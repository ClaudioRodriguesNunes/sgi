from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol
from uuid import uuid4

from backend.app.domain.academic import AcademicStatus, CurriculumGrade
from backend.app.domain.academic_binding import (
    AcademicBinding,
    AcademicBindingStatus,
    CurriculumMigrationRequest,
    CurriculumMigrationStatus,
    EnrollmentDerivationStatus,
)
from backend.app.domain.accounts import UserAccount, UserProfile
from backend.app.services.validator_scope import (
    ValidatorCourseScopePermissionError,
    ValidatorCourseScopeService,
)


class AcademicBindingError(ValueError):
    """Base error for the vínculo and individual migration contract."""


class AcademicBindingNotFoundError(AcademicBindingError):
    pass


class AcademicBindingPermissionError(AcademicBindingError):
    pass


class InvalidAcademicBindingError(AcademicBindingError):
    pass


class CurriculumMigrationNotFoundError(AcademicBindingError):
    pass


class InvalidCurriculumMigrationError(AcademicBindingError):
    pass


class AcademicBindingRepository(Protocol):
    def get_binding_for_student(self, student_user_id: str) -> AcademicBinding | None: ...

    def get_binding(self, binding_id: str) -> AcademicBinding | None: ...

    def derive_enrollment(self, enrollment_raw: str) -> dict[str, object]: ...

    def create_binding(self, binding: AcademicBinding, *, actor_user_id: str) -> AcademicBinding: ...

    def decide_binding(
        self,
        binding: AcademicBinding,
        *,
        actor_user_id: str,
        course_id: str | None,
        initial_grade_id: str | None,
        current_grade_id: str | None,
        admission_year: int | None,
        current_period: int | None,
        academic_status: AcademicStatus | None,
        decision_reason: str | None,
    ) -> AcademicBinding: ...

    def list_pending_bindings(self, course_ids: tuple[str, ...]) -> list[AcademicBinding]: ...

    def create_migration_request(
        self, request: CurriculumMigrationRequest, *, actor_user_id: str
    ) -> CurriculumMigrationRequest: ...

    def get_migration_request(self, request_id: str) -> CurriculumMigrationRequest | None: ...

    def list_migration_requests(self, course_ids: tuple[str, ...]) -> list[CurriculumMigrationRequest]: ...

    def list_migrations_for_student(
        self, student_user_id: str
    ) -> list[CurriculumMigrationRequest]: ...

    def list_eligible_migration_targets(
        self, *, course_id: str, source_grade_id: str
    ) -> list[CurriculumGrade]: ...

    def complement_migration_request(
        self, request: CurriculumMigrationRequest, *, complement: str, actor_user_id: str
    ) -> CurriculumMigrationRequest: ...

    def cancel_migration_request(
        self, request: CurriculumMigrationRequest, *, actor_user_id: str
    ) -> CurriculumMigrationRequest: ...

    def decide_migration_request(
        self,
        request: CurriculumMigrationRequest,
        *,
        actor_user_id: str,
        state: CurriculumMigrationStatus,
        decision_justification: str,
    ) -> CurriculumMigrationRequest: ...


@dataclass(frozen=True, slots=True)
class SubmitEnrollmentCommand:
    enrollment: str


@dataclass(frozen=True, slots=True)
class ConfirmBindingCommand:
    decision: AcademicBindingStatus
    course_id: str | None = None
    initial_grade_id: str | None = None
    current_grade_id: str | None = None
    admission_year: int | None = None
    current_period: int | None = None
    academic_status: AcademicStatus | None = None
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class RequestCurriculumMigrationCommand:
    target_grade_id: str
    justification: str


