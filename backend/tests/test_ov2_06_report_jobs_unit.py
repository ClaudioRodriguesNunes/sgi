from __future__ import annotations

import csv
import io
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from backend.app.domain.operations import Task, TaskStatus, TaskType
from backend.app.domain.accounts import UserProfile
from backend.app.domain.authorization import Capability
from backend.app.infrastructure.artifact_storage import LocalArtifactStorage
from backend.app.services.report_jobs import (
    ReportJobError,
    ReportJobService,
    _csv_line,
    _export_filename,
    neutralize_csv_formula,
)


class OV206ReportJobUnitTests(unittest.TestCase):
    def test_student_owned_export_is_denied_even_with_legacy_grant(self) -> None:
        reports = MagicMock()
        reports.capabilities.return_value = {
            Capability.VIEW_OPERATIONAL_REPORTS,
            Capability.EXPORT_DATA,
        }
        service = ReportJobService("postgresql://unused", reports, None, None)  # type: ignore[arg-type]
        actor = SimpleNamespace(user_id="student-1", profile=UserProfile.ALUNO)
        record = {
            "report_type": "STUDENT_HOURS_SCOPED",
            "normalized_filters": {
                "student_id": "student-1",
                "course_id": "course-1",
            },
            "course_ids": ["course-1"],
        }

        with self.assertRaises(ReportJobError) as raised:
            service._reauthorize(actor, record, export=True)  # type: ignore[arg-type]

        self.assertEqual(raised.exception.status, 404)
        self.assertEqual(raised.exception.code, "RESOURCE_NOT_FOUND")
        reports.authorize.assert_not_called()

    def test_student_capabilities_never_expose_export_even_with_legacy_grant(self) -> None:
        reports = MagicMock()
        reports.capabilities.return_value = {
            Capability.VIEW_OPERATIONAL_REPORTS,
            Capability.EXPORT_DATA,
        }
        service = ReportJobService("postgresql://unused", reports, None, None)  # type: ignore[arg-type]
        actor = SimpleNamespace(user_id="student-1", profile=UserProfile.ALUNO)

        self.assertEqual(
            service.capabilities(actor),
            {
                "can_view": True,
                "can_export": False,
                "can_reprocess": False,
                "can_view_dashboards": False,
            },
        )

    def test_export_filename_matches_persisted_temporal_constraint(self) -> None:
        filename = _export_filename("PENDING_VALIDATION", datetime(2026, 11, 16, 0, 28, 20, tzinfo=UTC))
        self.assertEqual(filename, "pending-validation-20261116T002820Z.csv")
        self.assertRegex(filename, r"^[a-z0-9-]+-[0-9]{8}T[0-9]{6}Z\.csv$")

    def test_formula_neutralization_preserves_original_prefix_and_unicode(self) -> None:
        for value in ("=1+1", " +SUM(A1:A2)", "\t-2", "\r\n@cmd", "\x7f+3"):
            with self.subTest(value=value):
                self.assertEqual(neutralize_csv_formula(value), "'" + value)
        self.assertEqual(neutralize_csv_formula("ação segura"), "ação segura")

    def test_csv_is_rfc4180_utf8_and_formats_null_number_and_utc_timestamp(self) -> None:
        headers = ["text", "note", "count", "created_at", "empty"]
        output = _csv_line(
            ["=danger", 'vírgula, aspas " e\r\nlinha', 12, datetime(2026, 10, 12, 15, 30, tzinfo=UTC), None],
            headers,
        )
        rows = list(csv.reader(io.StringIO(output.decode("utf-8"), newline="")))
        self.assertEqual(rows, [["'=danger", 'vírgula, aspas " e\r\nlinha', "12", "2026-10-12T15:30:00Z", ""]])
        self.assertTrue(output.endswith(b"\r\n"))

    def test_csv_json_fields_are_compact_deterministic_and_formula_safe(self) -> None:
        output = _csv_line([[{"z": "=x", "a": 1}]], ["limitations_json"])
        row = next(csv.reader(io.StringIO(output.decode("utf-8"), newline="")))
        self.assertEqual(row[0], '[{"a":1,"z":"=x"}]')

    def test_report_filter_catalog_rejects_extra_and_requires_scoped_keys(self) -> None:
        service = ReportJobService("", None, None, None)  # type: ignore[arg-type]
        self.assertEqual(
            service._normalize("LOW_WORKLOAD_STUDENTS", {"course_id": "course-1"}),
            {"course_id": "course-1", "grade_id": None, "rule_version_id": None, "q": None},
        )
        with self.assertRaises(ReportJobError):
            service._normalize("LOW_WORKLOAD_STUDENTS", {})
        with self.assertRaises(ReportJobError):
            service._normalize("PENDING_VALIDATION", {"cursor": "forbidden"})

    def test_advanced_catalog_normalizes_filters_and_measures(self) -> None:
        service = ReportJobService("", None, None, None)  # type: ignore[arg-type]
        self.assertEqual(
            service._normalize(
                "PROJECT_HOURS",
                {
                    "reference_semester": "2026.1",
                    "realization_month": "4",
                    "scholarship_condition": "COM_BOLSA",
                },
            ),
            {
                "reference_semester": "2026.1",
                "course_id": None,
                "grade_id": None,
                "category_id": None,
                "subcategory_id": None,
                "realization_month": 4,
                "realization_year": None,
                "scholarship_condition": "COM_BOLSA",
            },
        )
        self.assertEqual(
            service._normalize_measures("PROJECT_HOURS", ["approved_hours", "contributions_count"]),
            ["approved_hours", "contributions_count"],
        )
        with self.assertRaises(ReportJobError):
            service._normalize_measures("PROJECT_HOURS", ["declared_hours"])
        with self.assertRaises(ReportJobError):
            service._normalize_measures("DIST_REFERENCE_SEMESTER", ["approved_hours", "approved_hours"])

    def test_advanced_csv_projection_leaves_unrequested_measures_empty(self) -> None:
        flat = ReportJobService._flatten(
            "SCHOLARSHIP_HOURS",
            {
                "scholarship_condition": "COM_BOLSA",
                "approved_hours": 12,
                "calculation_status": "COMPLETE",
                "limitations": [],
            },
            {},
        )
        self.assertEqual(flat["scholarship_condition"], "COM_BOLSA")
        self.assertEqual(flat["approved_hours"], 12)
        self.assertIsNone(flat["declared_hours"])
        self.assertEqual(flat["limitations_json"], [])

    def test_task_eligibility_is_state_and_recoverability_driven(self) -> None:
        now = datetime.now(UTC)

        def task(status: TaskStatus, *, recoverable: bool = False) -> Task:
            return Task(
                task_id="task-1", task_type=TaskType.GENERATE_REPORT_CSV,
                idempotency_key="idem-12345678", status=status, priority=100,
                attempt_count=1, max_attempts=3, next_attempt_at=now,
                timeout_seconds=30, lease_owner=None, lease_expires_at=None,
                correlation_id="corr-1", related_entity_type="report_export",
                related_entity_id="export-1", course_id="course-1",
                failure_code=None, metadata={}, created_at=now, updated_at=now,
                failure_recoverable=recoverable,
            )

        self.assertTrue(task(TaskStatus.PENDING).is_cancellable)
        self.assertTrue(task(TaskStatus.RUNNING).is_cancellable)
        self.assertFalse(task(TaskStatus.SUCCEEDED).is_cancellable)
        self.assertTrue(task(TaskStatus.FAILED_FINAL, recoverable=True).is_reprocessable)
        self.assertFalse(task(TaskStatus.FAILED_FINAL).is_reprocessable)

    def test_local_artifact_storage_uses_opaque_reference_and_idempotent_delete(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            storage = LocalArtifactStorage(Path(directory))
            writer = storage.begin("export")
            writer.write(b"a,b\r\n1,2\r\n")
            artifact = writer.finalize()
            self.assertRegex(artifact.reference, r"^art1_export_[0-9a-f]{32}$")
            self.assertTrue(storage.verify(artifact.reference, sha256=artifact.sha256, size_bytes=artifact.size_bytes))
            self.assertEqual(b"".join(storage.iter_bytes(artifact.reference)), b"a,b\r\n1,2\r\n")
            self.assertTrue(storage.delete(artifact.reference))
            self.assertFalse(storage.delete(artifact.reference))

    def test_incomplete_snapshot_cleanup_is_fenced_before_object_deletion(self) -> None:
        storage = MagicMock()
        service = ReportJobService("postgresql://unused", None, None, storage)  # type: ignore[arg-type]
        now = datetime.now(UTC)
        task = Task(
            task_id="task-1", task_type=TaskType.GENERATE_REPORT_SNAPSHOT,
            idempotency_key="idem-12345678", status=TaskStatus.RUNNING, priority=100,
            attempt_count=1, max_attempts=3, next_attempt_at=now,
            timeout_seconds=30, lease_owner="worker-1", lease_expires_at=now,
            correlation_id="corr-1", related_entity_type="report_execution",
            related_entity_id="execution-1", course_id="course-1",
            failure_code=None, metadata={}, created_at=now, updated_at=now,
            execution_generation=2, lease_token="lease-2",
        )
        connection = MagicMock()
        connection.__enter__.return_value = connection
        connection.execute.return_value.fetchall.return_value = [("art1_snapshot_" + "a" * 32,)]

        with patch("backend.app.services.report_jobs.psycopg.connect", return_value=connection):
            service._reset_incomplete_snapshot(task, "execution-1")

        statement = connection.execute.call_args.args[0]
        self.assertIn("lease_token", statement)
        self.assertIn("RETURNING chunk.object_reference", statement)
        connection.commit.assert_called_once()
        storage.delete.assert_called_once_with("art1_snapshot_" + "a" * 32)

    def test_failed_integrity_check_is_not_retried_as_transient_storage_failure(self) -> None:
        storage = MagicMock()
        writer = MagicMock()
        writer.finalize.return_value = SimpleNamespace(
            reference="art1_export_" + "a" * 32,
            sha256="b" * 64,
            size_bytes=10,
        )
        storage.begin.return_value = writer
        storage.verify.return_value = False
        service = ReportJobService("postgresql://unused", None, None, storage)  # type: ignore[arg-type]
        now = datetime.now(UTC)
        task = Task(
            task_id="task-1", task_type=TaskType.GENERATE_REPORT_CSV,
            idempotency_key="idem-12345678", status=TaskStatus.RUNNING, priority=100,
            attempt_count=1, max_attempts=3, next_attempt_at=now,
            timeout_seconds=30, lease_owner="worker-1", lease_expires_at=now,
            correlation_id="corr-1", related_entity_type="report_export",
            related_entity_id="export-1", course_id="course-1",
            failure_code=None, metadata={}, created_at=now, updated_at=now,
            execution_generation=0, lease_token="lease-1",
        )

        with (
            patch.object(service, "_heartbeat", return_value=True),
            patch.object(service, "_pages", return_value=iter([([], {})])),
        ):
            with self.assertRaises(ReportJobError) as raised:
                service._execute_export(
                    task,
                    MagicMock(),
                    {"report_type": "PENDING_VALIDATION", "resource_id": "export-1"},
                    lambda: 1,
                )

        self.assertEqual(raised.exception.code, "STORAGE_INTEGRITY_FAILURE")
        self.assertFalse(raised.exception.recoverable)


if __name__ == "__main__":
    unittest.main()
