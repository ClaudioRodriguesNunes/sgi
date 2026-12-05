from __future__ import annotations

import unittest
from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.app.api.academic_dashboards import (
    get_dashboard_service,
    get_report_job_service,
    router,
)
from backend.app.api.auth import get_current_account
from backend.app.domain.accounts import AccountStatus, UserAccount, UserProfile
from backend.app.domain.authorization import Capability
from backend.app.domain.operations import Task, TaskStatus, TaskType
from backend.app.services.academic_reports import ReportAuthorizationError
from backend.app.services.academic_dashboards import (
    AcademicDashboardService,
    DashboardError,
    normalize_dashboard_filters,
)
from backend.app.services.report_jobs import (
    ReportJobError,
    ReportJobService,
    dashboard_public_state,
)


def account(profile: UserProfile = UserProfile.VALIDADOR) -> UserAccount:
    now = datetime.now(UTC)
    return UserAccount(
        user_id="user-1",
        name="Pessoa",
        email="pessoa@example.test",
        profile=profile,
        password_hash="hash",
        status=AccountStatus.ATIVA,
        active=True,
        created_at=now,
        updated_at=now,
    )


def dashboard_task(status: TaskStatus = TaskStatus.PENDING, **changes: object) -> Task:
    now = datetime.now(UTC)
    task = Task(
        task_id="task-1",
        task_type=TaskType.GENERATE_REPORT_SNAPSHOT,
        idempotency_key="idem-12345678",
        status=status,
        priority=100,
        attempt_count=0,
        max_attempts=3,
        next_attempt_at=now,
        timeout_seconds=3600,
        lease_owner=None,
        lease_expires_at=None,
        correlation_id="corr-1",
        related_entity_type="report_execution",
        related_entity_id="execution-1",
        course_id=None,
        failure_code=None,
        metadata={"report_type": "VALIDATOR_DASHBOARD"},
        created_at=now,
        updated_at=now,
        created_by_user_id="user-1",
    )
    return replace(task, **changes)


