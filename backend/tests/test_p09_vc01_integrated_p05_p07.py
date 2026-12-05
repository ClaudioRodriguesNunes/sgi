from __future__ import annotations

import os
import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import psycopg
from fastapi.testclient import TestClient

from backend.app.domain.authorization import Capability
from backend.app.domain.accounts import UserProfile
from backend.app.domain.audit import AuditActor
from backend.app.infrastructure.audit_repositories import PostgresAuditEventRepository
from backend.app.infrastructure.repositories import PostgresUserAccountRepository
from backend.app.main import create_app
from backend.app.services.audit import AuditService
from backend.app.services.local_identity import CreateLocalIdentityCommand, LocalIdentityService
from backend.tests.identity_test_support import retain_active_capabilities
from backend.tests.identity_test_support import seed_confirmed_student_identity
from backend.tests.test_validator_certificate_detail_api import (
    ValidatorCertificateDetailApiTests as _CertificateFlowHelpers,
)
from backend.tests.test_validator_institutional_forwarding_api import (
    ValidatorInstitutionalForwardingApiTests as _ForwardingHelpers,
)

_CertificateFlowHelpers.__test__ = False
_ForwardingHelpers.__test__ = False


RUN_ID = "p09vc01-20261116-055700"
E2E_DSN = os.environ.get("SGI_DATABASE_URL")


def _evidence_dir() -> Path:
    return Path(os.environ["P09_EVIDENCE_DIR"])


def _write_json(name: str, payload: object) -> None:
    import json

    _evidence_dir().mkdir(parents=True, exist_ok=True)
    (_evidence_dir() / name).write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, default=str) + "\n",
        encoding="utf-8",
    )


