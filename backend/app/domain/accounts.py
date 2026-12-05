from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from uuid import uuid4


class DuplicateEmailError(ValueError):
    """Raised when an email is already registered in the local identity store."""


class AccountStatus(StrEnum):
    PRE_CADASTRO = "PRE_CADASTRO"
    ATIVA = "ATIVA"
    INATIVA = "INATIVA"


class UserProfile(StrEnum):
    ALUNO = "ALUNO"
    VALIDADOR = "VALIDADOR"
    ADMINISTRADOR = "ADMINISTRADOR"


@dataclass(slots=True)
class UserAccount:
    user_id: str
    name: str
    email: str
    profile: UserProfile | None
    password_hash: str | None
    status: AccountStatus
    active: bool
    created_at: datetime
    updated_at: datetime

    @classmethod
    def start_pre_registration(cls, name: str, email: str) -> "UserAccount":
        now = datetime.now(UTC)
        return cls(
            user_id=str(uuid4()),
            name=name,
            email=email,
            profile=None,
            password_hash=None,
            status=AccountStatus.PRE_CADASTRO,
            active=False,
            created_at=now,
            updated_at=now,
        )

    def assign_profile(self, profile: UserProfile) -> None:
        self.profile = profile
        self.touch()

    def store_password_hash(self, password_hash: str) -> None:
        self.password_hash = password_hash
        self.touch()

    def activate(self) -> None:
        if self.profile is None:
            raise ValueError("An active account must have an access profile.")
        if self.password_hash is None:
            raise ValueError("An active account must have a password hash.")
        self.status = AccountStatus.ATIVA
        self.active = True
        self.touch()

    def is_ready_for_local_authentication(self) -> bool:
        return (
            self.status == AccountStatus.ATIVA
            and self.active
            and self.profile is not None
            and self.password_hash is not None
        )

    def touch(self) -> None:
        self.updated_at = datetime.now(UTC)
