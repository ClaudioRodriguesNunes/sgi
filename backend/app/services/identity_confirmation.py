from __future__ import annotations

import hashlib
import hmac
import ipaddress
import smtplib
from dataclasses import dataclass
from datetime import UTC, datetime
from email.message import EmailMessage
from enum import StrEnum
from secrets import token_urlsafe
from typing import Protocol
from uuid import uuid4

import psycopg
from psycopg.rows import dict_row

from backend.app.domain.accounts import AccountStatus, DuplicateEmailError, UserAccount, UserProfile
from backend.app.domain.authorization import Capability
from backend.app.domain.security import ScryptPasswordHasher


IDENTITY_CONTRACT_VERSION = "1.0"
PUBLIC_CONFIRMATION_MESSAGE = (
    "Se os dados forem elegíveis, enviaremos instruções de confirmação."
)


class ConfirmationState(StrEnum):
    DESCONHECIDO = "DESCONHECIDO"
    PENDENTE = "PENDENTE"
    CONFIRMADO = "CONFIRMADO"


class IdentityUnavailableError(RuntimeError):
    pass


class ConfirmationRequiredError(ValueError):
    pass


class IdentityConfirmationSender(Protocol):
    def send_confirmation(self, *, email: str, token: str, context: str) -> None: ...


@dataclass(slots=True)
class InMemoryIdentityConfirmationSender:
    deliveries: list[dict[str, str]]

    def __init__(self) -> None:
        self.deliveries = []

    def send_confirmation(self, *, email: str, token: str, context: str) -> None:
        self.deliveries.append({"email": email, "token": token, "context": context})


@dataclass(frozen=True, slots=True)
class SmtpIdentityConfirmationSender:
    host: str
    port: int
    sender_email: str
    public_base_url: str
    username: str | None = None
    password: str | None = None
    use_tls: bool = True
    timeout_seconds: int = 20

    def send_confirmation(self, *, email: str, token: str, context: str) -> None:
        message = EmailMessage()
        message["Subject"] = "Confirme seu e-mail institucional no SGI"
        message["From"] = self.sender_email
        message["To"] = email
        message.set_content(
            "Confirme seu endereço institucional no SGI: "
            f"{self.public_base_url.rstrip('/')}/confirmar-email#token={token}\n"
            "O link é individual, de uso único e expira em 24 horas."
        )
        with smtplib.SMTP(self.host, self.port, timeout=self.timeout_seconds) as smtp:
            if self.use_tls:
                smtp.starttls()
            if self.username and self.password:
                smtp.login(self.username, self.password)
            smtp.send_message(message)


@dataclass(frozen=True, slots=True)
class IdentityDecision:
    state: ConfirmationState
    identity_version: int
    eligible: bool
    legacy_ends_at: datetime | None


@dataclass(frozen=True, slots=True)
class IdentityContractResult:
    contract_version: str
    account_id: str
    normalized_email: str
    confirmation_state: ConfirmationState
    identity_version: int
    evaluated_at: datetime


@dataclass(frozen=True, slots=True)
class PendingIdentityAccount:
    account_id: str
    normalized_email: str
    created_at: datetime
    confirmation_state: ConfirmationState
    is_legacy: bool


