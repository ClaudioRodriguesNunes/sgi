from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Protocol

import psycopg
from psycopg import errors
from psycopg.rows import dict_row

from backend.app.domain.accounts import AccountStatus, DuplicateEmailError, UserProfile
from backend.app.domain.accounts import UserAccount
from backend.app.domain.audit import AuditEvent
from backend.app.domain.authorization import Capability
from backend.app.infrastructure.audit_repositories import TransactionalAuditEventWriter


class UserAccountRepository(Protocol):
    def save(
        self,
        account: UserAccount,
        *,
        audit_event: AuditEvent | None = None,
        additional_audit_events: tuple[AuditEvent, ...] = (),
        initial_capabilities: tuple[Capability, ...] = (),
    ) -> UserAccount:
        """Persist an account and return the stored representation."""

    def get(self, user_id: str) -> UserAccount | None:
        """Return a persisted account by id."""

    def get_by_email(self, email: str) -> UserAccount | None:
        """Return a persisted account by normalized email."""

    def list_by_profiles(
        self,
        profiles: tuple[UserProfile, ...],
    ) -> list[UserAccount]:
        """Return accounts whose primary profile belongs to the given set."""


@dataclass(frozen=True, slots=True)
class PasswordRecoveryToken:
    token_id: str
    user_id: str
    token_hash: str
    expires_at: datetime
    used_at: datetime | None
    created_at: datetime


class PasswordRecoveryTokenRepository(Protocol):
    def save_password_recovery_token(
        self,
        recovery_token: PasswordRecoveryToken,
    ) -> PasswordRecoveryToken:
        """Persist a password recovery token metadata record."""

    def get_password_recovery_token_by_hash(
        self,
        token_hash: str,
    ) -> PasswordRecoveryToken | None:
        """Return a recovery token by its stored hash."""

    def mark_password_recovery_token_used(
        self,
        token_id: str,
        used_at: datetime,
    ) -> None:
        """Mark a recovery token as used."""

    def reset_password_with_recovery_token(
        self,
        *,
        token_hash: str,
        password_hash: str,
        used_at: datetime,
    ) -> bool:
        """Atomically consume a valid token and persist the new password hash."""


class InMemoryUserAccountRepository:
    def __init__(self) -> None:
        self._accounts: dict[str, UserAccount] = {}
        self._capabilities: dict[str, set[Capability]] = {}

    def save(
        self,
        account: UserAccount,
        *,
        audit_event: AuditEvent | None = None,
        additional_audit_events: tuple[AuditEvent, ...] = (),
        initial_capabilities: tuple[Capability, ...] = (),
    ) -> UserAccount:
        if audit_event is not None or additional_audit_events:
            raise RuntimeError(
                "In-memory account persistence cannot guarantee durable audit atomicity."
            )
        if any(not isinstance(capability, Capability) for capability in initial_capabilities):
            raise ValueError("Initial capability must be canonical.")
        for stored_account in self._accounts.values():
            if (
                stored_account.user_id != account.user_id
                and stored_account.email.lower() == account.email.lower()
            ):
                raise DuplicateEmailError("Este e-mail já está cadastrado.")
        stored_account = deepcopy(account)
        self._accounts[stored_account.user_id] = stored_account
        if initial_capabilities:
            self._capabilities[stored_account.user_id] = set(initial_capabilities)
        return deepcopy(stored_account)

    def list_active_capabilities(self, user_id: str) -> frozenset[Capability]:
        return frozenset(self._capabilities.get(user_id, set()))

    def get(self, user_id: str) -> UserAccount | None:
        account = self._accounts.get(user_id)
        if account is None:
            return None
        return deepcopy(account)

    def get_by_email(self, email: str) -> UserAccount | None:
        normalized_email = email.strip().lower()
        for account in self._accounts.values():
            if account.email.lower() == normalized_email:
                return deepcopy(account)
        return None

    def list_by_profiles(
        self,
        profiles: tuple[UserProfile, ...],
    ) -> list[UserAccount]:
        allowed_profiles = set(profiles)
        accounts = [
            deepcopy(account)
            for account in self._accounts.values()
            if account.profile in allowed_profiles
        ]
        return sorted(
            accounts,
            key=lambda account: (
                account.profile.value if account.profile is not None else "",
                account.name.casefold(),
                account.email.casefold(),
                account.user_id,
            ),
        )


