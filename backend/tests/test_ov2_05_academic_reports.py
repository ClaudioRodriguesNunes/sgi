from __future__ import annotations

import base64
import hashlib
import hmac
import json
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
    InvalidReportQueryError,
    ReportAuthorizationError,
    ReportPage,
    ReportResourceNotFoundError,
    _CURSOR_KEY,
    _strict_report_cursor,
    decode_cursor,
    encode_cursor,
)


def _account(profile: UserProfile = UserProfile.VALIDADOR) -> UserAccount:
    now = datetime.now(UTC)
    return UserAccount(
        user_id="actor-ov2-05",
        name="Pessoa OV2-05",
        email="ov2-05@example.invalid",
        profile=profile,
        password_hash="unused",
        status=AccountStatus.ATIVA,
        active=True,
        created_at=now,
        updated_at=now,
    )


class _AggregateRepositorySpy:
    def __init__(self) -> None:
        self.authorizations: list[str] = []
        self.calls: list[tuple[str, dict[str, object]]] = []

    def authorize_operational_aggregate(self, account, *, course_id: str):
        self.authorizations.append(course_id)
        if account.profile is UserProfile.ALUNO:
            raise ReportAuthorizationError("perfil negado")
        return (course_id,)

    def operational_report_courses(self, account):
        if account.profile is UserProfile.ALUNO:
            raise ReportAuthorizationError("perfil negado")
        return [{"course_id": "course-1", "code": "CC", "name": "Computação", "active": True}]

    @staticmethod
    def _page(report_type: str, item: dict[str, object], filters: dict[str, object]) -> ReportPage:
        return ReportPage(
            items=[item], page_size=25, has_more=False, next_cursor=None,
            reference_at=datetime(2026, 10, 9, 12, 0, tzinfo=UTC), filters=filters,
            order=["stable:asc"], report_type=report_type,
            metric_name=("BELOW_EXPECTED_STUDENTS" if report_type == "LOW_WORKLOAD_STUDENTS" else "APPROVED_HOURS"),
            metric_unit=("STUDENTS" if report_type == "LOW_WORKLOAD_STUDENTS" else "HOURS"),
            metric_value=(1 if report_type == "LOW_WORKLOAD_STUDENTS" else 10),
        )

    def low_workload_students(self, account, *, filters, course_ids, page_size, cursor):
        self.calls.append(("LOW_WORKLOAD_STUDENTS", filters))
        checksum = "a" * 64
        return self._page("LOW_WORKLOAD_STUDENTS", {
            "student": {"user_id": "student-1", "name": "Ana", "enrollment": "1"},
            "course": {"course_id": "course-1", "code": "CC", "name": "Computação"},
            "grade": {"grade_id": "grade-1", "name": "2026"},
            "target_rule": {"version_id": "rule-1", "version_number": 1, "checksum": checksum},
            "contributing_rule_versions": [],
            "criterion": {"basis": "APPROVED_HOURS", "minimum_required_hours": 40, "observed_approved_hours": 10, "missing_hours": 30},
            "totals": {"declared_hours": 20, "calculated_hours": 15, "approved_hours": 10},
            "classification": "BELOW_EXPECTED", "limitations": [],
        }, filters)

    def hours_by_category(self, account, *, filters, course_ids, page_size, cursor):
        self.calls.append(("HOURS_BY_CATEGORY", filters))
        checksum = "b" * 64
        return self._page("HOURS_BY_CATEGORY", {
            "group_key": {"course_id": "course-1", "grade_id": "grade-1", "rule_version_id": "rule-1", "category_id": "cat-1", "subcategory_id": None},
            "course": {"course_id": "course-1", "code": "CC", "name": "Computação"},
            "grade": {"grade_id": "grade-1", "name": "2026"},
            "rule_snapshot": {"version_id": "rule-1", "version_number": 1, "checksum": checksum},
            "category": {"category_id": "cat-1", "name": "Pesquisa", "label_source": "SNAPSHOT"},
            "subcategory": None, "classification_status": "UNCHANGED", "calculation_status": "COMPLETE",
            "totals": {"declared_hours": 20, "calculated_hours": 15, "approved_hours": 10},
            "contributions_count": 1, "limitations": [],
        }, filters)


