from __future__ import annotations

from datetime import UTC, datetime
import unittest

from backend.app.domain.accounts import AccountStatus, UserAccount, UserProfile
from backend.app.domain.audit import AuditActor, AuditEvent
from backend.app.domain.notifications import NotificationChannel, NotificationEventType
from backend.app.domain.operations import TaskStatus, TaskType, next_retry_at
from backend.app.services.audit import AuditService
from backend.app.services.observability import redact, set_correlation_id, structured_log
from backend.app.services.operations import (
    InternalNotificationIntent,
    OperationalAuthorizationError,
    OperationalService,
    OperationalTaskConflictError,
)


class RecordingOperationalRepository:
    def __init__(self) -> None:
        self.reconciliation_items: list[dict[str, object]] = []

    def get_outbox_item(self, outbox_id):
        return None

    def get_recipient_email(self, user_id):
        return "student@example.test"

    def claim_due_tasks(self, *, worker_id, limit=1, lease_seconds=30, now=None):
        return []

    def mark_task_succeeded(self, task_id, *, now=None):
        return None

    def mark_task_failed(self, task, *, failure_code, now=None):
        return TaskStatus.RETRY_SCHEDULED

    def mark_outbox_delivered(self, outbox_id, *, now=None):
        return None

    def mark_outbox_failed(self, outbox_id, *, failure_code, final, now=None):
        return None

    def list_reconciliation_items(self):
        return self.reconciliation_items

    def reprocess_task(self, task_id, *, now=None):
        return task_id == "task-retry"

    def can_reprocess_task(self, task_id, user_id):
        return task_id == "task-retry"


class RecordingNotificationRepository:
    def save_notification_event(self, event):
        return event


class RecordingAuditRepository:
    def __init__(self) -> None:
        self.events: list[AuditEvent] = []

    def append_event(self, event: AuditEvent) -> AuditEvent:
        self.events.append(event)
        return event


