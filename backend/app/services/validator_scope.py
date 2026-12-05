from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from collections.abc import Callable
from typing import Protocol
from uuid import uuid4

from backend.app.domain.academic import Course, ValidatorCourseAssignment
from backend.app.domain.accounts import UserAccount, UserProfile
from backend.app.domain.authorization import (
    AuthorizationDecision,
    AuthorizationRequest,
    Capability,
    decide_authorization,
)
from backend.app.domain.audit import AuditActor, AuditEvent
from backend.app.infrastructure.repositories import UserAccountRepository
from backend.app.services.audit import AuditService, RecordAuditEventCommand


class ValidatorCourseScopeError(ValueError):
    """Base error for validator-course scope operations."""


class ValidatorCourseScopePermissionError(ValidatorCourseScopeError):
    """Raised when the current account cannot perform a scope operation."""


class ValidatorCourseScopeNotFoundError(ValidatorCourseScopeError):
    """Raised when a required validator-course scope resource does not exist."""


class InvalidValidatorCourseScopeError(ValidatorCourseScopeError):
    """Raised when validator-course scope data is not valid for SGI V0."""


class ValidatorCourseRepository(Protocol):
    def get_course(self, course_id: str) -> Course | None:
        """Return a course by id."""

    def save_validator_course_assignment(
        self,
        assignment: ValidatorCourseAssignment,
        *,
        requested_can_parameterize_rules: bool | None,
        audit_event_factory: Callable[[str], AuditEvent],
    ) -> ValidatorCourseAssignment:
        """Persist or reactivate a validator-course assignment."""

    def get_validator_course_assignment(
        self,
        *,
        user_id: str,
        course_id: str,
    ) -> ValidatorCourseAssignment | None:
        """Return a validator-course assignment by logical key."""

    def deactivate_validator_course_assignment(
        self,
        *,
        user_id: str,
        course_id: str,
        updated_at: datetime,
        audit_event_factory: Callable[[str], AuditEvent],
    ) -> ValidatorCourseAssignment | None:
        """Deactivate a validator-course assignment."""

    def list_active_courses_for_validator(self, user_id: str) -> list[Course]:
        """Return active courses currently assigned to a validator."""

    def list_active_course_ids_for_validator(self, user_id: str) -> list[str]:
        """Return ids of active courses currently assigned to a validator."""


class ValidatorCapabilityRepository(Protocol):
    def list_active_capabilities(self, user_id: str) -> frozenset[Capability]: ...


@dataclass(frozen=True, slots=True)
class AssignValidatorCourseCommand:
    validator_user_id: str
    course_id: str
    can_parameterize_rules: bool | None = None
    valid_from: datetime | None = None
    valid_to: datetime | None = None


