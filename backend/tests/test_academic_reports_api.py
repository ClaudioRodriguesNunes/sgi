from __future__ import annotations

import unittest
from datetime import UTC, datetime

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.app.api.academic_reports import get_reports_repository, router
from backend.app.api.auth import get_current_account
from backend.app.domain.accounts import AccountStatus, UserAccount, UserProfile
from backend.app.domain.authorization import Capability
from backend.app.services.academic_reports import (
    AcademicReportsRepository,
    ReportAuthorizationError,
    ReportPage,
)


def _account(profile: UserProfile = UserProfile.VALIDADOR) -> UserAccount:
    now = datetime.now(UTC)
    return UserAccount(
        user_id="actor-1",
        name="Pessoa de Teste",
        email="actor@example.test",
        profile=profile,
        password_hash="unused",
        status=AccountStatus.ATIVA,
        active=True,
        created_at=now,
        updated_at=now,
    )


class _ReportsRepositorySpy:
    def __init__(self, *, denied: bool = False) -> None:
        self.denied = denied
        self.authorization_calls: list[tuple[Capability, str | None, str | None]] = []
        self.report_calls: list[tuple[str, tuple[str, ...]]] = []

    def authorize(
        self,
        account: UserAccount,
        capability: Capability,
        *,
        course_id: str | None = None,
        ownership_user_id: str | None = None,
    ) -> tuple[str, ...]:
        self.authorization_calls.append((capability, course_id, ownership_user_id))
        if self.denied:
            raise ReportAuthorizationError("Capacidade explícita ausente.")
        return (course_id or "course-1",)

    def authorize_history(self, account: UserAccount) -> tuple[str, ...]:
        return self.authorize(
            account,
            Capability.VIEW_DASHBOARDS,
            ownership_user_id=account.user_id,
        )

    @staticmethod
    def _page(report_type: str) -> ReportPage:
        return ReportPage(
            items=[
                {
                    "certificate_id": "certificate-1",
                    "course": {"course_id": "course-1"},
                    "docente_status": "SUBMETIDO",
                    "institutional_status": "SEM_ENCAMINHAMENTO_INSTITUCIONAL",
                    "_private": "must-not-leak",
                }
            ],
            page_size=25,
            has_more=False,
            next_cursor=None,
            reference_at=datetime(2026, 10, 8, tzinfo=UTC),
            filters={"page_size": 25},
            order=["submitted_at:asc", "certificate_id:asc"],
            report_type=report_type,
            metric_name="PAGE_ITEMS",
            metric_unit="CERTIFICATES",
            metric_value=1,
        )

    def list_history(self, *args, **kwargs) -> ReportPage:
        return self._page("STUDENT_CERTIFICATE_HISTORY")

    def list_context(self, *args, **kwargs):
        current = {
            "certificate_id": "certificate-1",
            "student": {"user_id": "student-1"},
            "course": {"course_id": "course-1"},
        }
        return current, self._page("VALIDATOR_STUDENT_CONTEXT")

    def list_report(
        self,
        account: UserAccount,
        report_type: str,
        filters: dict[str, object],
        course_ids: tuple[str, ...],
        page_size: int,
        cursor: str | None,
        order: list[str],
        *,
        rejected: bool = False,
    ) -> ReportPage:
        self.report_calls.append((report_type, course_ids))
        return self._page(report_type)

    def directory(self, *args, **kwargs) -> ReportPage:
        return self._page("STUDENT_HOURS_DIRECTORY")

    def hours(self, *args, report_type: str = "STUDENT_HOURS", **kwargs):
        return {
            "student": {"user_id": kwargs["student_id"]},
            "course": {"course_id": kwargs["course_id"]},
            "totals": {"declared_hours": 12, "calculated_hours": 12, "approved_hours": 0},
            "items": [],
            "page": {"page_size": 25, "has_more": False, "next_cursor": None},
            "query_definition": {"report_type": report_type},
        }

    def operational_report_course_grades(self, account: UserAccount):
        return [{"course_id": "course-1", "code": "C1", "name": "Curso 1", "grades": [{"grade_id": "grade-1", "name": "Grade 1"}]}]

    def compare_courses(self, account: UserAccount, *, selections, filters):
        self.report_calls.append(("COURSE_GRADE_COMPARISON", tuple(item["course_id"] for item in selections)))
        return {
            "sides": [],
            "filters": filters,
            "query_definition": {
                "report_type": "COURSE_GRADE_COMPARISON",
                "filters": filters,
                "order": ["course_id:asc"],
                "reference_at": "2026-10-19T00:00:00Z",
            },
            "correlation_id": "corr-1",
        }


