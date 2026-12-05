from __future__ import annotations

from dataclasses import dataclass

import psycopg

from backend.app.domain.accounts import UserAccount, UserProfile
from backend.app.domain.audit import AuditActor
from backend.app.infrastructure.audit_repositories import PostgresAuditEventRepository
from backend.app.infrastructure.repositories import (
    PostgresUserAccountRepository,
    UserAccountRepository,
)
from backend.app.services.local_identity import (
    CreateLocalIdentityCommand,
    LocalIdentityService,
)
from backend.app.services.audit import AuditService
from backend.migrations.schema_guard import assert_schema_current


ADMIN_BOOTSTRAP_ADVISORY_LOCK_KEY = 202606090015


class AdministratorAlreadyExistsError(RuntimeError):
    """Raised when the V0 database already contains any administrator account."""


@dataclass(frozen=True, slots=True)
class BootstrapAdminCommand:
    name: str
    email: str
    plain_password: str


class AdminBootstrapService:
    def __init__(
        self,
        *,
        dsn: str,
        repository: UserAccountRepository,
        local_identity_service: LocalIdentityService | None = None,
    ) -> None:
        self._dsn = dsn
        self._local_identity_service = local_identity_service or LocalIdentityService(
            repository=repository
        )

    def bootstrap_first_administrator(
        self,
        command: BootstrapAdminCommand,
    ) -> UserAccount:
        with psycopg.connect(self._dsn) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT pg_advisory_xact_lock(%s)",
                    (ADMIN_BOOTSTRAP_ADVISORY_LOCK_KEY,),
                )
                if self._administrator_exists(cursor):
                    raise AdministratorAlreadyExistsError(
                        "An administrator account already exists in this SGI database."
                    )

                return self._local_identity_service.create_local_identity(
                    CreateLocalIdentityCommand(
                        name=command.name,
                        email=command.email,
                        plain_password=command.plain_password,
                        profile=UserProfile.ADMINISTRADOR,
                    ),
                    audit_actor=AuditActor.system(),
                )

    def _administrator_exists(self, cursor: psycopg.Cursor[object]) -> bool:
        cursor.execute(
            """
            SELECT EXISTS (
                SELECT 1
                FROM sgi_user_accounts
                WHERE profile = %s
            )
            """,
            (UserProfile.ADMINISTRADOR.value,),
        )
        row = cursor.fetchone()
        return bool(row is not None and row[0])


def build_postgres_admin_bootstrap_service(dsn: str) -> AdminBootstrapService:
    assert_schema_current(dsn)
    audit_repository = PostgresAuditEventRepository(dsn)
    repository = PostgresUserAccountRepository(
        dsn,
        audit_event_writer=audit_repository,
    )
    local_identity_service = LocalIdentityService(
        repository=repository,
        audit_service=AuditService(repository=audit_repository),
    )
    return AdminBootstrapService(
        dsn=dsn,
        repository=repository,
        local_identity_service=local_identity_service,
    )
