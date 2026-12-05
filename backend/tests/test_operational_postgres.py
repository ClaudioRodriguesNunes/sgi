from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from uuid import uuid4

import psycopg
from fastapi.testclient import TestClient
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from backend.app.domain.accounts import UserProfile
from backend.app.domain.audit import AuditActor
from backend.app.domain.authorization import Capability
from backend.app.infrastructure.audit_repositories import PostgresAuditEventRepository
from backend.app.infrastructure.notification_repositories import (
    PostgresNotificationRepository,
)
from backend.app.infrastructure.operations_repositories import (
    PostgresOperationalRepository,
)
from backend.app.infrastructure.repositories import PostgresUserAccountRepository
from backend.app.main import create_app
from backend.app.services.audit import AuditService, RecordAuditEventCommand
from backend.app.services.local_identity import (
    CreateLocalIdentityCommand,
    LocalIdentityService,
)
from backend.app.services.operations import (
    InternalNotificationIntent,
    OperationalService,
)
from backend.app.domain.notifications import NotificationEventType
from backend.tests.migration_support import apply_migrations
from backend.tests.postgres_support import PostgresTestCluster, PostgresTestSupportError


PROJECT_ROOT = Path(__file__).resolve().parents[2]


class FailingNotificationRepository:
    def save_notification_event(self, event):
        raise RuntimeError("controlled notification failure")


class FixedCapabilityRepository:
    def __init__(self, capabilities: frozenset[Capability]) -> None:
        self._capabilities = capabilities

    def list_active_capabilities(self, user_id: str) -> frozenset[Capability]:
        del user_id
        return self._capabilities


class OperationalPostgresTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.cluster = PostgresTestCluster.start()
        apply_migrations(cls.cluster.dsn)

    @classmethod
    def tearDownClass(cls) -> None:
        try:
            cls.cluster.stop()
        except PostgresTestSupportError as exc:
            if exc.classification != "DIRECTORY_OR_ACL":
                raise

    def setUp(self) -> None:
        with psycopg.connect(self.cluster.dsn) as connection:
            connection.execute(
                "TRUNCATE sgi_report_snapshot_chunks, "
                "sgi_report_execution_courses, sgi_report_export_courses, "
                "sgi_report_executions, sgi_report_exports, sgi_task_queue, "
                "sgi_notification_outbox, sgi_notification_events, "
                "sgi_audit_events"
            )
            connection.commit()
        self.operations = PostgresOperationalRepository(self.cluster.dsn)
        self.notifications = PostgresNotificationRepository(self.cluster.dsn)
        self.audit_repository = PostgresAuditEventRepository(self.cluster.dsn)
        self.audit_service = AuditService(self.audit_repository)
        self.account_repository = PostgresUserAccountRepository(self.cluster.dsn)
        self.identity_service = LocalIdentityService(self.account_repository)
        self.account = self.identity_service.create_local_identity(
            CreateLocalIdentityCommand(
                name="Operador de teste",
                email=f"operador.{uuid4().hex}@id.uff.br",
                plain_password="SenhaOperacional123",
                profile=UserProfile.ALUNO,
            )
        )

    def _service(
        self,
        *,
        notification_repository=None,
        capabilities: frozenset[Capability] = frozenset(
            {
                Capability.VIEW_OPERATIONAL_REPORTS,
                Capability.REPROCESS_TASKS,
                Capability.VIEW_AUDIT,
            }
        ),
    ) -> OperationalService:
        return OperationalService(
            self.operations,
            notification_repository=notification_repository or self.notifications,
            audit_service=self.audit_service,
            current_capability_repository=FixedCapabilityRepository(capabilities),
        )

    def _prepare_and_persist(
        self,
        *,
        service: OperationalService | None = None,
        now: datetime | None = None,
        discriminator: str | None = None,
    ):
        active_service = service or self._service()
        prepared = active_service.prepare_internal_notification(
            InternalNotificationIntent(
                event_type=NotificationEventType.CERTIFICATE_SUBMITTED,
                related_entity_type="submitted_certificate",
                related_entity_id=f"certificate-{uuid4().hex}",
                course_id="curso-ciencia-computacao",
                recipient_user_id=self.account.user_id,
                title="Certificado recebido",
                message="O certificado foi recebido para processamento interno.",
                discriminator=discriminator,
            ),
            now=now,
            correlation_id=f"corr-{uuid4().hex}",
        )
        with psycopg.connect(self.cluster.dsn, row_factory=dict_row) as connection:
            self.operations.append_outbox_and_task_in_transaction(
                prepared.outbox_item,
                prepared.task,
                connection,
            )
            connection.commit()
        return prepared

    def _task_row(self, task_id: str) -> dict[str, object]:
        with psycopg.connect(self.cluster.dsn, row_factory=dict_row) as connection:
            row = connection.execute(
                "SELECT * FROM sgi_task_queue WHERE task_id = %s",
                (task_id,),
            ).fetchone()
        self.assertIsNotNone(row)
        assert row is not None
        return dict(row)

    def _outbox_row(self, outbox_id: str) -> dict[str, object]:
        with psycopg.connect(self.cluster.dsn, row_factory=dict_row) as connection:
            row = connection.execute(
                "SELECT * FROM sgi_notification_outbox WHERE outbox_id = %s",
                (outbox_id,),
            ).fetchone()
        self.assertIsNotNone(row)
        assert row is not None
        return dict(row)

    def test_constraints_and_idempotency_are_enforced_by_postgresql(self) -> None:
        prepared = self._prepare_and_persist(discriminator="persistent-idempotency")
        with psycopg.connect(self.cluster.dsn, row_factory=dict_row) as connection:
            self.operations.append_outbox_and_task_in_transaction(
                prepared.outbox_item,
                prepared.task,
                connection,
            )
            connection.commit()
            counts = connection.execute(
                "SELECT "
                "(SELECT COUNT(*) FROM sgi_notification_outbox WHERE idempotency_key = %s) "
                "AS outbox_count, "
                "(SELECT COUNT(*) FROM sgi_task_queue WHERE idempotency_key = %s) "
                "AS task_count",
                (
                    prepared.outbox_item.idempotency_key,
                    prepared.task.idempotency_key,
                ),
            ).fetchone()
        self.assertEqual((counts["outbox_count"], counts["task_count"]), (1, 1))

        with self.assertRaises(psycopg.errors.CheckViolation):
            with psycopg.connect(self.cluster.dsn) as connection:
                connection.execute(
                    "UPDATE sgi_task_queue SET max_attempts = 0 WHERE task_id = %s",
                    (prepared.task.task_id,),
                )

        with self.assertRaises(psycopg.errors.ForeignKeyViolation):
            with psycopg.connect(self.cluster.dsn) as connection:
                connection.execute(
                    "UPDATE sgi_notification_outbox SET recipient_user_id = %s "
                    "WHERE outbox_id = %s",
                    ("missing-user", prepared.outbox_item.outbox_id),
                )

    def test_concurrent_claim_has_one_winner_and_lease_recovers_after_expiry(self) -> None:
        now = datetime(2026, 9, 14, 12, 0, tzinfo=UTC)
        prepared = self._prepare_and_persist(now=now)

        with ThreadPoolExecutor(max_workers=2) as executor:
            claims = list(
                executor.map(
                    lambda worker: self.operations.claim_due_tasks(
                        worker_id=worker,
                        limit=1,
                        lease_seconds=30,
                        now=now,
                    ),
                    ("worker-a", "worker-b"),
                )
            )

        claimed = [task for worker_claim in claims for task in worker_claim]
        self.assertEqual(len(claimed), 1)
        self.assertEqual(claimed[0].task_id, prepared.task.task_id)
        first_owner = claimed[0].lease_owner
        self.assertIn(first_owner, {"worker-a", "worker-b"})
        second_owner = "worker-b" if first_owner == "worker-a" else "worker-a"
        self.assertEqual(
            self.operations.claim_due_tasks(
                worker_id=second_owner,
                now=now + timedelta(seconds=29),
            ),
            [],
        )

        recovered = self.operations.claim_due_tasks(
            worker_id=second_owner,
            now=now + timedelta(seconds=30),
        )
        self.assertEqual(len(recovered), 1)
        self.assertEqual(recovered[0].task_id, prepared.task.task_id)
        self.assertEqual(recovered[0].lease_owner, second_owner)
        self.assertEqual(recovered[0].attempt_count, 2)

    def test_retry_backoff_final_failure_reconciliation_and_reprocess(self) -> None:
        now = datetime(2026, 9, 14, 13, 0, tzinfo=UTC)
        prepared = self._prepare_and_persist(now=now)
        task = self.operations.claim_due_tasks(worker_id="retry-worker", now=now)[0]

        first_status = self.operations.mark_task_failed_and_outbox_failed(
            task,
            prepared.outbox_item.outbox_id,
            failure_code="RuntimeError password=must-not-leak",
            now=now,
        )
        first_row = self._task_row(task.task_id)
        self.assertEqual(first_status.value, "RETRY_SCHEDULED")
        self.assertEqual(first_row["next_attempt_at"], now + timedelta(seconds=60))
        self.assertNotIn("MUST_NOT_LEAK", str(first_row["failure_code"]))
        self.assertEqual(
            self.operations.claim_due_tasks(
                worker_id="early-worker",
                now=now + timedelta(seconds=59),
            ),
            [],
        )

        second_due = now + timedelta(seconds=60)
        second = self.operations.claim_due_tasks(
            worker_id="retry-worker",
            now=second_due,
        )[0]
        self.operations.mark_task_failed_and_outbox_failed(
            second,
            prepared.outbox_item.outbox_id,
            failure_code="RuntimeError",
            now=second_due,
        )
        second_row = self._task_row(task.task_id)
        self.assertEqual(second_row["next_attempt_at"], second_due + timedelta(seconds=120))

        third_due = second_due + timedelta(seconds=120)
        third = self.operations.claim_due_tasks(
            worker_id="retry-worker",
            now=third_due,
        )[0]
        final_status = self.operations.mark_task_failed_and_outbox_failed(
            third,
            prepared.outbox_item.outbox_id,
            failure_code="RuntimeError",
            now=third_due,
        )
        final_row = self._task_row(task.task_id)
        original_keys = (
            final_row["idempotency_key"],
            self._outbox_row(prepared.outbox_item.outbox_id)["idempotency_key"],
        )
        self.assertEqual(final_status.value, "FAILED_FINAL")
        self.assertEqual(final_row["status"], "FAILED_FINAL")
        self.assertIsNone(final_row["lease_owner"])
        self.assertIsNone(final_row["lease_expires_at"])
        issues = {
            (item["issue"], item["item_id"])
            for item in self.operations.list_reconciliation_items()
        }
        self.assertIn(("FINAL_FAILURE", task.task_id), issues)
        self.assertIn(("PENDING_OUTBOX", prepared.outbox_item.outbox_id), issues)

        self.assertTrue(self.operations.reprocess_task(task.task_id, now=third_due))
        reprocessed = self._task_row(task.task_id)
        self.assertEqual(reprocessed["status"], "PENDING")
        self.assertEqual(
            (
                reprocessed["idempotency_key"],
                self._outbox_row(prepared.outbox_item.outbox_id)["idempotency_key"],
            ),
            original_keys,
        )
        self.assertFalse(self.operations.reprocess_task("missing-task", now=third_due))

    def test_report_reprocess_scope_requires_current_validator_delegation(self) -> None:
        validator_identity_service = LocalIdentityService(
            PostgresUserAccountRepository(
                self.cluster.dsn,
                audit_event_writer=self.audit_repository,
            ),
            audit_service=self.audit_service,
        )
        validator = validator_identity_service.create_local_identity(
            CreateLocalIdentityCommand(
                name="Validador P06",
                email=f"validador.p06.{uuid4().hex}@id.uff.br",
                plain_password="SenhaOperacionalP06",
                profile=UserProfile.VALIDADOR,
            ),
            audit_actor=AuditActor.system(),
        )
        course_id = f"curso-p06-{uuid4().hex}"
        task_id = f"task-p06-{uuid4().hex}"
        execution_id = f"execution-p06-{uuid4().hex}"
        now = datetime.now(UTC)
        with psycopg.connect(self.cluster.dsn) as connection:
            connection.execute(
                """
                INSERT INTO sgi_courses
                    (course_id,name,code,active,created_at,updated_at)
                VALUES (%s,%s,%s,TRUE,%s,%s)
                """,
                (course_id, "Curso P06", f"P06-{uuid4().hex[:8]}", now, now),
            )
            connection.execute(
                """
                INSERT INTO sgi_user_capability_grants
                    (user_id,capability,active,granted_at,revoked_at,updated_at)
                VALUES (%s,'REPROCESS_TASKS',TRUE,%s,NULL,%s)
                ON CONFLICT (user_id,capability) DO UPDATE
                SET active=TRUE, revoked_at=NULL, updated_at=EXCLUDED.updated_at
                """,
                (validator.user_id, now, now),
            )
            connection.execute(
                """
                INSERT INTO sgi_validator_courses
                    (assignment_id,user_id,course_id,can_parameterize_rules,
                     active,created_at,updated_at,valid_from,valid_to)
                VALUES (%s,%s,%s,FALSE,TRUE,%s,%s,%s,%s)
                """,
                (
                    f"assignment-p06-{uuid4().hex}",
                    validator.user_id,
                    course_id,
                    now,
                    now,
                    now - timedelta(days=2),
                    now - timedelta(seconds=1),
                ),
            )
            connection.execute(
                """
                INSERT INTO sgi_task_queue
                    (task_id,task_type,idempotency_key,status,priority,attempt_count,
                     max_attempts,next_attempt_at,timeout_seconds,correlation_id,
                     related_entity_type,related_entity_id,course_id,metadata,
                     created_at,updated_at,failed_at,created_by_user_id,
                     failure_recoverable,execution_generation,failure_code)
                VALUES (%s,'GENERATE_REPORT_SNAPSHOT',%s,'FAILED_FINAL',100,1,
                        3,%s,3600,%s,'report_execution',%s,%s,%s,%s,%s,%s,%s,TRUE,0,'TEST_FAILURE')
                """,
                (
                    task_id,
                    f"sgi:p06:{uuid4().hex}",
                    now,
                    f"corr-p06-{uuid4().hex}",
                    execution_id,
                    course_id,
                    Jsonb({"report_type": "PENDING_VALIDATION"}),
                    now,
                    now,
                    now,
                    validator.user_id,
                ),
            )
            connection.execute(
                """
                INSERT INTO sgi_report_executions
                    (execution_id,task_id,requested_by_user_id,report_type,
                     schema_version,client_idempotency_key,request_fingerprint,
                     normalized_filters,filters_digest,scope_digest,order_definition,
                     reference_at,snapshot_version,created_at)
                VALUES (%s,%s,%s,'PENDING_VALIDATION','snapshot-v1',%s,%s,%s,%s,%s,%s,%s,'ndjson-chunks-v1',%s)
                """,
                (
                    execution_id,
                    task_id,
                    validator.user_id,
                    f"p06-{uuid4().hex}",
                    "a" * 64,
                    Jsonb({"course_id": course_id}),
                    "b" * 64,
                    "c" * 64,
                    Jsonb(["submitted_at:asc", "certificate_id:asc"]),
                    now,
                    now,
                ),
            )
            connection.execute(
                "INSERT INTO sgi_report_execution_courses (execution_id,course_id) VALUES (%s,%s)",
                (execution_id, course_id),
            )
            connection.commit()

        self.assertFalse(self.operations.can_access_task(task_id, validator.user_id))
        self.assertFalse(self.operations.can_reprocess_task(task_id, validator.user_id))

        with psycopg.connect(self.cluster.dsn) as connection:
            connection.execute(
                "UPDATE sgi_validator_courses SET valid_to=NULL WHERE user_id=%s AND course_id=%s",
                (validator.user_id, course_id),
            )
            connection.commit()

        self.assertTrue(self.operations.can_access_task(task_id, validator.user_id))
        self.assertTrue(self.operations.can_reprocess_task(task_id, validator.user_id))

    def test_worker_once_processes_real_task_idempotently(self) -> None:
        prepared = self._prepare_and_persist()
        environment = os.environ.copy()
        environment["SGI_DATABASE_URL"] = self.cluster.dsn

        for worker_id in ("entrypoint-worker-a", "entrypoint-worker-b"):
            completed = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "backend.app.worker",
                    "--once",
                    "--worker-id",
                    worker_id,
                ],
                cwd=PROJECT_ROOT,
                env=environment,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=60,
                check=False,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)

        task = self._task_row(prepared.task.task_id)
        outbox = self._outbox_row(prepared.outbox_item.outbox_id)
        with psycopg.connect(self.cluster.dsn) as connection:
            notification_count = connection.execute(
                "SELECT COUNT(*) FROM sgi_notification_events "
                "WHERE notification_id = %s",
                (prepared.outbox_item.outbox_id,),
            ).fetchone()[0]
        self.assertEqual(task["status"], "SUCCEEDED")
        self.assertEqual(task["attempt_count"], 1)
        self.assertEqual(outbox["status"], "DELIVERED")
        self.assertEqual(notification_count, 1)

    def test_worker_recovers_abandoned_claim_after_expired_lease(self) -> None:
        abandoned_at = datetime.now(UTC) - timedelta(minutes=2)
        prepared = self._prepare_and_persist(now=abandoned_at)
        abandoned = self.operations.claim_due_tasks(
            worker_id="interrupted-worker",
            lease_seconds=1,
            now=abandoned_at,
        )
        self.assertEqual(len(abandoned), 1)

        environment = os.environ.copy()
        environment["SGI_DATABASE_URL"] = self.cluster.dsn
        completed = subprocess.run(
            [
                sys.executable,
                "-m",
                "backend.app.worker",
                "--once",
                "--worker-id",
                "recovery-worker",
            ],
            cwd=PROJECT_ROOT,
            env=environment,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=60,
            check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        recovered = self._task_row(prepared.task.task_id)
        with psycopg.connect(self.cluster.dsn) as connection:
            notification_count = connection.execute(
                "SELECT COUNT(*) FROM sgi_notification_events "
                "WHERE notification_id = %s",
                (prepared.outbox_item.outbox_id,),
            ).fetchone()[0]
        self.assertEqual(recovered["status"], "SUCCEEDED")
        self.assertEqual(recovered["attempt_count"], 2)
        self.assertEqual(notification_count, 1)

    def test_real_handler_failure_persists_retry_and_keeps_outbox_reconcilable(self) -> None:
        failing_service = self._service(
            notification_repository=FailingNotificationRepository()
        )
        prepared = self._prepare_and_persist(service=failing_service)

        self.assertEqual(
            failing_service.run_worker_cycle(worker_id="failing-worker"),
            0,
        )
        task = self._task_row(prepared.task.task_id)
        outbox = self._outbox_row(prepared.outbox_item.outbox_id)
        self.assertEqual(task["status"], "RETRY_SCHEDULED")
        self.assertEqual(task["attempt_count"], 1)
        self.assertEqual(task["failure_code"], "RUNTIMEERROR")
        self.assertEqual(outbox["status"], "PENDING")
        self.assertEqual(outbox["attempt_count"], 1)

    def test_reconciliation_reports_every_declared_state_with_minimal_payload(
        self,
    ) -> None:
        now = datetime.now(UTC)
        outbox_without_task = self._prepare_and_persist(discriminator="orphan-outbox")
        task_without_outbox = self._prepare_and_persist(discriminator="orphan-task")
        expired_lease = self._prepare_and_persist(discriminator="expired-lease")
        final_failure = self._prepare_and_persist(discriminator="final-failure")

        with psycopg.connect(self.cluster.dsn) as connection:
            connection.execute(
                "DELETE FROM sgi_task_queue WHERE task_id = %s",
                (outbox_without_task.task.task_id,),
            )
            connection.execute(
                "DELETE FROM sgi_notification_outbox WHERE outbox_id = %s",
                (task_without_outbox.outbox_item.outbox_id,),
            )
            connection.execute(
                "UPDATE sgi_task_queue SET status = 'RUNNING', "
                "lease_owner = 'interrupted-worker', "
                "lease_token = 'interrupted-lease-token', lease_expires_at = %s "
                "WHERE task_id = %s",
                (now - timedelta(seconds=1), expired_lease.task.task_id),
            )
            connection.execute(
                "UPDATE sgi_task_queue SET status = 'FAILED_FINAL' "
                "WHERE task_id = %s",
                (final_failure.task.task_id,),
            )
            connection.commit()

        items = self.operations.list_reconciliation_items()
        observed = {(item["issue"], item["item_id"]) for item in items}
        expected = {
            ("OUTBOX_WITHOUT_TASK", outbox_without_task.outbox_item.outbox_id),
            ("TASK_WITHOUT_OUTBOX", task_without_outbox.task.task_id),
            ("EXPIRED_LEASE", expired_lease.task.task_id),
            ("FINAL_FAILURE", final_failure.task.task_id),
            ("PENDING_OUTBOX", expired_lease.outbox_item.outbox_id),
        }
        self.assertTrue(expected.issubset(observed))
        self.assertTrue(
            all(
                set(item)
                == {
                    "issue",
                    "item_id",
                    "related_entity_id",
                    "course_id",
                    "correlation_id",
                }
                for item in items
            )
        )
        serialized = str(items).lower()
        for forbidden in ("password", "cookie", "postgresql://", "message", "title"):
            self.assertNotIn(forbidden, serialized)

    def test_operational_api_contract_authorization_and_safe_errors(self) -> None:
        upload_dir = Path(tempfile.mkdtemp(prefix="sgi_operational_api_"))
        app = create_app(
            database_dsn=self.cluster.dsn,
            session_secret="operational-api-session-secret",
            session_cookie_secure=False,
            certificate_upload_dir=upload_dir,
        )
        try:
            with TestClient(app) as client:
                health = client.get(
                    "/health",
                    headers={"X-SGI-Correlation-ID": "corr-health-contract"},
                )
                self.assertEqual(health.status_code, 200)
                self.assertEqual(health.json()["status"], "OK")
                self.assertEqual(
                    health.json()["correlation_id"],
                    "corr-health-contract",
                )
                self.assertEqual(
                    datetime.fromisoformat(health.json()["timestamp_utc"]).utcoffset(),
                    timedelta(0),
                )
                self.assertNotIn("password", health.text.lower())
                self.assertEqual(client.get("/operational/readiness").status_code, 401)

                login = client.post(
                    "/auth/login",
                    json={
                        "email": self.account.email,
                        "plain_password": "SenhaOperacional123",
                    },
                )
                self.assertEqual(login.status_code, 200)
                readiness = client.get("/operational/readiness")
                self.assertEqual(readiness.status_code, 200, readiness.text)
                signal_names = {item["name"] for item in readiness.json()["signals"]}
                self.assertEqual(
                    signal_names,
                    {
                        "api",
                        "database",
                        "storage",
                        "tasks",
                        "worker",
                        "email",
                        "ocr",
                        "retention",
                        "reports",
                    },
                )
                self.assertNotIn("postgresql://", readiness.text.lower())

                prepared = self._prepare_and_persist()
                with psycopg.connect(self.cluster.dsn) as connection:
                    connection.execute(
                        "UPDATE sgi_task_queue SET status = 'FAILED_FINAL', "
                        "failure_recoverable = TRUE "
                        "WHERE task_id = %s",
                        (prepared.task.task_id,),
                    )
                    connection.commit()
                audit_event = self.audit_service.record_event(
                    RecordAuditEventCommand(
                        actor=AuditActor.user(self.account.user_id),
                        action_type="OPERATIONAL_API_TEST",
                        detail="entity=task;result=VISIBLE",
                        entity_type="task",
                        entity_id=prepared.task.task_id,
                        result="VISIBLE",
                        correlation_id="corr-audit-api",
                    )
                )

                app.state.operational_service = self._service(
                    capabilities=frozenset({Capability.VIEW_OPERATIONAL_REPORTS})
                )
                denied_reprocess = client.post(
                    f"/operational/tasks/{prepared.task.task_id}/reprocess"
                )
                denied_audit = client.get(
                    f"/operational/audit/{audit_event.event_id}"
                )
                self.assertEqual(denied_reprocess.status_code, 404)
                self.assertEqual(
                    denied_reprocess.json()["detail"]["code"],
                    "RESOURCE_NOT_FOUND",
                )
                self.assertEqual(denied_audit.status_code, 403)
                self.assertEqual(
                    self._task_row(prepared.task.task_id)["status"],
                    "FAILED_FINAL",
                )

                validator_identity_service = LocalIdentityService(
                    PostgresUserAccountRepository(
                        self.cluster.dsn,
                        audit_event_writer=self.audit_repository,
                    ),
                    audit_service=self.audit_service,
                )
                validator = validator_identity_service.create_local_identity(
                    CreateLocalIdentityCommand(
                        name="Validador operacional",
                        email=f"validador.operacional.{uuid4().hex}@id.uff.br",
                        plain_password="SenhaValidadorOperacional123",
                        profile=UserProfile.VALIDADOR,
                    ),
                    audit_actor=AuditActor.system(),
                    initial_capabilities=(
                        Capability.REPROCESS_TASKS,
                        Capability.VIEW_AUDIT,
                    ),
                )
                validator_login = client.post(
                    "/auth/login",
                    json={
                        "email": validator.email,
                        "plain_password": "SenhaValidadorOperacional123",
                    },
                )
                self.assertEqual(validator_login.status_code, 200)
                app.state.operational_service = self._service()
                self.assertEqual(
                    client.get(f"/operational/audit/{audit_event.event_id}").status_code,
                    404,
                )
                admin_identity_service = LocalIdentityService(
                    PostgresUserAccountRepository(
                        self.cluster.dsn,
                        audit_event_writer=self.audit_repository,
                    ),
                    audit_service=self.audit_service,
                )
                administrator = admin_identity_service.create_local_identity(
                    CreateLocalIdentityCommand(
                        name="Administrador operacional",
                        email=f"administrador.operacional.{uuid4().hex}@id.uff.br",
                        plain_password="SenhaAdministradorOperacional123",
                        profile=UserProfile.ADMINISTRADOR,
                    ),
                    audit_actor=AuditActor.system(),
                )
                administrator_login = client.post(
                    "/auth/login",
                    json={
                        "email": administrator.email,
                        "plain_password": "SenhaAdministradorOperacional123",
                    },
                )
                self.assertEqual(administrator_login.status_code, 200)
                app.state.operational_service = self._service()
                reconciliation = client.get("/operational/reconciliation")
                self.assertEqual(reconciliation.status_code, 200)
                self.assertIn(
                    ("FINAL_FAILURE", prepared.task.task_id),
                    {
                        (item["issue"], item["item_id"])
                        for item in reconciliation.json()
                    },
                )
                reprocessed = client.post(
                    f"/operational/tasks/{prepared.task.task_id}/reprocess"
                )
                self.assertEqual(reprocessed.status_code, 202)
                self.assertTrue(reprocessed.json()["reprocessed"])
                self.assertEqual(
                    client.post("/operational/tasks/missing-task/reprocess").status_code,
                    404,
                )
                audit = client.get(f"/operational/audit/{audit_event.event_id}")
                self.assertEqual(audit.status_code, 200)
                self.assertEqual(audit.json()["event_id"], audit_event.event_id)
                self.assertEqual(
                    client.get("/operational/audit/missing-event").status_code,
                    404,
                )
                with psycopg.connect(self.cluster.dsn) as connection:
                    reprocess_audit = connection.execute(
                        "SELECT entity_id, result FROM sgi_audit_events "
                        "WHERE action_type = 'TASK_REPROCESS_REQUESTED' "
                        "AND entity_id IN (%s, %s) ORDER BY entity_id",
                        (prepared.task.task_id, "missing-task"),
                    ).fetchall()
                self.assertEqual(
                    set(reprocess_audit),
                    {
                        (prepared.task.task_id, "SUCCESS"),
                    },
                )
                serialized = " ".join(
                    [
                        readiness.text,
                        reconciliation.text,
                        reprocessed.text,
                        audit.text,
                    ]
                ).lower()
                for forbidden in (
                    "traceback",
                    "password",
                    "cookie",
                    "postgresql://",
                ):
                    self.assertNotIn(forbidden, serialized)
        finally:
            shutil.rmtree(upload_dir, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
