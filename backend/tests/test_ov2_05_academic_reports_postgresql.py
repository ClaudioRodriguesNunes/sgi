from __future__ import annotations

import os
import unittest
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from uuid import uuid4

import psycopg
from fastapi.testclient import TestClient

from backend.app.api.auth import get_current_account
from backend.app.domain.accounts import AccountStatus, UserAccount, UserProfile
from backend.app.main import create_app
from backend.app.services.academic_reports import AcademicReportsRepository
from backend.tests.migration_support import (
    apply_migrations,
    ensure_synthetic_rule_versions,
    reset_reference_seed,
)
from backend.tests.postgres_support import PostgresTestCluster


class _CapturedCursor:
    def __init__(self, cursor, captures: list[tuple[str, dict]]) -> None:
        self._cursor = cursor
        self._captures = captures

    def __enter__(self):
        self._cursor.__enter__()
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        return self._cursor.__exit__(exc_type, exc_value, traceback)

    def execute(self, query, params=None, **kwargs):
        self._captures.append((str(query), dict(params or {})))
        self._cursor.execute(query, params, **kwargs)
        return self

    def __getattr__(self, name):
        return getattr(self._cursor, name)


class _CapturedConnection:
    def __init__(self, connection, captures: list[tuple[str, dict]]) -> None:
        self._connection = connection
        self._captures = captures

    def __enter__(self):
        self._connection.__enter__()
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        return self._connection.__exit__(exc_type, exc_value, traceback)

    def cursor(self, *args, **kwargs):
        return _CapturedCursor(self._connection.cursor(*args, **kwargs), self._captures)

    def __getattr__(self, name):
        return getattr(self._connection, name)


@contextmanager
def _capture_repository_queries():
    original_connect = psycopg.connect
    captures: list[tuple[str, dict]] = []

    def connect(*args, **kwargs):
        return _CapturedConnection(original_connect(*args, **kwargs), captures)

    psycopg.connect = connect
    try:
        yield captures
    finally:
        psycopg.connect = original_connect


