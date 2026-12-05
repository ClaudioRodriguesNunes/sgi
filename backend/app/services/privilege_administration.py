from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Protocol

from backend.app.domain.accounts import AccountStatus, UserAccount, UserProfile
from backend.app.domain.authorization import (
    AuthorizationDecision,
    AuthorizationRequest,
    Capability,
    decide_authorization,
)
from backend.app.domain.audit import AuditActor, AuditEvent
from backend.app.services.audit import AuditService, RecordAuditEventCommand


class PrivilegeOperation(StrEnum):
    GRANT = "GRANT"
    REVOKE = "REVOKE"


class PrivilegeKind(StrEnum):
    PROFILE = "PROFILE"
    CAPABILITY = "CAPABILITY"
    COURSE = "COURSE"


@dataclass(frozen=True, slots=True)
class PrivilegeCommand:
    operation: PrivilegeOperation
    kind: PrivilegeKind
    value: str
    replacement_profile: UserProfile | None = None
    can_parameterize_rules: bool | None = None
    valid_from: datetime | None = None
    valid_to: datetime | None = None


@dataclass(frozen=True, slots=True)
class AdministrativeCourseDelegation:
    course_id: str
    active: bool
    can_parameterize_rules: bool


@dataclass(frozen=True, slots=True)
class AdministrativePrivilegeState:
    user_id: str
    name: str
    profile: UserProfile
    status: AccountStatus
    active: bool
    capabilities: tuple[Capability, ...]
    course_ids: tuple[str, ...]
    course_delegations: tuple[AdministrativeCourseDelegation, ...]
    version: int


class PrivilegeAdministrationError(ValueError):
    """Base error for the administrative privilege aggregate."""


class PrivilegePermissionError(PrivilegeAdministrationError):
    """Raised when the actor cannot manage users and delegations."""


class PrivilegeTargetNotFoundError(PrivilegeAdministrationError):
    """Raised when the opaque target id does not resolve to an account."""


class PrivilegeTargetInapplicableError(PrivilegeAdministrationError):
    """Raised when the target/profile/resource combination is not eligible."""


class PrivilegeVersionConflictError(PrivilegeAdministrationError):
    """Raised when an administrative write uses an obsolete version."""


class PrivilegeRepository(Protocol):
    def list_active_capabilities(self, user_id: str) -> frozenset[Capability]: ...

    def get_state(self, user_id: str) -> AdministrativePrivilegeState | None: ...

    def apply_command(
        self,
        *,
        actor_user_id: str,
        target_user_id: str,
        expected_version: int,
        command: PrivilegeCommand,
        audit_event_factory: "PrivilegeAuditEventFactory",
    ) -> AdministrativePrivilegeState: ...


class PrivilegeAuditEventFactory(Protocol):
    def __call__(
        self,
        *,
        action_type: str,
        detail: str,
        result: str,
        course_id: str | None = None,
    ) -> AuditEvent: ...


