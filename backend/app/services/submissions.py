from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol
from uuid import uuid4

from backend.app.domain.academic import AcademicActivityVersionStatus, AcademicCatalogState
from backend.app.domain.academic_binding import AcademicBindingStatus
from backend.app.domain.accounts import UserAccount, UserProfile
from backend.app.domain.authorization import (
    AuthorizationDecision,
    AuthorizationRequest,
    Capability,
    decide_authorization,
)
from backend.app.domain.certificates import validate_certificate_file
from backend.app.domain.submissions import (
    AcademicSubmission,
    AcademicSubmissionStatus,
    FINAL_SUBMISSION_STATUSES,
    InvalidSubmissionError,
    InvalidSubmissionEvidenceError,
    SubmissionComplementRequest,
    SubmissionDecisionSnapshot,
    SubmissionError,
    SubmissionEvidence,
    SubmissionNotFoundError,
    SubmissionPermissionError,
    SubmissionStateError,
    SubmissionTimelineEntry,
    SubmissionVersionConflictError,
)
from backend.app.infrastructure.submission_repositories import PostgresSubmissionRepository
from backend.app.infrastructure.evidence_storage import LocalEvidenceStorage
from backend.app.services.evidence_storage import EvidenceIntegrity
from backend.app.services.validator_scope import (
    ValidatorCourseScopePermissionError,
    ValidatorCourseScopeService,
)


class SubmissionBindingRepository(Protocol):
    def get_binding_for_student(self, student_user_id: str): ...


class SubmissionCatalogRepository(Protocol):
    def get_course(self, course_id: str): ...

    def get_grade(self, course_id: str, grade_id: str): ...

    def get_academic_activity(self, *, course_id: str, grade_id: str, activity_id: str): ...

    def get_academic_activity_version(self, *, course_id: str, grade_id: str, activity_version_id: str): ...


class SubmissionCapabilityRepository(Protocol):
    def list_active_capabilities(self, user_id: str) -> frozenset[Capability]: ...


@dataclass(frozen=True, slots=True)
class CreateSubmissionCommand:
    activity_id: str
    activity_version_id: str
    form_data: dict[str, object]
    observations: str | None = None


@dataclass(frozen=True, slots=True)
class DecideSubmissionCommand:
    outcome: AcademicSubmissionStatus
    recognized_hours: int
    reason: str


@dataclass(frozen=True, slots=True)
class ComplementEvidenceCommand:
    original_filename: str
    content: bytes
    content_type: str | None
    replaces_evidence_id: str | None = None


