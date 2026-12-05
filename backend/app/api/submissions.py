from __future__ import annotations

import base64
import binascii
from typing import Literal

from fastapi import APIRouter, Body, Depends, Header, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from starlette.responses import JSONResponse

from backend.app.api.auth import get_current_account
from backend.app.domain.accounts import UserAccount
from backend.app.domain.submissions import (
    AcademicSubmission,
    AcademicSubmissionStatus,
    InvalidSubmissionError,
    InvalidSubmissionEvidenceError,
    SubmissionError,
    SubmissionNotFoundError,
    SubmissionPermissionError,
    SubmissionStateError,
    SubmissionVersionConflictError,
)
from backend.app.services.evidence_storage import EvidenceStorageError
from backend.app.services.submissions import (
    AcademicSubmissionService,
    CreateSubmissionCommand,
    ComplementEvidenceCommand,
    DecideSubmissionCommand,
)
from backend.app.domain.certificates import CERTIFICATE_FILE_MAX_BYTES


router = APIRouter(prefix="/academic", tags=["submissions"])

MAX_COMPLEMENT_BODY_BYTES = 2_700_000
MAX_COMPLEMENT_BASE64_LENGTH = ((2_000_000 + 2) // 3) * 4


class UploadBodyTooLargeError(ValueError):
    """Raised after the binary request stream exceeds the raw file limit."""


async def read_limited_upload_body(request: Request, max_bytes: int) -> bytes:
    """Read at most max_bytes from the request stream before validation."""

    declared_length = request.headers.get("content-length")
    if declared_length is not None:
        try:
            if int(declared_length) > max_bytes:
                raise UploadBodyTooLargeError
        except UploadBodyTooLargeError:
            raise
        except ValueError:
            # A malformed Content-Length is not trusted; the stream remains authoritative.
            pass

    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        if not chunk:
            continue
        total += len(chunk)
        if total > max_bytes:
            raise UploadBodyTooLargeError
        chunks.append(bytes(chunk))
    return b"".join(chunks)


class SubmissionFormRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    form_data: dict[str, object] = Field(min_length=1)
    observations: str | None = Field(default=None, max_length=4000)


class CreateSubmissionRequest(SubmissionFormRequest):
    activity_id: str = Field(min_length=1, max_length=120)
    activity_version_id: str = Field(min_length=1, max_length=120)


class SubmissionDecisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    outcome: Literal["APPROVED", "REJECTED"]
    recognized_hours: int = Field(ge=0, le=1000)
    reason: str = Field(min_length=1, max_length=2000)


class SubmissionInformationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    requested_form_fields: list[str] = Field(default_factory=list, max_length=30)
    request_evidence: bool = False
    request_observations: bool = False
    instruction: str = Field(min_length=1, max_length=2000)


class ComplementEvidenceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    original_filename: str = Field(min_length=1, max_length=255)
    content_type: str | None = Field(default=None, max_length=120)
    content_base64: str = Field(min_length=1, max_length=MAX_COMPLEMENT_BASE64_LENGTH)
    replaces_evidence_id: str | None = Field(default=None, min_length=1, max_length=120)


class ComplementResponseRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: str = Field(min_length=1, max_length=120)
    form_data: dict[str, object] = Field(default_factory=dict)
    observations: str | None = Field(default=None, max_length=4000)
    evidence: ComplementEvidenceRequest | None = None


class ComplementRequestResponse(BaseModel):
    request_id: str
    submission_id: str
    requested_by: str
    requested_at: str
    requested_form_fields: list[str]
    request_evidence: bool
    request_observations: bool
    instruction: str
    round_number: int
    response_id: str | None
    responded_at: str | None
    previous_form_data: dict[str, object] | None
    response_form_data: dict[str, object] | None
    previous_observations: str | None
    response_observations: str | None
    result_observations: str | None
    response_evidence_id: str | None


class SubmissionResponse(BaseModel):
    submission_id: str
    student_user_id: str
    binding_id: str
    course_id: str
    grade_id: str
    activity_id: str
    activity_version_id: str
    form_data: dict[str, object]
    observations: str | None
    status: AcademicSubmissionStatus
    state_version: int
    created_at: str
    updated_at: str
    submitted_at: str | None
    decided_at: str | None
    recognized_hours: int
    decision_reason: str | None
    complement_request: ComplementRequestResponse | None = None


class SubmissionEvidenceResponse(BaseModel):
    evidence_id: str
    submission_id: str
    position: int
    original_filename: str
    extension: str
    size_bytes: int
    mime_type: str
    content_hash_algorithm: str
    content_hash: str
    uploaded_at: str
    complement_request_id: str | None = None
    replaces_evidence_id: str | None = None


class SubmissionTimelineResponse(BaseModel):
    event_id: str
    submission_id: str
    event_type: str
    previous_status: AcademicSubmissionStatus | None
    new_status: AcademicSubmissionStatus
    actor_user_id: str
    reason: str | None
    occurred_at: str
    state_version: int


class SubmissionSnapshotResponse(BaseModel):
    snapshot_id: str
    submission_id: str
    event_id: str
    outcome: AcademicSubmissionStatus
    recognized_hours: int
    snapshot: dict[str, object]
    decided_by: str
    decided_at: str


def get_submission_service(request: Request) -> AcademicSubmissionService:
    return request.app.state.academic_submission_service


def _complement_request_response(item) -> ComplementRequestResponse:
    return ComplementRequestResponse(
        request_id=item.request_id,
        submission_id=item.submission_id,
        requested_by=item.requested_by,
        requested_at=item.requested_at.isoformat(),
        requested_form_fields=list(item.requested_form_fields),
        request_evidence=item.request_evidence,
        request_observations=item.request_observations,
        instruction=item.instruction,
        round_number=item.round_number,
        response_id=item.response_id,
        responded_at=item.responded_at.isoformat() if item.responded_at else None,
        previous_form_data=item.previous_form_data,
        response_form_data=item.response_form_data,
        previous_observations=item.previous_observations,
        response_observations=item.response_observations,
        result_observations=item.result_observations,
        response_evidence_id=item.response_evidence_id,
    )


def _response(submission: AcademicSubmission, complement_request=None) -> SubmissionResponse:
    return SubmissionResponse(
        submission_id=submission.submission_id,
        student_user_id=submission.student_user_id,
        binding_id=submission.binding_id,
        course_id=submission.course_id,
        grade_id=submission.grade_id,
        activity_id=submission.activity_id,
        activity_version_id=submission.activity_version_id,
        form_data=submission.form_data,
        observations=submission.observations,
        status=submission.status,
        state_version=submission.state_version,
        created_at=submission.created_at.isoformat(),
        updated_at=submission.updated_at.isoformat(),
        submitted_at=submission.submitted_at.isoformat() if submission.submitted_at else None,
        decided_at=submission.decided_at.isoformat() if submission.decided_at else None,
        recognized_hours=submission.recognized_hours,
        decision_reason=submission.decision_reason,
        complement_request=(
            _complement_request_response(complement_request)
            if complement_request is not None
            else None
        ),
    )


def _evidence_response(item) -> SubmissionEvidenceResponse:
    return SubmissionEvidenceResponse(
        evidence_id=item.evidence_id,
        submission_id=item.submission_id,
        position=item.position,
        original_filename=item.original_filename,
        extension=item.extension,
        size_bytes=item.size_bytes,
        mime_type=item.mime_type,
        content_hash_algorithm=item.content_hash_algorithm,
        content_hash=item.content_hash,
        uploaded_at=item.uploaded_at.isoformat(),
        complement_request_id=item.complement_request_id,
        replaces_evidence_id=item.replaces_evidence_id,
    )


def _handle_error(exc: Exception) -> HTTPException:
    if isinstance(exc, SubmissionPermissionError):
        return HTTPException(status_code=403, detail=str(exc))
    if isinstance(exc, SubmissionNotFoundError):
        return HTTPException(status_code=404, detail=str(exc))
    if isinstance(exc, SubmissionVersionConflictError):
        return HTTPException(status_code=412, detail={"code": "VERSION_CONFLICT", "message": str(exc)})
    if isinstance(exc, SubmissionStateError):
        return HTTPException(status_code=409, detail={"code": "SUBMISSION_STATE_DENIED", "message": str(exc)})
    if isinstance(exc, (InvalidSubmissionError, InvalidSubmissionEvidenceError)):
        if "tamanho máximo" in str(exc):
            return HTTPException(status_code=413, detail={"code": "FILE_TOO_LARGE", "message": str(exc)})
        return HTTPException(status_code=400, detail=str(exc))
    return HTTPException(status_code=500, detail="Não foi possível concluir a operação da Submissão.")


def _version(if_match: str | None, current: int) -> int:
    if if_match is None:
        return current
    value = if_match.strip().strip('"')
    try:
        parsed = int(value)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail={"code": "INVALID_VERSION", "message": "If-Match inválido."}) from exc
    return parsed


