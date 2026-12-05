from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from backend.app.api.auth import get_current_account
from backend.app.domain.accounts import UserAccount
from backend.app.services.observability import get_correlation_id
from backend.app.services.report_jobs import ReportJobError, ReportJobService


router = APIRouter(prefix="/academic/reports", tags=["report-jobs"])


class ReportJobRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    report_type: str = Field(min_length=1, max_length=80)
    filters: dict[str, Any]
    measures: list[str] | None = Field(default=None, min_length=1, max_length=4)


def get_report_job_service(request: Request) -> ReportJobService:
    return request.app.state.report_job_service


def _failure(exc: ReportJobError) -> HTTPException:
    return HTTPException(
        status_code=exc.status,
        detail={
            "code": exc.code,
            "message": str(exc),
            "correlation_id": get_correlation_id(),
            "field_errors": [],
        },
        headers={"Cache-Control": "no-store"},
    )


def _create(
    *,
    export: bool,
    payload: ReportJobRequest,
    response: Response,
    actor: UserAccount,
    service: ReportJobService,
    idempotency_key: str | None,
) -> dict[str, Any]:
    response.headers["Cache-Control"] = "no-store"
    if idempotency_key is None:
        raise _failure(ReportJobError("Idempotency-Key é obrigatório.", code="PRECONDITION_REQUIRED", status=428))
    try:
        result = service.create(
            actor,
            report_type=payload.report_type,
            filters=payload.filters,
            idempotency_key=idempotency_key,
            export=export,
            measures=payload.measures,
        )
    except ReportJobError as exc:
        raise _failure(exc) from exc
    response.status_code = 200 if result.replay else 202
    if result.replay:
        response.headers["Idempotent-Replay"] = "true"
    return {"task": service.task_payload(result.task)}


@router.get("/capabilities")
def report_capabilities(
    response: Response,
    actor: UserAccount = Depends(get_current_account),
    service: ReportJobService = Depends(get_report_job_service),
) -> dict[str, bool]:
    response.headers["Cache-Control"] = "no-store"
    return service.capabilities(actor)


@router.post("/jobs", status_code=202)
def create_report_job(
    payload: ReportJobRequest,
    response: Response,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    actor: UserAccount = Depends(get_current_account),
    service: ReportJobService = Depends(get_report_job_service),
) -> dict[str, Any]:
    return _create(export=False, payload=payload, response=response, actor=actor, service=service, idempotency_key=idempotency_key)


@router.post("/exports", status_code=202)
def create_report_export(
    payload: ReportJobRequest,
    response: Response,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    actor: UserAccount = Depends(get_current_account),
    service: ReportJobService = Depends(get_report_job_service),
) -> dict[str, Any]:
    return _create(export=True, payload=payload, response=response, actor=actor, service=service, idempotency_key=idempotency_key)


@router.get("/jobs/{task_id}/result")
def report_job_result(
    task_id: str,
    response: Response,
    page_size: int = Query(default=25, ge=1, le=100),
    cursor: str | None = Query(default=None, max_length=2048),
    actor: UserAccount = Depends(get_current_account),
    service: ReportJobService = Depends(get_report_job_service),
) -> dict[str, Any]:
    response.headers["Cache-Control"] = "no-store"
    try:
        status, payload = service.snapshot_page(actor, task_id, page_size=page_size, cursor=cursor)
    except ReportJobError as exc:
        raise _failure(exc) from exc
    response.status_code = status
    return payload


@router.get("/exports/{task_id}/download")
def report_export_download(
    task_id: str,
    actor: UserAccount = Depends(get_current_account),
    service: ReportJobService = Depends(get_report_job_service),
) -> StreamingResponse:
    try:
        stream, headers = service.download(actor, task_id)
    except ReportJobError as exc:
        raise _failure(exc) from exc
    return StreamingResponse(stream, media_type="text/csv", headers=headers)
