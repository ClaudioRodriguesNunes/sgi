from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Mapping

from backend.app.domain.notifications import NotificationChannel, NotificationEventType
from backend.app.services.observability import redact


_SENSITIVE_FAILURE_VALUE = re.compile(
    r"\b(password|senha|token|cookie|credential|credencial|secret|segredo|dsn)"
    r"\s*[:=]\s*[^\s;,]+",
    re.IGNORECASE,
)


class OutboxStatus(StrEnum):
    PENDING = "PENDING"
    TASK_CREATED = "TASK_CREATED"
    DELIVERED = "DELIVERED"
    FAILED = "FAILED"


class TaskStatus(StrEnum):
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    SUCCEEDED = "SUCCEEDED"
    RETRY_SCHEDULED = "RETRY_SCHEDULED"
    FAILED_FINAL = "FAILED_FINAL"
    CANCELLED = "CANCELLED"


class TaskType(StrEnum):
    DELIVER_INTERNAL_NOTIFICATION = "DELIVER_INTERNAL_NOTIFICATION"
    DELIVER_ACADEMIC_EMAIL = "DELIVER_ACADEMIC_EMAIL"
    GENERATE_REPORT_SNAPSHOT = "GENERATE_REPORT_SNAPSHOT"
    GENERATE_REPORT_CSV = "GENERATE_REPORT_CSV"


class TaskResultKind(StrEnum):
    REPORT_SNAPSHOT = "REPORT_SNAPSHOT"
    CSV_EXPORT = "CSV_EXPORT"


@dataclass(frozen=True, slots=True)
class NotificationOutboxItem:
    outbox_id: str
    event_type: NotificationEventType
    related_entity_type: str
    related_entity_id: str
    course_id: str | None
    recipient_user_id: str
    channel: NotificationChannel
    status: OutboxStatus
    idempotency_key: str
    correlation_id: str
    title: str
    message: str
    created_at: datetime
    updated_at: datetime
    next_attempt_at: datetime | None = None
    attempt_count: int = 0
    last_error_code: str | None = None
    event_reason: str | None = None
    academic_state: str | None = None
    operational_state: str | None = None
    revision_id: str | None = None
    terminal_generation: int = 0


@dataclass(frozen=True, slots=True)
class Task:
    task_id: str
    task_type: TaskType
    idempotency_key: str
    status: TaskStatus
    priority: int
    attempt_count: int
    max_attempts: int
    next_attempt_at: datetime
    timeout_seconds: int
    lease_owner: str | None
    lease_expires_at: datetime | None
    correlation_id: str
    related_entity_type: str | None
    related_entity_id: str | None
    course_id: str | None
    failure_code: str | None
    metadata: Mapping[str, object]
    created_at: datetime
    updated_at: datetime
    started_at: datetime | None = None
    completed_at: datetime | None = None
    failed_at: datetime | None = None
    deadline_at: datetime | None = None
    failure_generation: int = 0
    created_by_user_id: str | None = None
    cancel_requested_at: datetime | None = None
    cancel_requested_by_user_id: str | None = None
    progress_current: int | None = None
    progress_total: int | None = None
    progress_unit: str | None = None
    failure_recoverable: bool = False
    execution_generation: int = 0
    lease_token: str | None = None
    result_kind: TaskResultKind | None = None
    result_reference: str | None = None

    @property
    def is_terminal(self) -> bool:
        return self.status in {
            TaskStatus.SUCCEEDED,
            TaskStatus.FAILED_FINAL,
            TaskStatus.CANCELLED,
        }

    @property
    def is_cancellable(self) -> bool:
        if self.status in {TaskStatus.PENDING, TaskStatus.RETRY_SCHEDULED}:
            return True
        return self.status is TaskStatus.RUNNING and self.task_type in {
            TaskType.GENERATE_REPORT_SNAPSHOT,
            TaskType.GENERATE_REPORT_CSV,
        }

    @property
    def is_reprocessable(self) -> bool:
        return self.status is TaskStatus.FAILED_FINAL and self.failure_recoverable


def build_notification_idempotency_key(
    *,
    event_type: NotificationEventType,
    related_entity_id: str,
    recipient_user_id: str,
    channel: NotificationChannel,
    discriminator: str | None = None,
) -> str:
    parts = [
        "notification",
        event_type.value,
        related_entity_id,
        recipient_user_id,
        channel.value,
    ]
    if discriminator:
        parts.append(discriminator)
    digest = hashlib.sha256("\0".join(parts).encode("utf-8")).hexdigest()
    return f"sgi:notif:{digest}"


def sanitize_failure_code(value: str | None) -> str | None:
    if value is None:
        return None
    sanitized = _SENSITIVE_FAILURE_VALUE.sub(r"\1=<redacted>", value)
    redacted = str(redact(sanitized)).strip().upper()
    normalized = "".join(char if char.isalnum() or char == "_" else "_" for char in redacted)
    normalized = "_".join(part for part in normalized.split("_") if part)
    if not normalized:
        return "FAILURE"
    return normalized[:80]


def next_retry_at(
    now: datetime,
    attempt_count: int,
    *,
    base_seconds: int = 60,
    cap_seconds: int = 3600,
) -> datetime:
    if now.tzinfo is None or now.utcoffset() is None:
        now = now.replace(tzinfo=UTC)
    if base_seconds < 1 or cap_seconds < base_seconds:
        raise ValueError("Retry backoff bounds are invalid.")
    delay_seconds = min(
        base_seconds * (2 ** max(attempt_count - 1, 0)),
        cap_seconds,
    )
    return now.astimezone(UTC) + timedelta(seconds=delay_seconds)