class DashboardContractUnitTests(unittest.TestCase):
    def test_student_filters_reject_identity_substitution_and_bad_semester(self) -> None:
        with self.assertRaises(DashboardError) as substitution:
            normalize_dashboard_filters(
                {"student_id": "other"}, dashboard_type="STUDENT"
            )
        self.assertEqual(substitution.exception.code, "INVALID_QUERY")
        self.assertEqual(
            substitution.exception.field_errors,
            [{"field": "student_id", "code": "UNSUPPORTED"}],
        )

        with self.assertRaises(DashboardError) as semester:
            normalize_dashboard_filters(
                {"reference_semester": "2026-1"}, dashboard_type="STUDENT"
            )
        self.assertEqual(semester.exception.code, "INVALID_QUERY")

    def test_student_capability_is_checked_before_profile_query(self) -> None:
        reports = MagicMock()
        reports.authorize.side_effect = ReportAuthorizationError(
            "capability ausente"
        )
        service = AcademicDashboardService("", reports)
        service._student_profile = MagicMock()  # type: ignore[method-assign]

        with self.assertRaises(DashboardError) as failure:
            service.resolve_scope(
                account(UserProfile.ALUNO),
                dashboard_type="STUDENT",
                filters={"reference_semester": None},
            )

        self.assertEqual(failure.exception.code, "CAPABILITY_REQUIRED")
        service._student_profile.assert_not_called()

    def test_dashboard_public_states_map_ov2_06_persistence_deterministically(self) -> None:
        self.assertEqual(dashboard_public_state(dashboard_task()), "QUEUED")
        self.assertEqual(
            dashboard_public_state(dashboard_task(TaskStatus.RETRY_SCHEDULED)),
            "QUEUED",
        )
        self.assertEqual(
            dashboard_public_state(
                dashboard_task(
                    TaskStatus.RUNNING,
                    cancel_requested_at=datetime.now(UTC),
                )
            ),
            "CANCEL_REQUESTED",
        )
        self.assertEqual(
            dashboard_public_state(dashboard_task(TaskStatus.FAILED_FINAL)),
            "FAILED",
        )
        self.assertEqual(
            dashboard_public_state(
                dashboard_task(
                    TaskStatus.FAILED_FINAL, failure_code="TASK_EXPIRED"
                )
            ),
            "EXPIRED",
        )
        self.assertEqual(
            dashboard_public_state(dashboard_task(TaskStatus.SUCCEEDED)),
            "SUCCEEDED",
        )
        self.assertEqual(
            dashboard_public_state(dashboard_task(TaskStatus.CANCELLED)),
            "CANCELLED",
        )

    def test_aggregate_counts_reuse_certificate_items_and_classify_active(self) -> None:
        reports = MagicMock()
        reports.list_report.side_effect = [
            SimpleNamespace(
                items=[
                    {
                        "docente_status": "SUBMETIDO",
                        "institutional_status": "AGUARDANDO_CONFIRMACAO_IDUFF",
                    },
                    {
                        "docente_status": "RECUSADO",
                        "institutional_status": "SEM_ENCAMINHAMENTO_INSTITUCIONAL",
                    },
                    {
                        "docente_status": "DUPLICADO",
                        "institutional_status": "AGUARDANDO_CONFIRMACAO_IDUFF",
                    },
                    {
                        "docente_status": "ARQUIVADO",
                        "institutional_status": "CONFIRMADO_ACADEMICAMENTE",
                    },
                ],
                has_more=False,
                next_cursor=None,
            ),
            SimpleNamespace(
                items=[{"docente_status": "RECUSADO"}],
                has_more=False,
                next_cursor=None,
            ),
        ]
        service = AcademicDashboardService("", reports)

        counts, states, limitations = service._certificate_counts(
            account(),
            ("course-1",),
            {
                "course_id": "course-1",
                "reference_semester": "2026.1",
                "grade_id": "grade-1",
                "rule_version_id": "rule-1",
            },
            datetime(2026, 10, 14, 12, 0, tzinfo=UTC),
        )

        self.assertEqual(
            counts,
            {"active": 2, "pending": 1, "awaiting": 2, "rejected": 1},
        )
        self.assertEqual(set(states.values()), {"COMPLETE"})
        self.assertEqual(limitations, [])
        self.assertEqual(reports.list_report.call_count, 2)
        self.assertEqual(
            reports.list_report.call_args_list[0].args[2]["_rule_version_id"],
            "rule-1",
        )

    def test_unknown_source_state_makes_affected_metrics_inconclusive(self) -> None:
        reports = MagicMock()
        reports.list_report.side_effect = [
            SimpleNamespace(
                items=[
                    {
                        "docente_status": "FUTURE_STATE",
                        "institutional_status": "FUTURE_AXIS",
                    }
                ],
                has_more=False,
                next_cursor=None,
            ),
            SimpleNamespace(items=[], has_more=False, next_cursor=None),
        ]
        service = AcademicDashboardService("", reports)

        _, states, limitations = service._certificate_counts(
            account(),
            ("course-1",),
            {
                "course_id": None,
                "reference_semester": None,
                "grade_id": None,
                "rule_version_id": None,
            },
            datetime(2026, 10, 14, 12, 0, tzinfo=UTC),
        )

        self.assertEqual(states["active"], "INCONCLUSIVE")
        self.assertEqual(states["pending"], "INCONCLUSIVE")
        self.assertEqual(states["rejected"], "INCONCLUSIVE")
        self.assertEqual(states["awaiting"], "INCONCLUSIVE")
        self.assertEqual(
            {item["code"] for item in limitations},
            {"UNKNOWN_DOCENTE_STATUS", "UNKNOWN_INSTITUTIONAL_STATUS"},
        )

    def test_dashboard_metric_order_and_reference_are_stable(self) -> None:
        service = AcademicDashboardService("", MagicMock())
        service._rule_context = MagicMock(  # type: ignore[method-assign]
            return_value=[
                {
                    "version_id": "rule-1",
                    "checksum": "a" * 64,
                    "context_kind": "TARGET",
                }
            ]
        )
        reference = datetime(2026, 10, 14, 12, 0, tzinfo=UTC)
        envelope = service._envelope(
            "STUDENT",
            {"reference_semester": "2026.1"},
            ("course-1",),
            reference,
            [
                service._metric("MISSING_HOURS", "Faltante", "HOURS", 10),
                service._metric("REQUIRED_HOURS", "Exigida", "HOURS", 100),
                service._metric("APPROVED_HOURS", "Aprovada", "HOURS", 90),
            ],
            [],
            [],
        )
        self.assertEqual(
            [metric["key"] for metric in envelope["metrics"]],
            ["REQUIRED_HOURS", "APPROVED_HOURS", "MISSING_HOURS"],
        )
        self.assertEqual(envelope["reference_at"], "2026-10-14T12:00:00Z")
        self.assertEqual(
            envelope["query_definition"]["reference_at"],
            envelope["reference_at"],
        )

    def test_dashboard_drill_down_targets_human_report_screen(self) -> None:
        reports = MagicMock()
        reports.capabilities.return_value = frozenset(
            {Capability.VIEW_OPERATIONAL_REPORTS}
        )
        reports.list_report.side_effect = [
            SimpleNamespace(items=[], has_more=False, next_cursor=None),
            SimpleNamespace(items=[], has_more=False, next_cursor=None),
        ]
        reports.low_workload_students.return_value = SimpleNamespace(
            items=[], has_more=False, next_cursor=None
        )
        reports.hours_by_category.return_value = SimpleNamespace(
            items=[], has_more=False, next_cursor=None
        )
        service = AcademicDashboardService("", reports)
        service._rule_context = MagicMock(  # type: ignore[method-assign]
            return_value=[
                {
                    "version_id": "rule-1",
                    "checksum": "a" * 64,
                    "context_kind": "TARGET",
                }
            ]
        )

        envelope = service._aggregate(
            account(),
            "VALIDATOR",
            {
                "course_id": "course-1",
                "reference_semester": None,
                "grade_id": None,
                "rule_version_id": None,
            },
            ("course-1",),
            datetime(2026, 10, 14, 12, 0, tzinfo=UTC),
        )

        pending = next(
            metric for metric in envelope["metrics"] if metric["key"] == "PENDING_VALIDATION"
        )
        self.assertEqual(
            pending["drill_down"]["href"],
            "/validador?report=pending-validation&course_id=course-1#academic-operational-reports-title",
        )

    def test_dashboard_export_is_rejected_before_persistence(self) -> None:
        service = ReportJobService("", None, None, None)  # type: ignore[arg-type]
        with self.assertRaises(ReportJobError) as failure:
            service.create(
                account(),
                report_type="VALIDATOR_DASHBOARD",
                filters={},
                idempotency_key="idem-12345678",
                export=True,
            )
        self.assertEqual(failure.exception.code, "DASHBOARD_EXPORT_NOT_ALLOWED")
        self.assertEqual(failure.exception.status, 422)

    def test_dashboard_worker_reauthorizes_with_dashboard_capability(self) -> None:
        actor = account()
        reports = MagicMock()
        reports.capabilities.return_value = frozenset({Capability.VIEW_DASHBOARDS})
        reports.authorize.return_value = ("course-1", "course-2", "course-3")
        accounts = MagicMock()
        accounts.get.return_value = actor
        service = ReportJobService("", reports, accounts, MagicMock())
        task = dashboard_task(TaskStatus.RUNNING)
        service._record = MagicMock(  # type: ignore[method-assign]
            return_value={
                "report_type": "VALIDATOR_DASHBOARD",
                "requested_by_user_id": actor.user_id,
                "course_ids": ["course-1", "course-2"],
                "normalized_filters": {
                    "course_id": None,
                    "reference_semester": None,
                    "grade_id": None,
                    "rule_version_id": None,
                },
                "resource_id": "execution-1",
            }
        )
        service._reset_incomplete_snapshot = MagicMock()  # type: ignore[method-assign]
        service._execute_snapshot = MagicMock(return_value=True)  # type: ignore[method-assign]
        service._audit_system = MagicMock()  # type: ignore[method-assign]

        self.assertTrue(service.execute(task))
        reports.authorize.assert_called_once_with(
            actor,
            Capability.VIEW_DASHBOARDS,
            course_id=None,
        )

    def test_retry_scheduled_is_queued_with_retry_metadata(self) -> None:
        service = ReportJobService("", MagicMock(), MagicMock(), MagicMock())
        task = dashboard_task(
            TaskStatus.RETRY_SCHEDULED,
            attempt_count=1,
            max_attempts=3,
        )

        payload = service.task_payload(task)

        self.assertEqual(payload["state"], "QUEUED")
        self.assertEqual(
            payload["retry"],
            {
                "scheduled": True,
                "attempt_count": 1,
                "max_attempts": 3,
                "next_attempt_at": task.next_attempt_at.isoformat().replace(
                    "+00:00", "Z"
                ),
            },
        )