class ValidatorCourseScopeService:
    def __init__(
        self,
        *,
        repository: ValidatorCourseRepository,
        account_repository: UserAccountRepository,
        capability_repository: ValidatorCapabilityRepository | None = None,
        audit_service: AuditService | None = None,
    ) -> None:
        self._repository = repository
        self._account_repository = account_repository
        self._capability_repository = capability_repository
        self._audit_service = audit_service

    def assign_course_to_validator(
        self,
        actor: UserAccount,
        command: AssignValidatorCourseCommand,
    ) -> ValidatorCourseAssignment:
        self._require_administrator(actor)
        validator = self._require_active_validator(command.validator_user_id)
        course = self._require_active_course(command.course_id)

        now = datetime.now(UTC)
        assignment = ValidatorCourseAssignment(
            assignment_id=str(uuid4()),
            user_id=validator.user_id,
            course_id=course.course_id,
            can_parameterize_rules=bool(command.can_parameterize_rules),
            active=True,
            created_at=now,
            updated_at=now,
            valid_from=command.valid_from or now,
            valid_to=command.valid_to,
        )
        return self._repository.save_validator_course_assignment(
            assignment,
            requested_can_parameterize_rules=command.can_parameterize_rules,
            audit_event_factory=self._audit_event_factory(
                actor=actor,
                validator_user_id=validator.user_id,
                course_id=course.course_id,
            ),
        )

    def deactivate_course_for_validator(
        self,
        actor: UserAccount,
        *,
        validator_user_id: str,
        course_id: str,
    ) -> ValidatorCourseAssignment:
        self._require_administrator(actor)
        self._require_active_validator(validator_user_id)
        self._require_existing_course(course_id)

        assignment = self._repository.deactivate_validator_course_assignment(
            user_id=validator_user_id,
            course_id=course_id,
            updated_at=datetime.now(UTC),
            audit_event_factory=self._audit_event_factory(
                actor=actor,
                validator_user_id=validator_user_id,
                course_id=course_id,
            ),
        )
        if assignment is None:
            raise ValidatorCourseScopeNotFoundError(
                "Vinculo entre validador e curso nao encontrado."
            )
        return assignment

    def list_courses_for_validator(
        self,
        account: UserAccount,
    ) -> list[Course]:
        persisted = self._require_validator_capability(account)
        return self._repository.list_active_courses_for_validator(persisted.user_id)

    def list_courses_for_validator_as_admin(
        self,
        actor: UserAccount,
        *,
        validator_user_id: str,
    ) -> list[Course]:
        self._require_administrator(actor)
        self._require_active_validator(validator_user_id)
        return self._repository.list_active_courses_for_validator(validator_user_id)

    def get_validator_course_assignment_as_admin(
        self,
        actor: UserAccount,
        *,
        validator_user_id: str,
        course_id: str,
    ) -> ValidatorCourseAssignment:
        self._require_administrator(actor)
        self._require_active_validator(validator_user_id)
        self._require_existing_course(course_id)

        assignment = self._repository.get_validator_course_assignment(
            user_id=validator_user_id,
            course_id=course_id,
        )
        if assignment is None:
            raise ValidatorCourseScopeNotFoundError(
                "Vinculo entre validador e curso nao encontrado."
            )
        if (
            assignment.user_id != validator_user_id
            or assignment.course_id != course_id
        ):
            raise InvalidValidatorCourseScopeError(
                "Vinculo validador-curso inconsistente."
            )
        return assignment

    def _audit_event_factory(
        self,
        *,
        actor: UserAccount,
        validator_user_id: str,
        course_id: str,
    ) -> Callable[[str], AuditEvent]:
        if self._audit_service is None:
            raise RuntimeError("Audit service is required for scope mutations.")

        def prepare(operation: str) -> AuditEvent:
            return self._audit_service.prepare_event(
                RecordAuditEventCommand(
                    actor=AuditActor.user(actor.user_id),
                    action_type="VALIDATOR_COURSE_ASSIGNMENT_UPDATED",
                    detail=(
                        "entity=validator_course;"
                        f"validator_user_id={validator_user_id};"
                        f"course_id={course_id};operation={operation}"
                    ),
                )
            )

        return prepare

    def list_active_course_ids_for_validator(
        self,
        account: UserAccount,
    ) -> tuple[str, ...]:
        persisted = self._require_validator_capability(account)
        return tuple(
            self._repository.list_active_course_ids_for_validator(persisted.user_id)
        )

    def list_active_course_ids_for_capability(
        self,
        account: UserAccount,
        capability: Capability,
    ) -> tuple[str, ...]:
        try:
            persisted = self._persisted_validator(account)
            grants = self._list_current_capabilities(persisted.user_id)
        except Exception as exc:
            raise ValidatorCourseScopePermissionError(
                "Não foi possível confirmar a autorização atual do validador."
            ) from exc
        if decide_authorization(
            AuthorizationRequest(
                actor=persisted,
                required_capability=capability,
                granted_capabilities=grants,
            )
        ) is not AuthorizationDecision.ALLOW:
            raise ValidatorCourseScopePermissionError(
                f"Conta sem a capacidade persistida {capability.value}."
            )
        return tuple(
            self._repository.list_active_course_ids_for_validator(persisted.user_id)
        )

    def list_active_course_ids_for_any_capability(
        self,
        account: UserAccount,
        capabilities: frozenset[Capability],
    ) -> tuple[str, ...]:
        try:
            persisted = self._persisted_validator(account)
            grants = self._list_current_capabilities(persisted.user_id)
        except Exception as exc:
            raise ValidatorCourseScopePermissionError(
                "Não foi possível confirmar a autorização atual do validador."
            ) from exc
        if not any(
            decide_authorization(
                AuthorizationRequest(
                    actor=persisted,
                    required_capability=capability,
                    granted_capabilities=grants,
                )
            )
            is AuthorizationDecision.ALLOW
            for capability in capabilities
        ):
            raise ValidatorCourseScopePermissionError(
                "Conta sem capacidade funcional para este componente."
            )
        return tuple(
            self._repository.list_active_course_ids_for_validator(persisted.user_id)
        )

    def can_validate_course(self, account: UserAccount, course_id: str) -> bool:
        try:
            persisted = self._persisted_validator(account)
            grants = self._list_current_capabilities(persisted.user_id)
            course_ids = self._repository.list_active_course_ids_for_validator(
                persisted.user_id
            )
        except Exception:
            return False
        return (
            decide_authorization(
                AuthorizationRequest(
                    actor=persisted,
                    required_capability=Capability.VALIDATE_CERTIFICATES,
                    granted_capabilities=grants,
                    course_scope_required=True,
                    resource_course_id=course_id,
                    granted_course_ids=frozenset(course_ids),
                )
            )
            is AuthorizationDecision.ALLOW
        )

    def require_validator_course_scope(
        self,
        account: UserAccount,
        course_id: str,
    ) -> None:
        if not self.can_validate_course(account, course_id):
            raise ValidatorCourseScopePermissionError(
                "Validador sem escopo ativo para este curso."
            )

    def can_parameterize_rules_for_course(
        self,
        account: UserAccount,
        course_id: str,
    ) -> bool:
        try:
            persisted_account = self._account_repository.get(account.user_id)
            course = self._repository.get_course(course_id)
            grants = self._list_current_capabilities(account.user_id)
        except Exception:
            return False

        if (
            persisted_account is None
            or persisted_account.user_id != account.user_id
            or persisted_account.profile != account.profile
            or not persisted_account.active
            or course is None
            or course.course_id != course_id
            or not course.active
        ):
            return False

        try:
            assignment = self._repository.get_validator_course_assignment(
                user_id=persisted_account.user_id,
                course_id=course_id,
            )
        except Exception:
            return False

        has_explicit_scope = bool(
            assignment is not None
            and persisted_account.profile is UserProfile.VALIDADOR
            and assignment.user_id == persisted_account.user_id
            and assignment.course_id == course_id
            and assignment.active
            and assignment.can_parameterize_rules
            and (assignment.valid_from is None or assignment.valid_from <= datetime.now(UTC))
            and (assignment.valid_to is None or assignment.valid_to > datetime.now(UTC))
        )
        granted_course_ids = frozenset({course_id}) if has_explicit_scope else frozenset()

        return (
            decide_authorization(
                AuthorizationRequest(
                    actor=persisted_account,
                    required_capability=Capability.PARAMETERIZE_COURSE_RULES,
                    granted_capabilities=grants,
                    course_scope_required=True,
                    resource_course_id=course_id,
                    granted_course_ids=granted_course_ids,
                )
            )
            is AuthorizationDecision.ALLOW
        )

    def require_rule_parameterization_scope(
        self,
        account: UserAccount,
        course_id: str,
    ) -> None:
        if not self.can_parameterize_rules_for_course(account, course_id):
            raise ValidatorCourseScopePermissionError(
                "Usuario sem autorizacao para parametrizar regras deste curso."
            )

    def restrict_course_ids_to_validator_scope(
        self,
        account: UserAccount,
        course_ids: list[str] | tuple[str, ...],
    ) -> tuple[str, ...]:
        persisted = self._require_validator_capability(account)
        allowed_course_ids = set(
            self._repository.list_active_course_ids_for_validator(persisted.user_id)
        )
        return tuple(
            course_id for course_id in course_ids if course_id in allowed_course_ids
        )

    def _require_administrator(self, account: UserAccount) -> None:
        if account.profile != UserProfile.ADMINISTRADOR:
            raise ValidatorCourseScopePermissionError(
                "Apenas administradores podem gerenciar vinculos validador-curso."
            )
        if not account.active:
            raise ValidatorCourseScopePermissionError(
                "Conta administrativa inativa nao pode gerenciar vinculos."
            )

    def _require_validator(self, account: UserAccount) -> None:
        if account.profile != UserProfile.VALIDADOR:
            raise ValidatorCourseScopePermissionError(
                "Apenas contas de validador podem acessar escopo de validacao."
            )
        if not account.active:
            raise ValidatorCourseScopePermissionError(
                "Conta de validador inativa nao pode acessar escopo de validacao."
            )

    def _require_validator_capability(self, account: UserAccount) -> UserAccount:
        try:
            persisted = self._persisted_validator(account)
            grants = self._list_current_capabilities(persisted.user_id)
        except Exception as exc:
            raise ValidatorCourseScopePermissionError(
                "Não foi possível confirmar a autorização atual do validador."
            ) from exc
        decision = decide_authorization(
            AuthorizationRequest(
                actor=persisted,
                required_capability=Capability.VALIDATE_CERTIFICATES,
                granted_capabilities=grants,
            )
        )
        if decision is not AuthorizationDecision.ALLOW:
            raise ValidatorCourseScopePermissionError(
                "Conta sem a capacidade persistida VALIDATE_CERTIFICATES."
            )
        return persisted

    def _persisted_validator(self, account: UserAccount) -> UserAccount:
        persisted = self._account_repository.get(account.user_id)
        if (
            persisted is None
            or persisted.user_id != account.user_id
            or persisted.profile != account.profile
            or persisted.profile is not UserProfile.VALIDADOR
            or not persisted.active
        ):
            raise ValidatorCourseScopePermissionError(
                "Conta de validador inativa ou inconsistente."
            )
        return persisted

    def _list_current_capabilities(self, user_id: str) -> frozenset[Capability]:
        if self._capability_repository is None:
            return frozenset()
        return self._capability_repository.list_active_capabilities(user_id)

    def _require_active_validator(self, user_id: str) -> UserAccount:
        account = self._account_repository.get(user_id)
        if account is None:
            raise ValidatorCourseScopeNotFoundError("Validador nao encontrado.")
        if account.profile != UserProfile.VALIDADOR:
            raise InvalidValidatorCourseScopeError(
                "Conta alvo precisa ter perfil VALIDADOR."
            )
        if not account.active:
            raise InvalidValidatorCourseScopeError(
                "Conta de validador precisa estar ativa."
            )
        return account

    def _require_existing_course(self, course_id: str) -> Course:
        course = self._repository.get_course(course_id)
        if course is None:
            raise ValidatorCourseScopeNotFoundError("Curso nao encontrado.")
        return course

    def _require_active_course(self, course_id: str) -> Course:
        course = self._require_existing_course(course_id)
        if not course.active:
            raise InvalidValidatorCourseScopeError("Curso precisa estar ativo.")
        return course
