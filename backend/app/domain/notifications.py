from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum


class NotificationEventType(StrEnum):
    ACCOUNT_CREATED = "ACCOUNT_CREATED"
    CERTIFICATE_SUBMITTED = "CERTIFICATE_SUBMITTED"
    DOCENTE_STATUS_CHANGED = "DOCENTE_STATUS_CHANGED"
    INSTITUTIONAL_STATUS_CHANGED = "INSTITUTIONAL_STATUS_CHANGED"
    CERTIFICATE_REFUSED = "CERTIFICATE_REFUSED"
    WORKLOAD_ALERT = "WORKLOAD_ALERT"
    SUBMISSAO_RECEBIDA = "SUBMISSAO_RECEBIDA"
    REENVIO_RECEBIDO = "REENVIO_RECEBIDO"
    CORRECAO_SOLICITADA = "CORRECAO_SOLICITADA"
    APROVACAO_DOCENTE_REGISTRADA = "APROVACAO_DOCENTE_REGISTRADA"
    REPROVACAO_DOCENTE_REGISTRADA = "REPROVACAO_DOCENTE_REGISTRADA"
    CONFIRMACAO_ACADEMICA_REGISTRADA = "CONFIRMACAO_ACADEMICA_REGISTRADA"
    PENDENCIA_VALIDACAO_CRIADA = "PENDENCIA_VALIDACAO_CRIADA"
    INTERVENCAO_OPERACIONAL_REQUERIDA = "INTERVENCAO_OPERACIONAL_REQUERIDA"


class NotificationChannel(StrEnum):
    INTERNAL = "INTERNAL"
    EMAIL = "EMAIL"


class InvalidNotificationEventError(ValueError):
    """Raised when an internal notification event is not valid for SGI V0."""


@dataclass(frozen=True, slots=True)
class NotificationEvent:
    notification_id: str
    recipient_user_id: str
    event_type: NotificationEventType
    channel: NotificationChannel
    title: str
    message: str
    related_entity_type: str | None
    related_entity_id: str | None
    created_at: datetime
    event_reason: str | None = None
    academic_state: str | None = None
    operational_state: str | None = None
    revision_id: str | None = None
    course_id: str | None = None


def normalize_notification_text(
    value: str,
    *,
    field_name: str,
    max_length: int,
) -> str:
    normalized = " ".join(value.strip().split())
    if len(normalized) < 2:
        raise InvalidNotificationEventError(f"Informe {field_name}.")
    if len(normalized) > max_length:
        raise InvalidNotificationEventError(
            f"{field_name.capitalize()} deve ter no máximo {max_length} caracteres."
        )
    return normalized


def normalize_notification_excerpt(
    value: str | None,
    *,
    max_length: int = 300,
) -> str | None:
    """Return a bounded, whitespace-normalized excerpt for technical channels."""
    if value is None:
        return None
    normalized = " ".join(value.strip().split())
    return normalized[:max_length] or None