class AcademicReportsApiTests(unittest.TestCase):
    def _client(
        self,
        repository: _ReportsRepositorySpy,
        *,
        profile: UserProfile = UserProfile.VALIDADOR,
    ) -> TestClient:
        app = FastAPI()
        app.include_router(router)
        app.dependency_overrides[get_current_account] = lambda: _account(profile)
        app.dependency_overrides[get_reports_repository] = lambda: repository
        return TestClient(app)

    def test_report_routes_share_safe_envelope_and_explicit_authorization(self) -> None:
        repository = _ReportsRepositorySpy()
        with self._client(repository) as client:
            responses = {
                "history": client.get("/academic/certificates/history"),
                "context": client.get(
                    "/academic/validator-certificates/certificate-1/student-context"
                ),
                "pending": client.get("/academic/reports/pending-validation"),
                "iduff": client.get("/academic/reports/awaiting-iduff"),
                "rejected": client.get("/academic/reports/rejected-certificates"),
                "students": client.get("/academic/reports/students"),
                "hours": client.get(
                    "/academic/reports/students/student-1/hours",
                    params={"course_id": "course-1"},
                ),
            }

        for name, response in responses.items():
            with self.subTest(route=name):
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(response.headers["cache-control"], "no-store")
                self.assertNotIn("must-not-leak", response.text)

        for name in ("history", "pending", "iduff", "rejected", "students"):
            payload = responses[name].json()
            self.assertEqual(
                set(payload),
                {"items", "page", "query_definition", "metric"},
            )
        self.assertEqual(
            [call[0] for call in repository.report_calls],
            ["PENDING_VALIDATION", "AWAITING_IDUFF", "REJECTED_CERTIFICATES"],
        )
        self.assertIn(
            (Capability.VIEW_DASHBOARDS, None, "actor-1"),
            repository.authorization_calls,
        )
        self.assertGreaterEqual(
            sum(
                capability is Capability.VIEW_OPERATIONAL_REPORTS
                for capability, _course, _owner in repository.authorization_calls
            ),
            5,
        )

    def test_report_route_denies_without_capability_using_safe_error(self) -> None:
        repository = _ReportsRepositorySpy(denied=True)
        with self._client(repository) as client:
            response = client.get("/academic/reports/pending-validation")

        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()["detail"]["code"], "CAPABILITY_REQUIRED")
        self.assertEqual(response.json()["detail"]["field_errors"], [])
        self.assertNotIn("sql", response.text.lower())
        self.assertNotIn("dsn", response.text.lower())

    def test_unexpected_report_failure_is_redacted(self) -> None:
        repository = _ReportsRepositorySpy()

        def fail(*args, **kwargs):
            raise RuntimeError("SQL relation sgi_private_table does not exist")

        repository.list_report = fail  # type: ignore[method-assign]
        with self._client(repository) as client:
            response = client.get("/academic/reports/pending-validation")

        self.assertEqual(response.status_code, 500)
        self.assertEqual(response.json()["detail"]["code"], "REPORT_QUERY_FAILED")
        self.assertEqual(
            response.json()["detail"]["message"],
            "Não foi possível concluir a consulta.",
        )
        self.assertNotIn("sql", response.text.lower())
        self.assertNotIn("sgi_private_table", response.text)

    def test_own_hours_uses_ownership_and_report_capability(self) -> None:
        repository = _ReportsRepositorySpy()
        with self._client(repository, profile=UserProfile.ALUNO) as client:
            response = client.get("/academic/reports/me/hours")

        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn(
            (Capability.VIEW_OPERATIONAL_REPORTS, None, "actor-1"),
            repository.authorization_calls,
        )
        self.assertEqual(response.json()["student"]["user_id"], "actor-1")
        self.assertEqual(
            response.json()["query_definition"]["report_type"],
            "STUDENT_HOURS_SELF",
        )

    def test_course_comparison_route_forwards_explicit_selections_and_filters(self) -> None:
        repository = _ReportsRepositorySpy()
        with self._client(repository) as client:
            response = client.post(
                "/academic/reports/course-comparison",
                json={
                    "selections": [
                        {"course_id": "course-1", "grade_id": "grade-1"},
                        {"course_id": "course-2", "grade_id": "grade-2"},
                    ],
                    "reference_semester": "2026.1",
                    "rule_version_id": "rule-1",
                },
            )

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertEqual(repository.report_calls[-1], ("COURSE_GRADE_COMPARISON", ("course-1", "course-2")))
        self.assertEqual(response.json()["filters"]["reference_semester"], "2026.1")

    def test_comparison_rejects_duplicate_selection_before_authorization(self) -> None:
        repository = AcademicReportsRepository("unused")
        repository.authorize = lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("authorization must follow input validation"))  # type: ignore[method-assign]

        with self.assertRaises(ValueError):
            repository.compare_courses(
                _account(),
                selections=[
                    {"course_id": "course-1", "grade_id": "grade-1"},
                    {"course_id": "course-1", "grade_id": "grade-1"},
                ],
                filters={},
            )


