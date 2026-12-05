from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum


MAX_AUDIT_IDENTIFIER_LENGTH = 120
MAX_AUDIT_ACTION_TYPE_LENGTH = 80
MAX_AUDIT_DETAIL_LENGTH = 500

_ACTION_TYPE_PATTERN = re.compile(r"^[A-Z][A-Z0-9_]{2,79}$")


class AuditActorKind(StrEnum):
    USER = "USER"
    SYSTEM = "SYSTEM"


class InvalidAuditEventError(ValueError):
    """Raised when an audit event violates the minimum SGI V0 contract."""


@dataclass(frozen=True, slots=True)
class AuditActor:
    kind: AuditActorKind
    user_id: str | None

    def __post_init__(self) -> None:
        if self.kind is AuditActorKind.USER:
            normalized_user_id = _normalize_identifier(
                self.user_id,
                field_name="o usuario responsavel",
            )
            object.__setattr__(self, "user_id", normalized_user_id)
            return

        if self.kind is AuditActorKind.SYSTEM:
            if self.user_id is not None:
                raise InvalidAuditEventError(
                    "Uma acao do sistema nao pode referenciar uma conta de usuario."
                )
            return

        raise InvalidAuditEventError("Informe um tipo de ator valido.")

    @classmethod
    def user(cls, user_id: str) -> AuditActor:
        return cls(kind=AuditActorKind.USER, user_id=user_id)

    @classmethod
    def system(cls) -> AuditActor:
        return cls(kind=AuditActorKind.SYSTEM, user_id=None)


@dataclass(frozen=True, slots=True)
class AuditEvent:
    event_id: str
    actor: AuditActor
    occurred_at: datetime
    action_type: str
    detail: str
    entity_type: str | None = None
    entity_id: str | None = None
    course_id: str | None = None
    result: str | None = None
    correlation_id: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "event_id",
            _normalize_identifier(self.event_id, field_name="o identificador do evento"),
        )
        if not isinstance(self.occurred_at, datetime):
            raise InvalidAuditEventError("Informe uma data/hora valida para o evento.")
        if self.occurred_at.tzinfo is None or self.occurred_at.utcoffset() is None:
            raise InvalidAuditEventError("A data/hora do evento deve conter fuso horario.")
        object.__setattr__(self, "occurred_at", self.occurred_at.astimezone(UTC))
        object.__setattr__(
            self,
            "action_type",
            normalize_audit_action_type(self.action_type),
        )
        object.__setattr__(self, "detail", normalize_audit_detail(self.detail))
        object.__setattr__(
            self,
            "entity_type",
            _normalize_optional_identifier(self.entity_type, field_name="o tipo da entidade"),
        )
        object.__setattr__(
            self,
            "entity_id",
            _normalize_optional_identifier(self.entity_id, field_name="a entidade"),
        )
        object.__setattr__(
            self,
            "course_id",
            _normalize_optional_identifier(self.course_id, field_name="o curso"),
        )
        object.__setattr__(
            self,
            "result",
            _normalize_optional_identifier(self.result, field_name="o resultado"),
        )
        object.__setattr__(
            self,
            "correlation_id",
            _normalize_optional_identifier(
                self.correlation_id,
                field_name="a correlacao",
            ),
        )


def normalize_audit_action_type(value: str) -> str:
    if not isinstance(value, str):
        raise InvalidAuditEventError("Informe um tipo de acao textual valido.")
    normalized = value.strip()
    if not _ACTION_TYPE_PATTERN.fullmatch(normalized):
        raise InvalidAuditEventError(
            "O tipo da acao deve usar de 3 a 80 caracteres em UPPER_SNAKE_CASE."
        )
    return normalized


def normalize_audit_detail(value: str) -> str:
    if not isinstance(value, str):
        raise InvalidAuditEventError(
            "O detalhe de auditoria deve ser um resumo textual pre-selecionado."
        )
    normalized = " ".join(value.strip().split())
    if not normalized:
        raise InvalidAuditEventError("Informe o detalhe essencial da acao.")
    if len(normalized) > MAX_AUDIT_DETAIL_LENGTH:
        raise InvalidAuditEventError(
            f"O detalhe de auditoria deve ter no maximo {MAX_AUDIT_DETAIL_LENGTH} caracteres."
        )
    return normalized


def _normalize_identifier(value: str | None, *, field_name: str) -> str:
    if not isinstance(value, str):
        raise InvalidAuditEventError(f"Informe {field_name}.")
    normalized = value.strip()
    if not normalized:
        raise InvalidAuditEventError(f"Informe {field_name}.")
    if len(normalized) > MAX_AUDIT_IDENTIFIER_LENGTH:
        raise InvalidAuditEventError(
            f"{field_name.capitalize()} deve ter no maximo "
            f"{MAX_AUDIT_IDENTIFIER_LENGTH} caracteres."
        )
    return normalized


def _normalize_optional_identifier(value: str | None, *, field_name: str) -> str | None:
    if value is None:
        return None
    return _normalize_identifier(value, field_name=field_name)