class OV205AcademicReportsApiTests(unittest.TestCase):
    def _client(self, repository: _AggregateRepositorySpy, profile: UserProfile = UserProfile.VALIDADOR) -> TestClient:
        app = FastAPI()
        app.include_router(router)
        app.dependency_overrides[get_current_account] = lambda: _account(profile)
        app.dependency_overrides[get_reports_repository] = lambda: repository
        return TestClient(app)

    def test_both_contracts_have_explicit_stable_envelopes_and_normalized_filters(self) -> None:
        repository = _AggregateRepositorySpy()
        with self._client(repository) as client:
            low = client.get("/academic/reports/low-workload-students", params={"course_id": " course-1 ", "q": " Ana "})
            grouped = client.get("/academic/reports/hours-by-category", params={"course_id": "course-1", "category_id": "cat-1"})
        self.assertEqual(low.status_code, 200, low.text)
        self.assertEqual(grouped.status_code, 200, grouped.text)
        self.assertEqual(low.headers["cache-control"], "no-store")
        self.assertEqual(grouped.headers["cache-control"], "no-store")
        self.assertEqual(set(low.json()), {"items", "page", "query_definition", "metric"})
        self.assertEqual(set(grouped.json()), {"items", "page", "query_definition", "metric"})
        self.assertEqual(repository.authorizations, ["course-1", "course-1"])
        self.assertEqual(repository.calls[0][1]["q"], "Ana")
        self.assertEqual(repository.calls[1][1]["category_id"], "cat-1")

    def test_course_is_required_before_authorization_or_repository_query(self) -> None:
        repository = _AggregateRepositorySpy()
        with self._client(repository) as client:
            response = client.get("/academic/reports/low-workload-students")
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertEqual(response.json()["detail"]["code"], "INVALID_QUERY")
        self.assertEqual(repository.authorizations, [])
        self.assertEqual(repository.calls, [])

    def test_authorized_course_source_uses_operational_report_authorization(self) -> None:
        repository = _AggregateRepositorySpy()
        with self._client(repository) as client:
            response = client.get("/academic/reports/authorized-courses")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertEqual(response.json(), [{
            "course_id": "course-1", "code": "CC", "name": "Computação", "active": True,
        }])

    def test_student_profile_is_denied_even_if_the_route_dependency_is_authenticated(self) -> None:
        repository = _AggregateRepositorySpy()
        with self._client(repository, UserProfile.ALUNO) as client:
            response = client.get("/academic/reports/hours-by-category", params={"course_id": "course-1"})
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertEqual(repository.calls, [])

    def test_unexpected_failure_is_redacted_and_keeps_correlation_shape(self) -> None:
        class FailingRepository(_AggregateRepositorySpy):
            def low_workload_students(self, *args, **kwargs):
                raise RuntimeError("SELECT secret FROM table AT postgresql://user:password@host/db")

        repository = FailingRepository()
        with self._client(repository) as client:
            response = client.get("/academic/reports/low-workload-students", params={"course_id": "course-1"})
        self.assertEqual(response.status_code, 500)
        self.assertEqual(response.headers["cache-control"], "no-store")
        detail = response.json()["detail"]
        self.assertEqual(detail["code"], "REPORT_QUERY_FAILED")
        self.assertIn("correlation_id", detail)
        self.assertNotIn("SELECT", response.text)
        self.assertNotIn("postgresql://", response.text)

    def test_openapi_exposes_response_models_for_both_new_routes(self) -> None:
        repository = _AggregateRepositorySpy()
        with self._client(repository) as client:
            schema = client.get("/openapi.json").json()
        paths = schema["paths"]
        for path in ("/academic/reports/low-workload-students", "/academic/reports/hours-by-category"):
            success = paths[path]["get"]["responses"]["200"]["content"]["application/json"]["schema"]
            self.assertIn("$ref", success)