@router.post("/submissions", response_model=SubmissionResponse, status_code=201)
def create_submission(
    payload: CreateSubmissionRequest,
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicSubmissionService = Depends(get_submission_service),
) -> SubmissionResponse:
    try:
        submission = service.create(
            current_account,
            CreateSubmissionCommand(
                activity_id=payload.activity_id,
                activity_version_id=payload.activity_version_id,
                form_data=payload.form_data,
                observations=payload.observations,
            ),
        )
    except SubmissionError as exc:
        raise _handle_error(exc) from exc
    return _response(submission)


@router.get("/submissions", response_model=list[SubmissionResponse])
def list_submissions(
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicSubmissionService = Depends(get_submission_service),
) -> list[SubmissionResponse]:
    try:
        return [_response(item) for item in service.list_for_student(current_account)]
    except SubmissionError as exc:
        raise _handle_error(exc) from exc


@router.get("/submissions/{submission_id}", response_model=SubmissionResponse)
def read_submission(
    submission_id: str,
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicSubmissionService = Depends(get_submission_service),
) -> SubmissionResponse:
    try:
        return _response(service.get_for_student(current_account, submission_id))
    except SubmissionError as exc:
        raise _handle_error(exc) from exc


@router.put("/submissions/{submission_id}", response_model=SubmissionResponse)
def update_submission(
    submission_id: str,
    payload: SubmissionFormRequest,
    if_match: str | None = Header(default=None, alias="If-Match"),
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicSubmissionService = Depends(get_submission_service),
) -> SubmissionResponse:
    try:
        current = service.get_for_student(current_account, submission_id)
        updated = service.update(
            current_account,
            submission_id=submission_id,
            expected_version=_version(if_match, current.state_version),
            form_data=payload.form_data,
            observations=payload.observations,
        )
    except SubmissionError as exc:
        raise _handle_error(exc) from exc
    return _response(updated)


