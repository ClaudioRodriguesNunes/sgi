from __future__ import annotations

import hashlib
import logging
import secrets
import smtplib
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from typing import Protocol
from urllib.parse import urlencode
from uuid import uuid4

from backend.app.domain.security import ScryptPasswordHasher
from backend.app.infrastructure.repositories import (
    PasswordRecoveryToken,
    PasswordRecoveryTokenRepository,
    UserAccountRepository,
)


logger = logging.getLogger(__name__)

PASSWORD_RECOVERY_RESPONSE_MESSAGE = (
    "Se existir uma conta local ativa para esse e-mail, enviaremos as instruções "
    "de recuperação de senha."
)


class InvalidPasswordRecoveryTokenError(ValueError):
    """Raised when a password recovery artifact cannot be used."""


@dataclass(frozen=True, slots=True)
class RequestPasswordRecoveryCommand:
    email: str


@dataclass(frozen=True, slots=True)
class ResetPasswordCommand:
    token: str
    plain_password: str


@dataclass(frozen=True, slots=True)
class PasswordRecoveryMessage:
    recipient_email: str
    reset_url: str
    expires_at: datetime


class PasswordRecoveryMessageSender(Protocol):
    def send_password_recovery_message(self, message: PasswordRecoveryMessage) -> None:
        """Deliver a transactional password recovery message."""


class InMemoryPasswordRecoveryMessageSender:
    """Local/test adapter that captures messages without exposing tokens publicly."""

    def __init__(self) -> None:
        self.messages: list[PasswordRecoveryMessage] = []

    def send_password_recovery_message(self, message: PasswordRecoveryMessage) -> None:
        self.messages.append(message)


class SmtpPasswordRecoveryMessageSender:
    """Transactional SMTP sender restricted to password recovery messages."""

    def __init__(
        self,
        host: str,
        port: int,
        sender_email: str,
        username: str | None = None,
        password: str | None = None,
        use_tls: bool = True,
    ) -> None:
        self._host = host
        self._port = port
        self._sender_email = sender_email
        self._username = username
        self._password = password
        self._use_tls = use_tls

    def send_password_recovery_message(self, message: PasswordRecoveryMessage) -> None:
        email = EmailMessage()
        email["From"] = self._sender_email
        email["To"] = message.recipient_email
        email["Subject"] = "Recuperação de senha do SGI"
        email.set_content(
            "\n".join(
                [
                    "Foi solicitada a recuperação da senha da sua conta local do SGI.",
                    "",
                    "Use o link abaixo para criar uma nova senha:",
                    message.reset_url,
                    "",
                    f"Este link expira em {message.expires_at.isoformat()}.",
                    "Se você não solicitou essa recuperação, ignore esta mensagem.",
                ]
            )
        )

        with smtplib.SMTP(self._host, self._port) as smtp:
            if self._use_tls:
                smtp.starttls()
            if self._username:
                smtp.login(self._username, self._password or "")
            smtp.send_message(email)


def hash_password_recovery_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


class PasswordRecoveryService:
    def __init__(
        self,
        account_repository: UserAccountRepository,
        token_repository: PasswordRecoveryTokenRepository,
        message_sender: PasswordRecoveryMessageSender,
        public_base_url: str,
        password_hasher: ScryptPasswordHasher | None = None,
        token_ttl_seconds: int = 30 * 60,
    ) -> None:
        self._account_repository = account_repository
        self._token_repository = token_repository
        self._message_sender = message_sender
        self._public_base_url = public_base_url.rstrip("/")
        self._password_hasher = password_hasher or ScryptPasswordHasher()
        self._token_ttl_seconds = token_ttl_seconds

    def request_password_recovery(
        self,
        command: RequestPasswordRecoveryCommand,
    ) -> None:
        email = command.email.strip().lower()
        account = self._account_repository.get_by_email(email)
        if account is None or not account.is_ready_for_local_authentication():
            return

        raw_token = secrets.token_urlsafe(32)
        now = datetime.now(UTC)
        expires_at = now + timedelta(seconds=self._token_ttl_seconds)
        self._token_repository.save_password_recovery_token(
            PasswordRecoveryToken(
                token_id=str(uuid4()),
                user_id=account.user_id,
                token_hash=hash_password_recovery_token(raw_token),
                expires_at=expires_at,
                used_at=None,
                created_at=now,
            )
        )
        try:
            self._message_sender.send_password_recovery_message(
                PasswordRecoveryMessage(
                    recipient_email=account.email,
                    reset_url=self._build_reset_url(raw_token),
                    expires_at=expires_at,
                )
            )
        except Exception:
            logger.debug("Failed to send SGI password recovery message.", exc_info=True)

    def reset_password(self, command: ResetPasswordCommand) -> None:
        raw_token = command.token.strip()
        if not raw_token or not command.plain_password:
            raise InvalidPasswordRecoveryTokenError(
                "Solicitação de recuperação inválida ou expirada."
            )

        reset_completed = self._token_repository.reset_password_with_recovery_token(
            token_hash=hash_password_recovery_token(raw_token),
            password_hash=self._password_hasher.hash_password(command.plain_password),
            used_at=datetime.now(UTC),
        )
        if not reset_completed:
            raise InvalidPasswordRecoveryTokenError(
                "Solicitação de recuperação inválida ou expirada."
            )

    def _build_reset_url(self, raw_token: str) -> str:
        query = urlencode({"token": raw_token})
        return f"{self._public_base_url}/redefinir-senha?{query}"
