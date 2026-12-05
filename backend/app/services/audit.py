from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol
from uuid import uuid4

from backend.app.domain.audit import AuditActor, AuditEvent, MAX_AUDIT_DETAIL_LENGTH
from backend.app.services.observability import get_correlation_id, redact


class AuditEventWriter(Protocol):
    def append_event(self, event: AuditEvent) -> AuditEvent:
        """Append one immutable event to the audit trail."""


@dataclass(frozen=True, slots=True)
class RecordAuditEventCommand:
    actor: AuditActor
    action_type: str
    detail: str
    entity_type: str | None = None
    entity_id: str | None = None
    course_id: str | None = None
    result: str | None = None
    correlation_id: str | None = None


class AuditService:
    def __init__(
        self,
        repository: AuditEventWriter,
        *,
        clock: Callable[[], datetime] | None = None,
        event_id_factory: Callable[[], str] | None = None,
    ) -> None:
        self._repository = repository
        self._clock = clock or (lambda: datetime.now(UTC))
        self._event_id_factory = event_id_factory or (lambda: str(uuid4()))

    def record_event(self, command: RecordAuditEventCommand) -> AuditEvent:
        return self._repository.append_event(self.prepare_event(command))

    def prepare_event(self, command: RecordAuditEventCommand) -> AuditEvent:
        """Build a validated event for an enclosing business transaction."""
        detail: object = command.detail
        if isinstance(detail, str) and len(" ".join(detail.strip().split())) <= MAX_AUDIT_DETAIL_LENGTH:
            detail = str(redact(detail))
        return AuditEvent(
            event_id=self._event_id_factory(),
            actor=command.actor,
            occurred_at=self._clock(),
            action_type=command.action_type,
            detail=detail,  # type: ignore[arg-type]
            entity_type=command.entity_type,
            entity_id=command.entity_id,
            course_id=command.course_id,
            result=command.result,
            correlation_id=command.correlation_id or get_correlation_id(),
        )