class AcademicSubmissionService:
    COMPLEMENT_EDITABLE_FIELDS = frozenset(
        {
            "declared_hours",
            "realization_month",
            "realization_year",
            "reference_semester",
            "institution",
            "proof_type",
        }
    )

    def __init__(
        self,
        *,
        repository: PostgresSubmissionRepository,
        binding_repository: SubmissionBindingRepository,
        catalog_repository: SubmissionCatalogRepository,
        validator_scope_service: ValidatorCourseScopeService,
        evidence_storage: LocalEvidenceStorage,
        max_upload_bytes: int,
        capability_repository: SubmissionCapabilityRepository | None = None,
    ) -> None:
        self._repository = repository
        self._binding_repository = binding_repository
        self._catalog = catalog_repository
        self._validator_scope = validator_scope_service
        self._evidence_storage = evidence_storage
        self._max_upload_bytes = max_upload_bytes
        self._capability_repository = capability_repository

    def create(self, account: UserAccount, command: CreateSubmissionCommand) -> AcademicSubmission:
        self._require_student_access(account)
        binding = self._confirmed_binding(account.user_id)
        activity, version = self._current_activity_context(
            course_id=binding.course_id,
            grade_id=binding.current_grade_id,
            activity_id=command.activity_id,
            activity_version_id=command.activity_version_id,
            require_active=True,
        )
        form_data = self._normalize_form(command.form_data)
        observations = self._normalize_observations(command.observations)
        now = datetime.now(UTC)
        return self._repository.create(
            AcademicSubmission(
                submission_id=str(uuid4()),
                student_user_id=account.user_id,
                binding_id=binding.binding_id,
                course_id=binding.course_id,
                grade_id=binding.current_grade_id,
                activity_id=activity.activity_id,
                activity_version_id=version.activity_version_id,
                form_data=form_data,
                observations=observations,
                status=AcademicSubmissionStatus.DRAFT,
                state_version=1,
                created_at=now,
                updated_at=now,
            )
        )

    def get_for_student(self, account: UserAccount, submission_id: str) -> AcademicSubmission:
        self._require_student_access(account)
        submission = self._repository.get(submission_id, student_user_id=account.user_id)
        if submission is None:
            raise SubmissionNotFoundError("Submissão não encontrada para este aluno.")
        return submission

    def list_for_student(self, account: UserAccount) -> list[AcademicSubmission]:
        self._require_student_access(account)
        return self._repository.list_for_student(account.user_id)

    def update(
        self,
        account: UserAccount,
        *,
        submission_id: str,
        expected_version: int,
        form_data: dict[str, object],
        observations: str | None,
    ) -> AcademicSubmission:
        current = self.get_for_student(account, submission_id)
        if current.status is not AcademicSubmissionStatus.DRAFT:
            raise SubmissionStateError("Somente uma Submissão DRAFT pode ser editada.")
        updated = self._repository.update_draft(
            submission_id,
            student_user_id=account.user_id,
            expected_version=expected_version,
            form_data=self._normalize_form(form_data),
            observations=self._normalize_observations(observations),
            actor_user_id=account.user_id,
        )
        if updated is None:
            raise SubmissionVersionConflictError("A versão da Submissão está obsoleta.")
        return updated

    def add_evidence(
        self,
        account: UserAccount,
        *,
        submission_id: str,
        original_filename: str,
        content: bytes,
        content_type: str | None,
    ) -> SubmissionEvidence:
        submission = self.get_for_student(account, submission_id)
        if submission.status not in {
            AcademicSubmissionStatus.DRAFT,
            AcademicSubmissionStatus.NEEDS_INFORMATION,
        }:
            raise SubmissionStateError("O comprovante só pode ser anexado em DRAFT ou NEEDS_INFORMATION.")
        if len(self._repository.list_evidence(submission_id)) >= 5:
            raise InvalidSubmissionEvidenceError("A Submissão pode possuir no máximo cinco comprovantes.")
        try:
            filename, extension, size_bytes = validate_certificate_file(
                original_filename=original_filename,
                content=content,
                declared_content_type=content_type,
                max_size_bytes=self._max_upload_bytes,
            )
            stored = self._evidence_storage.store(content)
        except Exception as exc:
            if isinstance(exc, (SubmissionError, InvalidSubmissionEvidenceError)):
                raise
            raise InvalidSubmissionEvidenceError(str(exc)) from exc
        evidence = SubmissionEvidence(
            evidence_id=str(uuid4()),
            submission_id=submission_id,
            position=0,
            original_filename=filename,
            storage_reference=stored.reference,
            content_hash_algorithm=stored.integrity.algorithm,
            content_hash=stored.integrity.digest,
            extension=extension,
            size_bytes=size_bytes,
            mime_type={
                "pdf": "application/pdf",
                "jpg": "image/jpeg",
                "jpeg": "image/jpeg",
                "png": "image/png",
            }[extension],
            uploaded_at=datetime.now(UTC),
        )
        try:
            return self._repository.add_evidence(evidence, actor_user_id=account.user_id)
        except Exception:
            self._evidence_storage.delete(stored.reference)
            raise

    def list_evidence(self, account: UserAccount, submission_id: str) -> list[SubmissionEvidence]:
        self._authorized_read(account, submission_id)
        return self._repository.list_evidence(submission_id)

    def read_evidence(
        self, account: UserAccount, *, submission_id: str, evidence_id: str
    ) -> tuple[SubmissionEvidence, bytes] | None:
        self._authorized_read(account, submission_id)
        evidence = next(
            (item for item in self._repository.list_evidence(submission_id) if item.evidence_id == evidence_id),
            None,
        )
        if evidence is None:
            return None
        content = self._evidence_storage.read(
            evidence.storage_reference,
            expected_integrity=EvidenceIntegrity(
                evidence.content_hash_algorithm, evidence.content_hash
            ),
        )
        return evidence, content.content

    def submit(self, account: UserAccount, submission_id: str) -> AcademicSubmission:
        submission = self.get_for_student(account, submission_id)
        if submission.status is not AcademicSubmissionStatus.DRAFT:
            raise SubmissionStateError("Somente uma Submissão DRAFT pode ser enviada.")
        if not self._repository.list_evidence(submission_id):
            raise InvalidSubmissionError("A Submissão exige ao menos um comprovante digital.")
        binding = self._confirmed_binding(account.user_id)
        if binding.course_id != submission.course_id or binding.current_grade_id != submission.grade_id:
            raise SubmissionStateError(
                "A Grade atual do vínculo mudou; crie nova Submissão para o contexto vigente."
            )
        self._current_activity_context(
            course_id=submission.course_id,
            grade_id=submission.grade_id,
            activity_id=submission.activity_id,
            activity_version_id=submission.activity_version_id,
            require_active=True,
        )
        updated = self._repository.transition(
            submission_id,
            actor_user_id=account.user_id,
            from_statuses=(AcademicSubmissionStatus.DRAFT,),
            target_status=AcademicSubmissionStatus.SUBMITTED,
        )
        if updated is None:
            raise SubmissionStateError("A Submissão não está mais em DRAFT.")
        return updated

    def cancel(self, account: UserAccount, submission_id: str) -> AcademicSubmission:
        submission = self.get_for_student(account, submission_id)
        if submission.status in FINAL_SUBMISSION_STATUSES or submission.status is AcademicSubmissionStatus.CANCELLED:
            raise SubmissionStateError("A Submissão já possui estado final e não pode ser cancelada.")
        updated = self._repository.transition(
            submission_id,
            actor_user_id=account.user_id,
            from_statuses=(
                AcademicSubmissionStatus.DRAFT,
                AcademicSubmissionStatus.SUBMITTED,
                AcademicSubmissionStatus.UNDER_REVIEW,
                AcademicSubmissionStatus.NEEDS_INFORMATION,
            ),
            target_status=AcademicSubmissionStatus.CANCELLED,
            reason="CANCELLED_BY_STUDENT",
        )
        if updated is None:
            raise SubmissionStateError("A Submissão não pode mais ser cancelada.")
        return updated

    def start_review(self, account: UserAccount, submission_id: str) -> AcademicSubmission:
        submission = self._get_for_validator(account, submission_id)
        updated = self._repository.transition(
            submission_id,
            actor_user_id=account.user_id,
            from_statuses=(AcademicSubmissionStatus.SUBMITTED,),
            target_status=AcademicSubmissionStatus.UNDER_REVIEW,
        )
        if updated is None:
            raise SubmissionStateError("A Submissão não está aguardando análise.")
        return updated

    def request_information(
        self,
        account: UserAccount,
        *,
        submission_id: str,
        requested_form_fields: list[str],
        request_evidence: bool,
        request_observations: bool,
        instruction: str,
    ) -> tuple[AcademicSubmission, SubmissionComplementRequest]:
        submission = self._get_for_validator(account, submission_id)
        normalized_instruction = self._required_reason(instruction)
        normalized_fields = self._requested_form_fields(submission, requested_form_fields)
        if not normalized_fields and not request_evidence and not request_observations:
            raise InvalidSubmissionError("Selecione ao menos um item para complementar.")
        result = self._repository.request_complement(
            submission_id,
            actor_user_id=account.user_id,
            requested_form_fields=normalized_fields,
            request_evidence=request_evidence,
            request_observations=request_observations,
            instruction=normalized_instruction,
        )
        if result is None:
            raise SubmissionStateError("A Submissão não está em análise ou já possui complemento pendente.")
        return result

    def complement(
        self,
        account: UserAccount,
        *,
        submission_id: str,
        form_data: dict[str, object],
        observations: str | None,
    ) -> AcademicSubmission:
        raise InvalidSubmissionError("O complemento deve informar a solicitação e os itens autorizados.")

    def respond_complement(
        self,
        account: UserAccount,
        *,
        submission_id: str,
        request_id: str,
        form_data: dict[str, object],
        observations: str | None,
        evidence: ComplementEvidenceCommand | None,
    ) -> AcademicSubmission:
        current = self.get_for_student(account, submission_id)
        if current.status is not AcademicSubmissionStatus.NEEDS_INFORMATION:
            raise SubmissionStateError("A Submissão não aceita complemento neste momento.")
        requests = self._repository.list_complement_requests(submission_id)
        request = next((item for item in requests if item.request_id == request_id), None)
        if request is None or request.response_id is not None:
            raise SubmissionStateError("A solicitação de complemento não está mais aberta.")
        partial_form = self._normalize_partial_form(form_data)
        requested_fields = set(request.requested_form_fields)
        if set(partial_form) != requested_fields:
            raise InvalidSubmissionError(
                "A resposta deve conter exatamente os campos indicados pelo Professor."
            )
        merged_form = dict(current.form_data)
        merged_form.update(partial_form)
        additional_observations = self._normalize_observations(observations)
        if request.request_observations and not additional_observations:
            raise InvalidSubmissionError("Informe as observações adicionais solicitadas.")
        if not request.request_observations and additional_observations:
            raise InvalidSubmissionError("Observações adicionais não foram solicitadas nesta rodada.")
        result_observations = current.observations
        if additional_observations:
            result_observations = (
                f"{current.observations}\n\nComplemento da rodada {request.round_number}: "
                f"{additional_observations}"
                if current.observations
                else additional_observations
            )
        if request.request_evidence and evidence is None:
            raise InvalidSubmissionEvidenceError("Anexe o novo comprovante solicitado.")
        if not request.request_evidence and evidence is not None:
            raise InvalidSubmissionEvidenceError("Comprovante novo não foi solicitado nesta rodada.")

        stored_reference: str | None = None
        prepared_evidence: SubmissionEvidence | None = None
        try:
            if evidence is not None:
                try:
                    filename, extension, size_bytes = validate_certificate_file(
                        original_filename=evidence.original_filename,
                        content=evidence.content,
                        declared_content_type=evidence.content_type,
                        max_size_bytes=self._max_upload_bytes,
                    )
                except Exception as exc:
                    raise InvalidSubmissionEvidenceError(str(exc)) from exc
                stored = self._evidence_storage.store(evidence.content)
                stored_reference = stored.reference
                existing_evidence = self._repository.list_evidence(submission_id)
                replacement_id = evidence.replaces_evidence_id or (
                    existing_evidence[-1].evidence_id if existing_evidence else None
                )
                if replacement_id is not None and not any(
                    item.evidence_id == replacement_id for item in existing_evidence
                ):
                    raise InvalidSubmissionEvidenceError("O comprovante anterior indicado não pertence à Submissão.")
                prepared_evidence = SubmissionEvidence(
                    evidence_id=str(uuid4()),
                    submission_id=submission_id,
                    position=0,
                    original_filename=filename,
                    storage_reference=stored.reference,
                    content_hash_algorithm=stored.integrity.algorithm,
                    content_hash=stored.integrity.digest,
                    extension=extension,
                    size_bytes=size_bytes,
                    mime_type={
                        "pdf": "application/pdf",
                        "jpg": "image/jpeg",
                        "jpeg": "image/jpeg",
                        "png": "image/png",
                    }[extension],
                    uploaded_at=datetime.now(UTC),
                    complement_request_id=request_id,
                    replaces_evidence_id=replacement_id,
                )
            updated = self._repository.respond_complement(
                submission_id,
                student_user_id=account.user_id,
                request_id=request_id,
                form_data=merged_form,
                previous_form_data=current.form_data,
                response_observations=additional_observations,
                previous_observations=current.observations,
                result_observations=result_observations,
                evidence=prepared_evidence,
            )
            if updated is None:
                raise SubmissionStateError("A Submissão não aceita complemento neste momento.")
        except Exception:
            if stored_reference is not None:
                self._evidence_storage.delete(stored_reference)
            raise
        return updated

    def complement_requests(
        self, account: UserAccount, submission_id: str
    ) -> list[SubmissionComplementRequest]:
        self._authorized_read(account, submission_id)
        return self._repository.list_complement_requests(submission_id)

    def decide(
        self,
        account: UserAccount,
        *,
        submission_id: str,
        command: DecideSubmissionCommand,
    ) -> tuple[AcademicSubmission, SubmissionDecisionSnapshot]:
        submission = self._get_for_validator(account, submission_id)
        if command.outcome not in {AcademicSubmissionStatus.APPROVED, AcademicSubmissionStatus.REJECTED}:
            raise InvalidSubmissionError("A decisão deve ser APPROVED ou REJECTED.")
        reason = self._required_reason(command.reason)
        if command.recognized_hours < 0 or command.recognized_hours > 1000:
            raise InvalidSubmissionError("Horas reconhecidas devem estar entre 0 e 1000.")
        declared_hours = submission.form_data.get("declared_hours")
        if isinstance(declared_hours, int) and command.recognized_hours > declared_hours:
            raise InvalidSubmissionError("Horas reconhecidas não podem exceder a carga declarada.")
        if command.outcome is AcademicSubmissionStatus.REJECTED and command.recognized_hours != 0:
            raise InvalidSubmissionError("Uma Submissão rejeitada não pode reconhecer horas.")
        activity = self._catalog.get_academic_activity(
            course_id=submission.course_id, grade_id=submission.grade_id, activity_id=submission.activity_id
        )
        version = self._catalog.get_academic_activity_version(
            course_id=submission.course_id, grade_id=submission.grade_id, activity_version_id=submission.activity_version_id
        )
        if activity is None or version is None:
            raise InvalidSubmissionError("O contexto acadêmico da Submissão não está disponível.")
        evidence = self._repository.list_evidence(submission_id)
        snapshot = {
            "schema_version": 1,
            "student": {"user_id": submission.student_user_id},
            "binding": {"binding_id": submission.binding_id, "course_id": submission.course_id, "grade_id": submission.grade_id},
            "course": {"course_id": submission.course_id},
            "grade": {"grade_id": submission.grade_id},
            "activity": {
                "activity_id": activity.activity_id,
                "name": activity.name,
                "required_hours": activity.required_hours,
            },
            "activity_version": {
                "activity_version_id": version.activity_version_id,
                "version_number": version.version_number,
                "checksum": version.checksum,
                "canonical_content": version.canonical_content,
                "effective_from": version.effective_from.isoformat(),
                "effective_to": version.effective_to.isoformat() if version.effective_to else None,
            },
            "rules_applied": {
                "items": version.canonical_content.get("items", []),
                "global_rules": version.canonical_content.get("global_rules", []),
            },
            "form_data": submission.form_data,
            "observations": submission.observations,
            "evidence": [
                {
                    "evidence_id": item.evidence_id,
                    "position": item.position,
                    "original_filename": item.original_filename,
                    "storage_reference": item.storage_reference,
                    "content_hash_algorithm": item.content_hash_algorithm,
                    "content_hash": item.content_hash,
                    "extension": item.extension,
                    "size_bytes": item.size_bytes,
                    "mime_type": item.mime_type,
                    "uploaded_at": item.uploaded_at.isoformat(),
                }
                for item in evidence
            ],
            "validator": {"user_id": account.user_id},
            "outcome": command.outcome.value,
            "recognized_hours": command.recognized_hours,
            "decided_at": datetime.now(UTC).isoformat(),
        }
        result = self._repository.decide(
            submission_id,
            actor_user_id=account.user_id,
            outcome=command.outcome,
            recognized_hours=command.recognized_hours,
            reason=reason,
            snapshot=snapshot,
        )
        if result is None:
            raise SubmissionStateError("APPROVED/REJECTED são decisões finais e não podem ser sobrescritas.")
        return result

    def timeline(self, account: UserAccount, submission_id: str) -> list[SubmissionTimelineEntry]:
        submission = self._authorized_read(account, submission_id)
        return self._repository.list_timeline(submission.submission_id)

    def snapshots(self, account: UserAccount, submission_id: str) -> list[SubmissionDecisionSnapshot]:
        submission = self._authorized_read(account, submission_id)
        return self._repository.list_snapshots(submission.submission_id)

    def list_for_validator(self, account: UserAccount) -> list[AcademicSubmission]:
        self._require_capability(account, Capability.VALIDATE_CERTIFICATES)
        if account.profile is not UserProfile.VALIDADOR or not account.active:
            raise SubmissionPermissionError("Somente Professor Validador ativo pode acessar a fila.")
        course_ids = self._validator_scope.list_active_course_ids_for_capability(
            account, Capability.VALIDATE_CERTIFICATES
        )
        return self._repository.list_for_validator(course_ids)

    def _get_for_validator(self, account: UserAccount, submission_id: str) -> AcademicSubmission:
        self._require_capability(account, Capability.VALIDATE_CERTIFICATES)
        if account.profile is not UserProfile.VALIDADOR or not account.active:
            raise SubmissionPermissionError("Somente Professor Validador ativo pode avaliar Submissões.")
        submission = self._repository.get(submission_id)
        if submission is None:
            raise SubmissionNotFoundError("Submissão não encontrada.")
        try:
            self._validator_scope.require_validator_course_scope(account, submission.course_id)
        except ValidatorCourseScopePermissionError as exc:
            raise SubmissionPermissionError(str(exc)) from exc
        return submission

    def _authorized_read(self, account: UserAccount, submission_id: str) -> AcademicSubmission:
        if account.profile is UserProfile.ALUNO:
            return self.get_for_student(account, submission_id)
        return self._get_for_validator(account, submission_id)

    def _confirmed_binding(self, student_user_id: str):
        binding = self._binding_repository.get_binding_for_student(student_user_id)
        if binding is None or binding.status is not AcademicBindingStatus.CONFIRMED:
            raise InvalidSubmissionError("Submissão exige vínculo acadêmico confirmado pelo Professor Validador.")
        if not binding.course_id or not binding.current_grade_id:
            raise InvalidSubmissionError("Vínculo confirmado sem Curso ou Grade atual.")
        return binding

    def _current_activity_context(
        self,
        *,
        course_id: str,
        grade_id: str,
        activity_id: str,
        activity_version_id: str,
        require_active: bool,
    ):
        activity = self._catalog.get_academic_activity(
            course_id=course_id, grade_id=grade_id, activity_id=activity_id
        )
        version = self._catalog.get_academic_activity_version(
            course_id=course_id, grade_id=grade_id, activity_version_id=activity_version_id
        )
        if activity is None or version is None or version.activity_id != activity_id:
            raise InvalidSubmissionError("AC, versão ou Grade não pertencem ao contexto acadêmico do vínculo.")
        if require_active and (
            activity.state is not AcademicCatalogState.ACTIVE
            or version.status is not AcademicActivityVersionStatus.ACTIVE
            or version.effective_from > datetime.now(UTC)
            or (version.effective_to is not None and datetime.now(UTC) >= version.effective_to)
        ):
            raise InvalidSubmissionError("A AC e sua versão precisam estar vigentes para a Submissão.")
        return activity, version

    @staticmethod
    def _normalize_form(form_data: dict[str, object]) -> dict[str, object]:
        if not isinstance(form_data, dict) or not form_data:
            raise InvalidSubmissionError("O formulário estruturado não pode ser vazio.")
        if "declared_hours" in form_data:
            declared = form_data["declared_hours"]
            if not isinstance(declared, int) or isinstance(declared, bool) or not 1 <= declared <= 1000:
                raise InvalidSubmissionError("declared_hours deve ser um inteiro entre 1 e 1000.")
        return dict(form_data)

    @staticmethod
    def _normalize_partial_form(form_data: dict[str, object]) -> dict[str, object]:
        if not isinstance(form_data, dict):
            raise InvalidSubmissionError("Os campos complementares devem ser um objeto.")
        normalized = dict(form_data)
        if "declared_hours" in normalized:
            declared = normalized["declared_hours"]
            if not isinstance(declared, int) or isinstance(declared, bool) or not 1 <= declared <= 1000:
                raise InvalidSubmissionError("declared_hours deve ser um inteiro entre 1 e 1000.")
        return normalized

    @staticmethod
    def _requested_form_fields(
        submission: AcademicSubmission, fields: list[str]
    ) -> tuple[str, ...]:
        normalized: list[str] = []
        for field in fields:
            name = field.strip()
            if not name or name in normalized:
                continue
            if name not in submission.form_data:
                raise InvalidSubmissionError(f"O campo solicitado não existe na Submissão: {name}.")
            if name not in AcademicSubmissionService.COMPLEMENT_EDITABLE_FIELDS:
                raise InvalidSubmissionError(
                    f"O campo solicitado não pode ser editado pelo aluno: {name}."
                )
            normalized.append(name)
        return tuple(normalized)

    @staticmethod
    def _normalize_observations(value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        if len(normalized) > 4000:
            raise InvalidSubmissionError("Observações devem ter no máximo 4000 caracteres.")
        return normalized or None

    @staticmethod
    def _required_reason(value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise InvalidSubmissionError("A justificativa é obrigatória.")
        if len(normalized) > 2000:
            raise InvalidSubmissionError("A justificativa deve ter no máximo 2000 caracteres.")
        return normalized

    @staticmethod
    def _require_student(account: UserAccount) -> None:
        if account.profile is not UserProfile.ALUNO or not account.active:
            raise SubmissionPermissionError("Apenas contas de aluno ativas podem operar Submissões.")

    def _require_student_access(self, account: UserAccount) -> None:
        self._require_student(account)
        self._require_capability(account, Capability.SUBMIT_OWN_CERTIFICATES)

    def _require_capability(self, account: UserAccount, capability: Capability) -> None:
        try:
            grants = (
                self._capability_repository.list_active_capabilities(account.user_id)
                if self._capability_repository is not None
                else frozenset()
            )
        except Exception as exc:
            raise SubmissionPermissionError(
                "Não foi possível confirmar as capacidades persistidas."
            ) from exc
        if decide_authorization(
            AuthorizationRequest(
                actor=account,
                required_capability=capability,
                granted_capabilities=grants,
            )
        ) is not AuthorizationDecision.ALLOW:
            raise SubmissionPermissionError(
                f"Conta sem a capacidade persistida {capability.value}."
            )