class PostgresUserAccountRepository:
    def __init__(
        self,
        dsn: str,
        *,
        audit_event_writer: TransactionalAuditEventWriter | None = None,
    ) -> None:
        self._dsn = dsn
        self._audit_event_writer = audit_event_writer

    def save(
        self,
        account: UserAccount,
        *,
        audit_event: AuditEvent | None = None,
        additional_audit_events: tuple[AuditEvent, ...] = (),
        initial_capabilities: tuple[Capability, ...] = (),
    ) -> UserAccount:
        query = """
        INSERT INTO sgi_user_accounts (
            user_id,
            name,
            email,
            profile,
            password_hash,
            status,
            active,
            created_at,
            updated_at
        ) VALUES (
            %(user_id)s,
            %(name)s,
            %(email)s,
            %(profile)s,
            %(password_hash)s,
            %(status)s,
            %(active)s,
            %(created_at)s,
            %(updated_at)s
        )
        ON CONFLICT (user_id) DO UPDATE SET
            name = EXCLUDED.name,
            email = EXCLUDED.email,
            profile = EXCLUDED.profile,
            password_hash = EXCLUDED.password_hash,
            status = EXCLUDED.status,
            active = EXCLUDED.active,
            created_at = EXCLUDED.created_at,
            updated_at = EXCLUDED.updated_at
        RETURNING
            user_id,
            name,
            email,
            profile,
            password_hash,
            status,
            active,
            created_at,
            updated_at
        """

        try:
            with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
                with connection.cursor() as cursor:
                    cursor.execute(query, self._to_record(account))
                    row = cursor.fetchone()
                    if account.profile in {
                        UserProfile.VALIDADOR,
                        UserProfile.ADMINISTRADOR,
                    }:
                        cursor.execute(
                            """
                            INSERT INTO sgi_user_privilege_states (
                                user_id, version, updated_at
                            ) VALUES (%(user_id)s, 1, %(updated_at)s)
                            ON CONFLICT (user_id) DO NOTHING
                            """,
                            {
                                "user_id": account.user_id,
                                "updated_at": account.updated_at,
                            },
                        )
                    for capability in initial_capabilities:
                        if not isinstance(capability, Capability):
                            raise ValueError("Initial capability must be canonical.")
                        cursor.execute(
                            """
                            INSERT INTO sgi_user_capability_grants (
                                user_id, capability, active, granted_at,
                                revoked_at, updated_at
                            ) VALUES (
                                %(user_id)s, %(capability)s, TRUE, %(updated_at)s,
                                NULL, %(updated_at)s
                            )
                            ON CONFLICT (user_id, capability) DO UPDATE SET
                                active = TRUE,
                                granted_at = EXCLUDED.granted_at,
                                revoked_at = NULL,
                                updated_at = EXCLUDED.updated_at
                            """,
                            {
                                "user_id": account.user_id,
                                "capability": capability.value,
                                "updated_at": account.updated_at,
                            },
                        )
                for event in (audit_event, *additional_audit_events):
                    self._append_audit_event(event, connection)
                connection.commit()
        except errors.UniqueViolation as exc:
            raise DuplicateEmailError("Este e-mail já está cadastrado.") from exc

        if row is None:
            raise RuntimeError("Failed to persist the SGI user account.")
        return self._from_record(row)

    def _append_audit_event(
        self,
        audit_event: AuditEvent | None,
        connection: psycopg.Connection[dict[str, object]],
    ) -> None:
        if audit_event is None:
            return
        if self._audit_event_writer is None:
            raise RuntimeError("Transactional audit writer is not configured.")
        self._audit_event_writer.append_event_in_transaction(audit_event, connection)

    def get(self, user_id: str) -> UserAccount | None:
        query = """
        SELECT
            user_id,
            name,
            email,
            profile,
            password_hash,
            status,
            active,
            created_at,
            updated_at
        FROM sgi_user_accounts
        WHERE user_id = %(user_id)s
        """

        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                cursor.execute(query, {"user_id": user_id})
                row = cursor.fetchone()

        if row is None:
            return None
        return self._from_record(row)

    def get_by_email(self, email: str) -> UserAccount | None:
        query = """
        SELECT
            user_id,
            name,
            email,
            profile,
            password_hash,
            status,
            active,
            created_at,
            updated_at
        FROM sgi_user_accounts
        WHERE LOWER(email) = LOWER(%(email)s)
        """

        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                cursor.execute(query, {"email": email})
                row = cursor.fetchone()

        if row is None:
            return None
        return self._from_record(row)

    def list_by_profiles(
        self,
        profiles: tuple[UserProfile, ...],
    ) -> list[UserAccount]:
        if not profiles:
            return []

        query = """
        SELECT
            user_id,
            name,
            email,
            profile,
            password_hash,
            status,
            active,
            created_at,
            updated_at
        FROM sgi_user_accounts
        WHERE profile = ANY(%(profiles)s)
        ORDER BY profile, LOWER(name), LOWER(email), user_id
        """

        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    query,
                    {"profiles": [profile.value for profile in profiles]},
                )
                rows = cursor.fetchall()

        return [self._from_record(row) for row in rows]

    def save_password_recovery_token(
        self,
        recovery_token: PasswordRecoveryToken,
    ) -> PasswordRecoveryToken:
        query = """
        INSERT INTO sgi_password_recovery_tokens (
            token_id,
            user_id,
            token_hash,
            expires_at,
            used_at,
            created_at
        ) VALUES (
            %(token_id)s,
            %(user_id)s,
            %(token_hash)s,
            %(expires_at)s,
            %(used_at)s,
            %(created_at)s
        )
        RETURNING
            token_id,
            user_id,
            token_hash,
            expires_at,
            used_at,
            created_at
        """

        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    query,
                    {
                        "token_id": recovery_token.token_id,
                        "user_id": recovery_token.user_id,
                        "token_hash": recovery_token.token_hash,
                        "expires_at": recovery_token.expires_at,
                        "used_at": recovery_token.used_at,
                        "created_at": recovery_token.created_at,
                    },
                )
                row = cursor.fetchone()
            connection.commit()

        if row is None:
            raise RuntimeError("Failed to persist the SGI password recovery token.")
        return self._password_recovery_from_record(row)

    def get_password_recovery_token_by_hash(
        self,
        token_hash: str,
    ) -> PasswordRecoveryToken | None:
        query = """
        SELECT
            token_id,
            user_id,
            token_hash,
            expires_at,
            used_at,
            created_at
        FROM sgi_password_recovery_tokens
        WHERE token_hash = %(token_hash)s
        """

        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                cursor.execute(query, {"token_hash": token_hash})
                row = cursor.fetchone()

        if row is None:
            return None
        return self._password_recovery_from_record(row)

    def mark_password_recovery_token_used(
        self,
        token_id: str,
        used_at: datetime,
    ) -> None:
        query = """
        UPDATE sgi_password_recovery_tokens
        SET used_at = %(used_at)s
        WHERE token_id = %(token_id)s
        """

        with psycopg.connect(self._dsn) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    query,
                    {
                        "token_id": token_id,
                        "used_at": used_at,
                    },
                )
            connection.commit()

    def reset_password_with_recovery_token(
        self,
        *,
        token_hash: str,
        password_hash: str,
        used_at: datetime,
    ) -> bool:
        query = """
        WITH candidate AS (
            SELECT
                token.token_id,
                account.user_id
            FROM sgi_password_recovery_tokens AS token
            INNER JOIN sgi_user_accounts AS account
                ON account.user_id = token.user_id
            WHERE token.token_hash = %(token_hash)s
              AND token.used_at IS NULL
              AND token.expires_at > %(used_at)s
              AND account.status = %(active_status)s
              AND account.active = TRUE
              AND account.profile IS NOT NULL
              AND account.password_hash IS NOT NULL
            FOR UPDATE OF token, account
        ),
        updated_account AS (
            UPDATE sgi_user_accounts AS account
            SET
                password_hash = %(password_hash)s,
                updated_at = %(used_at)s
            FROM candidate
            WHERE account.user_id = candidate.user_id
            RETURNING account.user_id
        ),
        updated_identity AS (
            UPDATE sgi_account_identity_states AS identity
            SET identity_version = identity.identity_version + 1,
                updated_at = %(used_at)s
            FROM updated_account
            WHERE identity.user_id = updated_account.user_id
            RETURNING identity.user_id
        ),
        updated_token AS (
            UPDATE sgi_password_recovery_tokens AS token
            SET used_at = %(used_at)s
            FROM candidate
            INNER JOIN updated_account
                ON updated_account.user_id = candidate.user_id
            WHERE token.token_id = candidate.token_id
              AND token.used_at IS NULL
            RETURNING token.token_id
        )
        SELECT
            EXISTS(SELECT 1 FROM updated_account) AS account_updated,
            EXISTS(SELECT 1 FROM updated_token) AS token_updated
        """

        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    query,
                    {
                        "token_hash": token_hash,
                        "password_hash": password_hash,
                        "used_at": used_at,
                        "active_status": AccountStatus.ATIVA.value,
                    },
                )
                row = cursor.fetchone()
            connection.commit()

        if row is None:
            return False
        return bool(row["account_updated"] and row["token_updated"])

    def _to_record(self, account: UserAccount) -> dict[str, object]:
        return {
            "user_id": account.user_id,
            "name": account.name,
            "email": account.email,
            "profile": account.profile.value if account.profile is not None else None,
            "password_hash": account.password_hash,
            "status": account.status.value,
            "active": account.active,
            "created_at": account.created_at,
            "updated_at": account.updated_at,
        }

    def _from_record(self, row: dict[str, object]) -> UserAccount:
        account = UserAccount(
            user_id=str(row["user_id"]),
            name=str(row["name"]),
            email=str(row["email"]),
            profile=None,
            password_hash=row["password_hash"] if row["password_hash"] is None else str(row["password_hash"]),
            status=AccountStatus(str(row["status"])),
            active=bool(row["active"]),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )
        if row["profile"] is not None:
            account = replace(account, profile=UserProfile(str(row["profile"])))
        return account

    def _password_recovery_from_record(
        self,
        row: dict[str, object],
    ) -> PasswordRecoveryToken:
        return PasswordRecoveryToken(
            token_id=str(row["token_id"]),
            user_id=str(row["user_id"]),
            token_hash=str(row["token_hash"]),
            expires_at=row["expires_at"],
            used_at=row["used_at"],
            created_at=row["created_at"],
        )