class P09VC01IntegratedP05P07Tests(unittest.TestCase):
    """Uses the official certificate helpers against the prepared E2E DB only."""

    @classmethod
    def setUpClass(cls) -> None:
        if not E2E_DSN:
            raise unittest.SkipTest("SGI_DATABASE_URL não está preparado")

    @classmethod
    def tearDownClass(cls) -> None:
        return None

    def setUp(self) -> None:
        for helper_name in (
            "_create_account",
            "_login_client",
            "_insert_course_with_grade",
            "_profile_payload",
            "_metadata_payload",
            "_create_certificate_flow",
            "_assign_validator_course",
        ):
            setattr(self, helper_name, getattr(_CertificateFlowHelpers, helper_name).__get__(self, type(self)))
        self._approve_certificate = _ForwardingHelpers._approve_certificate.__get__(self, type(self))
        self.cluster = SimpleNamespace(dsn=E2E_DSN)
        self.audit_repository = PostgresAuditEventRepository(E2E_DSN)
        self.repository = PostgresUserAccountRepository(E2E_DSN, audit_event_writer=self.audit_repository)
        self.academic_repository = __import__(
            "backend.app.infrastructure.academic_repositories",
            fromlist=["PostgresAcademicRepository"],
        ).PostgresAcademicRepository(E2E_DSN, audit_event_writer=self.audit_repository)
        self.upload_dir = Path(tempfile.mkdtemp(prefix="sgi_p09_vc01_upload_"))
        self.artifact_dir = Path(tempfile.mkdtemp(prefix="sgi_p09_vc01_artifact_"))
        self.audit_service = AuditService(repository=self.audit_repository)
        self.identity_service = LocalIdentityService(
            repository=self.repository,
            audit_service=self.audit_service,
        )
        self.scope_service = __import__(
            "backend.app.services.validator_scope",
            fromlist=["ValidatorCourseScopeService"],
        ).ValidatorCourseScopeService(
            repository=self.academic_repository,
            account_repository=self.repository,
            audit_service=self.audit_service,
        )
        self.app = create_app(
            database_dsn=E2E_DSN,
            session_secret=f"p09-vc01-e2e-{uuid4().hex}",
            certificate_upload_dir=self.upload_dir,
            certificate_upload_max_bytes=2_000_000,
            report_artifact_dir=self.artifact_dir,
        )
        self._old_artifact_dir = os.environ.get("SGI_REPORT_ARTIFACT_DIR")
        os.environ["SGI_REPORT_ARTIFACT_DIR"] = str(self.artifact_dir)

    def tearDown(self) -> None:
        shutil.rmtree(self.upload_dir, ignore_errors=True)
        shutil.rmtree(self.artifact_dir, ignore_errors=True)
        if self._old_artifact_dir is None:
            os.environ.pop("SGI_REPORT_ARTIFACT_DIR", None)
        else:
            os.environ["SGI_REPORT_ARTIFACT_DIR"] = self._old_artifact_dir

    def _fixture_account(self, scenario: str, role_slug: str):
        domain = "id.uff.br" if role_slug.startswith("student") else "example.invalid"
        email = f"e2e-p0-{RUN_ID}-{scenario}-{role_slug}@{domain}"
        account = self.repository.get_by_email(email)
        self.assertIsNotNone(account, email)
        return account

    def _deterministic_student(self, label: str, password: str):
        email = f"p09vc01-{RUN_ID}-{label}@id.uff.br"
        account = self.repository.get_by_email(email)
        if account is None:
            capabilities = [
                Capability.SUBMIT_OWN_CERTIFICATES,
                Capability.VIEW_DASHBOARDS,
                Capability.VIEW_OPERATIONAL_REPORTS,
            ]
            account = self.identity_service.create_local_identity(
                CreateLocalIdentityCommand(
                    name=f"Aluno sintético P07 {label}",
                    email=email,
                    plain_password=password,
                    profile=UserProfile.ALUNO,
                ),
                initial_capabilities=(
                    *capabilities,
                ),
            )
            seed_confirmed_student_identity(E2E_DSN, account)
            retain_active_capabilities(
                E2E_DSN,
                account,
                (
                    *(capability.value for capability in capabilities),
                ),
            )
        return account

    def _deterministic_reporting_admin(self):
        email = f"p09vc01-{RUN_ID}-reporting-admin@example.invalid"
        password = "P09VC01-Reporting-Admin-2026!"
        account = self.repository.get_by_email(email)
        if account is None:
            account = self.identity_service.create_local_identity(
                CreateLocalIdentityCommand(
                    name="Administrador sintético de relatórios P09-VC01",
                    email=email,
                    plain_password=password,
                    profile=UserProfile.ADMINISTRADOR,
                ),
                audit_actor=AuditActor.system(),
                initial_capabilities=(Capability.VIEW_OPERATIONAL_REPORTS,),
            )
            retain_active_capabilities(E2E_DSN, account, (Capability.VIEW_OPERATIONAL_REPORTS.value,))
        return account, password

    def _set_student_profile(self, account, password: str, course_id: str, grade_id: str) -> dict[str, object]:
        client = self._login_client(account, password)
        try:
            existing = client.get("/academic/profile")
            if existing.status_code == 200 and isinstance(existing.json(), dict):
                return existing.json()
            response = client.put(
                "/academic/profile",
                json=self._profile_payload(course_id=course_id, grade_id=grade_id),
            )
            self.assertEqual(response.status_code, 200, response.text)
            return response.json()
        finally:
            client.__exit__(None, None, None)

    def _login_fixture(self, account, scenario: str, role_slug: str) -> TestClient:
        return self._login_client(
            account,
            f"E2E-{RUN_ID}-{scenario}-{role_slug}-2026!",
        )

    def test_p05_r01_p07_r01_integrated_history_and_read_only_admin(self) -> None:
        course_id, grade_id = self._insert_course_with_grade()
        flow = self._create_certificate_flow(
            course_id=course_id,
            grade_id=grade_id,
            title=f"Certificado P05-P07 integrado {uuid4().hex[:8]}",
        )
        certificate_id = flow["submission"]["certificate_id"]
        validator = self._create_account(
            profile=UserProfile.VALIDADOR,
            name="Validador institucional P05-P07",
            capabilities=(Capability.VALIDATE_CERTIFICATES, Capability.MANAGE_INSTITUTIONAL_FOLLOWUP),
        )
        self._assign_validator_course(validator, course_id)

        validator_client = self._login_client(validator)
        try:
            decision = self._approve_certificate(validator_client, certificate_id)
            forwarding = validator_client.post(
                f"/academic/validator-certificates/{certificate_id}/institutional-forwarding",
                json={"protocol_reference": f"P09VC01-{uuid4().hex[:10]}", "forwarded_at": "2026-11-16"},
            )
            detail_as_validator = validator_client.get(f"/academic/validator-certificates/{certificate_id}")
        finally:
            validator_client.__exit__(None, None, None)
        self.assertEqual(forwarding.status_code, 200, forwarding.text)
        self.assertEqual(decision["docente_status"], "VALIDADO")
        self.assertEqual(detail_as_validator.status_code, 200, detail_as_validator.text)

        administrator, administrator_password = self._deterministic_reporting_admin()
        with psycopg.connect(E2E_DSN) as connection:
            before = connection.execute(
                """SELECT docente_status, institutional_status, decision_justification,
                          decision_author_user_id, current_revision_number
                   FROM sgi_submitted_certificates WHERE certificate_id=%s""",
                (certificate_id,),
            ).fetchone()
            forwarding_row = connection.execute(
                """SELECT protocol_reference, forwarded_at, responsible_user_id, status
                   FROM sgi_institutional_forwardings WHERE certificate_id=%s""",
                (certificate_id,),
            ).fetchone()

        admin_client = self._login_client(administrator, administrator_password)
        try:
            detail = admin_client.get(f"/academic/validator-certificates/{certificate_id}")
            file_response = admin_client.get(f"/academic/validator-certificates/{certificate_id}/file")
            decision_attempt = admin_client.post(
                f"/academic/validator-certificates/{certificate_id}/decision",
                json={"decision": "VALIDADO", "justification": "Tentativa negativa P09-VC01."},
            )
            forwarding_read = admin_client.get(f"/academic/validator-certificates/{certificate_id}/institutional")
            forwarding_attempt = admin_client.post(
                f"/academic/validator-certificates/{certificate_id}/institutional-forwarding",
                json={"protocol_reference": "NEGADO-P09VC01"},
            )
            self.assertEqual(detail.status_code, 200, detail.text)
            detail_payload = detail.json()
            self.assertEqual(file_response.status_code, 403)
            self.assertEqual(decision_attempt.status_code, 403)
            self.assertEqual(forwarding_read.status_code, 403)
            self.assertEqual(forwarding_attempt.status_code, 403)
            for forbidden_key in ("storage_path", "storage_reference", "url", "token"):
                self.assertNotIn(forbidden_key, str(detail_payload).lower())
            self.assertTrue(detail_payload["file_available"])
            self.assertEqual(detail_payload["institutional_status"], "ENCAMINHADO_PARA_TRAMITACAO")
            self.assertEqual(len(detail_payload["decision_history"]), 1)
        finally:
            admin_client.__exit__(None, None, None)

        with psycopg.connect(E2E_DSN) as connection:
            after = connection.execute(
                """SELECT docente_status, institutional_status, decision_justification,
                          decision_author_user_id, current_revision_number
                   FROM sgi_submitted_certificates WHERE certificate_id=%s""",
                (certificate_id,),
            ).fetchone()
            forwarding_count = connection.execute(
                "SELECT COUNT(*) FROM sgi_institutional_forwardings WHERE certificate_id=%s",
                (certificate_id,),
            ).fetchone()[0]
        self.assertEqual(after, before)
        self.assertEqual(forwarding_count, 1)

        _write_json("P05-R01-P07-R01-integrated-admin-readonly.json", {
            "certificate_id": certificate_id,
            "course_id": course_id,
            "student_name": flow["student"].name,
            "actors": {"validator": validator.user_id, "administrator": administrator.user_id},
            "frontend_login_contract": {"administrator_email": administrator.email, "password_not_materialized": True},
            "positive": {
                "decision_status": 200,
                "forwarding_status": forwarding.status_code,
                "detail_status": detail_as_validator.status_code,
                "institutional_status": forwarding.json()["institutional_status"],
                "forwarding_persisted": True,
                "forwarding_row": {
                    "protocol_reference_present": bool(forwarding_row[0]),
                    "responsible_user_id_matches_validator": forwarding_row[2] == validator.user_id,
                    "status": forwarding_row[3],
                },
            },
            "administrator_read_only": {
                "detail_status": detail.status_code,
                "file_status": file_response.status_code,
                "decision_status": decision_attempt.status_code,
                "institutional_read_status": forwarding_read.status_code,
                "institutional_write_status": forwarding_attempt.status_code,
                "state_unchanged_after_denials": after == before,
                "forwarding_count": forwarding_count,
                "metadata_fields_present": sorted(k for k in ("student_name", "course_name", "grade_name", "original_filename", "file_mime_type", "file_size_bytes", "file_available", "docente_status", "decision_justification", "institutional_status", "institutional_forwarding", "decision_history") if k in detail_payload),
            },
        })

    def test_p07_r02_student_scope_and_export_is_prohibited(self) -> None:
        course_id, grade_id = self._insert_course_with_grade()
        password_without = "P09VC01-Student-NoExport-2026!"
        password_with = "P09VC01-Student-LegacyGrant-2026!"
        student_without_export = self._deterministic_student("student-no-export", password_without)
        student_with_export = self._deterministic_student("student-grant-export-v2", password_with)
        profile_without = self._set_student_profile(student_without_export, password_without, course_id, grade_id)
        profile_with = self._set_student_profile(student_with_export, password_with, course_id, grade_id)
        course_without = str(profile_without["course_id"])
        course_with = str(profile_with["course_id"])

        # Negative legacy fixture: the persistence layer historically allowed this
        # incompatible row.  It is deliberately inserted only in this disposable
        # E2E database; authorization must still fail closed for ALUNO.
        with psycopg.connect(E2E_DSN) as connection:
            connection.execute(
                """
                INSERT INTO sgi_user_capability_grants
                    (user_id, capability, active, granted_at, revoked_at, updated_at)
                VALUES (%s, %s, TRUE, NOW(), NULL, NOW())
                ON CONFLICT (user_id, capability) DO UPDATE SET
                    active = TRUE, granted_at = NOW(), revoked_at = NULL, updated_at = NOW()
                """,
                (student_with_export.user_id, Capability.EXPORT_DATA.value),
            )
            persisted_legacy_grant = connection.execute(
                """
                SELECT capability, active, revoked_at IS NULL AS not_revoked
                FROM sgi_user_capability_grants
                WHERE user_id = %s AND capability = %s
                """,
                (student_with_export.user_id, Capability.EXPORT_DATA.value),
            ).fetchone()
            connection.commit()
        self.assertEqual(
            persisted_legacy_grant,
            (Capability.EXPORT_DATA.value, True, True),
            "fixture legada EXPORT_DATA deve estar persistida e ativa antes das chamadas",
        )

        no_export_client = self._login_client(student_without_export, password_without)
        try:
            no_caps = no_export_client.get("/academic/reports/capabilities")
            no_dashboard = no_export_client.get("/academic/student-dashboard")
            no_hours = no_export_client.get("/academic/reports/me/hours")
            no_export = no_export_client.post(
                "/academic/reports/exports",
                headers={"Idempotency-Key": f"p09vc01-no-export-{uuid4()}"},
                json={"report_type": "STUDENT_HOURS_SCOPED", "filters": {"student_id": student_without_export.user_id, "course_id": course_without}},
            )
            other_hours = no_export_client.get(
                f"/academic/reports/students/{student_with_export.user_id}/hours",
                params={"course_id": course_with},
            )
        finally:
            no_export_client.__exit__(None, None, None)

        second_student_client = self._login_client(student_with_export, password_with)
        try:
            with_caps = second_student_client.get("/academic/reports/capabilities")
            with_dashboard = second_student_client.get("/academic/student-dashboard")
            with_hours = second_student_client.get("/academic/reports/me/hours")
            second_export = second_student_client.post(
                "/academic/reports/exports",
                headers={"Idempotency-Key": f"p09vc01-with-export-{uuid4()}"},
                json={"report_type": "STUDENT_HOURS_SCOPED", "filters": {"student_id": student_with_export.user_id, "course_id": course_with}},
            )
            second_task = second_student_client.get("/operational/tasks/legacy-export-task")
            second_download = second_student_client.get("/academic/reports/exports/legacy-export-task/download")
            other_hours_from_second_student = second_student_client.get(
                f"/academic/reports/students/{student_without_export.user_id}/hours",
                params={"course_id": course_without},
            )
        finally:
            second_student_client.__exit__(None, None, None)

        self.assertEqual(no_caps.json(), {"can_view": True, "can_export": False, "can_reprocess": False, "can_view_dashboards": True})
        self.assertEqual(with_caps.json(), {"can_view": True, "can_export": False, "can_reprocess": False, "can_view_dashboards": True})
        self.assertEqual(no_dashboard.status_code, 200)
        self.assertEqual(with_dashboard.status_code, 200)
        self.assertEqual(no_hours.status_code, 200)
        self.assertEqual(with_hours.status_code, 200)
        self.assertEqual(no_export.status_code, 403)
        self.assertEqual(other_hours.status_code, 403)
        self.assertEqual(second_export.status_code, 403)
        self.assertEqual(second_task.status_code, 404)
        self.assertEqual(second_download.status_code, 404)
        self.assertEqual(other_hours_from_second_student.status_code, 403)

        _write_json("P07-R02-student-export-scope.json", {
            "course_id": course_with,
            "students": {
                "without_export": {"user_id": student_without_export.user_id, "capabilities": no_caps.json()},
                "second_student": {"user_id": student_with_export.user_id, "capabilities": with_caps.json()},
            },
            "legacy_export_grant_before_calls": {
                "capability": persisted_legacy_grant[0],
                "active": persisted_legacy_grant[1],
                "not_revoked": persisted_legacy_grant[2],
                "fixture_scope": "PostgreSQL descartável desta execução E2E",
            },
            "without_export": {
                "dashboard_status": no_dashboard.status_code,
                "own_report_status": no_hours.status_code,
                "direct_export_status": no_export.status_code,
                "other_student_report_status": other_hours.status_code,
            },
            "second_student": {
                "dashboard_status": with_dashboard.status_code,
                "own_report_status": with_hours.status_code,
                "export_create_status": second_export.status_code,
                "task_status": second_task.status_code,
                "download_status": second_download.status_code,
                "other_student_report_status": other_hours_from_second_student.status_code,
            },
            "capability_transition": "two distinct ALUNO identities retained own reports; one held a persisted active legacy EXPORT_DATA grant, which remained prohibited",
        })