@router.post("/submissions/{submission_id}/evidence", response_model=SubmissionEvidenceResponse, status_code=201)
async def upload_submission_evidence(
    submission_id: str,
    request: Request,
    x_sgi_filename: str = Header(..., alias="X-SGI-Filename"),
    content_type: str | None = Header(default=None, alias="Content-Type"),
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicSubmissionService = Depends(get_submission_service),
) -> SubmissionEvidenceResponse:
    try:
        content = await read_limited_upload_body(request, CERTIFICATE_FILE_MAX_BYTES)
    except UploadBodyTooLargeError:
        return JSONResponse(
            status_code=413,
            content={
                "detail": {
                    "code": "PAYLOAD_TOO_LARGE",
                    "message": "O comprovante excede o limite de 2 MB.",
                }
            },
        )
    try:
        evidence = service.add_evidence(
            current_account,
            submission_id=submission_id,
            original_filename=x_sgi_filename,
            content=content,
            content_type=content_type,
        )
    except SubmissionError as exc:
        raise _handle_error(exc) from exc
    return _evidence_response(evidence)


@router.get("/submissions/{submission_id}/evidence", response_model=list[SubmissionEvidenceResponse])
def list_submission_evidence(
    submission_id: str,
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicSubmissionService = Depends(get_submission_service),
) -> list[SubmissionEvidenceResponse]:
    try:
        return [_evidence_response(item) for item in service.list_evidence(current_account, submission_id)]
    except SubmissionError as exc:
        raise _handle_error(exc) from exc


@router.get("/submissions/{submission_id}/evidence/{evidence_id}")
def read_submission_evidence(
    submission_id: str,
    evidence_id: str,
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicSubmissionService = Depends(get_submission_service),
) -> Response:
    try:
        result = service.read_evidence(current_account, submission_id=submission_id, evidence_id=evidence_id)
    except (SubmissionError, EvidenceStorageError) as exc:
        if isinstance(exc, EvidenceStorageError):
            raise HTTPException(status_code=503, detail="Comprovante indisponível ou inconsistente.") from exc
        raise _handle_error(exc) from exc
    if result is None:
        raise HTTPException(status_code=404, detail="Comprovante não encontrado.")
    evidence, content = result
    return Response(
        content=content,
        media_type=evidence.mime_type,
        headers={"Content-Disposition": f'inline; filename="{evidence.original_filename.replace(chr(34), "_")}"'},
    )


@router.get("/submissions/{submission_id}/complement-requests", response_model=list[ComplementRequestResponse])
def submission_complement_requests(
    submission_id: str,
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicSubmissionService = Depends(get_submission_service),
) -> list[ComplementRequestResponse]:
    try:
        return [_complement_request_response(item) for item in service.complement_requests(current_account, submission_id)]
    except SubmissionError as exc:
        raise _handle_error(exc) from exc