class OV205CursorAndAuthorizationUnitTests(unittest.TestCase):
    def test_cursor_codec_reads_legacy_binary_separator_without_ambiguity(self) -> None:
        payload = {"legacy": True, "last": ["2026-10-09T12:00:00Z", "certificate-1"]}
        raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode()
        signature = hmac.new(_CURSOR_KEY, raw, hashlib.sha256).digest()
        legacy = base64.urlsafe_b64encode(raw + b"." + signature).decode().rstrip("=")
        self.assertEqual(decode_cursor(legacy), payload)

    def test_cursor_rejects_missing_extra_wrong_typed_and_cross_report_keys(self) -> None:
        account = _account()
        filters = {"course_id": "course-1", "page_size": 25}
        base = {
            "actor": account.user_id, "report_type": "HOURS_BY_CATEGORY", "filters": filters,
            "course_ids": ["course-1"], "reference_at": "2026-10-09T12:00:00Z",
            "key_schema": "HOURS_BY_CATEGORY:v1",
            "last_key": {"course_id": "course-1", "grade_id": None},
        }
        key_fields = (("course_id", str), ("grade_id", (str, type(None))))
        reference_at, key = _strict_report_cursor(encode_cursor(base), account=account, report_type="HOURS_BY_CATEGORY", filters=filters, course_ids=("course-1",), key_fields=key_fields)
        self.assertEqual(reference_at, datetime(2026, 10, 9, 12, 0, tzinfo=UTC))
        self.assertEqual(key, base["last_key"])
        invalid_payloads = [
            {**base, "extra": True},
            {**base, "last_key": {"course_id": "course-1"}},
            {**base, "last_key": {"course_id": "course-1", "grade_id": 7}},
            {**base, "report_type": "LOW_WORKLOAD_STUDENTS"},
        ]
        for payload in invalid_payloads:
            with self.subTest(payload=payload), self.assertRaises(InvalidReportQueryError) as raised:
                _strict_report_cursor(encode_cursor(payload), account=account, report_type="HOURS_BY_CATEGORY", filters=filters, course_ids=("course-1",), key_fields=key_fields)
            self.assertEqual(raised.exception.code, "INVALID_CURSOR")

    def test_student_is_rejected_before_capability_or_scope_database_reads(self) -> None:
        class NoDatabaseRepository(AcademicReportsRepository):
            def capabilities(self, user_id: str):
                raise AssertionError("capability query must not run")

        repository = NoDatabaseRepository("postgresql://unused")
        with self.assertRaises(ReportAuthorizationError):
            repository.authorize_operational_aggregate(_account(UserProfile.ALUNO), course_id="course-1")

    def test_validator_and_admin_scope_matrix_is_default_deny(self) -> None:
        class ScopedRepository(AcademicReportsRepository):
            def capabilities(self, user_id: str):
                return frozenset({Capability.VIEW_OPERATIONAL_REPORTS})

            def validator_course_ids(self, user_id: str):
                return ("course-1",)

            def active_course_ids(self):
                return ("course-1",)

        repository = ScopedRepository("postgresql://unused")
        self.assertEqual(repository.authorize_operational_aggregate(_account(UserProfile.VALIDADOR), course_id="course-1"), ("course-1",))
        self.assertEqual(repository.authorize_operational_aggregate(_account(UserProfile.ADMINISTRADOR), course_id="course-1"), ("course-1",))
        with self.assertRaises(ReportAuthorizationError):
            repository.authorize_operational_aggregate(_account(UserProfile.VALIDADOR), course_id="course-outside")
        with self.assertRaises(ReportResourceNotFoundError):
            repository.authorize_operational_aggregate(_account(UserProfile.ADMINISTRADOR), course_id="course-inactive")

    def test_hours_group_mapping_applies_legacy_precedence_and_catalog_fallback(self) -> None:
        row = {
            "course_id": "course-1", "course_code": "CC", "course_name": "Computação",
            "grade_id": "grade-1", "grade_name": "Grade 2026",
            "rule_version_id": "rule-1", "version_number": 1, "rule_checksum": "c" * 64,
            "category_id": "cat-final", "subcategory_id": None,
            "contributions_count": 2, "declared_hours": 30, "calculated_hours": None,
            "approved_hours": 12, "has_legacy": True, "has_changed": True,
            "checksum_count": 1, "category_name_count": 0,
            "snapshot_category_name": None, "catalog_category_name": "Categoria final",
            "subcategory_name_count": 0, "snapshot_subcategory_name": None,
            "catalog_subcategory_name": None,
        }
        item = AcademicReportsRepository._hours_by_category_item(row)
        self.assertEqual(item["classification_status"], "LEGACY_INCONCLUSIVE")
        self.assertEqual(item["calculation_status"], "INCONCLUSIVE")
        self.assertEqual(item["category"], {"category_id": "cat-final", "name": "Categoria final", "label_source": "CURRENT_CATALOG"})
        self.assertEqual([entry["code"] for entry in item["limitations"]], ["LEGACY_SNAPSHOT_INCOMPLETE", "CHANGED_BY_DOCENTE"])

    def test_low_workload_mapping_preserves_historical_versions_and_three_hour_semantics(self) -> None:
        row = {
            "student_id": "student-1", "name": "Ana", "enrollment": "1",
            "course_id": "course-1", "course_code": "CC", "course_name": "Computação",
            "grade_id": "grade-1", "grade_name": "Grade 2026",
            "target_count": 1, "rule_version_id": "target-rule", "version_number": 3,
            "checksum": "d" * 64, "minimum_count": 1, "minimum_valid_count": 1,
            "minimum_required_hours": 40, "declared_hours": 30, "calculated_hours": 24,
            "approved_hours": 18, "missing_hours": 22, "snapshots_complete": True,
            "contributing_versions": [
                {"version_id": "historic-rule-1", "checksum": "a" * 64},
                {"version_id": "historic-rule-2", "checksum": "b" * 64},
            ],
            "classification": "BELOW_EXPECTED",
        }
        item = AcademicReportsRepository._low_workload_item(row)
        self.assertEqual(item["criterion"]["basis"], "APPROVED_HOURS")
        self.assertEqual(item["criterion"]["missing_hours"], 22)
        self.assertEqual(item["totals"], {"declared_hours": 30, "calculated_hours": 24, "approved_hours": 18})
        self.assertEqual([version["version_id"] for version in item["contributing_rule_versions"]], ["historic-rule-1", "historic-rule-2"])


if __name__ == "__main__":
    unittest.main()
