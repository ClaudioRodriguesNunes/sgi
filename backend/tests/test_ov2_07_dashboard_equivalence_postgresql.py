from __future__ import annotations

from datetime import UTC, datetime
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from uuid import uuid4

import psycopg
from psycopg.rows import dict_row
from starlette.testclient import TestClient

from backend.app.domain.accounts import AccountStatus, UserAccount, UserProfile
from backend.app.domain.authorization import Capability
from backend.app.main import create_app
from backend.app.worker import build_worker_service
from backend.tests.migration_support import apply_migrations, reset_reference_seed
from backend.tests.postgres_support import PostgresTestCluster, PostgresTestSupportError
from backend.app.infrastructure.repositories import PostgresUserAccountRepository


class OV207DashboardEquivalencePostgresTests(unittest.TestCase):
    """Compare the real dashboard service with its persisted worker snapshot."""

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
        reset_reference_seed(self.cluster.dsn)
        token = uuid4().hex
        self.course_one = "curso-ciencia-computacao"
        self.course_two = f"curso-ov207-{token}"
        self.validator_id = f"validator-ov207-{token}"
        self.reference_at = datetime(2026, 10, 14, 12, 0, tzinfo=UTC)
        now = datetime.now(UTC)

        with psycopg.connect(self.cluster.dsn) as connection:
            connection.execute(
                """
                INSERT INTO sgi_courses
                    (course_id, name, code, active, created_at, updated_at)
                VALUES (%s, %s, %s, TRUE, %s, %s)
                """,
                (self.course_two, "Curso sintético OV2-07", f"OV207{token[:8]}", now, now),
            )
            connection.commit()

        account = UserAccount(
            user_id=self.validator_id,
            name="Validador sintético OV2-07",
            email=f"validator.{token}@example.invalid",
            profile=UserProfile.VALIDADOR,
            password_hash="unused",
            status=AccountStatus.ATIVA,
            active=True,
            created_at=now,
            updated_at=now,
        )
        PostgresUserAccountRepository(self.cluster.dsn).save(
            account,
            initial_capabilities=(Capability.VIEW_DASHBOARDS,),
        )
        with psycopg.connect(self.cluster.dsn) as connection:
            connection.execute(
                """
                INSERT INTO sgi_validator_courses
                    (assignment_id, user_id, course_id, can_parameterize_rules,
                     active, created_at, updated_at)
                VALUES (%s, %s, %s, FALSE, TRUE, %s, %s),
                       (%s, %s, %s, FALSE, TRUE, %s, %s)
                """,
                (
                    f"assignment-1-{token}", self.validator_id, self.course_one, now, now,
                    f"assignment-2-{token}", self.validator_id, self.course_two, now, now,
                ),
            )
            connection.commit()
        self.account = account

    def test_sync_and_async_dashboard_envelopes_are_semantically_equivalent(self) -> None:
        filters = {"reference_semester": "2026.1"}
        scope = (self.course_one, self.course_two)

        with TestClient(create_app(database_dsn=self.cluster.dsn)) as client:
            app = client.app
            created = app.state.report_job_service.create(
                self.account,
                report_type="VALIDATOR_DASHBOARD",
                filters=filters,
                idempotency_key=f"ov207-equivalence-{uuid4().hex}",
                export=False,
            )
            with psycopg.connect(self.cluster.dsn, row_factory=dict_row) as connection:
                reference_row = connection.execute(
                    "SELECT reference_at FROM sgi_report_executions WHERE task_id = %s",
                    (created.task.task_id,),
                ).fetchone()
            self.assertIsNotNone(reference_row)
            synchronous = app.state.academic_dashboard_service.build(
                self.account,
                dashboard_type="VALIDATOR",
                filters=filters,
                course_ids=scope,
                reference_at=reference_row["reference_at"],
            )

            environment = os.environ.copy()
            environment["SGI_DATABASE_URL"] = self.cluster.dsn
            completed = subprocess.run(
                [sys.executable, "-m", "backend.app.worker", "--once", "--worker-id", f"ov207-{uuid4().hex}"],
                cwd=Path(__file__).resolve().parents[2],
                env=environment,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=60,
                check=False,
            )

            with psycopg.connect(self.cluster.dsn, row_factory=dict_row) as connection:
                task_row = connection.execute(
                    """
                    SELECT task_id, correlation_id, status, failure_code,
                           failure_recoverable, attempt_count, result_kind,
                           result_reference, created_at, started_at,
                           completed_at, failed_at, lease_owner,
                           lease_expires_at, updated_at
                      FROM sgi_task_queue
                     WHERE task_id = %s
                    """,
                    (created.task.task_id,),
                ).fetchone()
                audit_rows = connection.execute(
                    """
                    SELECT event_id, occurred_at, action_type, entity_type,
                           entity_id, result, correlation_id, detail
                      FROM sgi_audit_events
                     WHERE correlation_id = %s
                        OR entity_id = %s
                     ORDER BY occurred_at, event_id
                    """,
                    (created.task.correlation_id, created.task.task_id),
                ).fetchall()

            diagnostics = {
                "task_id": created.task.task_id,
                "correlation_id": created.task.correlation_id,
                "worker": {
                    "returncode": completed.returncode,
                    "stdout": completed.stdout,
                    "stderr": completed.stderr,
                },
                "persisted_task": dict(task_row) if task_row is not None else None,
                "audit_events": [dict(row) for row in audit_rows],
            }
            print("OV207_EQ01_DIAGNOSTICS " + json.dumps(diagnostics, default=str, sort_keys=True))
            self.assertEqual(completed.returncode, 0, completed.stderr)

            snapshot_error = None
            try:
                status, asynchronous = app.state.report_job_service.snapshot_page(
                    self.account,
                    created.task.task_id,
                    page_size=25,
                    cursor=None,
                )
            except Exception as exc:
                status = None
                asynchronous = None
                snapshot_error = {
                    "type": type(exc).__name__,
                    "message": str(exc),
                    "code": getattr(exc, "code", None),
                    "status": getattr(exc, "status", None),
                }
            print(
                "OV207_EQ01_SNAPSHOT "
                + json.dumps(
                    {
                        "task_id": created.task.task_id,
                        "status": status,
                        "payload": asynchronous,
                        "error": snapshot_error,
                    },
                    default=str,
                    sort_keys=True,
                )
            )

        self.assertIsNone(snapshot_error)
        self.assertEqual(status, 200)
        self.assertEqual(asynchronous["dashboard_type"], synchronous["dashboard_type"])
        self.assertEqual(asynchronous["reference_at"], synchronous["reference_at"])
        self.assertEqual(asynchronous["query_definition"], synchronous["query_definition"])
        self.assertEqual(asynchronous["rule_context"], synchronous["rule_context"])
        self.assertEqual(asynchronous["metrics"], synchronous["metrics"])
        self.assertEqual(asynchronous["breakdowns"], synchronous["breakdowns"])
        self.assertEqual(asynchronous["limitations"], synchronous["limitations"])


if __name__ == "__main__":
    unittest.main()
