from __future__ import annotations

import re
from dataclasses import dataclass

from backend.app.domain.accounts import DuplicateEmailError, UserAccount, UserProfile
from backend.app.domain.audit import AuditActor
from backend.app.domain.authorization import (
    Capability,
    capability_dependencies,
    default_capabilities_for_profile,
    is_capability_compatible,
)
from backend.app.domain.security import ScryptPasswordHasher
from backend.app.infrastructure.repositories import UserAccountRepository
from backend.app.services.notifications import NotificationService
from backend.app.services.audit import AuditService, RecordAuditEventCommand
from backend.app.services.identity_confirmation import IdentityConfirmationService


INSTITUTIONAL_EMAIL_PATTERN = re.compile(r"^[^@\s]+@id\.uff\.br$", re.IGNORECASE)
GENERIC_EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", re.IGNORECASE)


class UnsupportedIdentityCapabilityError(ValueError):
    """Raised when a prohibited identity capability is requested in V0."""


class InvalidInstitutionalEmailError(ValueError):
    """Raised when the account email does not use the institutional domain."""


class InvalidEmailError(ValueError):
    """Raised when the account email is not valid for the requested profile."""


@dataclass(frozen=True, slots=True)
class CreateLocalIdentityCommand:
    name: str
    email: str
    plain_password: str
    profile: UserProfile
    request_magic_link: bool = False
    request_mfa: bool = False
    external_directory_name: str | None = None