class AcademicBindingService:
    def __init__(
        self,
        *,
        repository: AcademicBindingRepository,
        validator_scope_service: ValidatorCourseScopeService,
    ) -> None:
        self._repository = repository
        self._validator_scope = validator_scope_service

    def get_binding_for_student(self, account: UserAccount) -> AcademicBinding | None:
        self._require_student(account)
        return self._repository.get_binding_for_student(account.user_id)

    def submit_enrollment(
        self, account: UserAccount, command: SubmitEnrollmentCommand
    ) -> AcademicBinding:
        self._require_student(account)
        if not isinstance(command.enrollment, str) or not command.enrollment.strip():
            raise InvalidAcademicBindingError("Matrícula é obrigatória.")
        derived = self._repository.derive_enrollment(command.enrollment)
        existing = self._repository.get_binding_for_student(account.user_id)
        if existing is not None and existing.status is AcademicBindingStatus.CONFIRMED:
            raise InvalidAcademicBindingError(
                "Vínculo confirmado não pode ser substituído por nova matrícula sem decisão autorizada."
            )
        now = datetime.now(UTC)
        binding = AcademicBinding(
            binding_id=existing.binding_id if existing else str(uuid4()),
            student_user_id=account.user_id,
            enrollment_raw=str(derived["enrollment_raw"]),
            status=AcademicBindingStatus.PENDING_CONFIRMATION,
            derivation_status=EnrollmentDerivationStatus(str(derived["derivation_status"])),
            derivation_rule=str(derived["derivation_rule"]),
            derived_data=dict(derived["derived_data"]),
            course_id=derived.get("course_id") if isinstance(derived.get("course_id"), str) else None,
            initial_grade_id=None,
            current_grade_id=None,
            confirmed_by=None,
            confirmed_at=None,
            rejection_reason=None,
            state_version=(existing.state_version + 1 if existing else 1),
            created_at=existing.created_at if existing else now,
            updated_at=now,
        )
        return self._repository.create_binding(binding, actor_user_id=account.user_id)

    def list_pending_bindings(self, account: UserAccount) -> list[AcademicBinding]:
        course_ids = self._validator_scope.list_active_course_ids_for_validator(account)
        return self._repository.list_pending_bindings(course_ids)

    def decide_binding(
        self,
        account: UserAccount,
        binding_id: str,
        command: ConfirmBindingCommand,
    ) -> AcademicBinding:
        binding = self._repository.get_binding(binding_id)
        if binding is None:
            raise AcademicBindingNotFoundError("Vínculo acadêmico não encontrado.")
        if binding.status is not AcademicBindingStatus.PENDING_CONFIRMATION:
            raise InvalidAcademicBindingError("Vínculo acadêmico já possui decisão final.")
        if command.decision not in {
            AcademicBindingStatus.CONFIRMED,
            AcademicBindingStatus.REJECTED,
        }:
            raise InvalidAcademicBindingError("Decisão de vínculo inválida.")
        course_id = command.course_id or binding.course_id
        if not course_id:
            raise InvalidAcademicBindingError(
                "Curso não foi determinado; a confirmação humana deve informar o Curso."
            )
        try:
            self._validator_scope.require_validator_course_scope(account, course_id)
        except ValidatorCourseScopePermissionError as exc:
            raise AcademicBindingPermissionError(str(exc)) from exc

        if command.decision is AcademicBindingStatus.REJECTED:
            reason = (command.reason or "").strip()
            if not reason:
                raise InvalidAcademicBindingError("A rejeição exige justificativa.")
            return self._repository.decide_binding(
                binding,
                actor_user_id=account.user_id,
                course_id=course_id,
                initial_grade_id=None,
                current_grade_id=None,
                admission_year=None,
                current_period=None,
                academic_status=None,
                decision_reason=reason,
            )

        if command.initial_grade_id is None or command.current_grade_id is None:
            raise InvalidAcademicBindingError(
                "A confirmação exige Grade inicial e Grade atual explícitas."
            )
        if command.initial_grade_id != command.current_grade_id:
            raise InvalidAcademicBindingError(
                "A confirmação inicial deve preservar a mesma Grade inicial e atual."
            )
        return self._repository.decide_binding(
            binding,
            actor_user_id=account.user_id,
            course_id=course_id,
            initial_grade_id=command.initial_grade_id,
            current_grade_id=command.current_grade_id,
            admission_year=command.admission_year,
            current_period=command.current_period,
            academic_status=command.academic_status,
            decision_reason=None,
        )

    def get_migration_for_student(
        self, account: UserAccount, request_id: str
    ) -> CurriculumMigrationRequest:
        self._require_student(account)
        request = self._repository.get_migration_request(request_id)
        if request is None or request.student_user_id != account.user_id:
            raise CurriculumMigrationNotFoundError("Solicitação de migração não encontrada.")
        return request

    def list_migrations_for_student(
        self, account: UserAccount
    ) -> list[CurriculumMigrationRequest]:
        self._require_student(account)
        return self._repository.list_migrations_for_student(account.user_id)

    def list_eligible_migration_destinations(
        self, account: UserAccount
    ) -> list[CurriculumGrade]:
        self._require_student(account)
        binding = self._repository.get_binding_for_student(account.user_id)
        if (
            binding is None
            or binding.status is not AcademicBindingStatus.CONFIRMED
            or not binding.course_id
            or not binding.current_grade_id
        ):
            return []
        return self._repository.list_eligible_migration_targets(
            course_id=binding.course_id,
            source_grade_id=binding.current_grade_id,
        )

    def request_migration(
        self,
        account: UserAccount,
        command: RequestCurriculumMigrationCommand,
    ) -> CurriculumMigrationRequest:
        self._require_student(account)
        binding = self._repository.get_binding_for_student(account.user_id)
        if binding is None or binding.status is not AcademicBindingStatus.CONFIRMED:
            raise InvalidCurriculumMigrationError(
                "Migração exige vínculo acadêmico confirmado."
            )
        if not binding.course_id or not binding.current_grade_id:
            raise InvalidCurriculumMigrationError(
                "Vínculo confirmado sem Curso ou Grade atual consistente."
            )
        target = command.target_grade_id.strip()
        justification = command.justification.strip()
        if not target or not justification:
            raise InvalidCurriculumMigrationError(
                "Grade destino e justificativa são obrigatórias."
            )
        if target == binding.current_grade_id:
            raise InvalidCurriculumMigrationError(
                "A Grade destino deve ser diferente da Grade atual."
            )
        eligible_targets = self._repository.list_eligible_migration_targets(
            course_id=binding.course_id,
            source_grade_id=binding.current_grade_id,
        )
        if target not in {grade.grade_id for grade in eligible_targets}:
            raise InvalidCurriculumMigrationError(
                "Não existe uma nova grade disponível para migração neste momento."
            )
        now = datetime.now(UTC)
        request = CurriculumMigrationRequest(
            request_id=str(uuid4()),
            binding_id=binding.binding_id,
            student_user_id=account.user_id,
            course_id=binding.course_id,
            source_grade_id=binding.current_grade_id,
            target_grade_id=target,
            state=CurriculumMigrationStatus.REQUESTED,
            justification=justification,
            student_complement=None,
            requested_by=account.user_id,
            requested_at=now,
            decided_by=None,
            decided_at=None,
            decision_justification=None,
            state_version=1,
            created_at=now,
            updated_at=now,
        )
        return self._repository.create_migration_request(
            request, actor_user_id=account.user_id
        )

    def list_migrations_for_validator(
        self, account: UserAccount
    ) -> list[CurriculumMigrationRequest]:
        course_ids = self._validator_scope.list_active_course_ids_for_validator(account)
        return self._repository.list_migration_requests(course_ids)

    def complement_migration(
        self, account: UserAccount, request_id: str, complement: str
    ) -> CurriculumMigrationRequest:
        self._require_student(account)
        request = self._repository.get_migration_request(request_id)
        if request is None or request.student_user_id != account.user_id:
            raise CurriculumMigrationNotFoundError("Solicitação de migração não encontrada.")
        if request.state is not CurriculumMigrationStatus.NEEDS_INFORMATION:
            raise InvalidCurriculumMigrationError(
                "Complemento só é permitido quando há pedido de informação."
            )
        if not complement.strip():
            raise InvalidCurriculumMigrationError("O complemento não pode ser vazio.")
        return self._repository.complement_migration_request(
            request, complement=complement.strip(), actor_user_id=account.user_id
        )

    def cancel_migration(
        self, account: UserAccount, request_id: str
    ) -> CurriculumMigrationRequest:
        self._require_student(account)
        request = self._repository.get_migration_request(request_id)
        if request is None or request.student_user_id != account.user_id:
            raise CurriculumMigrationNotFoundError("Solicitação de migração não encontrada.")
        if request.state not in {
            CurriculumMigrationStatus.REQUESTED,
            CurriculumMigrationStatus.NEEDS_INFORMATION,
        }:
            raise InvalidCurriculumMigrationError("A solicitação não pode mais ser cancelada.")
        return self._repository.cancel_migration_request(
            request, actor_user_id=account.user_id
        )

    def decide_migration(
        self,
        account: UserAccount,
        request_id: str,
        *,
        state: CurriculumMigrationStatus,
        justification: str,
    ) -> CurriculumMigrationRequest:
        if account.profile is not UserProfile.VALIDADOR or not account.active:
            raise AcademicBindingPermissionError(
                "Somente Professor Validador ativo pode decidir migração."
            )
        request = self._repository.get_migration_request(request_id)
        if request is None:
            raise CurriculumMigrationNotFoundError("Solicitação de migração não encontrada.")
        try:
            self._validator_scope.require_validator_course_scope(account, request.course_id)
        except ValidatorCourseScopePermissionError as exc:
            raise AcademicBindingPermissionError(str(exc)) from exc
        if request.state not in {
            CurriculumMigrationStatus.REQUESTED,
            CurriculumMigrationStatus.NEEDS_INFORMATION,
        }:
            raise InvalidCurriculumMigrationError("A solicitação já possui estado final.")
        if state is CurriculumMigrationStatus.APPROVED:
            justification = justification.strip()
            if not justification:
                raise InvalidCurriculumMigrationError("A aprovação exige justificativa.")
        elif state is CurriculumMigrationStatus.NEEDS_INFORMATION:
            justification = justification.strip()
            if not justification:
                raise InvalidCurriculumMigrationError("O pedido de informação exige justificativa.")
        elif state is CurriculumMigrationStatus.REJECTED:
            justification = justification.strip()
            if not justification:
                raise InvalidCurriculumMigrationError("A rejeição exige justificativa.")
        else:
            raise InvalidCurriculumMigrationError("Transição de migração não permitida.")
        return self._repository.decide_migration_request(
            request,
            actor_user_id=account.user_id,
            state=state,
            decision_justification=justification,
        )

    @staticmethod
    def _require_student(account: UserAccount) -> None:
        if account.profile is not UserProfile.ALUNO or not account.active:
            raise AcademicBindingPermissionError(
                "Apenas contas de aluno ativas podem operar o vínculo acadêmico."
            )