class _DashboardServiceFake:
    def resolve_scope(self, actor, *, dashboard_type, filters):
        return filters, ("course-1", "course-2")

    def requires_async(self, dashboard_type, scope):
        return True


class _JobsFake:
    def __init__(self) -> None:
        self.created = None

    def create(self, actor, **kwargs):
        self.created = kwargs
        return SimpleNamespace(task=dashboard_task(), replay=False)

    def dashboard_request_payload(self, task, actor):
        return {
            "dashboard_type": "VALIDATOR",
            "reference_at": "2026-10-14T12:00:00Z",
            "query_definition": {
                "filters": {},
                "scope_type": "MULTI_COURSE",
                "course_ids": ["course-1", "course-2"],
                "reference_at": "2026-10-14T12:00:00Z",
            },
            "task_id": task.task_id,
            "correlation_id": task.correlation_id,
            "state": "QUEUED",
            "progress": {"current": 0, "total": None, "unit": "ROWS"},
            "failure": None,
            "reason": None,
            "task": {"task_id": task.task_id, "status": "QUEUED"},
        }


class DashboardApiUnitTests(unittest.TestCase):
    def test_multicourse_dashboard_returns_typed_202_and_requires_idempotency(self) -> None:
        app = FastAPI()
        app.include_router(router)
        dashboard = _DashboardServiceFake()
        jobs = _JobsFake()
        app.dependency_overrides[get_current_account] = lambda: account()
        app.dependency_overrides[get_dashboard_service] = lambda: dashboard
        app.dependency_overrides[get_report_job_service] = lambda: jobs

        with TestClient(app) as client:
            missing = client.get("/academic/validator-dashboard")
            accepted = client.get(
                "/academic/validator-dashboard",
                headers={"Idempotency-Key": "idem-12345678"},
            )

        self.assertEqual(missing.status_code, 428)
        self.assertEqual(missing.json()["detail"]["code"], "PRECONDITION_REQUIRED")
        self.assertEqual(accepted.status_code, 202)
        self.assertEqual(accepted.headers["cache-control"], "no-store")
        self.assertEqual(accepted.json()["state"], "QUEUED")
        self.assertEqual(accepted.json()["task_id"], "task-1")
        self.assertEqual(jobs.created["report_type"], "VALIDATOR_DASHBOARD")


if __name__ == "__main__":
    unittest.main()