class LocalIdentityService:
    def __init__(
        self,
        repository: UserAccountRepository,
        password_hasher: ScryptPasswordHasher | None = None,
        notification_service: NotificationService | None = None,
        audit_service: AuditService | None = None,
        identity_confirmation_service: IdentityConfirmationService | None = None,
    ) -> None:
        self._repository = repository
        self._password_hasher = password_hasher or ScryptPasswordHasher()
        self._notification_service = notification_service
        self._audit_service = audit_service
        self._identity_confirmation_service = identity_confirmation_service

    def create_local_identity(
        self,
        command: CreateLocalIdentityCommand,
        *,
        audit_actor: AuditActor | None = None,
        initial_capabilities: tuple[Capability, ...] = (),
    ) -> UserAccount:
        self._ensure_local_only(command)
        self._validate_minimal_user_data(command)
        normalized_email = self._normalize_email(command)
        self._ensure_email_is_available(normalized_email)
        default_capabilities = default_capabilities_for_profile(command.profile)
        requested_initial = tuple(dict.fromkeys(initial_capabilities))
        for capability in requested_initial:
            if not isinstance(capability, Capability):
                raise ValueError("A capacidade inicial precisa pertencer ao catálogo canônico.")
            if not is_capability_compatible(command.profile, capability):
                raise ValueError(
                    f"A capacidade {capability.value} não é compatível com o perfil {command.profile.value}."
                )
        available_capabilities = frozenset((*default_capabilities, *requested_initial))
        for capability in requested_initial:
            missing = capability_dependencies(capability).difference(available_capabilities)
            if missing:
                raise ValueError(
                    f"A capacidade {capability.value} exige dependências persistidas: "
                    + ", ".join(sorted(item.value for item in missing))
                )
        capabilities_to_persist = tuple(
            dict.fromkeys((*default_capabilities, *requested_initial))
        )

        if command.profile == UserProfile.ALUNO and self._identity_confirmation_service:
            account = self._identity_confirmation_service.register_student(
                name=command.name,
                email=normalized_email,
                plain_password=command.plain_password,
                initial_capabilities=capabilities_to_persist,
            )
            return account

        account = UserAccount.start_pre_registration(
            name=command.name.strip(),
            email=normalized_email,
        )
        account.assign_profile(command.profile)
        account.store_password_hash(
            self._password_hasher.hash_password(command.plain_password)
        )
        account.activate()
        audit_event = None
        if command.profile in {
            UserProfile.ADMINISTRADOR,
            UserProfile.VALIDADOR,
        }:
            if audit_actor is None:
                raise RuntimeError(
                    "Audit actor is required for privileged account provisioning."
                )
            if self._audit_service is None:
                raise RuntimeError(
                    "Audit service is required for privileged account provisioning."
                )
            audit_event = self._audit_service.prepare_event(
                RecordAuditEventCommand(
                    actor=audit_actor,
                    action_type="PRIVILEGED_ACCOUNT_PROVISIONED",
                    detail=(
                        f"entity=user_account;user_id={account.user_id};"
                        f"profile={command.profile.value};operation=PROVISIONED"
                    ),
                )
            )
        default_capability_set = set(default_capabilities)
        additional_audit_events = tuple(
            self._audit_service.prepare_event(
                RecordAuditEventCommand(
                    actor=audit_actor,
                    action_type="CAPABILITY_GRANTED",
                    detail=(
                        "entity=user_privilege;kind=CAPABILITY;"
                        f"capability={capability.value};before=INACTIVE;"
                        f"after=ACTIVE;origin={'SYSTEM_DEFAULT' if capability in default_capability_set else 'ADMINISTRATIVE_PROVISIONING'};"
                        "result=SUCCESS"
                    ),
                    entity_type="user_privilege",
                    entity_id=account.user_id,
                    result="SUCCESS",
                )
            )
            for capability in capabilities_to_persist
        ) if audit_actor is not None and self._audit_service is not None else ()
        if (
            command.profile in {UserProfile.ADMINISTRADOR, UserProfile.VALIDADOR}
            and capabilities_to_persist
            and len(additional_audit_events) != len(capabilities_to_persist)
        ):
            raise RuntimeError(
                "Audit actor and audit service are required for initial capabilities."
            )
        if capabilities_to_persist:
            persisted_account = self._repository.save(
                account,
                audit_event=audit_event,
                additional_audit_events=additional_audit_events,
                initial_capabilities=capabilities_to_persist,
            )
        else:
            # Mantém compatibilidade com adaptadores legados que implementam
            # apenas o contrato anterior quando não há grant inicial.
            persisted_account = self._repository.save(
                account,
                audit_event=audit_event,
            )
        if self._notification_service is not None:
            self._notification_service.notify_account_created(persisted_account)
        return persisted_account

    def verify_local_password(self, plain_password: str, password_hash: str) -> bool:
        return self._password_hasher.verify_password(plain_password, password_hash)

    def list_privileged_identities(
        self,
        profile: UserProfile | None = None,
    ) -> list[UserAccount]:
        allowed_profiles = (
            UserProfile.VALIDADOR,
            UserProfile.ADMINISTRADOR,
        )
        profiles = (profile,) if profile is not None else allowed_profiles
        if any(candidate not in allowed_profiles for candidate in profiles):
            raise ValueError(
                "A listagem administrativa aceita apenas VALIDADOR ou ADMINISTRADOR."
            )
        return self._repository.list_by_profiles(profiles)

    def _ensure_local_only(self, command: CreateLocalIdentityCommand) -> None:
        if command.request_magic_link:
            raise UnsupportedIdentityCapabilityError(
                "Magic link is outside the scope of the SGI V0."
            )
        if command.request_mfa:
            raise UnsupportedIdentityCapabilityError(
                "MFA is outside the scope of the SGI V0."
            )
        if command.external_directory_name:
            raise UnsupportedIdentityCapabilityError(
                "External directories are outside the scope of the SGI V0."
            )

    def _validate_minimal_user_data(self, command: CreateLocalIdentityCommand) -> None:
        if not command.name.strip():
            raise ValueError("O nome não pode ficar vazio.")
        if not command.email.strip():
            raise ValueError("O e-mail não pode ficar vazio.")
        if not command.plain_password:
            raise ValueError("A senha não pode ficar vazia.")

    def _normalize_email(self, command: CreateLocalIdentityCommand) -> str:
        normalized_email = command.email.strip().lower()
        if command.profile == UserProfile.ALUNO:
            if not INSTITUTIONAL_EMAIL_PATTERN.fullmatch(normalized_email):
                raise InvalidInstitutionalEmailError(
                    "O e-mail deve usar o domínio institucional id.uff.br."
                )
            return normalized_email

        if not GENERIC_EMAIL_PATTERN.fullmatch(normalized_email):
            raise InvalidEmailError("O e-mail deve ser um endereço válido.")
        return normalized_email

    def _ensure_email_is_available(self, email: str) -> None:
        if self._repository.get_by_email(email) is not None:
            raise DuplicateEmailError("Este e-mail já está cadastrado.")