class OV205AcademicReportsPostgresTests(unittest.TestCase):
    """Contract integration tests; their execution requires the authorized PostgreSQL preflight."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.cluster = PostgresTestCluster.start()
        apply_migrations(cls.cluster.dsn)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.cluster.stop()

    def setUp(self) -> None:
        reset_reference_seed(self.cluster.dsn)
        token = uuid4().hex
        self.token = token
        self.course_id = "curso-ciencia-computacao"
        self.validator_id = f"validator-ov205-{token}"
        with psycopg.connect(self.cluster.dsn) as connection:
            grade_rows = connection.execute(
                "SELECT grade_id FROM sgi_curriculum_grades WHERE course_id=%s AND active=TRUE ORDER BY grade_id",
                (self.course_id,),
            ).fetchall()
            self.grade_ids = tuple(str(row[0]) for row in grade_rows)
            self.assertGreaterEqual(len(self.grade_ids), 2)
            self.grade_id = self.grade_ids[0]
            connection.execute(
                """INSERT INTO sgi_user_accounts
                   (user_id,name,email,profile,password_hash,status,active,created_at,updated_at)
                   VALUES (%s,'Validador OV2-05',%s,'VALIDADOR','unused','ATIVA',TRUE,NOW(),NOW())""",
                (self.validator_id, f"validator.{token}@example.invalid"),
            )
            connection.execute(
                """INSERT INTO sgi_user_capability_grants
                   (user_id,capability,active,granted_at,revoked_at,updated_at)
                   VALUES (%s,'VIEW_OPERATIONAL_REPORTS',TRUE,NOW(),NULL,NOW())""",
                (self.validator_id,),
            )
            connection.execute(
                """INSERT INTO sgi_validator_courses
                   (assignment_id,user_id,course_id,can_parameterize_rules,active,created_at,updated_at)
                   VALUES (%s,%s,%s,FALSE,TRUE,NOW(),NOW())""",
                (f"assignment-{token}", self.validator_id, self.course_id),
            )
            self.student_accounts: list[UserAccount] = []
            for position, (name, grade_id) in enumerate((
                ("Ana Sintética", self.grade_ids[0]),
                ("Bruna Sintética", self.grade_ids[0]),
                ("Carla Sintética", self.grade_ids[1]),
            ), start=1):
                student_id = f"student-ov205-{position}-{token}"
                connection.execute(
                    """INSERT INTO sgi_user_accounts
                       (user_id,name,email,profile,password_hash,status,active,created_at,updated_at)
                       VALUES (%s,%s,%s,'ALUNO','unused','ATIVA',TRUE,NOW(),NOW())""",
                    (student_id, name, f"student.{position}.{token}@id.uff.br"),
                )
                connection.execute(
                    """INSERT INTO sgi_academic_profiles
                       (profile_id,user_id,course_id,grade_id,enrollment,current_period,
                        academic_status,admission_year,created_at,updated_at)
                       VALUES (%s,%s,%s,%s,%s,1,'ATIVO',2026,NOW(),NOW())""",
                    (f"profile-{position}-{token}", student_id, self.course_id, grade_id, f"OV205{position}{token[:8]}"),
                )
                connection.execute(
                    """INSERT INTO sgi_user_capability_grants
                       (user_id,capability,active,granted_at,revoked_at,updated_at)
                       VALUES (%s,'SUBMIT_OWN_CERTIFICATES',TRUE,NOW(),NULL,NOW())""",
                    (student_id,),
                )
                now = datetime.now(UTC)
                self.student_accounts.append(UserAccount(
                    user_id=student_id, name=name,
                    email=f"student.{position}.{token}@id.uff.br",
                    profile=UserProfile.ALUNO, password_hash="unused",
                    status=AccountStatus.ATIVA, active=True,
                    created_at=now, updated_at=now,
                ))
            connection.commit()
        now = datetime.now(UTC)
        self.account = UserAccount(
            user_id=self.validator_id, name="Validador OV2-05",
            email=f"validator.{token}@example.invalid", profile=UserProfile.VALIDADOR,
            password_hash="unused", status=AccountStatus.ATIVA, active=True,
            created_at=now, updated_at=now,
        )
        self.repository = AcademicReportsRepository(self.cluster.dsn)

    def _measured_with_optional_plan(self, label: str, operation):
        if os.getenv("SGI_OV205_EXPLAIN") == "1":
            with _capture_repository_queries() as captures:
                started_at = perf_counter()
                result = operation()
                elapsed = perf_counter() - started_at
            self.assertEqual(len(captures), 1)
            query, params = captures[0]
            with psycopg.connect(self.cluster.dsn) as connection:
                plan_rows = connection.execute(
                    "EXPLAIN (ANALYZE, BUFFERS, FORMAT TEXT) " + query,
                    params,
                ).fetchall()
            print(f"OV2-05 {label} elapsed_seconds={elapsed:.6f}")
            print("\n".join(str(row[0]) for row in plan_rows))
        else:
            started_at = perf_counter()
            result = operation()
            elapsed = perf_counter() - started_at
        self.assertLess(elapsed, 5.0)
        return result

    def _seed_two_grade_grouped_contributions(self) -> tuple[str, str]:
        token = uuid4().hex[:12]
        category_id = f"OV205_SHARED_{token}"
        subcategory_id = f"OV205_SUB_{token}"
        with psycopg.connect(self.cluster.dsn) as connection:
            connection.execute(
                """INSERT INTO sgi_activity_categories
                   (course_id,category_id,name,nature,description,active,
                    requires_manual_review,created_at,updated_at,grade_id,
                    administrative_status)
                   VALUES (%s,%s,'Categoria sintética compartilhada','AC',
                           'Fixture OV2-05',TRUE,FALSE,NOW(),NOW(),NULL,'ACTIVE')""",
                (self.course_id, category_id),
            )
            connection.execute(
                """INSERT INTO sgi_activity_subcategories
                   (course_id,category_id,subcategory_id,name,description,active,
                    created_at,updated_at,grade_id,administrative_status)
                   VALUES (%s,%s,%s,'Subcategoria sintética compartilhada',
                           'Fixture OV2-05',TRUE,NOW(),NOW(),NULL,'ACTIVE')""",
                (self.course_id, category_id, subcategory_id),
            )
            for position, grade_id in enumerate(self.grade_ids[:2], start=1):
                connection.execute(
                    """INSERT INTO sgi_curricular_rules
                       (rule_id,course_id,grade_id,nature,category_id,subtype,
                        admission_year_start,admission_year_end,limit_type,
                        limit_hours,limit_unit,requires_formal_proof,allows_unlisted,
                        active,created_at,updated_at,requires_manual_review,
                        administrative_status)
                       VALUES (%s,%s,%s,'AC',%s,%s,NULL,NULL,'OCCURRENCE',20,
                               'HOURS',TRUE,FALSE,TRUE,NOW(),NOW(),FALSE,'ACTIVE')""",
                    (f"rule-ov205-{position}-{token}", self.course_id, grade_id, category_id, subcategory_id),
                )
            ensure_synthetic_rule_versions(
                connection, course_id=self.course_id, replace_active=True
            )
            connection.commit()

        with TemporaryDirectory(prefix="sgi-ov205-e2e-") as upload_dir:
            app = create_app(
                database_dsn=self.cluster.dsn,
                session_secret=f"ov205-{uuid4().hex}",
                certificate_upload_dir=Path(upload_dir),
            )
            for position, account in enumerate((self.student_accounts[0], self.student_accounts[2]), start=1):
                app.dependency_overrides[get_current_account] = lambda selected=account: selected
                with TestClient(app) as client:
                    created = client.post("/academic/certificate-metadata", json={
                        "activity_title": f"Atividade sintética OV2-05 {position}",
                        "category_id": category_id,
                        "category_nature": "AC",
                        "subtype": subcategory_id,
                        "declared_hours": 12 + position,
                        "realization_month": 4,
                        "realization_year": 2026,
                        "reference_semester": "2026.1",
                        "responsible_institution": "Instituição sintética",
                        "proof_type": "Certificado digital",
                        "project_condition": "SEM_PROJETO",
                        "scholarship_condition": "SEM_BOLSA",
                    })
                    self.assertEqual(created.status_code, 200, created.text)
                    metadata_id = created.json()["metadata_id"]
                    uploaded = client.post(
                        f"/academic/certificate-metadata/{metadata_id}/file",
                        content=b"%PDF-1.4\nfixture OV2-05",
                        headers={
                            "Content-Type": "application/pdf",
                            "X-SGI-Filename": f"ov205-{position}.pdf",
                            "If-Match": created.headers["etag"],
                            "Idempotency-Key": f"ov205-upload-{position}-{token}",
                        },
                    )
                    self.assertEqual(uploaded.status_code, 201, uploaded.text)
                    submitted = client.post(
                        f"/academic/certificate-metadata/{metadata_id}/submit",
                        headers={"If-Match": uploaded.headers["etag"]},
                    )
                    self.assertEqual(submitted.status_code, 200, submitted.text)
                    certificate_id = submitted.json()["certificate_id"]
                with psycopg.connect(self.cluster.dsn) as connection:
                    connection.execute(
                        """UPDATE sgi_submitted_certificates
                           SET docente_status='VALIDADO', homologated_hours=%s,
                               decision_justification='Fixture sintética OV2-05',
                               decision_author_user_id=%s, decided_at=NOW(),
                               final_category_id=%s, final_subtype=%s
                           WHERE certificate_id=%s""",
                        (8 + position, self.validator_id, category_id, subcategory_id, certificate_id),
                    )
                    connection.commit()
        return category_id, subcategory_id

    def test_zero_certificate_students_are_included_and_keyset_pagination_is_stable(self) -> None:
        course_ids = self.repository.authorize_operational_aggregate(self.account, course_id=self.course_id)
        filters = {"course_id": self.course_id, "grade_id": self.grade_id, "rule_version_id": None, "q": self.token[:8], "page_size": 1}
        first = self._measured_with_optional_plan(
            "LOW_WORKLOAD_STUDENTS",
            lambda: self.repository.low_workload_students(
                self.account, filters=filters, course_ids=course_ids,
                page_size=1, cursor=None,
            ),
        )
        self.assertEqual(len(first.items), 1)
        self.assertEqual(first.items[0]["classification"], "BELOW_EXPECTED")
        self.assertEqual(first.items[0]["totals"], {"declared_hours": 0, "calculated_hours": 0, "approved_hours": 0})
        self.assertTrue(first.has_more)
        self.assertIsNotNone(first.next_cursor)
        second = self.repository.low_workload_students(self.account, filters=filters, course_ids=course_ids, page_size=1, cursor=first.next_cursor)
        self.assertEqual(len(second.items), 1)
        self.assertNotEqual(first.items[0]["student"]["user_id"], second.items[0]["student"]["user_id"])

    def test_hours_by_category_executes_against_postgresql_and_keeps_empty_shape(self) -> None:
        course_ids = self.repository.authorize_operational_aggregate(self.account, course_id=self.course_id)
        filters = {"course_id": self.course_id, "grade_id": self.grade_id, "rule_version_id": None, "category_id": f"missing-{self.token}", "subcategory_id": None, "page_size": 25}
        page = self._measured_with_optional_plan(
            "HOURS_BY_CATEGORY_EMPTY",
            lambda: self.repository.hours_by_category(
                self.account, filters=filters, course_ids=course_ids,
                page_size=25, cursor=None,
            ),
        )
        self.assertEqual(page.items, [])
        self.assertFalse(page.has_more)
        self.assertEqual(page.report_type, "HOURS_BY_CATEGORY")

    def test_full_group_key_separates_two_grades_and_pages_without_duplication(self) -> None:
        category_id, subcategory_id = self._seed_two_grade_grouped_contributions()
        course_ids = self.repository.authorize_operational_aggregate(self.account, course_id=self.course_id)
        filters = {"course_id": self.course_id, "grade_id": None, "rule_version_id": None, "category_id": category_id, "subcategory_id": subcategory_id, "page_size": 1}
        first = self._measured_with_optional_plan(
            "HOURS_BY_CATEGORY_GROUPED",
            lambda: self.repository.hours_by_category(
                self.account, filters=filters, course_ids=course_ids,
                page_size=1, cursor=None,
            ),
        )
        self.assertTrue(first.has_more)
        self.assertIsNotNone(first.next_cursor)
        second = self.repository.hours_by_category(self.account, filters=filters, course_ids=course_ids, page_size=1, cursor=first.next_cursor)
        self.assertEqual(len(first.items), 1)
        self.assertEqual(len(second.items), 1)
        keys = [first.items[0]["group_key"], second.items[0]["group_key"]]
        self.assertNotEqual(keys[0], keys[1])
        self.assertNotEqual(keys[0]["grade_id"], keys[1]["grade_id"])
        self.assertEqual({key["category_id"] for key in keys}, {category_id})
        self.assertEqual({key["subcategory_id"] for key in keys}, {subcategory_id})
        self.assertEqual(first.items[0]["classification_status"], "UNCHANGED")
        self.assertEqual(second.items[0]["classification_status"], "UNCHANGED")


if __name__ == "__main__":
    unittest.main()