class ObservabilityOperationTests(unittest.TestCase):
    def test_redacts_sensitive_fields_before_structured_log_payload(self) -> None:
        set_correlation_id("corr-redaction")

        sanitized = redact(
            {
                "token": "raw-token",
                "nested": {"cookie": "sgi_session=abc"},
                "database_url": "postgresql://user:secret@localhost/db",
                "safe": "visible",
            }
        )
        event = structured_log(
            component="unit",
            operation="redaction",
            result="OK",
            token="raw-token",
            safe="visible",
        )

        self.assertEqual(sanitized["token"], "<redacted>")
        self.assertEqual(sanitized["nested"]["cookie"], "<redacted>")
        self.assertEqual(sanitized["safe"], "visible")
        self.assertEqual(event.correlation_id, "corr-redaction")
        self.assertEqual(event.context["token"], "<redacted>")
        self.assertEqual(event.context["safe"], "visible")
        self.assertTrue(event.timestamp_utc.endswith("+00:00"))

    def test_prepares_outbox_and_task_with_shared_correlation_and_idempotency(self) -> None:
        set_correlation_id("corr-outbox")
        service = OperationalService(
            RecordingOperationalRepository(),
            notification_repository=RecordingNotificationRepository(),
        )

        prepared = service.prepare_internal_notification(
            InternalNotificationIntent(
                event_type=NotificationEventType.CERTIFICATE_SUBMITTED,
                related_entity_type="submitted_certificate",
                related_entity_id="cert-1",
                course_id="course-1",
                recipient_user_id="student-1",
                title="Certificado enviado",
                message="Envio recebido pelo SGI.",
                discriminator="student",
            ),
            now=datetime(2026, 9, 9, 12, 0, tzinfo=UTC),
        )

        self.assertEqual(prepared.outbox_item.correlation_id, "corr-outbox")
        self.assertEqual(prepared.task.correlation_id, "corr-outbox")
        self.assertEqual(prepared.task.status, TaskStatus.PENDING)
        self.assertEqual(prepared.task.metadata["outbox_id"], prepared.outbox_item.outbox_id)
        self.assertTrue(prepared.outbox_item.idempotency_key.startswith("sgi:notif:"))
        self.assertTrue(prepared.task.idempotency_key.startswith("sgi:task:"))

    def test_prepares_complementary_academic_email_with_approved_bounds(self) -> None:
        service = OperationalService(
            RecordingOperationalRepository(),
            notification_repository=RecordingNotificationRepository(),
        )
        prepared = service.prepare_academic_email(
            InternalNotificationIntent(
                event_type=NotificationEventType.SUBMISSAO_RECEBIDA,
                related_entity_type="submitted_certificate",
                related_entity_id="cert-email-1",
                course_id="course-1",
                recipient_user_id="student-1",
                title="Submissão recebida",
                message="A submissão foi recebida pelo SGI.",
                discriminator="student:revision-1",
                created_by_user_id="student-1",
            ),
            now=datetime(2026, 9, 9, 12, 0, tzinfo=UTC),
        )

        self.assertEqual(prepared.outbox_item.channel, NotificationChannel.EMAIL)
        self.assertEqual(prepared.task.task_type, TaskType.DELIVER_ACADEMIC_EMAIL)
        self.assertEqual(prepared.task.created_by_user_id, "student-1")
        self.assertEqual(prepared.task.max_attempts, 4)
        self.assertEqual(prepared.task.timeout_seconds, 600)
        self.assertEqual(prepared.task.deadline_at, datetime(2026, 9, 9, 13, 0, tzinfo=UTC))
        self.assertEqual(prepared.task.metadata["backoff_base_seconds"], 60)
        self.assertEqual(prepared.task.metadata["backoff_cap_seconds"], 300)
        self.assertNotEqual(
            prepared.outbox_item.idempotency_key,
            service.prepare_internal_notification(
                InternalNotificationIntent(
                    event_type=NotificationEventType.SUBMISSAO_RECEBIDA,
                    related_entity_type="submitted_certificate",
                    related_entity_id="cert-email-1",
                    course_id="course-1",
                    recipient_user_id="student-1",
                    title="Submissão recebida",
                    message="A submissão foi recebida pelo SGI.",
                    discriminator="student:revision-1",
                ),
                now=datetime(2026, 9, 9, 12, 0, tzinfo=UTC),
            ).outbox_item.idempotency_key,
        )

    def test_academic_email_requires_authorized_origin(self) -> None:
        service = OperationalService(
            RecordingOperationalRepository(),
            notification_repository=RecordingNotificationRepository(),
        )

        with self.assertRaises(OperationalTaskConflictError):
            service.prepare_academic_email(
                InternalNotificationIntent(
                    event_type=NotificationEventType.SUBMISSAO_RECEBIDA,
                    related_entity_type="submitted_certificate",
                    related_entity_id="cert-email-without-author",
                    course_id="course-1",
                    recipient_user_id="student-1",
                    title="Submissão recebida",
                    message="A submissão foi recebida pelo SGI.",
                )
            )

    def test_backoff_is_bounded_and_authorization_denies_without_grant(self) -> None:
        now = datetime(2026, 9, 9, 12, 0, tzinfo=UTC)
        self.assertEqual(next_retry_at(now, 1), now.replace(second=0) + (next_retry_at(now, 1) - now))
        self.assertLessEqual((next_retry_at(now, 20) - now).total_seconds(), 3600)

        audit_repository = RecordingAuditRepository()
        service = OperationalService(
            RecordingOperationalRepository(),
            notification_repository=RecordingNotificationRepository(),
            audit_service=AuditService(audit_repository),
            granted_capabilities=frozenset(),
        )
        account = UserAccount(
            user_id="admin-1",
            name="Admin",
            email="admin@example.test",
            profile=UserProfile.ADMINISTRADOR,
            password_hash="hash",
            status=AccountStatus.ATIVA,
            active=True,
            created_at=now,
            updated_at=now,
        )

        with self.assertRaises(OperationalAuthorizationError):
            service.list_reconciliation_items(account)

        self.assertEqual(audit_repository.events[0].actor, AuditActor.user("admin-1"))
        self.assertEqual(audit_repository.events[0].action_type, "OPERATIONAL_ACCESS_DENIED")
        self.assertEqual(audit_repository.events[0].result, "DENIED")


if __name__ == "__main__":
    unittest.main()