class PrivilegeAdministrationService:
    def __init__(
        self,
        *,
        repository: PrivilegeRepository,
        audit_service: AuditService,
    ) -> None:
        self._repository = repository
        self._audit_service = audit_service

    def require_manager(self, actor: UserAccount) -> None:
        try:
            grants = self._repository.list_active_capabilities(actor.user_id)
        except Exception:
            grants = frozenset()
        decision = decide_authorization(
            AuthorizationRequest(
                actor=actor,
                required_capability=Capability.MANAGE_USERS_AND_DELEGATIONS,
                granted_capabilities=grants,
            )
        )
        if (
            actor.profile is UserProfile.ADMINISTRADOR
            and decision is AuthorizationDecision.ALLOW
        ):
            return
        try:
            self._record_denied(actor, actor.user_id, "MANAGE_CAPABILITY_NOT_ACTIVE")
        except Exception:
            # A falha de auditoria nunca converte uma negativa fail-closed em acesso.
            pass
        raise PrivilegePermissionError(
            "Conta de administrador sem capacidade explícita para administrar usuários e delegações."
        )

    def read_state(
        self,
        actor: UserAccount,
        *,
        target_user_id: str,
    ) -> AdministrativePrivilegeState:
        self.require_manager(actor)
        state = self._repository.get_state(target_user_id)
        if state is None:
            raise PrivilegeTargetNotFoundError("Usuário-alvo não encontrado.")
        self._ensure_eligible_state(state)
        return state

    def execute(
        self,
        actor: UserAccount,
        *,
        target_user_id: str,
        expected_version: int,
        command: PrivilegeCommand,
    ) -> AdministrativePrivilegeState:
        self.require_manager(actor)
        if actor.user_id == target_user_id:
            self._record_denied(actor, target_user_id, "SELF_PRIVILEGE_CHANGE")
            raise PrivilegePermissionError(
                "Autoconcessão e autorrevogação crítica não são permitidas."
            )
        if not isinstance(expected_version, int) or expected_version < 1:
            self._record_denied(actor, target_user_id, "INVALID_EXPECTED_VERSION")
            raise PrivilegeVersionConflictError("Informe uma versão administrativa válida.")

        try:
            self._validate_command(command)
        except PrivilegeTargetInapplicableError:
            self._record_denied(actor, target_user_id, "INVALID_PRIVILEGE_COMMAND")
            raise
        return self._repository.apply_command(
            actor_user_id=actor.user_id,
            target_user_id=target_user_id,
            expected_version=expected_version,
            command=command,
            audit_event_factory=self._audit_factory(actor, target_user_id),
        )

    def _validate_command(self, command: PrivilegeCommand) -> None:
        if not isinstance(command, PrivilegeCommand) or not command.value.strip():
            raise PrivilegeTargetInapplicableError("Comando de privilégio inválido.")
        if command.kind is not PrivilegeKind.PROFILE and command.replacement_profile is not None:
            raise PrivilegeTargetInapplicableError(
                "replacement_profile só se aplica à revogação de perfil."
            )
        if command.kind is not PrivilegeKind.COURSE and command.can_parameterize_rules is not None:
            raise PrivilegeTargetInapplicableError(
                "can_parameterize_rules só se aplica à delegação de curso."
            )
        if command.kind is not PrivilegeKind.COURSE and (
            command.valid_from is not None or command.valid_to is not None
        ):
            raise PrivilegeTargetInapplicableError(
                "A vigência só se aplica à delegação de curso."
            )
        if command.kind is PrivilegeKind.COURSE and command.valid_from is not None:
            if command.valid_from.tzinfo is None or command.valid_from.utcoffset() is None:
                raise PrivilegeTargetInapplicableError(
                    "A vigência inicial precisa informar fuso horário."
                )
            if command.valid_to is not None:
                if command.valid_to.tzinfo is None or command.valid_to.utcoffset() is None:
                    raise PrivilegeTargetInapplicableError(
                        "A vigência final precisa informar fuso horário."
                    )
                if command.valid_from >= command.valid_to:
                    raise PrivilegeTargetInapplicableError(
                        "A vigência final deve ser posterior à inicial."
                    )
        if command.kind is PrivilegeKind.CAPABILITY:
            try:
                Capability(command.value)
            except ValueError as exc:
                raise PrivilegeTargetInapplicableError(
                    "A capacidade informada não pertence ao catálogo canônico."
                ) from exc
        elif command.kind is PrivilegeKind.PROFILE:
            try:
                profile = UserProfile(command.value)
            except ValueError as exc:
                raise PrivilegeTargetInapplicableError("Perfil privilegiado inválido.") from exc
            if profile not in {UserProfile.VALIDADOR, UserProfile.ADMINISTRADOR}:
                raise PrivilegeTargetInapplicableError(
                    "A gestão administrativa abrange apenas VALIDADOR e ADMINISTRADOR."
                )
            if command.operation is PrivilegeOperation.REVOKE:
                replacement = command.replacement_profile
                if replacement not in {UserProfile.VALIDADOR, UserProfile.ADMINISTRADOR}:
                    raise PrivilegeTargetInapplicableError(
                        "Revogar o perfil primário exige perfil substituto explícito."
                    )
                if replacement.value == command.value:
                    raise PrivilegeTargetInapplicableError(
                        "O perfil substituto deve ser diferente do perfil revogado."
                    )

    def _ensure_eligible_state(self, state: AdministrativePrivilegeState) -> None:
        if (
            state.profile not in {UserProfile.VALIDADOR, UserProfile.ADMINISTRADOR}
            or state.status is not AccountStatus.ATIVA
            or not state.active
        ):
            raise PrivilegeTargetInapplicableError(
                "O usuário-alvo não está elegível para gestão de privilégios."
            )

    def _audit_factory(
        self,
        actor: UserAccount,
        target_user_id: str,
    ) -> PrivilegeAuditEventFactory:
        def prepare(
            *,
            action_type: str,
            detail: str,
            result: str,
            course_id: str | None = None,
        ) -> AuditEvent:
            return self._audit_service.prepare_event(
                RecordAuditEventCommand(
                    actor=AuditActor.user(actor.user_id),
                    action_type=action_type,
                    detail=detail,
                    entity_type="user_privilege",
                    entity_id=target_user_id,
                    course_id=course_id,
                    result=result,
                )
            )

        return prepare

    def _record_denied(
        self,
        actor: UserAccount,
        target_user_id: str,
        reason: str,
    ) -> None:
        self._audit_service.record_event(
            RecordAuditEventCommand(
                actor=AuditActor.user(actor.user_id),
                action_type="PRIVILEGE_CHANGE_DENIED",
                detail=(
                    "entity=user_privilege;result=DENIED;"
                    f"reason={reason};target_user_id={target_user_id}"
                ),
                entity_type="user_privilege",
                entity_id=target_user_id,
                result="DENIED",
            )
        )