@router.post("/submissions/{submission_id}/submit", response_model=SubmissionResponse)
def submit_submission(
    submission_id: str,
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicSubmissionService = Depends(get_submission_service),
) -> SubmissionResponse:
    try:
        return _response(service.submit(current_account, submission_id))
    except SubmissionError as exc:
        raise _handle_error(exc) from exc


@router.post("/submissions/{submission_id}/complement", response_model=SubmissionResponse)
def complement_submission(
    submission_id: str,
    payload: ComplementResponseRequest,
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicSubmissionService = Depends(get_submission_service),
) -> SubmissionResponse:
    evidence = None
    if payload.evidence is not None:
        try:
            content = base64.b64decode(payload.evidence.content_base64, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise HTTPException(status_code=400, detail="Conteúdo do comprovante inválido.") from exc
        evidence = ComplementEvidenceCommand(
            original_filename=payload.evidence.original_filename,
            content=content,
            content_type=payload.evidence.content_type,
            replaces_evidence_id=payload.evidence.replaces_evidence_id,
        )
    try:
        return _response(service.respond_complement(
            current_account,
            submission_id=submission_id,
            request_id=payload.request_id,
            form_data=payload.form_data,
            observations=payload.observations,
            evidence=evidence,
        ))
    except SubmissionError as exc:
        raise _handle_error(exc) from exc


@router.post("/submissions/{submission_id}/cancel", response_model=SubmissionResponse)
def cancel_submission(
    submission_id: str,
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicSubmissionService = Depends(get_submission_service),
) -> SubmissionResponse:
    try:
        return _response(service.cancel(current_account, submission_id))
    except SubmissionError as exc:
        raise _handle_error(exc) from exc


@router.get("/submissions/{submission_id}/timeline", response_model=list[SubmissionTimelineResponse])
def submission_timeline(
    submission_id: str,
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicSubmissionService = Depends(get_submission_service),
) -> list[SubmissionTimelineResponse]:
    try:
        entries = service.timeline(current_account, submission_id)
    except SubmissionError as exc:
        raise _handle_error(exc) from exc
    return [SubmissionTimelineResponse(
        event_id=item.event_id,
        submission_id=item.submission_id,
        event_type=item.event_type,
        previous_status=item.previous_status,
        new_status=item.new_status,
        actor_user_id=item.actor_user_id,
        reason=item.reason,
        occurred_at=item.occurred_at.isoformat(),
        state_version=item.state_version,
    ) for item in entries]


@router.get("/submissions/{submission_id}/snapshots", response_model=list[SubmissionSnapshotResponse])
def submission_snapshots(
    submission_id: str,
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicSubmissionService = Depends(get_submission_service),
) -> list[SubmissionSnapshotResponse]:
    try:
        snapshots = service.snapshots(current_account, submission_id)
    except SubmissionError as exc:
        raise _handle_error(exc) from exc
    return [SubmissionSnapshotResponse(
        snapshot_id=item.snapshot_id,
        submission_id=item.submission_id,
        event_id=item.event_id,
        outcome=item.outcome,
        recognized_hours=item.recognized_hours,
        snapshot=item.snapshot,
        decided_by=item.decided_by,
        decided_at=item.decided_at.isoformat(),
    ) for item in snapshots]


@router.get("/validator-submissions", response_model=list[SubmissionResponse])
def validator_submissions(
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicSubmissionService = Depends(get_submission_service),
) -> list[SubmissionResponse]:
    try:
        return [_response(item) for item in service.list_for_validator(current_account)]
    except SubmissionError as exc:
        raise _handle_error(exc) from exc


@router.get("/validator-submissions/{submission_id}", response_model=SubmissionResponse)
def validator_submission(
    submission_id: str,
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicSubmissionService = Depends(get_submission_service),
) -> SubmissionResponse:
    try:
        return _response(service._get_for_validator(current_account, submission_id))
    except SubmissionError as exc:
        raise _handle_error(exc) from exc


@router.get("/validator-submissions/{submission_id}/evidence", response_model=list[SubmissionEvidenceResponse])
def validator_submission_evidence(
    submission_id: str,
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicSubmissionService = Depends(get_submission_service),
) -> list[SubmissionEvidenceResponse]:
    try:
        return [_evidence_response(item) for item in service.list_evidence(current_account, submission_id)]
    except SubmissionError as exc:
        raise _handle_error(exc) from exc


@router.get("/validator-submissions/{submission_id}/complement-requests", response_model=list[ComplementRequestResponse])
def validator_submission_complement_requests(
    submission_id: str,
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicSubmissionService = Depends(get_submission_service),
) -> list[ComplementRequestResponse]:
    try:
        return [_complement_request_response(item) for item in service.complement_requests(current_account, submission_id)]
    except SubmissionError as exc:
        raise _handle_error(exc) from exc


@router.get("/validator-submissions/{submission_id}/evidence/{evidence_id}")
def read_validator_submission_evidence(
    submission_id: str,
    evidence_id: str,
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicSubmissionService = Depends(get_submission_service),
) -> Response:
    try:
        result = service.read_evidence(current_account, submission_id=submission_id, evidence_id=evidence_id)
    except (SubmissionError, EvidenceStorageError) as exc:
        if isinstance(exc, EvidenceStorageError):
            raise HTTPException(status_code=503, detail="Comprovante indisponível ou inconsistente.") from exc
        raise _handle_error(exc) from exc
    if result is None:
        raise HTTPException(status_code=404, detail="Comprovante não encontrado.")
    evidence, content = result
    return Response(content=content, media_type=evidence.mime_type)


@router.get("/validator-submissions/{submission_id}/timeline", response_model=list[SubmissionTimelineResponse])
def validator_submission_timeline(
    submission_id: str,
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicSubmissionService = Depends(get_submission_service),
) -> list[SubmissionTimelineResponse]:
    try:
        entries = service.timeline(current_account, submission_id)
    except SubmissionError as exc:
        raise _handle_error(exc) from exc
    return [SubmissionTimelineResponse(
        event_id=item.event_id,
        submission_id=item.submission_id,
        event_type=item.event_type,
        previous_status=item.previous_status,
        new_status=item.new_status,
        actor_user_id=item.actor_user_id,
        reason=item.reason,
        occurred_at=item.occurred_at.isoformat(),
        state_version=item.state_version,
    ) for item in entries]


@router.get("/validator-submissions/{submission_id}/snapshots", response_model=list[SubmissionSnapshotResponse])
def validator_submission_snapshots(
    submission_id: str,
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicSubmissionService = Depends(get_submission_service),
) -> list[SubmissionSnapshotResponse]:
    try:
        snapshots = service.snapshots(current_account, submission_id)
    except SubmissionError as exc:
        raise _handle_error(exc) from exc
    return [SubmissionSnapshotResponse(
        snapshot_id=item.snapshot_id,
        submission_id=item.submission_id,
        event_id=item.event_id,
        outcome=item.outcome,
        recognized_hours=item.recognized_hours,
        snapshot=item.snapshot,
        decided_by=item.decided_by,
        decided_at=item.decided_at.isoformat(),
    ) for item in snapshots]


@router.post("/validator-submissions/{submission_id}/review", response_model=SubmissionResponse)
def review_submission(
    submission_id: str,
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicSubmissionService = Depends(get_submission_service),
) -> SubmissionResponse:
    try:
        return _response(service.start_review(current_account, submission_id))
    except SubmissionError as exc:
        raise _handle_error(exc) from exc


@router.post("/validator-submissions/{submission_id}/request-information", response_model=SubmissionResponse)
def request_submission_information(
    submission_id: str,
    payload: SubmissionInformationRequest,
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicSubmissionService = Depends(get_submission_service),
) -> SubmissionResponse:
    try:
        submission, request = service.request_information(
            current_account,
            submission_id=submission_id,
            requested_form_fields=payload.requested_form_fields,
            request_evidence=payload.request_evidence,
            request_observations=payload.request_observations,
            instruction=payload.instruction,
        )
        return _response(submission, request)
    except SubmissionError as exc:
        raise _handle_error(exc) from exc


@router.post("/validator-submissions/{submission_id}/decision", response_model=SubmissionResponse)
def decide_submission(
    submission_id: str,
    payload: SubmissionDecisionRequest,
    current_account: UserAccount = Depends(get_current_account),
    service: AcademicSubmissionService = Depends(get_submission_service),
) -> SubmissionResponse:
    try:
        submission, _snapshot = service.decide(
            current_account,
            submission_id=submission_id,
            command=DecideSubmissionCommand(
                outcome=AcademicSubmissionStatus(payload.outcome),
                recognized_hours=payload.recognized_hours,
                reason=payload.reason,
            ),
        )
        return _response(submission)
    except SubmissionError as exc:
        raise _handle_error(exc) from exc
