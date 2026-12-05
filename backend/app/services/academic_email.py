from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
import re
import smtplib
import ssl
from email.message import EmailMessage
from typing import Protocol


ACADEMIC_EMAIL_MAX_ATTEMPTS = 4
ACADEMIC_EMAIL_DEADLINE_SECONDS = 3600
ACADEMIC_EMAIL_TIMEOUT_SECONDS = 600
ACADEMIC_EMAIL_BACKOFF_BASE_SECONDS = 60
ACADEMIC_EMAIL_BACKOFF_CAP_SECONDS = 300
ACADEMIC_EMAIL_LEASE_SECONDS = 720

_EMAIL_PATTERN = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")


class AcademicEmailFailureKind(StrEnum):
    TRANSIENT = "TRANSIENT"
    PERMANENT = "PERMANENT"
    CONFIGURATION = "CONFIGURATION"
    AMBIGUOUS = "AMBIGUOUS"
    ACCEPTED = "ACCEPTED"


@dataclass(frozen=True, slots=True)
class AcademicEmailClassification:
    kind: AcademicEmailFailureKind
    code: str
    retryable: bool
    recoverable: bool


class AcademicEmailDeliveryError(RuntimeError):
    """Base error for an academic email delivery attempt."""

    def __init__(
        self,
        message: str,
        *,
        code: str,
        retryable: bool,
        recoverable: bool = True,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.retryable = retryable
        self.recoverable = recoverable


class AcademicEmailTransientError(AcademicEmailDeliveryError):
    """A provider or transport result that may succeed on a later attempt."""


class AcademicEmailPermanentError(AcademicEmailDeliveryError):
    """A provider result that must not be retried automatically."""


class AcademicEmailConfigurationError(AcademicEmailDeliveryError):
    """A TLS, authentication or provider configuration failure."""


class AcademicEmailAmbiguousError(AcademicEmailDeliveryError):
    """The provider may have accepted the message, but the result is unknown."""


class AcademicEmailRecipientUnavailableError(AcademicEmailPermanentError):
    """The authoritative address is absent, invalid or not dispatchable."""


class AcademicEmailIdentityUnavailableError(AcademicEmailPermanentError):
    """The authoritative identity contract could not be consumed safely."""

    def __init__(self, code: str = "IDENTITY_CONTRACT_UNAVAILABLE") -> None:
        super().__init__(
            "A identidade autoritativa não está disponível para despacho.",
            code=code,
            retryable=False,
        )


class AcademicEmailIdentityNotConfirmedError(AcademicEmailPermanentError):
    """The current account/address is not confirmed for academic delivery."""

    def __init__(self, code: str = "IDENTITY_NOT_CONFIRMED") -> None:
        super().__init__(
            "A identidade atual não está confirmada para despacho acadêmico.",
            code=code,
            retryable=False,
        )


class AcademicEmailGateBlockedError(AcademicEmailPermanentError):
    """Raised when academic email delivery is disabled by its operational gate."""

    def __init__(self) -> None:
        super().__init__(
            "Academic email delivery is disabled by GAT-V1-008.",
            code="GAT_V1_008",
            retryable=False,
            recoverable=True,
        )


@dataclass(frozen=True, slots=True)
class AcademicEmailMessage:
    """Transient delivery data; it must not be persisted or logged verbatim."""

    recipient_user_id: str
    recipient_address: str
    subject: str
    body: str
    correlation_id: str
    occurrence_key: str


class AcademicEmailSender(Protocol):
    """Replaceable boundary for an authorized academic email provider."""

    def send(self, message: AcademicEmailMessage) -> None:
        """Deliver one already-authorized message through the configured provider."""


def classify_smtp_response(
    code: int,
    *,
    after_data: bool = False,
) -> AcademicEmailClassification:
    """Classify a numeric SMTP response without retaining provider text."""

    if 200 <= code < 300:
        return AcademicEmailClassification(
            AcademicEmailFailureKind.ACCEPTED,
            f"SMTP_{code}",
            retryable=False,
            recoverable=False,
        )
    if 400 <= code < 500:
        return AcademicEmailClassification(
            AcademicEmailFailureKind.TRANSIENT,
            f"SMTP_{code}",
            retryable=True,
            recoverable=True,
        )
    if code in {530, 535, 538}:
        return AcademicEmailClassification(
            AcademicEmailFailureKind.CONFIGURATION,
            f"SMTP_{code}",
            retryable=False,
            recoverable=True,
        )
    if 500 <= code < 600:
        return AcademicEmailClassification(
            AcademicEmailFailureKind.PERMANENT,
            f"SMTP_{code}",
            retryable=False,
            recoverable=True,
        )
    return AcademicEmailClassification(
        AcademicEmailFailureKind.AMBIGUOUS if after_data else AcademicEmailFailureKind.TRANSIENT,
        f"SMTP_{code}",
        retryable=not after_data,
        recoverable=True,
    )


def classify_bounce_status(status: str) -> AcademicEmailClassification:
    """Classify an enhanced DSN status while keeping the bounce body out of state."""

    first_class = status.strip().split(".", 1)[0]
    if first_class == "4":
        return AcademicEmailClassification(
            AcademicEmailFailureKind.TRANSIENT,
            "BOUNCE_4XX",
            retryable=False,
            recoverable=True,
        )
    if first_class == "5":
        return AcademicEmailClassification(
            AcademicEmailFailureKind.PERMANENT,
            "BOUNCE_5XX",
            retryable=False,
            recoverable=True,
        )
    return AcademicEmailClassification(
        AcademicEmailFailureKind.AMBIGUOUS,
        "BOUNCE_AMBIGUOUS",
        retryable=False,
        recoverable=True,
    )


def _validate_recipient(address: str) -> str:
    normalized = address.strip().lower()
    if not _EMAIL_PATTERN.fullmatch(normalized):
        raise AcademicEmailRecipientUnavailableError(
            "O endereço acadêmico não está disponível para despacho.",
            code="RECIPIENT_ADDRESS_UNAVAILABLE",
            retryable=False,
        )
    return normalized


class SmtpAcademicEmailSender:
    """STARTTLS SMTP adapter for an explicitly authorized sandbox/provider."""

    def __init__(
        self,
        host: str,
        port: int,
        sender_email: str,
        username: str,
        password: str,
        *,
        timeout_seconds: int = ACADEMIC_EMAIL_TIMEOUT_SECONDS,
        require_tls: bool = True,
        require_auth: bool = True,
    ) -> None:
        if not host.strip() or not sender_email.strip():
            raise ValueError("Academic SMTP host and sender are required.")
        if port < 1 or port > 65535:
            raise ValueError("Academic SMTP port is invalid.")
        if timeout_seconds < 1:
            raise ValueError("Academic SMTP timeout must be positive.")
        if require_tls is not True or require_auth is not True:
            raise ValueError("Academic SMTP requires STARTTLS and authentication.")
        self._host = host
        self._port = port
        self._sender_email = sender_email.strip().lower()
        self._username = username
        self._password = password
        self._timeout_seconds = timeout_seconds

    def send(self, message: AcademicEmailMessage) -> None:
        recipient = _validate_recipient(message.recipient_address)
        email = EmailMessage()
        email["From"] = self._sender_email
        email["To"] = recipient
        email["Subject"] = message.subject
        email.set_content(message.body)

        try:
            with smtplib.SMTP(
                self._host,
                self._port,
                timeout=self._timeout_seconds,
            ) as smtp:
                smtp.ehlo()
                smtp.starttls(context=ssl.create_default_context())
                smtp.ehlo()
                smtp.login(self._username, self._password)
                smtp.send_message(email)
        except smtplib.SMTPAuthenticationError as exc:
            raise AcademicEmailConfigurationError(
                "A autenticação SMTP não foi aceita.",
                code=f"SMTP_{int(exc.smtp_code)}",
                retryable=False,
            ) from exc
        except smtplib.SMTPResponseException as exc:
            classification = classify_smtp_response(
                int(exc.smtp_code),
                after_data=isinstance(exc, smtplib.SMTPDataError),
            )
            error_type = {
                AcademicEmailFailureKind.TRANSIENT: AcademicEmailTransientError,
                AcademicEmailFailureKind.PERMANENT: AcademicEmailPermanentError,
                AcademicEmailFailureKind.CONFIGURATION: AcademicEmailConfigurationError,
                AcademicEmailFailureKind.AMBIGUOUS: AcademicEmailAmbiguousError,
            }.get(classification.kind, AcademicEmailPermanentError)
            raise error_type(
                "O provedor SMTP recusou ou não confirmou o despacho.",
                code=classification.code,
                retryable=classification.retryable,
                recoverable=classification.recoverable,
            ) from exc
        except smtplib.SMTPConnectError as exc:
            raise AcademicEmailTransientError(
                "Não foi possível conectar ao provedor SMTP.",
                code="SMTP_CONNECT_ERROR",
                retryable=True,
            ) from exc
        except (smtplib.SMTPServerDisconnected, TimeoutError, OSError) as exc:
            raise AcademicEmailAmbiguousError(
                "A conexão SMTP terminou sem confirmação segura do resultado.",
                code="SMTP_AMBIGUOUS",
                retryable=False,
            ) from exc
        except smtplib.SMTPException as exc:
            raise AcademicEmailTransientError(
                "O provedor SMTP apresentou uma falha transitória.",
                code="SMTP_TRANSIENT_ERROR",
                retryable=True,
            ) from exc


class GateBlockedAcademicEmailSender:
    """Safe default while GAT-V1-008 has not been opened."""

    def send(self, message: AcademicEmailMessage) -> None:
        del message
        raise AcademicEmailGateBlockedError()