class IdentityConfirmationService:
    def __init__(
        self,
        dsn: str,
        sender: IdentityConfirmationSender,
        *,
        environment_id: str,
        release_identity: str,
        origin_secret: str,
        trusted_proxy_addresses: frozenset[str] = frozenset(),
        password_hasher: ScryptPasswordHasher | None = None,
    ) -> None:
        self._dsn = dsn
        self._sender = sender
        self._environment_id = environment_id
        self._release_identity = release_identity
        self._origin_secret = origin_secret.encode("utf-8")
        self._trusted_proxies = trusted_proxy_addresses
        self._password_hasher = password_hasher or ScryptPasswordHasher()

    def activate_legacy_cutover(self, correlation_id: str) -> None:
        """Create the one durable cutover and classify the same transaction's students."""
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", ("sgi-identity-cutover:" + self._environment_id,))
                cursor.execute(
                    "SELECT environment_id FROM sgi_identity_activations WHERE environment_id = %s",
                    (self._environment_id,),
                )
                if cursor.fetchone() is not None:
                    connection.commit()
                    return
                cursor.execute("SELECT clock_timestamp() AS now")
                now = cursor.fetchone()["now"]
                cursor.execute(
                    """
                    INSERT INTO sgi_identity_activations (
                        environment_id, release_identity, t0_legacy, legacy_ends_at,
                        state, correlation_id, created_at
                    ) VALUES (%s, %s, %s, %s + INTERVAL '24 hours', 'ACTIVE', %s, %s)
                    """,
                    (self._environment_id, self._release_identity, now, now, correlation_id, now),
                )
                cursor.execute(
                    """
                    INSERT INTO sgi_account_identity_states (
                        user_id, email_normalized, confirmation_state, identity_version,
                        is_legacy, activation_environment_id, confirmed_at, created_at, updated_at
                    )
                    SELECT user_id, LOWER(BTRIM(email)), 'DESCONHECIDO', 1, TRUE, %s,
                           NULL, %s, %s
                    FROM sgi_user_accounts
                    WHERE profile = 'ALUNO'
                    ON CONFLICT (user_id) DO NOTHING
                    """,
                    (self._environment_id, now, now),
                )
                self._audit(cursor, "IDENTITY_LEGACY_CUTOVER_ACTIVATED", correlation_id, now)
            connection.commit()

    def register_student(
        self,
        *,
        name: str,
        email: str,
        plain_password: str,
        initial_capabilities: tuple[Capability, ...] = (),
    ) -> UserAccount:
        normalized = email.strip().lower()
        now = datetime.now(UTC)
        account = UserAccount(
            user_id=str(uuid4()), name=name.strip(), email=normalized,
            profile=UserProfile.ALUNO,
            password_hash=self._password_hasher.hash_password(plain_password),
            status=AccountStatus.ATIVA, active=True, created_at=now, updated_at=now,
        )
        challenge_id = str(uuid4())
        secret = token_urlsafe(32)
        token = f"{challenge_id}.{secret}"
        token_hash = self._hash_token(secret)
        try:
            with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
                with connection.cursor() as cursor:
                    cursor.execute(
                        """
                        INSERT INTO sgi_user_accounts
                            (user_id,name,email,profile,password_hash,status,active,created_at,updated_at)
                        VALUES (%s,%s,%s,'ALUNO',%s,'ATIVA',TRUE,%s,%s)
                        """,
                        (account.user_id, account.name, account.email, account.password_hash, now, now),
                    )
                    cursor.execute(
                        """
                        INSERT INTO sgi_account_identity_states
                            (user_id,email_normalized,confirmation_state,identity_version,is_legacy,
                             activation_environment_id,confirmed_at,created_at,updated_at)
                        VALUES (%s,%s,'PENDENTE',1,FALSE,NULL,NULL,%s,%s)
                        """,
                        (account.user_id, normalized, now, now),
                    )
                    for capability in initial_capabilities:
                        if not isinstance(capability, Capability):
                            raise ValueError("Initial capability must be canonical.")
                        cursor.execute(
                            """
                            INSERT INTO sgi_user_capability_grants (
                                user_id, capability, active, granted_at,
                                revoked_at, updated_at
                            ) VALUES (%s, %s, TRUE, %s, NULL, %s)
                            """,
                            (account.user_id, capability.value, now, now),
                        )
                        self._audit_capability_grant(
                            cursor, account.user_id, capability, now
                        )
                    self._insert_challenge(cursor, challenge_id, account.user_id, normalized, "REGISTRATION", token_hash, now)
                    self._insert_delivery_task(cursor, challenge_id, now)
                    self._audit(cursor, "STUDENT_CONFIRMATION_CHALLENGE_ISSUED", account.user_id, now)
                connection.commit()
        except psycopg.errors.UniqueViolation as exc:
            raise DuplicateEmailError("Este e-mail já está cadastrado.") from exc
        self._deliver_new_challenge(
            challenge_id=challenge_id, email=normalized, token=token,
            context="REGISTRATION"
        )
        return account

    def request_confirmation(self, *, email: str, origin: str) -> None:
        normalized = email.strip().lower()
        token: str | None = None
        context = "RECOVERY"
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                now = self._db_now(cursor)
                if not self._consume_origin_budget(cursor, origin, "PUBLIC_REQUEST", 10, now):
                    connection.commit()
                    return
                cursor.execute(
                    """
                    SELECT a.user_id, s.confirmation_state
                    FROM sgi_user_accounts a JOIN sgi_account_identity_states s USING (user_id)
                    WHERE LOWER(a.email)=LOWER(%s) AND a.profile='ALUNO'
                    FOR UPDATE OF s
                    """,
                    (normalized,),
                )
                row = cursor.fetchone()
                if row is None or row["confirmation_state"] == "CONFIRMADO":
                    connection.commit()
                    return
                cursor.execute(
                    """SELECT issued_at FROM sgi_identity_challenges
                       WHERE user_id=%s ORDER BY issued_at DESC LIMIT 1""",
                    (row["user_id"],),
                )
                latest = cursor.fetchone()
                if latest and now < latest["issued_at"] + self._interval("5 minutes"):
                    connection.commit()
                    return
                cursor.execute(
                    """SELECT COUNT(*) AS n FROM sgi_identity_challenges
                       WHERE user_id=%s AND issued_at > %s - INTERVAL '24 hours'""",
                    (row["user_id"], now),
                )
                if cursor.fetchone()["n"] >= 5:
                    connection.commit()
                    return
                cursor.execute(
                    "UPDATE sgi_identity_challenges SET status='INVALIDADO', invalidated_at=%s WHERE user_id=%s AND status='PENDENTE'",
                    (now, row["user_id"]),
                )
                challenge_id = str(uuid4())
                secret = token_urlsafe(32)
                token = f"{challenge_id}.{secret}"
                self._insert_challenge(cursor, challenge_id, row["user_id"], normalized, context, self._hash_token(secret), now)
                self._insert_delivery_task(cursor, challenge_id, now)
                self._audit(cursor, "STUDENT_CONFIRMATION_CHALLENGE_ISSUED", row["user_id"], now)
            connection.commit()
        if token is not None:
            self._deliver_new_challenge(
                challenge_id=challenge_id, email=normalized, token=token,
                context=context
            )

    def confirm(self, *, token: str, origin: str) -> bool:
        try:
            challenge_id, secret = token.split(".", 1)
        except ValueError:
            challenge_id, secret = "", ""
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                now = self._db_now(cursor)
                if not self._consume_origin_budget(cursor, origin, "CONFIRMATION", 30, now):
                    connection.commit()
                    return False
                cursor.execute(
                    "SELECT * FROM sgi_identity_challenges WHERE challenge_id=%s FOR UPDATE",
                    (challenge_id,),
                )
                challenge = cursor.fetchone()
                if challenge is None:
                    connection.commit()
                    return False
                if not hmac.compare_digest(challenge["token_hash"], self._hash_token(secret)):
                    cursor.execute(
                        """UPDATE sgi_identity_challenges
                           SET invalid_attempts=LEAST(5,invalid_attempts+1),
                               status=CASE WHEN invalid_attempts+1>=5
                                    THEN 'BLOQUEADO_POR_TENTATIVAS' ELSE status END
                           WHERE challenge_id=%s AND status='PENDENTE'""",
                        (challenge_id,),
                    )
                    connection.commit()
                    return False
                if challenge["status"] != "PENDENTE" or challenge["expires_at"] <= now:
                    if challenge["status"] == "PENDENTE":
                        cursor.execute("UPDATE sgi_identity_challenges SET status='EXPIRADO' WHERE challenge_id=%s", (challenge["challenge_id"],))
                    connection.commit()
                    return False
                cursor.execute(
                    """UPDATE sgi_identity_challenges SET status='CONSUMIDO', consumed_at=%s
                       WHERE challenge_id=%s AND status='PENDENTE'""",
                    (now, challenge["challenge_id"]),
                )
                if cursor.rowcount != 1:
                    connection.rollback()
                    return False
                cursor.execute(
                    """UPDATE sgi_account_identity_states
                       SET confirmation_state='CONFIRMADO', confirmed_at=%s,
                           identity_version=identity_version+1, updated_at=%s
                       WHERE user_id=%s AND email_normalized=%s""",
                    (now, now, challenge["user_id"], challenge["email_normalized"]),
                )
                if cursor.rowcount != 1:
                    connection.rollback()
                    return False
                self._audit(cursor, "STUDENT_EMAIL_CONFIRMED", challenge["user_id"], now)
            connection.commit()
        return True

    def record_invalid_attempt(self, *, challenge_id: str, origin: str) -> None:
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                now = self._db_now(cursor)
                if not self._consume_origin_budget(cursor, origin, "CONFIRMATION", 30, now):
                    connection.commit(); return
                cursor.execute(
                    """UPDATE sgi_identity_challenges
                       SET invalid_attempts=LEAST(5,invalid_attempts+1),
                           status=CASE WHEN invalid_attempts+1>=5 THEN 'BLOQUEADO_POR_TENTATIVAS' ELSE status END
                       WHERE challenge_id=%s AND status='PENDENTE'""",
                    (challenge_id,),
                )
            connection.commit()

    def authentication_decision(self, account: UserAccount) -> IdentityDecision:
        if account.profile != UserProfile.ALUNO:
            return IdentityDecision(ConfirmationState.CONFIRMADO, 0, True, None)
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            row = connection.execute(
                """
                SELECT s.confirmation_state,s.identity_version,s.is_legacy,a.legacy_ends_at,
                       clock_timestamp() AS evaluated_at
                FROM sgi_account_identity_states s
                LEFT JOIN sgi_identity_activations a
                  ON a.environment_id=s.activation_environment_id
                WHERE s.user_id=%s AND s.email_normalized=LOWER(BTRIM(%s))
                """,
                (account.user_id, account.email),
            ).fetchone()
        if row is None:
            return IdentityDecision(ConfirmationState.DESCONHECIDO, 0, False, None)
        state = ConfirmationState(row["confirmation_state"])
        legacy_open = bool(row["is_legacy"] and row["legacy_ends_at"] and row["evaluated_at"] < row["legacy_ends_at"])
        return IdentityDecision(state, int(row["identity_version"]), state == ConfirmationState.CONFIRMADO or legacy_open, row["legacy_ends_at"])

    def query_contract(self, *, contract_version: str, account_id: str, normalized_email: str) -> IdentityContractResult:
        if contract_version != IDENTITY_CONTRACT_VERSION:
            raise IdentityUnavailableError("UNAVAILABLE")
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            row = connection.execute(
                """SELECT email_normalized,confirmation_state,identity_version,clock_timestamp() AS evaluated_at
                   FROM sgi_account_identity_states WHERE user_id=%s""",
                (account_id,),
            ).fetchone()
        if row is None:
            raise IdentityUnavailableError("NOT_FOUND_OR_UNAVAILABLE")
        if not hmac.compare_digest(row["email_normalized"], normalized_email.strip().lower()):
            raise IdentityUnavailableError("MISMATCH")
        return IdentityContractResult(IDENTITY_CONTRACT_VERSION, account_id, row["email_normalized"], ConfirmationState(row["confirmation_state"]), int(row["identity_version"]), row["evaluated_at"])

    def list_pending_accounts(self) -> list[PendingIdentityAccount]:
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            rows = connection.execute(
                """SELECT a.user_id,s.email_normalized,a.created_at,
                          s.confirmation_state,s.is_legacy
                   FROM sgi_user_accounts a JOIN sgi_account_identity_states s USING(user_id)
                   WHERE a.profile='ALUNO' AND s.confirmation_state<>'CONFIRMADO'
                   ORDER BY a.created_at,a.user_id"""
            ).fetchall()
        return [
            PendingIdentityAccount(
                row["user_id"], row["email_normalized"], row["created_at"],
                ConfirmationState(row["confirmation_state"]), bool(row["is_legacy"])
            )
            for row in rows
        ]

    def delete_eligible_pending_account(self, account_id: str) -> bool:
        """Fail closed unless the new pending identity has no retained relationship."""
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """SELECT a.created_at,s.confirmation_state,s.is_legacy
                       FROM sgi_user_accounts a JOIN sgi_account_identity_states s USING(user_id)
                       WHERE a.user_id=%s FOR UPDATE OF a,s""",
                    (account_id,),
                )
                row = cursor.fetchone()
                now = self._db_now(cursor)
                if (
                    row is None
                    or row["confirmation_state"] != "PENDENTE"
                    or row["is_legacy"]
                    or now < row["created_at"] + self._interval("1440 minutes")
                ):
                    connection.rollback()
                    return False
                # Inventory every FK to the account table. Identity-owned challenge/state
                # rows are the only relationships that may be removed in this operation.
                cursor.execute(
                    """SELECT conrelid::regclass::text AS table_name,
                              a.attname AS column_name
                       FROM pg_constraint c
                       JOIN unnest(c.conkey) WITH ORDINALITY AS k(attnum,ord) ON TRUE
                       JOIN pg_attribute a ON a.attrelid=c.conrelid AND a.attnum=k.attnum
                       WHERE c.contype='f' AND c.confrelid='sgi_user_accounts'::regclass"""
                )
                for dependency in cursor.fetchall():
                    table = dependency["table_name"].split(".")[-1]
                    column = dependency["column_name"]
                    if table in {"sgi_account_identity_states", "sgi_identity_challenges"}:
                        continue
                    cursor.execute(
                        psycopg.sql.SQL("SELECT 1 FROM {} WHERE {}=%s LIMIT 1").format(
                            psycopg.sql.Identifier(table), psycopg.sql.Identifier(column)
                        ),
                        (account_id,),
                    )
                    if cursor.fetchone() is not None:
                        connection.rollback()
                        return False
                cursor.execute(
                    "DELETE FROM sgi_identity_delivery_tasks WHERE challenge_id IN (SELECT challenge_id FROM sgi_identity_challenges WHERE user_id=%s)",
                    (account_id,),
                )
                cursor.execute("DELETE FROM sgi_identity_challenges WHERE user_id=%s", (account_id,))
                cursor.execute("DELETE FROM sgi_account_identity_states WHERE user_id=%s", (account_id,))
                cursor.execute("DELETE FROM sgi_user_accounts WHERE user_id=%s", (account_id,))
                deleted = cursor.rowcount == 1
            connection.commit()
        return deleted

    def _insert_challenge(self, cursor, challenge_id: str, user_id: str, email: str, context: str, token_hash: str, now: datetime) -> None:
        cursor.execute(
            """INSERT INTO sgi_identity_challenges
               (challenge_id,user_id,email_normalized,context,token_hash,status,invalid_attempts,issued_at,expires_at)
               VALUES (%s,%s,%s,%s,%s,'PENDENTE',0,%s,%s + INTERVAL '24 hours')""",
            (challenge_id, user_id, email, context, token_hash, now, now),
        )

    @staticmethod
    def _insert_delivery_task(cursor, challenge_id: str, now: datetime) -> None:
        cursor.execute(
            """INSERT INTO sgi_identity_delivery_tasks
               (task_id,challenge_id,status,attempts,next_attempt_at,reconcile_after,created_at,updated_at)
               VALUES(%s,%s,'PENDENTE',0,%s,%s+INTERVAL '15 minutes',%s,%s)""",
            (str(uuid4()), challenge_id, now, now, now, now),
        )

    def _consume_origin_budget(self, cursor, origin: str, scope: str, limit: int, now: datetime) -> bool:
        origin_hash = hmac.new(self._origin_secret, origin.encode("utf-8"), hashlib.sha256).hexdigest()
        cursor.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (scope + origin_hash,))
        cursor.execute(
            "SELECT COUNT(*) AS n FROM sgi_identity_origin_events WHERE origin_hash=%s AND event_scope=%s AND occurred_at>%s-INTERVAL '10 minutes'",
            (origin_hash, scope, now),
        )
        if cursor.fetchone()["n"] >= limit:
            return False
        cursor.execute(
            "INSERT INTO sgi_identity_origin_events(event_id,origin_hash,event_scope,occurred_at) VALUES(%s,%s,%s,%s)",
            (str(uuid4()), origin_hash, scope, now),
        )
        return True

    def resolve_origin(self, *, direct_ip: str, forwarded_for: str | None) -> str:
        try:
            direct = str(ipaddress.ip_address(direct_ip))
        except ValueError:
            return "invalid"
        if direct not in self._trusted_proxies or not forwarded_for:
            return direct
        parts = [part.strip() for part in forwarded_for.split(",")]
        try:
            parsed = [str(ipaddress.ip_address(part)) for part in parts]
        except ValueError:
            return direct
        if not parsed:
            return direct

        # X-Forwarded-For is a hop chain: the rightmost entry is the hop
        # closest to the direct peer.  Walk it backwards and stop at the
        # first address that is not explicitly trusted.  This prevents a
        # client-controlled leftmost value from winning when an edge proxy
        # appends the actual client address to the chain.
        for candidate in reversed(parsed):
            if candidate in self._trusted_proxies:
                continue
            return candidate
        return direct

    def process_due_deliveries(self, limit: int = 25) -> int:
        claim_token = str(uuid4())
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            connection.execute(
                """UPDATE sgi_identity_delivery_tasks
                   SET status='RETRY',next_attempt_at=clock_timestamp(),
                       claim_token=NULL,claimed_at=NULL,last_error_code='LEASE_RECOVERED',
                       updated_at=clock_timestamp()
                   WHERE status='PROCESSANDO'
                     AND claimed_at<=clock_timestamp()-INTERVAL '15 minutes'
                     AND attempts<3"""
            )
            rows = connection.execute(
                """WITH due AS (
                       SELECT t.task_id
                       FROM sgi_identity_delivery_tasks t
                       JOIN sgi_identity_challenges c USING(challenge_id)
                       WHERE t.status IN ('PENDENTE','RETRY')
                         AND t.next_attempt_at<=clock_timestamp()
                         AND c.status='PENDENTE'
                       ORDER BY t.next_attempt_at
                       FOR UPDATE OF t SKIP LOCKED LIMIT %s
                   ), claimed AS (
                       UPDATE sgi_identity_delivery_tasks t
                       SET status='PROCESSANDO',claim_token=%s,
                           claimed_at=clock_timestamp(),updated_at=clock_timestamp()
                       FROM due WHERE t.task_id=due.task_id
                       RETURNING t.challenge_id
                   )
                   SELECT c.challenge_id,c.email_normalized,c.context
                   FROM claimed JOIN sgi_identity_challenges c USING(challenge_id)""",
                (limit, claim_token),
            ).fetchall()
            connection.commit()
        processed = 0
        for row in rows:
            secret = token_urlsafe(32)
            token = f"{row['challenge_id']}.{secret}"
            with psycopg.connect(self._dsn) as connection:
                connection.execute(
                    "UPDATE sgi_identity_challenges SET token_hash=%s WHERE challenge_id=%s AND status='PENDENTE'",
                    (self._hash_token(secret), row["challenge_id"]),
                )
                connection.commit()
            self._attempt_delivery(
                challenge_id=row["challenge_id"], email=row["email_normalized"],
                token=token, context=row["context"], claim_token=claim_token
            )
            processed += 1
        return processed

    def _attempt_delivery(
        self, *, challenge_id: str, email: str, token: str, context: str,
        claim_token: str,
    ) -> None:
        try:
            self._sender.send_confirmation(email=email, token=token, context=context)
        except Exception:
            with psycopg.connect(self._dsn) as connection:
                connection.execute(
                    """UPDATE sgi_identity_delivery_tasks
                       SET attempts=attempts+1,
                           status=CASE WHEN attempts+1>=3 THEN 'FALHA_FINAL' ELSE 'RETRY' END,
                           next_attempt_at=clock_timestamp()+CASE
                               WHEN attempts+1=1 THEN INTERVAL '1 minute'
                               ELSE INTERVAL '5 minutes' END,
                           last_error_code='SMTP_DELIVERY_FAILED',claim_token=NULL,
                           claimed_at=NULL,updated_at=clock_timestamp()
                       WHERE challenge_id=%s AND attempts<3 AND claim_token=%s""",
                    (challenge_id, claim_token),
                )
                connection.commit()
            return
        with psycopg.connect(self._dsn) as connection:
            connection.execute(
                """UPDATE sgi_identity_delivery_tasks
                   SET attempts=attempts+1,status='ENTREGUE',last_error_code=NULL,
                       claim_token=NULL,claimed_at=NULL,updated_at=clock_timestamp()
                   WHERE challenge_id=%s AND attempts<3 AND claim_token=%s""",
                (challenge_id, claim_token),
            )
            connection.commit()

    def _deliver_new_challenge(
        self, *, challenge_id: str, email: str, token: str, context: str
    ) -> None:
        claim_token = str(uuid4())
        with psycopg.connect(self._dsn) as connection:
            cursor = connection.execute(
                """UPDATE sgi_identity_delivery_tasks
                   SET status='PROCESSANDO',claim_token=%s,claimed_at=clock_timestamp(),
                       updated_at=clock_timestamp()
                   WHERE challenge_id=%s AND status='PENDENTE'""",
                (claim_token, challenge_id),
            )
            claimed = cursor.rowcount == 1
            connection.commit()
        if claimed:
            self._attempt_delivery(
                challenge_id=challenge_id, email=email, token=token,
                context=context, claim_token=claim_token
            )

    def _hash_token(self, token: str) -> str:
        return hmac.new(self._origin_secret, token.encode("utf-8"), hashlib.sha256).hexdigest()

    @staticmethod
    def _db_now(cursor) -> datetime:
        cursor.execute("SELECT clock_timestamp() AS now")
        return cursor.fetchone()["now"]

    @staticmethod
    def _interval(value: str):
        from datetime import timedelta
        amount, unit = value.split()
        return timedelta(minutes=int(amount)) if unit.startswith("minute") else timedelta()

    @staticmethod
    def _audit(cursor, action: str, entity: str, now: datetime) -> None:
        cursor.execute(
            """INSERT INTO sgi_audit_events
               (event_id,actor_kind,actor_user_id,occurred_at,action_type,detail,entity_type,entity_id,result)
               VALUES(%s,'SYSTEM',NULL,%s,%s,%s,'identity',%s,'SUCCESS')""",
            (str(uuid4()), now, action, f"entity=identity;reference={entity};result=SUCCESS", entity),
        )

    @staticmethod
    def _audit_capability_grant(
        cursor,
        user_id: str,
        capability: Capability,
        now: datetime,
    ) -> None:
        cursor.execute(
            """
            INSERT INTO sgi_audit_events
                (event_id,actor_kind,actor_user_id,occurred_at,action_type,detail,
                 entity_type,entity_id,result)
            VALUES (%s,'SYSTEM',NULL,%s,'CAPABILITY_GRANTED',%s,
                    'user_privilege',%s,'SUCCESS')
            """,
            (
                str(uuid4()),
                now,
                "entity=user_privilege;kind=CAPABILITY;"
                f"capability={capability.value};before=INACTIVE;"
                "after=ACTIVE;origin=SYSTEM_DEFAULT;result=SUCCESS",
                user_id,
            ),
        )