class AcademicReportsRepositoryTests(unittest.TestCase):
    def test_hours_transforms_non_empty_rows_before_calculating_summary(self) -> None:
        reference_at = datetime(2026, 10, 8, tzinfo=UTC)
        source_item = {
            "certificate_id": "certificate-1",
            "current_revision_id": "revision-1",
            "student": {
                "user_id": "actor-1",
                "name": "Pessoa de Teste",
                "enrollment": "OV204AJ012026",
            },
            "course": {
                "course_id": "course-1",
                "code": "CCOMP",
                "name": "Ciência da Computação",
            },
            "category": {
                "category_id": "AC_NOVA_01",
                "nature": "AC",
                "subtype": None,
            },
            "declared_hours": 2,
            "docente_status": "SUBMETIDO",
            "institutional_status": "SEM_ENCAMINHAMENTO_INSTITUCIONAL",
            "submitted_at": "2026-10-08T21:00:00Z",
            "_academic_calculation_snapshot": {"calculated_hours": 2},
            "_homologated_hours": 0,
            "_academic_rule_version_id": "rule-version-1",
            "_academic_rule_checksum": "a" * 64,
        }
        page = ReportPage(
            items=[source_item],
            page_size=25,
            has_more=False,
            next_cursor=None,
            reference_at=reference_at,
            filters={"page_size": 25},
            order=["submitted_at:desc", "certificate_id:desc"],
            report_type="STUDENT_HOURS_SELF",
            metric_name="PAGE_ITEMS",
            metric_unit="CERTIFICATES",
            metric_value=1,
        )
        repository = AcademicReportsRepository("unused")
        repository._rows = lambda **_kwargs: page  # type: ignore[method-assign]

        result = repository.hours(
            _account(UserProfile.ALUNO),
            student_id="actor-1",
            course_id="course-1",
            filters={"page_size": 25},
            course_ids=("course-1",),
            page_size=25,
            cursor=None,
            report_type="STUDENT_HOURS_SELF",
        )

        self.assertEqual(result["summary"]["declared_hours"], 2)
        self.assertEqual(result["summary"]["calculated_hours"], 2)
        self.assertEqual(result["summary"]["approved_hours"], 0)
        self.assertEqual(result["items"][0]["revision_id"], "revision-1")


if __name__ == "__main__":
    unittest.main()
