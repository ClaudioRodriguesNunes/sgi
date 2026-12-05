from __future__ import annotations

from pathlib import Path
import shutil
import tempfile
import unittest
from uuid import uuid4

import psycopg
from fastapi.testclient import TestClient

from backend.app.domain.accounts import UserProfile
from backend.app.domain.audit import AuditActor
from backend.app.domain.authorization import Capability
from backend.app.infrastructure.academic_repositories import PostgresAcademicRepository
from backend.app.infrastructure.audit_repositories import PostgresAuditEventRepository
from backend.app.infrastructure.repositories import PostgresUserAccountRepository
from backend.app.main import create_app
from backend.app.services.audit import AuditService
from backend.app.services.local_identity import (
    CreateLocalIdentityCommand,
    LocalIdentityService,
)
from backend.app.services.validator_scope import (
    AssignValidatorCourseCommand,
    ValidatorCourseScopeService,
)
from backend.tests.postgres_support import PostgresTestCluster
from backend.tests.migration_support import (
    apply_migrations,
    ensure_synthetic_rule_versions,
    reset_reference_seed,
)
from backend.tests.identity_test_support import (
    retain_active_capabilities,
    seed_confirmed_student_identity,
)


class ValidatorCertificateDetailApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.cluster = PostgresTestCluster.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.cluster.stop()

    def setUp(self) -> None:
        self.audit_repository = PostgresAuditEventRepository(self.cluster.dsn)
        self.repository = PostgresUserAccountRepository(
            self.cluster.dsn,
            audit_event_writer=self.audit_repository,
        )
        self.academic_repository = PostgresAcademicRepository(
            self.cluster.dsn,
            audit_event_writer=self.audit_repository,
        )
        apply_migrations(self.cluster.dsn)
        reset_reference_seed(self.cluster.dsn)
        self.upload_dir = Path(tempfile.mkdtemp(prefix="sgi_validator_detail_"))
        self.audit_service = AuditService(repository=self.audit_repository)
        self.identity_service = LocalIdentityService(
            repository=self.repository,
            audit_service=self.audit_service,
        )
        self.scope_service = ValidatorCourseScopeService(
            repository=self.academic_repository,
            account_repository=self.repository,
            audit_service=self.audit_service,
        )
        self.app = create_app(
            database_dsn=self.cluster.dsn,
            session_secret="test-session-secret",
            certificate_upload_dir=self.upload_dir,
            certificate_upload_max_bytes=2_000_000,
        )

    def tearDown(self) -> None:
        shutil.rmtree(self.upload_dir, ignore_errors=True)

    def _create_account(
        self,
        *,
        profile: UserProfile = UserProfile.ALUNO,
        password: str = "SenhaDetalhe123456",
        name: str | None = None,
        capabilities: tuple[Capability, ...] | None = None,
    ):
        account = self.identity_service.create_local_identity(
            CreateLocalIdentityCommand(
                name=name or f"Usuario {profile.value} {uuid4().hex[:8]}",
                email=f"detalhe.{profile.value.lower()}.{uuid4().hex}@id.uff.br",
                plain_password=password,
                profile=profile,
            ),
            audit_actor=(
                AuditActor.system()
                if profile in {UserProfile.ADMINISTRADOR, UserProfile.VALIDADOR}
                else None
            ),
            initial_capabilities=(
                capabilities
                if capabilities is not None
                else (
                    (Capability.VALIDATE_CERTIFICATES,)
                    if profile is UserProfile.VALIDADOR
                    else ()
                )
            ),
        )
        if capabilities is not None:
            retain_active_capabilities(
                self.cluster.dsn,
                account,
                tuple(capability.value for capability in capabilities),
            )
        if profile is UserProfile.ALUNO:
            seed_confirmed_student_identity(self.cluster.dsn, account)
        return account

    def _login_client(
        self,
        account,
        password: str = "SenhaDetalhe123456",
    ) -> TestClient:
        client = TestClient(self.app)
        client.__enter__()
        response = client.post(
            "/auth/login",
            json={
                "email": account.email,
                "plain_password": password,
            },
        )
        self.assertEqual(response.status_code, 200)
        return client

    def _insert_course_with_grade(
        self,
        *,
        grade_name: str | None = None,
    ) -> tuple[str, str]:
        suffix = uuid4().hex
        course_id = f"curso-detalhe-{suffix}"
        grade_id = f"grade-detalhe-{suffix}"
        course_code = f"DET{suffix[:6]}"
        with psycopg.connect(self.cluster.dsn) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    INSERT INTO sgi_courses (
                        course_id,
                        name,
                        code,
                        active,
                        created_at,
                        updated_at
                    ) VALUES (%s, %s, %s, TRUE, NOW(), NOW())
                    """,
                    (course_id, f"Curso Detalhe {course_code}", course_code),
                )
                cursor.execute(
                    """
                    INSERT INTO sgi_curriculum_grades (
                        grade_id,
                        course_id,
                        name,
                        active,
                        created_at,
                        updated_at
                    ) VALUES (%s, %s, %s, TRUE, NOW(), NOW())
                    """,
                    (
                        grade_id,
                        course_id,
                        grade_name or f"Grade Detalhe {course_code}",
                    ),
                )
                cursor.execute(
                    """
                    INSERT INTO sgi_activity_categories (
                        course_id,
                        category_id,
                        name,
                        nature,
                        description,
                        active,
                        requires_manual_review,
                        created_at,
                        updated_at
                    ) VALUES (%s, %s, %s, %s, NULL, TRUE, FALSE, NOW(), NOW())
                    """,
                    (
                        course_id,
                        "ATIVIDADE_AC",
                        "Atividades Complementares",
                        "AC",
                    ),
                )
                cursor.execute(
                    """
                    INSERT INTO sgi_curricular_requirements (
                        requirement_id,
                        grade_id,
                        nature,
                        required_hours,
                        mandatory,
                        active,
                        created_at,
                        updated_at
                    ) VALUES
                        (%s, %s, 'AC', 32, TRUE, TRUE, NOW(), NOW())
                    """,
                    (
                        f"req-{grade_id}-ac",
                        grade_id,
                    ),
                )
                cursor.execute(
                    """
                    INSERT INTO sgi_curricular_rules (
                        rule_id,
                        course_id,
                        grade_id,
                        nature,
                        category_id,
                        subtype,
                        admission_year_start,
                        admission_year_end,
                        limit_type,
                        limit_hours,
                        limit_unit,
                        requires_formal_proof,
                        allows_unlisted,
                        active,
                        created_at,
                        updated_at
                    ) VALUES (
                        %s, %s, %s, %s, %s, NULL, NULL, NULL,
                        'OCCURRENCE', 100, 'HOURS', TRUE, FALSE, TRUE,
                        NOW(), NOW()
                    )
                    """,
                    (
                        f"rule-{grade_id}-ac",
                        course_id,
                        grade_id,
                        "AC",
                        "ATIVIDADE_AC",
                    ),
                )
            ensure_synthetic_rule_versions(
                connection, course_id=course_id, grade_id=grade_id
            )
            connection.commit()
        return course_id, grade_id

    def _profile_payload(
        self,
        *,
        course_id: str,
        grade_id: str,
        enrollment: str | None = None,
    ) -> dict[str, object]:
        return {
            "course_id": course_id,
            "grade_id": grade_id,
            "enrollment": enrollment or f"MAT{uuid4().hex[:10].upper()}",
            "current_period": 2,
            "academic_status": "ATIVO",
            "admission_year": 2026,
        }

    def _metadata_payload(
        self,
        *,
        title: str,
        category_nature: str = "AC",
        reference_semester: str = "2026.1",
    ) -> dict[str, object]:
        return {
            "activity_title": title,
            "category_id": "ATIVIDADE_AC",
            "category_nature": category_nature,
            "subtype": None,
            "declared_hours": 12,
            "realization_month": 4,
            "realization_year": 2026,
            "reference_semester": reference_semester,
            "responsible_institution": "Instituto de Computacao",
            "proof_type": "Certificado digital",
            "project_condition": "SEM_PROJETO",
            "scholarship_condition": "SEM_BOLSA",
        }

    def _create_certificate_flow(
        self,
        *,
        course_id: str,
        grade_id: str,
        title: str,
        student_name: str | None = None,
        enrollment: str | None = None,
    ) -> dict[str, object]:
        student = self._create_account(
            profile=UserProfile.ALUNO,
            name=student_name,
        )
        client = self._login_client(student)
        try:
            profile_response = client.put(
                "/academic/profile",
                json=self._profile_payload(
                    course_id=course_id,
                    grade_id=grade_id,
                    enrollment=enrollment,
                ),
            )
            metadata_response = client.post(
                "/academic/certificate-metadata",
                json=self._metadata_payload(title=title),
            )
            metadata_id = metadata_response.json()["metadata_id"]
            upload_response = client.post(
                f"/academic/certificate-metadata/{metadata_id}/file",
                content=b"%PDF-1.4\nconteudo",
                headers={
                    "Content-Type": "application/pdf",
                    "X-SGI-Filename": "comprovante-detalhe.pdf",
                    "If-Match": metadata_response.headers["etag"],
                    "Idempotency-Key": str(uuid4()),
                },
            )
            submit_response = client.post(
                f"/academic/certificate-metadata/{metadata_id}/submit",
                headers={"If-Match": upload_response.headers["etag"]},
            )
        finally:
            client.__exit__(None, None, None)

        self.assertEqual(profile_response.status_code, 200)
        self.assertEqual(metadata_response.status_code, 200)
        self.assertEqual(upload_response.status_code, 201)
        self.assertEqual(submit_response.status_code, 200)

        return {
            "student": student,
            "profile": profile_response.json(),
            "metadata_id": metadata_id,
            "submission": submit_response.json(),
        }

    def _assign_validator_course(self, validator, course_id: str) -> None:
        admin = self._create_account(profile=UserProfile.ADMINISTRADOR)
        self.scope_service.assign_course_to_validator(
            admin,
            AssignValidatorCourseCommand(
                validator_user_id=validator.user_id,
                course_id=course_id,
            ),
        )

    def test_detail_requires_authentication_and_validator_profile(self) -> None:
        course_id, grade_id = self._insert_course_with_grade()
        flow = self._create_certificate_flow(
            course_id=course_id,
            grade_id=grade_id,
            title=f"Atividade perfil detalhe {uuid4().hex[:8]}",
        )
        certificate_id = flow["submission"]["certificate_id"]

        with TestClient(self.app) as unauthenticated_client:
            unauthenticated_response = unauthenticated_client.get(
                f"/academic/validator-certificates/{certificate_id}"
            )

        student_client = self._login_client(flow["student"])
        try:
            student_response = student_client.get(
                f"/academic/validator-certificates/{certificate_id}"
            )
            student_file_response = student_client.get(
                f"/academic/validator-certificates/{certificate_id}/file"
            )
        finally:
            student_client.__exit__(None, None, None)

        admin = self._create_account(profile=UserProfile.ADMINISTRADOR)
        retain_active_capabilities(self.cluster.dsn, admin, ())
        admin_client = self._login_client(admin)
        try:
            admin_response = admin_client.get(
                f"/academic/validator-certificates/{certificate_id}"
            )
        finally:
            admin_client.__exit__(None, None, None)

        reporting_admin = self._create_account(
            profile=UserProfile.ADMINISTRADOR,
            capabilities=(Capability.VIEW_OPERATIONAL_REPORTS,),
        )
        reporting_admin_client = self._login_client(reporting_admin)
        try:
            reporting_admin_response = reporting_admin_client.get(
                f"/academic/validator-certificates/{certificate_id}"
            )
        finally:
            reporting_admin_client.__exit__(None, None, None)

        self.assertEqual(unauthenticated_response.status_code, 401)
        self.assertEqual(student_response.status_code, 403)
        self.assertEqual(student_file_response.status_code, 403)
        self.assertEqual(admin_response.status_code, 403)
        self.assertEqual(
            admin_response.json()["detail"]["code"],
            "CAPABILITY_REQUIRED",
        )
        self.assertNotIn("sql", admin_response.text.lower())
        self.assertNotIn("sgi_user_capability_grants", admin_response.text.lower())
        self.assertEqual(reporting_admin_response.status_code, 200)
        self.assertEqual(
            reporting_admin_response.json()["certificate_id"],
            certificate_id,
        )
        with psycopg.connect(self.cluster.dsn) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT detail
                    FROM sgi_audit_events
                    WHERE actor_user_id = %s
                      AND action_type = 'STUDENT_CERTIFICATE_ACCESS_DENIED'
                      AND detail LIKE '%%operation=VALIDATOR_FILE_DOWNLOAD%%'
                    """,
                    (flow["student"].user_id,),
                )
                denied_audits = [row[0] for row in cursor.fetchall()]

        self.assertEqual(len(denied_audits), 1)
        self.assertIn("result=DENIED", denied_audits[0])
        self.assertNotIn("filename", denied_audits[0].lower())
        self.assertNotIn("storage", denied_audits[0].lower())

    def test_validator_reads_assigned_certificate_detail_without_internal_ids(
        self,
    ) -> None:
        course_id, grade_id = self._insert_course_with_grade()
        title = f"Atividade detalhe permitido {uuid4().hex[:8]}"
        flow = self._create_certificate_flow(
            course_id=course_id,
            grade_id=grade_id,
            title=title,
            student_name="Aluna Detalhe",
            enrollment="MATDETALHE01",
        )
        certificate_id = flow["submission"]["certificate_id"]
        validator = self._create_account(profile=UserProfile.VALIDADOR)
        self._assign_validator_course(validator, course_id)

        client = self._login_client(validator)
        try:
            response = client.get(
                f"/academic/validator-certificates/{certificate_id}"
            )
        finally:
            client.__exit__(None, None, None)

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["certificate_id"], certificate_id)
        self.assertEqual(payload["student_name"], "Aluna Detalhe")
        self.assertEqual(payload["student_enrollment"], "MATDETALHE01")
        self.assertIn("Curso Detalhe", payload["course_name"])
        self.assertIn("Grade Detalhe", payload["grade_name"])
        self.assertEqual(payload["activity_title"], title)
        self.assertEqual(payload["category_nature"], "AC")
        self.assertEqual(payload["declared_hours"], 12)
        self.assertEqual(payload["reference_semester"], "2026.1")
        self.assertEqual(payload["responsible_institution"], "Instituto de Computacao")
        self.assertEqual(payload["proof_type"], "Certificado digital")
        self.assertEqual(payload["original_filename"], "comprovante-detalhe.pdf")
        self.assertEqual(payload["file_extension"], "pdf")
        self.assertEqual(payload["file_mime_type"], "application/pdf")
        self.assertTrue(payload["file_available"])
        self.assertEqual(payload["docente_status"], "SUBMETIDO")
        self.assertEqual(
            payload["institutional_status"],
            "SEM_ENCAMINHAMENTO_INSTITUCIONAL",
        )
        self.assertEqual(payload["decision_history"], [])

        serialized_payload = str(payload).lower()
        self.assertNotIn("metadata_id", serialized_payload)
        self.assertNotIn("file_id", serialized_payload)
        self.assertNotIn("user_id", serialized_payload)
        self.assertNotIn("profile_id", serialized_payload)
        self.assertNotIn("storage_path", serialized_payload)

    def test_administrator_certificate_detail_is_read_only_and_revocable(self) -> None:
        course_id, grade_id = self._insert_course_with_grade()
        flow = self._create_certificate_flow(
            course_id=course_id,
            grade_id=grade_id,
            title=f"Atividade administrativa somente leitura {uuid4().hex[:8]}",
        )
        certificate_id = flow["submission"]["certificate_id"]
        administrator = self._create_account(
            profile=UserProfile.ADMINISTRADOR,
            capabilities=(Capability.VIEW_OPERATIONAL_REPORTS,),
        )

        with psycopg.connect(self.cluster.dsn) as connection:
            before = connection.execute(
                """
                SELECT docente_status, institutional_status,
                       current_revision_id, current_revision_number,
                       decision_justification, decision_author_user_id,
                       decided_at
                FROM sgi_submitted_certificates
                WHERE certificate_id = %s
                """,
                (certificate_id,),
            ).fetchone()
            before_forwardings = connection.execute(
                """
                SELECT COUNT(*)
                FROM sgi_institutional_forwardings
                WHERE certificate_id = %s
                """,
                (certificate_id,),
            ).fetchone()[0]

        client = self._login_client(administrator)
        try:
            detail_response = client.get(
                f"/academic/validator-certificates/{certificate_id}"
            )
            file_response = client.get(
                f"/academic/validator-certificates/{certificate_id}/file"
            )
            review_response = client.post(
                f"/academic/validator-certificates/{certificate_id}/decision",
                json={
                    "decision": "DEVOLVIDO_PARA_CORRECAO",
                    "justification": "Tentativa administrativa de solicitar complemento.",
                },
            )
            decision_response = client.post(
                f"/academic/validator-certificates/{certificate_id}/decision",
                json={
                    "decision": "VALIDADO",
                    "justification": "Tentativa administrativa de decisão.",
                },
            )
            institutional_read_response = client.get(
                f"/academic/validator-certificates/{certificate_id}/institutional"
            )
            institutional_write_response = client.post(
                f"/academic/validator-certificates/{certificate_id}/institutional-forwarding",
                json={"protocol_reference": "PROTO-ADMIN-NEGADO"},
            )
            institutional_update_response = client.patch(
                f"/academic/validator-certificates/{certificate_id}/institutional-forwarding",
                json={"status": "AGUARDANDO_CONFIRMACAO_IDUFF"},
            )

            self.assertEqual(detail_response.status_code, 200)
            payload = detail_response.json()
            self.assertEqual(payload["certificate_id"], certificate_id)
            self.assertEqual(payload["student_name"], flow["student"].name)
            self.assertEqual(
                payload["course_name"],
                f"Curso Detalhe DET{course_id.split('-')[-1][:6]}",
            )
            self.assertIn("grade_name", payload)
            self.assertIn("docente_status", payload)
            self.assertIn("institutional_status", payload)
            self.assertIn("decision_history", payload)
            self.assertIn("original_filename", payload)
            self.assertIn("file_mime_type", payload)
            self.assertIn("file_size_bytes", payload)
            self.assertIn("file_available", payload)
            self.assertTrue(
                {
                    "final_category_options",
                    "revision_id",
                    "revision_number",
                    "files",
                    "duplicate_assessment",
                    "duplicate_assessment_history",
                    "legacy_duplicate_without_assessment",
                }.isdisjoint(payload)
            )
            serialized_payload = str(payload).lower()
            self.assertNotIn("%pdf", serialized_payload)
            self.assertNotIn("storage_path", serialized_payload)
            self.assertNotIn("storage_reference", serialized_payload)
            self.assertNotIn("authorization", serialized_payload)
            self.assertNotIn("token", serialized_payload)
            self.assertNotIn("url", serialized_payload)
            self.assertEqual(file_response.status_code, 403)
            self.assertEqual(review_response.status_code, 403)
            self.assertEqual(decision_response.status_code, 403)
            self.assertEqual(institutional_read_response.status_code, 403)
            self.assertEqual(institutional_write_response.status_code, 403)
            self.assertEqual(institutional_update_response.status_code, 403)

            with psycopg.connect(self.cluster.dsn) as connection:
                connection.execute(
                    """
                    UPDATE sgi_user_capability_grants
                    SET active = FALSE, revoked_at = NOW(), updated_at = NOW()
                    WHERE user_id = %s AND capability = %s
                    """,
                    (
                        administrator.user_id,
                        Capability.VIEW_OPERATIONAL_REPORTS.value,
                    ),
                )
                connection.commit()

            revoked_response = client.get(
                f"/academic/validator-certificates/{certificate_id}"
            )
        finally:
            client.__exit__(None, None, None)

        self.assertEqual(revoked_response.status_code, 403)
        self.assertEqual(revoked_response.json()["detail"]["code"], "CAPABILITY_REQUIRED")

        with psycopg.connect(self.cluster.dsn) as connection:
            after = connection.execute(
                """
                SELECT docente_status, institutional_status,
                       current_revision_id, current_revision_number,
                       decision_justification, decision_author_user_id,
                       decided_at
                FROM sgi_submitted_certificates
                WHERE certificate_id = %s
                """,
                (certificate_id,),
            ).fetchone()
            after_forwardings = connection.execute(
                """
                SELECT COUNT(*)
                FROM sgi_institutional_forwardings
                WHERE certificate_id = %s
                """,
                (certificate_id,),
            ).fetchone()[0]

        self.assertEqual(after, before)
        self.assertEqual(after_forwardings, before_forwardings)

    def test_administrator_detail_denies_inactive_account_and_inactive_course(self) -> None:
        course_id, grade_id = self._insert_course_with_grade()
        flow = self._create_certificate_flow(
            course_id=course_id,
            grade_id=grade_id,
            title=f"Atividade administrativa escopo ativo {uuid4().hex[:8]}",
        )
        certificate_id = flow["submission"]["certificate_id"]
        administrator = self._create_account(
            profile=UserProfile.ADMINISTRADOR,
            capabilities=(Capability.VIEW_OPERATIONAL_REPORTS,),
        )
        client = self._login_client(administrator)
        try:
            with psycopg.connect(self.cluster.dsn) as connection:
                connection.execute(
                    "UPDATE sgi_courses SET active = FALSE, updated_at = NOW() WHERE course_id = %s",
                    (course_id,),
                )
                connection.commit()
            inactive_course_response = client.get(
                f"/academic/validator-certificates/{certificate_id}"
            )

            with psycopg.connect(self.cluster.dsn) as connection:
                connection.execute(
                    """
                    UPDATE sgi_user_accounts
                    SET active = FALSE, status = 'INATIVA', updated_at = NOW()
                    WHERE user_id = %s
                    """,
                    (administrator.user_id,),
                )
                connection.commit()
            inactive_account_response = client.get(
                f"/academic/validator-certificates/{certificate_id}"
            )
        finally:
            client.__exit__(None, None, None)

        self.assertEqual(inactive_course_response.status_code, 404)
        self.assertEqual(inactive_account_response.status_code, 401)

    def test_report_only_validator_is_scoped_and_cannot_use_validation_routes(
        self,
    ) -> None:
        course_id, grade_id = self._insert_course_with_grade()
        other_course_id, other_grade_id = self._insert_course_with_grade()
        allowed_flow = self._create_certificate_flow(
            course_id=course_id,
            grade_id=grade_id,
            title=f"Atividade relatorio permitida {uuid4().hex[:8]}",
        )
        hidden_flow = self._create_certificate_flow(
            course_id=other_course_id,
            grade_id=other_grade_id,
            title=f"Atividade relatorio oculta {uuid4().hex[:8]}",
        )
        allowed_certificate_id = allowed_flow["submission"]["certificate_id"]
        hidden_certificate_id = hidden_flow["submission"]["certificate_id"]
        validator = self._create_account(
            profile=UserProfile.VALIDADOR,
            capabilities=(Capability.VIEW_OPERATIONAL_REPORTS,),
        )
        self._assign_validator_course(validator, course_id)

        client = self._login_client(validator)
        try:
            report_response = client.get("/academic/reports/pending-validation")
            detail_response = client.get(
                f"/academic/validator-certificates/{allowed_certificate_id}"
            )
            hidden_detail_response = client.get(
                f"/academic/validator-certificates/{hidden_certificate_id}"
            )
            file_response = client.get(
                f"/academic/validator-certificates/{allowed_certificate_id}/file"
            )
            decision_response = client.post(
                f"/academic/validator-certificates/{allowed_certificate_id}/decision",
                json={
                    "decision": "VALIDADO",
                    "justification": "Capacidade de relatório não pode decidir.",
                },
            )

            with psycopg.connect(self.cluster.dsn) as connection:
                connection.execute(
                    """
                    UPDATE sgi_user_capability_grants
                    SET active = FALSE, revoked_at = NOW(), updated_at = NOW()
                    WHERE user_id = %s AND capability = %s
                    """,
                    (validator.user_id, Capability.VIEW_OPERATIONAL_REPORTS.value),
                )
                connection.commit()
            revoked_response = client.get("/academic/reports/pending-validation")
        finally:
            client.__exit__(None, None, None)

        self.assertEqual(report_response.status_code, 200)
        self.assertEqual(report_response.headers["cache-control"], "no-store")
        report_items = report_response.json()["items"]
        self.assertEqual(
            [item["certificate_id"] for item in report_items],
            [allowed_certificate_id],
        )
        self.assertEqual(
            {item["course"]["course_id"] for item in report_items},
            {course_id},
        )
        self.assertNotIn(hidden_certificate_id, report_response.text)
        self.assertEqual(detail_response.status_code, 200)
        self.assertEqual(hidden_detail_response.status_code, 404)
        self.assertEqual(file_response.status_code, 403)
        self.assertEqual(decision_response.status_code, 403)
        self.assertEqual(revoked_response.status_code, 403)
        self.assertEqual(
            revoked_response.json()["detail"]["code"],
            "CAPABILITY_REQUIRED",
        )

    def test_validator_without_scope_is_blocked_and_out_of_scope_is_hidden(
        self,
    ) -> None:
        course_id, grade_id = self._insert_course_with_grade()
        other_course_id, _other_grade_id = self._insert_course_with_grade()
        flow = self._create_certificate_flow(
            course_id=course_id,
            grade_id=grade_id,
            title=f"Atividade fora escopo detalhe {uuid4().hex[:8]}",
        )
        certificate_id = flow["submission"]["certificate_id"]

        validator_without_scope = self._create_account(profile=UserProfile.VALIDADOR)
        no_scope_client = self._login_client(validator_without_scope)
        try:
            no_scope_response = no_scope_client.get(
                f"/academic/validator-certificates/{certificate_id}"
            )
        finally:
            no_scope_client.__exit__(None, None, None)

        validator_other_scope = self._create_account(profile=UserProfile.VALIDADOR)
        self._assign_validator_course(validator_other_scope, other_course_id)
        other_scope_client = self._login_client(validator_other_scope)
        try:
            detail_response = other_scope_client.get(
                f"/academic/validator-certificates/{certificate_id}"
            )
            file_response = other_scope_client.get(
                f"/academic/validator-certificates/{certificate_id}/file"
            )
        finally:
            other_scope_client.__exit__(None, None, None)

        self.assertEqual(no_scope_response.status_code, 403)
        self.assertEqual(detail_response.status_code, 404)
        self.assertEqual(file_response.status_code, 404)

    def test_detail_returns_decision_history_in_reverse_chronological_order(
        self,
    ) -> None:
        course_id, grade_id = self._insert_course_with_grade()
        flow = self._create_certificate_flow(
            course_id=course_id,
            grade_id=grade_id,
            title=f"Atividade ordenacao historico {uuid4().hex[:8]}",
        )
        certificate_id = flow["submission"]["certificate_id"]
        validator = self._create_account(
            profile=UserProfile.VALIDADOR,
            name="Validadora Ordem",
        )
        self._assign_validator_course(validator, course_id)

        client = self._login_client(validator)
        try:
            first_response = client.post(
                f"/academic/validator-certificates/{certificate_id}/decision",
                json={
                    "decision": "VALIDADO_PARCIAL",
                    "homologated_hours": 6,
                    "justification": "Primeira decisão parcial.",
                },
            )
            second_response = client.post(
                f"/academic/validator-certificates/{certificate_id}/decision",
                json={
                    "decision": "DEVOLVIDO_PARA_CORRECAO",
                    "justification": "Segunda decisão para correção.",
                },
            )
            third_response = client.post(
                f"/academic/validator-certificates/{certificate_id}/decision",
                json={
                    "decision": "VALIDADO",
                    "justification": "Terceira decisão final.",
                },
            )
            detail_response = client.get(
                f"/academic/validator-certificates/{certificate_id}"
            )
        finally:
            client.__exit__(None, None, None)

        self.assertEqual(first_response.status_code, 200)
        self.assertEqual(second_response.status_code, 200)
        self.assertEqual(third_response.status_code, 200)
        self.assertEqual(detail_response.status_code, 200)

        payload = detail_response.json()
        self.assertEqual(payload["docente_status"], "VALIDADO")
        self.assertEqual(payload["homologated_hours"], 12)
        self.assertEqual(len(payload["decision_history"]), 3)

        newest_event = payload["decision_history"][0]
        middle_event = payload["decision_history"][1]
        oldest_event = payload["decision_history"][2]

        self.assertEqual(
            newest_event["previous_value"],
            "DEVOLVIDO_PARA_CORRECAO",
        )
        self.assertEqual(newest_event["new_value"], "VALIDADO")
        self.assertEqual(newest_event["responsible_name"], "Validadora Ordem")
        self.assertEqual(newest_event["reason"], "Terceira decisão final.")
        self.assertEqual(newest_event["homologated_hours"], 12)

        self.assertEqual(
            middle_event["previous_value"],
            "VALIDADO_PARCIAL",
        )
        self.assertEqual(
            middle_event["new_value"],
            "DEVOLVIDO_PARA_CORRECAO",
        )
        self.assertEqual(middle_event["reason"], "Segunda decisão para correção.")
        self.assertIsNone(middle_event["homologated_hours"])

        self.assertEqual(oldest_event["previous_value"], "SUBMETIDO")
        self.assertEqual(oldest_event["new_value"], "VALIDADO_PARCIAL")
        self.assertEqual(oldest_event["reason"], "Primeira decisão parcial.")
        self.assertEqual(oldest_event["homologated_hours"], 6)

    def test_validator_opens_certificate_file_through_mediated_route(self) -> None:
        course_id, grade_id = self._insert_course_with_grade()
        flow = self._create_certificate_flow(
            course_id=course_id,
            grade_id=grade_id,
            title=f"Atividade arquivo detalhe {uuid4().hex[:8]}",
        )
        certificate_id = flow["submission"]["certificate_id"]
        validator = self._create_account(profile=UserProfile.VALIDADOR)
        self._assign_validator_course(validator, course_id)

        client = self._login_client(validator)
        try:
            response = client.get(
                f"/academic/validator-certificates/{certificate_id}/file"
            )
        finally:
            client.__exit__(None, None, None)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, b"%PDF-1.4\nconteudo")
        self.assertTrue(response.headers["content-type"].startswith("application/pdf"))
        self.assertIn("comprovante-detalhe.pdf", response.headers["content-disposition"])
        self.assertEqual(response.headers["x-content-type-options"], "nosniff")
        self.assertEqual(response.headers["cache-control"], "private, no-store")

        with psycopg.connect(self.cluster.dsn) as connection:
            audit_row = connection.execute(
                """
                SELECT actor_user_id, detail
                FROM sgi_audit_events
                WHERE action_type = 'CERTIFICATE_EVIDENCE_ACCESSED'
                  AND detail LIKE %s
                ORDER BY occurred_at DESC
                LIMIT 1
                """,
                (f"%resource_id={certificate_id};%",),
            ).fetchone()
        self.assertIsNotNone(audit_row)
        assert audit_row is not None
        self.assertEqual(audit_row[0], validator.user_id)
        self.assertIn(f"course_scope={course_id}", audit_row[1])
        self.assertIn("result=SUCCESS", audit_row[1])
        self.assertIn("correlation_id=", audit_row[1])
        self.assertNotIn("storage", audit_row[1].lower())
        self.assertNotIn("hash", audit_row[1].lower())

    def test_missing_physical_file_is_reported_without_exposing_storage_path(
        self,
    ) -> None:
        course_id, grade_id = self._insert_course_with_grade()
        flow = self._create_certificate_flow(
            course_id=course_id,
            grade_id=grade_id,
            title=f"Atividade arquivo ausente {uuid4().hex[:8]}",
        )
        certificate_id = flow["submission"]["certificate_id"]
        for stored_file in self.upload_dir.rglob("*.bin"):
            stored_file.unlink()

        validator = self._create_account(profile=UserProfile.VALIDADOR)
        self._assign_validator_course(validator, course_id)

        client = self._login_client(validator)
        try:
            detail_response = client.get(
                f"/academic/validator-certificates/{certificate_id}"
            )
            file_response = client.get(
                f"/academic/validator-certificates/{certificate_id}/file"
            )
        finally:
            client.__exit__(None, None, None)

        self.assertEqual(detail_response.status_code, 200)
        self.assertFalse(detail_response.json()["file_available"])
        self.assertNotIn("storage_path", str(detail_response.json()).lower())
        self.assertEqual(file_response.status_code, 404)

    def test_corrupted_file_is_rejected_without_path_or_bytes(self) -> None:
        course_id, grade_id = self._insert_course_with_grade()
        flow = self._create_certificate_flow(
            course_id=course_id,
            grade_id=grade_id,
            title=f"Atividade arquivo corrompido {uuid4().hex[:8]}",
        )
        certificate_id = flow["submission"]["certificate_id"]
        [stored_file] = list(self.upload_dir.rglob("*.bin"))
        stored_file.write_bytes(b"conteudo adulterado")

        validator = self._create_account(profile=UserProfile.VALIDADOR)
        self._assign_validator_course(validator, course_id)
        client = self._login_client(validator)
        try:
            detail_response = client.get(
                f"/academic/validator-certificates/{certificate_id}"
            )
            file_response = client.get(
                f"/academic/validator-certificates/{certificate_id}/file"
            )
        finally:
            client.__exit__(None, None, None)

        self.assertEqual(detail_response.status_code, 200)
        self.assertFalse(detail_response.json()["file_available"])
        self.assertEqual(file_response.status_code, 503)
        self.assertNotIn(str(self.upload_dir).lower(), file_response.text.lower())
        self.assertNotIn("storage_path", file_response.text.lower())
        self.assertNotIn("conteudo adulterado", file_response.text.lower())

        with psycopg.connect(self.cluster.dsn) as connection:
            audit_detail = connection.execute(
                """
                SELECT detail
                FROM sgi_audit_events
                WHERE action_type = 'CERTIFICATE_EVIDENCE_ACCESS_FAILED'
                  AND detail LIKE %s
                ORDER BY occurred_at DESC
                LIMIT 1
                """,
                (f"%resource_id={certificate_id};%",),
            ).fetchone()
        self.assertIsNotNone(audit_detail)
        assert audit_detail is not None
        self.assertIn("reason=INTEGRITY_OR_STORAGE_FAILURE", audit_detail[0])
        self.assertNotIn("path", audit_detail[0].lower())
        self.assertNotIn("hash", audit_detail[0].lower())


if __name__ == "__main__":
    unittest.main()
