from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
import shutil
import tempfile
import unittest
from urllib.parse import urlencode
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
from backend.tests.identity_test_support import seed_confirmed_student_identity


class ValidatorQueueApiTests(unittest.TestCase):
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
        self.upload_dir = Path(tempfile.mkdtemp(prefix="sgi_validator_queue_"))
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
        password: str = "SenhaFila123456",
        name: str | None = None,
    ):
        account = self.identity_service.create_local_identity(
            CreateLocalIdentityCommand(
                name=name or f"Usuario {profile.value} {uuid4().hex[:8]}",
                email=f"fila.{profile.value.lower()}.{uuid4().hex}@id.uff.br",
                plain_password=password,
                profile=profile,
            ),
            audit_actor=(
                AuditActor.system()
                if profile in {UserProfile.ADMINISTRADOR, UserProfile.VALIDADOR}
                else None
            ),
            initial_capabilities=(
                (Capability.VALIDATE_CERTIFICATES,)
                if profile is UserProfile.VALIDADOR
                else ()
            ),
        )
        if profile is UserProfile.ALUNO:
            seed_confirmed_student_identity(self.cluster.dsn, account)
        return account

    def _login_client(self, account, password: str = "SenhaFila123456") -> TestClient:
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
        course_id = f"curso-fila-{suffix}"
        grade_id = f"grade-fila-{suffix}"
        course_code = f"FILA{suffix[:6]}"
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
                    (course_id, f"Curso Fila {course_code}", course_code),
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
                    (grade_id, course_id, grade_name or f"Grade Fila {course_code}"),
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
                    (course_id, "ATIVIDADE_AC", "Atividades Complementares", "AC"),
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
        category_nature: str = "AC",
        reference_semester: str = "2026.1",
        submit: bool = True,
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
                json=self._metadata_payload(
                    title=title,
                    category_nature=category_nature,
                    reference_semester=reference_semester,
                ),
            )
            metadata_id = metadata_response.json()["metadata_id"]
            upload_response = client.post(
                f"/academic/certificate-metadata/{metadata_id}/file",
                content=b"%PDF-1.4\nconteudo",
                headers={
                    "Content-Type": "application/pdf",
                    "X-SGI-Filename": "comprovante-fila.pdf",
                    "If-Match": metadata_response.headers["etag"],
                    "Idempotency-Key": str(uuid4()),
                },
            )
            submit_response = (
                client.post(
                    f"/academic/certificate-metadata/{metadata_id}/submit",
                    headers={"If-Match": upload_response.headers["etag"]},
                )
                if submit
                else None
            )
        finally:
            client.__exit__(None, None, None)

        self.assertEqual(profile_response.status_code, 200)
        self.assertEqual(metadata_response.status_code, 200)
        self.assertEqual(upload_response.status_code, 201)
        if submit_response is not None:
            self.assertEqual(submit_response.status_code, 200)

        return {
            "student": student,
            "profile": profile_response.json(),
            "metadata_id": metadata_id,
            "submission": submit_response.json() if submit_response else None,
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

    def test_validator_queue_requires_authentication_and_validator_profile(
        self,
    ) -> None:
        with TestClient(self.app) as unauthenticated_client:
            unauthenticated_response = unauthenticated_client.get(
                "/academic/validator-queue"
            )

        student = self._create_account(profile=UserProfile.ALUNO)
        student_client = self._login_client(student)
        try:
            student_response = student_client.get("/academic/validator-queue")
        finally:
            student_client.__exit__(None, None, None)

        admin = self._create_account(profile=UserProfile.ADMINISTRADOR)
        admin_client = self._login_client(admin)
        try:
            admin_response = admin_client.get("/academic/validator-queue")
        finally:
            admin_client.__exit__(None, None, None)

        self.assertEqual(unauthenticated_response.status_code, 401)
        self.assertEqual(student_response.status_code, 403)
        self.assertEqual(admin_response.status_code, 403)

    def test_validator_without_active_course_scope_receives_empty_queue(self) -> None:
        course_id, grade_id = self._insert_course_with_grade()
        self._create_certificate_flow(
            course_id=course_id,
            grade_id=grade_id,
            title="Atividade fora do escopo vazio",
        )
        validator = self._create_account(profile=UserProfile.VALIDADOR)

        client = self._login_client(validator)
        try:
            response = client.get("/academic/validator-queue")
        finally:
            client.__exit__(None, None, None)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), [])

    def test_validator_queue_lists_only_submitted_certificates_for_assigned_courses(
        self,
    ) -> None:
        first_course_id, first_grade_id = self._insert_course_with_grade()
        second_course_id, second_grade_id = self._insert_course_with_grade()
        unassigned_course_id, unassigned_grade_id = self._insert_course_with_grade()
        first_title = f"Atividade curso permitido A {uuid4().hex[:8]}"
        second_title = f"Atividade curso permitido B {uuid4().hex[:8]}"
        unassigned_title = f"Atividade curso nao atribuido {uuid4().hex[:8]}"
        draft_title = f"Draft nao submetido {uuid4().hex[:8]}"

        self._create_certificate_flow(
            course_id=first_course_id,
            grade_id=first_grade_id,
            title=first_title,
        )
        self._create_certificate_flow(
            course_id=second_course_id,
            grade_id=second_grade_id,
            title=second_title,
        )
        self._create_certificate_flow(
            course_id=unassigned_course_id,
            grade_id=unassigned_grade_id,
            title=unassigned_title,
        )
        self._create_certificate_flow(
            course_id=first_course_id,
            grade_id=first_grade_id,
            title=draft_title,
            submit=False,
        )

        validator = self._create_account(profile=UserProfile.VALIDADOR)
        self._assign_validator_course(validator, first_course_id)
        self._assign_validator_course(validator, second_course_id)

        client = self._login_client(validator)
        try:
            response = client.get("/academic/validator-queue")
        finally:
            client.__exit__(None, None, None)

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        titles = {certificate["activity_title"] for certificate in payload}
        self.assertEqual(titles, {first_title, second_title})

        first_item = payload[0]
        self.assertIn("certificate_id", first_item)
        self.assertIn("student_name", first_item)
        self.assertIn("student_enrollment", first_item)
        self.assertIn("course_name", first_item)
        self.assertIn("course_code", first_item)
        self.assertIn("grade_name", first_item)
        self.assertEqual(first_item["category_nature"], "AC")
        self.assertEqual(first_item["docente_status"], "SUBMETIDO")
        self.assertEqual(
            first_item["institutional_status"],
            "SEM_ENCAMINHAMENTO_INSTITUCIONAL",
        )

        serialized_payload = str(payload).lower()
        self.assertNotIn("metadata_id", serialized_payload)
        self.assertNotIn("file_id", serialized_payload)
        self.assertNotIn("user_id", serialized_payload)
        self.assertNotIn("profile_id", serialized_payload)
        self.assertNotIn("storage_path", serialized_payload)
        self.assertNotIn("original_filename", serialized_payload)
        self.assertNotIn(unassigned_title.lower(), serialized_payload)
        self.assertNotIn(draft_title.lower(), serialized_payload)

    def test_validator_queue_orders_by_recent_submission_and_applies_limit(
        self,
    ) -> None:
        course_id, grade_id = self._insert_course_with_grade()
        older_title = f"Atividade antiga {uuid4().hex[:8]}"
        newer_title = f"Atividade recente {uuid4().hex[:8]}"
        self._create_certificate_flow(
            course_id=course_id,
            grade_id=grade_id,
            title=older_title,
        )
        self._create_certificate_flow(
            course_id=course_id,
            grade_id=grade_id,
            title=newer_title,
        )
        self._set_submitted_at_by_title(
            older_title,
            datetime(2026, 1, 1, 12, 0, tzinfo=UTC),
        )
        self._set_submitted_at_by_title(
            newer_title,
            datetime(2026, 2, 1, 12, 0, tzinfo=UTC),
        )

        validator = self._create_account(profile=UserProfile.VALIDADOR)
        self._assign_validator_course(validator, course_id)

        client = self._login_client(validator)
        try:
            response = client.get("/academic/validator-queue?limit=1")
        finally:
            client.__exit__(None, None, None)

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(len(payload), 1)
        self.assertEqual(payload[0]["activity_title"], newer_title)

    def test_validator_queue_filters_preserve_scope_and_use_and_semantics(
        self,
    ) -> None:
        shared_grade_name = f"Grade compartilhada {uuid4().hex[:8]}"
        assigned_course_id, assigned_grade_id = self._insert_course_with_grade(
            grade_name=shared_grade_name,
        )
        other_assigned_course_id, other_assigned_grade_id = (
            self._insert_course_with_grade()
        )
        unassigned_course_id, unassigned_grade_id = self._insert_course_with_grade(
            grade_name=shared_grade_name,
        )
        target_title = f"Atividade filtro alvo {uuid4().hex[:8]}"
        other_title = f"Atividade filtro secundaria {uuid4().hex[:8]}"
        unassigned_title = f"Atividade filtro fora escopo {uuid4().hex[:8]}"
        shared_student_name = f"Aluno Filtro {uuid4().hex[:8]}"

        self._create_certificate_flow(
            course_id=assigned_course_id,
            grade_id=assigned_grade_id,
            title=target_title,
            student_name=shared_student_name,
            enrollment=f"MATFILTRO{uuid4().hex[:6].upper()}",
            category_nature="AC",
            reference_semester="2026.1",
        )
        self._create_certificate_flow(
            course_id=other_assigned_course_id,
            grade_id=other_assigned_grade_id,
            title=other_title,
            category_nature="AC",
            reference_semester="2026.2",
        )
        self._create_certificate_flow(
            course_id=unassigned_course_id,
            grade_id=unassigned_grade_id,
            title=unassigned_title,
            student_name=shared_student_name,
            category_nature="AC",
            reference_semester="2026.1",
        )

        validator = self._create_account(profile=UserProfile.VALIDADOR)
        self._assign_validator_course(validator, assigned_course_id)
        self._assign_validator_course(validator, other_assigned_course_id)

        cases = [
            ({"student": shared_student_name}, {target_title}),
            ({"reference_semester": "2026.1"}, {target_title}),
            ({"category_nature": "AC"}, {target_title, other_title}),
            ({"grade": shared_grade_name}, {target_title}),
            ({"docente_status": "SUBMETIDO"}, {target_title, other_title}),
            (
                {"institutional_status": "SEM_ENCAMINHAMENTO_INSTITUCIONAL"},
                {target_title, other_title},
            ),
            (
                {
                    "student": shared_student_name,
                    "reference_semester": "2026.1",
                    "category_nature": "AC",
                    "grade": shared_grade_name,
                    "docente_status": "SUBMETIDO",
                    "institutional_status": "SEM_ENCAMINHAMENTO_INSTITUCIONAL",
                },
                {target_title},
            ),
        ]

        client = self._login_client(validator)
        try:
            for params, expected_titles in cases:
                with self.subTest(query=urlencode(params)):
                    response = client.get("/academic/validator-queue", params=params)
                    self.assertEqual(response.status_code, 200)
                    titles = {
                        certificate["activity_title"]
                        for certificate in response.json()
                    }
                    self.assertEqual(titles, expected_titles)
                    self.assertNotIn(unassigned_title, titles)
        finally:
            client.__exit__(None, None, None)

    def test_validator_queue_escapes_special_characters_in_text_filters(
        self,
    ) -> None:
        course_id, grade_id = self._insert_course_with_grade(
            grade_name="Grade com caractere especial 50%_Real",
        )
        special_student_name = "Aluno 50%_Real"
        target_title = "Atividade caractere especial %_"
        control_title = "Atividade controle sem caractere"

        self._create_certificate_flow(
            course_id=course_id,
            grade_id=grade_id,
            title=target_title,
            student_name=special_student_name,
            enrollment="MAT50REAL01",
            category_nature="AC",
            reference_semester="2026.1",
        )
        self._create_certificate_flow(
            course_id=course_id,
            grade_id=grade_id,
            title=control_title,
            student_name="Aluno Controle",
            enrollment="MATCONTROLE01",
            category_nature="AC",
            reference_semester="2026.1",
        )

        validator = self._create_account(profile=UserProfile.VALIDADOR)
        self._assign_validator_course(validator, course_id)

        client = self._login_client(validator)
        try:
            response = client.get(
                "/academic/validator-queue",
                params={
                    "student": special_student_name,
                    "grade": "Grade com caractere especial 50%_Real",
                },
            )
        finally:
            client.__exit__(None, None, None)

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(
            [certificate["activity_title"] for certificate in payload],
            [target_title],
        )

    def test_validator_queue_rejects_invalid_filter_values(self) -> None:
        validator = self._create_account(profile=UserProfile.VALIDADOR)

        client = self._login_client(validator)
        try:
            invalid_student_response = client.get(
                "/academic/validator-queue?student=a"
            )
            invalid_reference_response = client.get(
                "/academic/validator-queue?reference_semester=2026.3"
            )
            invalid_category_response = client.get(
                "/academic/validator-queue?category_nature=INVALIDA"
            )
        finally:
            client.__exit__(None, None, None)

        self.assertEqual(invalid_student_response.status_code, 400)
        self.assertEqual(invalid_reference_response.status_code, 400)
        self.assertEqual(invalid_category_response.status_code, 422)

    def test_validator_queue_rejects_invalid_limit_values(self) -> None:
        course_id, grade_id = self._insert_course_with_grade()
        self._create_certificate_flow(
            course_id=course_id,
            grade_id=grade_id,
            title=f"Atividade limite invalido {uuid4().hex[:8]}",
        )
        validator = self._create_account(profile=UserProfile.VALIDADOR)
        self._assign_validator_course(validator, course_id)

        client = self._login_client(validator)
        try:
            zero_limit_response = client.get("/academic/validator-queue?limit=0")
            over_limit_response = client.get("/academic/validator-queue?limit=101")
        finally:
            client.__exit__(None, None, None)

        self.assertEqual(zero_limit_response.status_code, 422)
        self.assertEqual(over_limit_response.status_code, 422)

    def test_validator_capability_revocation_applies_on_the_next_request(self) -> None:
        course_id, _grade_id = self._insert_course_with_grade()
        validator = self._create_account(profile=UserProfile.VALIDADOR)
        self._assign_validator_course(validator, course_id)

        client = self._login_client(validator)
        try:
            allowed = client.get("/academic/validator-queue")
            with psycopg.connect(self.cluster.dsn) as connection:
                connection.execute(
                    """
                    UPDATE sgi_user_capability_grants
                    SET active = FALSE, revoked_at = NOW(), updated_at = NOW()
                    WHERE user_id = %s AND capability = %s
                    """,
                    (validator.user_id, Capability.VALIDATE_CERTIFICATES.value),
                )
                connection.commit()
            denied = client.get("/academic/validator-queue")
        finally:
            client.__exit__(None, None, None)

        self.assertEqual(allowed.status_code, 200)
        self.assertEqual(denied.status_code, 403)

    def _set_submitted_at_by_title(
        self,
        title: str,
        submitted_at: datetime,
    ) -> None:
        with psycopg.connect(self.cluster.dsn) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    UPDATE sgi_submitted_certificates AS submitted
                    SET submitted_at = %s
                    FROM sgi_certificate_metadata_drafts AS metadata
                    WHERE metadata.metadata_id = submitted.metadata_id
                      AND metadata.activity_title = %s
                    """,
                    (submitted_at, title),
                )
            connection.commit()


if __name__ == "__main__":
    unittest.main()
