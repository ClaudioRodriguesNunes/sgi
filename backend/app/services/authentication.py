from __future__ import annotations

from dataclasses import dataclass

from backend.app.domain.accounts import UserAccount
from backend.app.domain.security import ScryptPasswordHasher
from backend.app.infrastructure.repositories import UserAccountRepository
from backend.app.services.identity_confirmation import (
    ConfirmationRequiredError,
    IdentityConfirmationService,
)


class InvalidCredentialsError(ValueError):
    """Raised when local SGI credentials do not match an active account."""


class InactiveAccountError(ValueError):
    """Raised when an existing account cannot open an authenticated session."""


@dataclass(frozen=True, slots=True)
class AuthenticateLocalAccountCommand:
    email: str
    plain_password: str


class LocalAuthenticationService:
    def __init__(
        self,
        repository: UserAccountRepository,
        password_hasher: ScryptPasswordHasher | None = None,
        identity_confirmation_service: IdentityConfirmationService | None = None,
    ) -> None:
        self._repository = repository
        self._password_hasher = password_hasher or ScryptPasswordHasher()
        self._identity_confirmation_service = identity_confirmation_service

    def authenticate(self, command: AuthenticateLocalAccountCommand) -> UserAccount:
        email = command.email.strip().lower()
        if not email or not command.plain_password:
            raise InvalidCredentialsError("E-mail ou senha inválidos.")

        account = self._repository.get_by_email(email)
        if account is None or account.password_hash is None:
            raise InvalidCredentialsError("E-mail ou senha inválidos.")

        if not account.is_ready_for_local_authentication():
            raise InactiveAccountError("A conta local do SGI não está ativa.")

        try:
            password_matches = self._password_hasher.verify_password(
                command.plain_password,
                account.password_hash,
            )
        except ValueError:
            password_matches = False

        if not password_matches:
            raise InvalidCredentialsError("E-mail ou senha inválidos.")

        if self._identity_confirmation_service is not None:
            decision = self._identity_confirmation_service.authentication_decision(account)
            if not decision.eligible:
                raise ConfirmationRequiredError("Confirmação institucional necessária.")

        return account
