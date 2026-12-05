from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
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
from backend.app.services.certificate_metadata import (
    CertificateMetadataService,
    RegisterInstitutionalForwardingCommand,
    UpdateInstitutionalStatusCommand,
)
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


class ValidatorInstitutionalForwardingApiTests(unittest.TestCase):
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
        self.upload_dir = Path(tempfile.mkdtemp(prefix="sgi_inst_forwarding_"))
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
        password: str = "SenhaEncaminha123456",
        name: str | None = None,
    ):
        account = self.identity_service.create_local_identity(
            CreateLocalIdentityCommand(
                name=name or f"Usuario {profile.value} {uuid4().hex[:8]}",
                email=f"encaminha.{profile.value.lower()}.{uuid4().hex}@id.uff.br",
                plain_password=password,
                profile=profile,
            ),
            audit_actor=(
                AuditActor.system()
                if profile in {UserProfile.ADMINISTRADOR, UserProfile.VALIDADOR}
                else None
            ),
            initial_capabilities=(
                (
                    Capability.VALIDATE_CERTIFICATES,
                    Capability.MANAGE_INSTITUTIONAL_FOLLOWUP,
                )
                if profile is UserProfile.VALIDADOR
                else ()
            ),
        )
        if profile is UserProfile.ALUNO:
            seed_confirmed_student_identity(self.cluster.dsn, account)
        return account

    def _login_client(
        self,
        account,
        password: str = "SenhaEncaminha123456",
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

    def _insert_course_with_grade(self) -> tuple[str, str]:
        suffix = uuid4().hex
        course_id = f"curso-encaminha-{suffix}"
        grade_id = f"grade-encaminha-{suffix}"
        course_code = f"ENC{suffix[:6]}"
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
                    (course_id, f"Curso Encaminha {course_code}", course_code),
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
                    (grade_id, course_id, f"Grade Encaminha {course_code}"),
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
                        %s, %s, %s, 'AC', 'ATIVIDADE_AC', NULL, NULL, NULL,
                        'OCCURRENCE', 100, 'HOURS', TRUE, FALSE, TRUE,
                        NOW(), NOW()
                    )
                    """,
                    (f"rule-{grade_id}-ac", course_id, grade_id),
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
    ) -> dict[str, object]:
        return {
            "course_id": course_id,
            "grade_id": grade_id,
            "enrollment": f"MAT{uuid4().hex[:10].upper()}",
            "current_period": 2,
            "academic_status": "ATIVO",
            "admission_year": 2026,
        }

    def _metadata_payload(
        self,
        *,
        title: str,
        declared_hours: int = 12,
    ) -> dict[str, object]:
        return {
            "activity_title": title,
            "category_id": "ATIVIDADE_AC",
            "category_nature": "AC",
            "subtype": None,
            "declared_hours": declared_hours,
            "realization_month": 4,
            "realization_year": 2026,
            "reference_semester": "2026.1",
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
        declared_hours: int = 12,
    ) -> dict[str, object]:
        student = self._create_account(profile=UserProfile.ALUNO)
        client = self._login_client(student)
        try:
            profile_response = client.put(
                "/academic/profile",
                json=self._profile_payload(course_id=course_id, grade_id=grade_id),
            )
            metadata_response = client.post(
                "/academic/certificate-metadata",
                json=self._metadata_payload(
                    title=title,
                    declared_hours=declared_hours,
                ),
            )
            self.assertEqual(profile_response.status_code, 200, profile_response.text)
            self.assertEqual(
                metadata_response.status_code,
                200,
                metadata_response.text,
            )
            metadata_id = metadata_response.json()["metadata_id"]
            upload_response = client.post(
                f"/academic/certificate-metadata/{metadata_id}/file",
                content=b"%PDF-1.4\nconteudo",
                headers={
                    "Content-Type": "application/pdf",
                    "X-SGI-Filename": "comprovante-encaminha.pdf",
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

    def _approve_certificate(
        self,
        client: TestClient,
        certificate_id: str,
        *,
        decision: str = "VALIDADO",
        homologated_hours: int | None = None,
    ) -> dict[str, object]:
        payload: dict[str, object] = {
            "decision": decision,
            "justification": "Certificado aceito para encaminhamento.",
        }
        if homologated_hours is not None:
            payload["homologated_hours"] = homologated_hours
        response = client.post(
            f"/academic/validator-certificates/{certificate_id}/decision",
            json=payload,
        )
        self.assertEqual(response.status_code, 200)
        return response.json()

    def test_validator_registers_institutional_forwarding_and_preserves_docente_axis(
        self,
    ) -> None:
        course_id, grade_id = self._insert_course_with_grade()
        flow = self._create_certificate_flow(
            course_id=course_id,
            grade_id=grade_id,
            title=f"Atividade encaminhamento nominal {uuid4().hex[:8]}",
        )
        certificate_id = flow["submission"]["certificate_id"]
        validator = self._create_account(
            profile=UserProfile.VALIDADOR,
            name="Validadora Encaminhamento",
        )
        self._assign_validator_course(validator, course_id)

        client = self._login_client(validator)
        try:
            decision_payload = self._approve_certificate(client, certificate_id)
            forwarding_response = client.post(
                f"/academic/validator-certificates/{certificate_id}/institutional-forwarding",
                json={
                    "protocol_reference": "PROTO 2026/001",
                    "forwarded_at": "2026-04-03",
                },
            )
            detail_response = client.get(
                f"/academic/validator-certificates/{certificate_id}"
            )
        finally:
            client.__exit__(None, None, None)

        self.assertEqual(decision_payload["docente_status"], "VALIDADO")
        self.assertEqual(forwarding_response.status_code, 200)
        payload = forwarding_response.json()
        self.assertEqual(payload["certificate_id"], certificate_id)
        self.assertNotIn("docente_status", payload)
        self.assertEqual(
            payload["institutional_status"],
            "ENCAMINHADO_PARA_TRAMITACAO",
        )
        self.assertEqual(
            payload["institutional_forwarding"]["protocol_reference"],
            "PROTO 2026/001",
        )
        self.assertEqual(
            payload["institutional_forwarding"]["forwarded_at"],
            "2026-04-03",
        )
        self.assertEqual(
            payload["institutional_forwarding"]["responsible_name"],
            "Validadora Encaminhamento",
        )
        datetime.fromisoformat(payload["institutional_forwarding"]["registered_at"])
        self.assertEqual(detail_response.status_code, 200)
        self.assertEqual(detail_response.json()["docente_status"], "VALIDADO")
        self.assertEqual(detail_response.json()["homologated_hours"], 12)
        self.assertEqual(
            detail_response.json()["decision_justification"],
            "Certificado aceito para encaminhamento.",
        )
        self.assertEqual(len(detail_response.json()["decision_history"]), 1)
        self.assertEqual(
            detail_response.json()["institutional_status"],
            "ENCAMINHADO_PARA_TRAMITACAO",
        )

        serialized_payload = str(payload).lower()
        self.assertNotIn("metadata_id", serialized_payload)
        self.assertNotIn("file_id", serialized_payload)
        self.assertNotIn("user_id", serialized_payload)
        self.assertNotIn("profile_id", serialized_payload)
        self.assertNotIn("storage_path", serialized_payload)

        with psycopg.connect(self.cluster.dsn) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT
                        submitted.institutional_status,
                        submitted.docente_status,
                        submitted.decision_justification,
                        forwarding.protocol_reference,
                        forwarding.forwarded_at,
                        forwarding.responsible_user_id,
                        forwarding.status
                    FROM sgi_submitted_certificates AS submitted
                    INNER JOIN sgi_institutional_forwardings AS forwarding
                        ON forwarding.certificate_id = submitted.certificate_id
                    WHERE submitted.certificate_id = %s
                    """,
                    (certificate_id,),
                )
                row = cursor.fetchone()
                cursor.execute(
                    """
                    SELECT outbox.status, task.status,
                           outbox.correlation_id, task.correlation_id
                    FROM sgi_notification_outbox AS outbox
                    INNER JOIN sgi_task_queue AS task
                      ON task.metadata->>'outbox_id' = outbox.outbox_id
                    WHERE outbox.related_entity_id = %s
                      AND outbox.channel = 'INTERNAL'
                      AND outbox.event_type = 'CONFIRMACAO_ACADEMICA_REGISTRADA'
                    """,
                    (certificate_id,),
                )
                operational_rows = cursor.fetchall()

        self.assertIsNotNone(row)
        self.assertEqual(row[0], "ENCAMINHADO_PARA_TRAMITACAO")
        self.assertEqual(row[1], "VALIDADO")
        self.assertEqual(row[2], "Certificado aceito para encaminhamento.")
        self.assertEqual(row[3], "PROTO 2026/001")
        self.assertEqual(row[4], date(2026, 4, 3))
        self.assertEqual(row[5], validator.user_id)
        self.assertEqual(row[6], "ENCAMINHADO_PARA_TRAMITACAO")
        self.assertEqual(operational_rows, [])

    def test_institutional_mutations_fail_closed_without_audit_service(self) -> None:
        course_id, grade_id = self._insert_course_with_grade()
        flow = self._create_certificate_flow(
            course_id=course_id,
            grade_id=grade_id,
            title=f"Atividade institucional sem auditoria {uuid4().hex[:8]}",
        )
        certificate_id = flow["submission"]["certificate_id"]
        validator = self._create_account(profile=UserProfile.VALIDADOR)
        self._assign_validator_course(validator, course_id)

        client = self._login_client(validator)
        try:
            self._approve_certificate(client, certificate_id)
        finally:
            client.__exit__(None, None, None)

        service_without_audit = CertificateMetadataService(
            repository=self.academic_repository,
            evidence_storage=self.app.state.evidence_storage,
            max_upload_bytes=2_000_000,
            current_capability_repository=self.app.state.privilege_repository,
            current_account_repository=self.repository,
        )
        with self.assertRaisesRegex(RuntimeError, "Audit service is required"):
            service_without_audit.register_validator_institutional_forwarding(
                validator,
                certificate_id=certificate_id,
                course_ids=(course_id,),
                command=RegisterInstitutionalForwardingCommand(
                    protocol_reference="PROTO-SEM-AUDITORIA",
                    forwarded_at="2026-04-03",
                ),
            )

        client = self._login_client(validator)
        try:
            forwarding_response = client.post(
                f"/academic/validator-certificates/{certificate_id}/institutional-forwarding",
                json={
                    "protocol_reference": "PROTO-COM-AUDITORIA",
                    "forwarded_at": "2026-04-03",
                },
            )
        finally:
            client.__exit__(None, None, None)
        self.assertEqual(forwarding_response.status_code, 200)

        with self.assertRaisesRegex(RuntimeError, "Audit service is required"):
            service_without_audit.update_validator_institutional_status(
                validator,
                certificate_id=certificate_id,
                course_ids=(course_id,),
                command=UpdateInstitutionalStatusCommand(
                    status="AGUARDANDO_CONFIRMACAO_IDUFF"
                ),
            )

        with psycopg.connect(self.cluster.dsn) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT institutional_status
                    FROM sgi_submitted_certificates
                    WHERE certificate_id = %s
                    """,
                    (certificate_id,),
                )
                self.assertEqual(
                    cursor.fetchone(),
                    ("ENCAMINHADO_PARA_TRAMITACAO",),
                )
                cursor.execute(
                    """
                    SELECT action_type
                    FROM sgi_audit_events
                    WHERE detail LIKE %s
                      AND action_type IN (
                          'INSTITUTIONAL_FORWARDING_RECORDED',
                          'INSTITUTIONAL_STATUS_UPDATED'
                      )
                    ORDER BY occurred_at ASC
                    """,
                    (f"%certificate_id={certificate_id};%",),
                )
                self.assertEqual(
                    cursor.fetchall(),
                    [("INSTITUTIONAL_FORWARDING_RECORDED",)],
                )

    def test_validator_updates_institutional_status_and_preserves_docente_axis(
        self,
    ) -> None:
        course_id, grade_id = self._insert_course_with_grade()
        flow = self._create_certificate_flow(
            course_id=course_id,
            grade_id=grade_id,
            title=f"Atividade acompanhamento institucional {uuid4().hex[:8]}",
        )
        certificate_id = flow["submission"]["certificate_id"]
        validator = self._create_account(
            profile=UserProfile.VALIDADOR,
            name="Validadora Seguimento",
        )
        self._assign_validator_course(validator, course_id)

        client = self._login_client(validator)
        try:
            self._approve_certificate(client, certificate_id)
            forwarding_response = client.post(
                f"/academic/validator-certificates/{certificate_id}/institutional-forwarding",
                json={
                    "protocol_reference": "PROTO 2026/ACOMP",
                    "forwarded_at": "2026-04-03",
                },
            )
            awaiting_response = client.patch(
                f"/academic/validator-certificates/{certificate_id}/institutional-forwarding",
                json={"status": "AGUARDANDO_CONFIRMACAO_IDUFF"},
            )
            confirmed_response = client.patch(
                f"/academic/validator-certificates/{certificate_id}/institutional-forwarding",
                json={"status": "CONFIRMADO_ACADEMICAMENTE"},
            )
            detail_response = client.get(
                f"/academic/validator-certificates/{certificate_id}"
            )
        finally:
            client.__exit__(None, None, None)

        self.assertEqual(forwarding_response.status_code, 200)
        self.assertEqual(awaiting_response.status_code, 200)
        awaiting_payload = awaiting_response.json()
        self.assertNotIn("docente_status", awaiting_payload)
        self.assertEqual(
            awaiting_payload["institutional_status"],
            "AGUARDANDO_CONFIRMACAO_IDUFF",
        )
        self.assertEqual(
            awaiting_payload["institutional_forwarding"]["protocol_reference"],
            "PROTO 2026/ACOMP",
        )
        self.assertEqual(
            awaiting_payload["institutional_forwarding"]["forwarded_at"],
            "2026-04-03",
        )
        self.assertEqual(
            awaiting_payload["institutional_forwarding"]["responsible_name"],
            "Validadora Seguimento",
        )
        self.assertEqual(confirmed_response.status_code, 200)
        confirmed_payload = confirmed_response.json()
        self.assertNotIn("docente_status", confirmed_payload)
        self.assertEqual(
            confirmed_payload["institutional_status"],
            "CONFIRMADO_ACADEMICAMENTE",
        )
        self.assertEqual(detail_response.status_code, 200)
        self.assertEqual(
            detail_response.json()["institutional_status"],
            "CONFIRMADO_ACADEMICAMENTE",
        )
        self.assertEqual(detail_response.json()["docente_status"], "VALIDADO")

        with psycopg.connect(self.cluster.dsn) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT institutional_status, docente_status, decision_justification
                    FROM sgi_submitted_certificates
                    WHERE certificate_id = %s
                    """,
                    (certificate_id,),
                )
                submitted_row = cursor.fetchone()
                cursor.execute(
                    """
                    SELECT status
                    FROM sgi_institutional_forwardings
                    WHERE certificate_id = %s
                    ORDER BY registered_at ASC
                    """,
                    (certificate_id,),
                )
                status_rows = cursor.fetchall()
                cursor.execute(
                    """
                    SELECT COUNT(*)
                    FROM sgi_certificate_status_history
                    WHERE certificate_id = %s
                      AND status_type = 'docente'
                    """,
                    (certificate_id,),
                )
                docente_history_count = cursor.fetchone()[0]
                cursor.execute(
                    """
                    SELECT action_type, actor_user_id, detail
                    FROM sgi_audit_events
                    WHERE detail LIKE %s
                      AND action_type IN (
                          'INSTITUTIONAL_FORWARDING_RECORDED',
                          'INSTITUTIONAL_STATUS_UPDATED'
                      )
                    ORDER BY occurred_at ASC
                    """,
                    (f"%certificate_id={certificate_id};%",),
                )
                audit_rows = cursor.fetchall()
                cursor.execute(
                    """
                    SELECT outbox.status, task.status,
                           outbox.correlation_id, task.correlation_id
                    FROM sgi_notification_outbox AS outbox
                    INNER JOIN sgi_task_queue AS task
                      ON task.metadata->>'outbox_id' = outbox.outbox_id
                    WHERE outbox.related_entity_id = %s
                      AND outbox.channel = 'INTERNAL'
                      AND outbox.event_type = 'CONFIRMACAO_ACADEMICA_REGISTRADA'
                    ORDER BY outbox.created_at ASC
                    """,
                    (certificate_id,),
                )
                operational_rows = cursor.fetchall()

        self.assertEqual(
            submitted_row,
            (
                "CONFIRMADO_ACADEMICAMENTE",
                "VALIDADO",
                "Certificado aceito para encaminhamento.",
            ),
        )
        self.assertEqual(
            [row[0] for row in status_rows],
            [
                "ENCAMINHADO_PARA_TRAMITACAO",
                "AGUARDANDO_CONFIRMACAO_IDUFF",
                "CONFIRMADO_ACADEMICAMENTE",
            ],
        )
        self.assertEqual(
            audit_rows,
            [
                (
                    "INSTITUTIONAL_FORWARDING_RECORDED",
                    validator.user_id,
                    (
                        f"entity=certificate;certificate_id={certificate_id};"
                        "institutional_status=ENCAMINHADO_PARA_TRAMITACAO"
                    ),
                ),
                (
                    "INSTITUTIONAL_STATUS_UPDATED",
                    validator.user_id,
                    (
                        f"entity=certificate;certificate_id={certificate_id};"
                        "institutional_status=AGUARDANDO_CONFIRMACAO_IDUFF"
                    ),
                ),
                (
                    "INSTITUTIONAL_STATUS_UPDATED",
                    validator.user_id,
                    (
                        f"entity=certificate;certificate_id={certificate_id};"
                        "institutional_status=CONFIRMADO_ACADEMICAMENTE"
                    ),
                ),
            ],
        )
        self.assertEqual(len(operational_rows), 1)
        self.assertTrue(
            all(
                row[0:2] == ("DELIVERED", "SUCCEEDED")
                and row[2] == row[3]
                for row in operational_rows
            )
        )
        self.assertEqual(docente_history_count, 1)

    def test_institutional_status_update_rejects_invalid_status_without_changes(
        self,
    ) -> None:
        course_id, grade_id = self._insert_course_with_grade()
        flow = self._create_certificate_flow(
            course_id=course_id,
            grade_id=grade_id,
            title=f"Atividade status invalido {uuid4().hex[:8]}",
        )
        certificate_id = flow["submission"]["certificate_id"]
        validator = self._create_account(profile=UserProfile.VALIDADOR)
        self._assign_validator_course(validator, course_id)

        client = self._login_client(validator)
        try:
            self._approve_certificate(client, certificate_id)
            missing_forwarding_response = client.patch(
                f"/academic/validator-certificates/{certificate_id}/institutional-forwarding",
                json={"status": "AGUARDANDO_CONFIRMACAO_IDUFF"},
            )
            forwarding_response = client.post(
                f"/academic/validator-certificates/{certificate_id}/institutional-forwarding",
                json={"protocol_reference": "PROTO 2026/STATUS"},
            )
            invalid_sem_response = client.patch(
                f"/academic/validator-certificates/{certificate_id}/institutional-forwarding",
                json={"status": "SEM_ENCAMINHAMENTO_INSTITUCIONAL"},
            )
            invalid_unknown_response = client.patch(
                f"/academic/validator-certificates/{certificate_id}/institutional-forwarding",
                json={"status": "INTEGRADO_IDUFF"},
            )
            same_status_response = client.patch(
                f"/academic/validator-certificates/{certificate_id}/institutional-forwarding",
                json={"status": "ENCAMINHADO_PARA_TRAMITACAO"},
            )
            detail_response = client.get(
                f"/academic/validator-certificates/{certificate_id}"
            )
        finally:
            client.__exit__(None, None, None)

        self.assertEqual(missing_forwarding_response.status_code, 400)
        self.assertEqual(forwarding_response.status_code, 200)
        self.assertEqual(invalid_sem_response.status_code, 400)
        self.assertEqual(invalid_unknown_response.status_code, 400)
        self.assertEqual(same_status_response.status_code, 400)
        self.assertNotIn("Traceback", str(invalid_unknown_response.json()))
        self.assertEqual(detail_response.status_code, 200)
        self.assertEqual(
            detail_response.json()["institutional_status"],
            "ENCAMINHADO_PARA_TRAMITACAO",
        )
        self.assertEqual(detail_response.json()["docente_status"], "VALIDADO")

        with psycopg.connect(self.cluster.dsn) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT status
                    FROM sgi_institutional_forwardings
                    WHERE certificate_id = %s
                    """,
                    (certificate_id,),
                )
                status_rows = cursor.fetchall()

        self.assertEqual(
            [row[0] for row in status_rows],
            ["ENCAMINHADO_PARA_TRAMITACAO"],
        )

    def test_validator_registers_partial_decision_forwarding_with_positive_hours(
        self,
    ) -> None:
        course_id, grade_id = self._insert_course_with_grade()
        flow = self._create_certificate_flow(
            course_id=course_id,
            grade_id=grade_id,
            title=f"Atividade parcial encaminhamento {uuid4().hex[:8]}",
            declared_hours=12,
        )
        certificate_id = flow["submission"]["certificate_id"]
        validator = self._create_account(
            profile=UserProfile.VALIDADOR,
            name="Validadora Parcial",
        )
        self._assign_validator_course(validator, course_id)

        client = self._login_client(validator)
        try:
            decision_payload = self._approve_certificate(
                client,
                certificate_id,
                decision="VALIDADO_PARCIAL",
                homologated_hours=5,
            )
            forwarding_response = client.post(
                f"/academic/validator-certificates/{certificate_id}/institutional-forwarding",
                json={
                    "protocol_reference": "PROTO PARCIAL 2026/001",
                    "forwarded_at": "2026-04-04",
                },
            )
            detail_response = client.get(
                f"/academic/validator-certificates/{certificate_id}"
            )
        finally:
            client.__exit__(None, None, None)

        self.assertEqual(decision_payload["docente_status"], "VALIDADO_PARCIAL")
        self.assertEqual(decision_payload["homologated_hours"], 5)
        self.assertEqual(forwarding_response.status_code, 200)
        payload = forwarding_response.json()
        self.assertNotIn("docente_status", payload)
        self.assertEqual(
            payload["institutional_status"],
            "ENCAMINHADO_PARA_TRAMITACAO",
        )
        self.assertEqual(
            payload["institutional_forwarding"]["protocol_reference"],
            "PROTO PARCIAL 2026/001",
        )
        self.assertEqual(
            payload["institutional_forwarding"]["forwarded_at"],
            "2026-04-04",
        )
        self.assertEqual(
            payload["institutional_forwarding"]["responsible_name"],
            "Validadora Parcial",
        )
        self.assertEqual(detail_response.status_code, 200)
        detail_payload = detail_response.json()
        self.assertEqual(detail_payload["docente_status"], "VALIDADO_PARCIAL")
        self.assertEqual(detail_payload["homologated_hours"], 5)
        self.assertEqual(
            detail_payload["institutional_status"],
            "ENCAMINHADO_PARA_TRAMITACAO",
        )

        with psycopg.connect(self.cluster.dsn) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT
                        submitted.institutional_status,
                        submitted.docente_status,
                        submitted.homologated_hours,
                        forwarding.protocol_reference,
                        forwarding.forwarded_at,
                        forwarding.responsible_user_id
                    FROM sgi_submitted_certificates AS submitted
                    INNER JOIN sgi_institutional_forwardings AS forwarding
                        ON forwarding.certificate_id = submitted.certificate_id
                    WHERE submitted.certificate_id = %s
                    """,
                    (certificate_id,),
                )
                row = cursor.fetchone()

        self.assertIsNotNone(row)
        self.assertEqual(row[0], "ENCAMINHADO_PARA_TRAMITACAO")
        self.assertEqual(row[1], "VALIDADO_PARCIAL")
        self.assertEqual(row[2], 5)
        self.assertEqual(row[3], "PROTO PARCIAL 2026/001")
        self.assertEqual(row[4], date(2026, 4, 4))
        self.assertEqual(row[5], validator.user_id)

    def test_forwarding_derives_date_when_not_supplied(self) -> None:
        course_id, grade_id = self._insert_course_with_grade()
        flow = self._create_certificate_flow(
            course_id=course_id,
            grade_id=grade_id,
            title=f"Atividade data derivada {uuid4().hex[:8]}",
        )
        certificate_id = flow["submission"]["certificate_id"]
        validator = self._create_account(profile=UserProfile.VALIDADOR)
        self._assign_validator_course(validator, course_id)

        client = self._login_client(validator)
        try:
            self._approve_certificate(client, certificate_id)
            response = client.post(
                f"/academic/validator-certificates/{certificate_id}/institutional-forwarding",
                json={"protocol_reference": None},
            )
        finally:
            client.__exit__(None, None, None)

        self.assertEqual(response.status_code, 200)
        forwarded_at = date.fromisoformat(
            response.json()["institutional_forwarding"]["forwarded_at"]
        )
        self.assertLessEqual(forwarded_at, datetime.now(UTC).date())

    def test_forwarding_rejects_invalid_inputs_without_changing_institutional_status(
        self,
    ) -> None:
        course_id, grade_id = self._insert_course_with_grade()
        flow = self._create_certificate_flow(
            course_id=course_id,
            grade_id=grade_id,
            title=f"Atividade data invalida {uuid4().hex[:8]}",
        )
        certificate_id = flow["submission"]["certificate_id"]
        validator = self._create_account(profile=UserProfile.VALIDADOR)
        self._assign_validator_course(validator, course_id)
        future_date = (datetime.now(UTC).date() + timedelta(days=2)).isoformat()

        client = self._login_client(validator)
        try:
            self._approve_certificate(client, certificate_id)
            invalid_date_response = client.post(
                f"/academic/validator-certificates/{certificate_id}/institutional-forwarding",
                json={"forwarded_at": "2026-99-99"},
            )
            future_date_response = client.post(
                f"/academic/validator-certificates/{certificate_id}/institutional-forwarding",
                json={"forwarded_at": future_date},
            )
            short_protocol_response = client.post(
                f"/academic/validator-certificates/{certificate_id}/institutional-forwarding",
                json={"protocol_reference": "AB"},
            )
            forged_payload_response = client.post(
                f"/academic/validator-certificates/{certificate_id}/institutional-forwarding",
                json={
                    "protocol_reference": "PROTO 2026/002",
                    "responsible_user_id": "usuario-forjado",
                    "status": "CONFIRMADO_ACADEMICAMENTE",
                },
            )
            detail_response = client.get(
                f"/academic/validator-certificates/{certificate_id}"
            )
        finally:
            client.__exit__(None, None, None)

        self.assertEqual(invalid_date_response.status_code, 400)
        self.assertEqual(future_date_response.status_code, 400)
        self.assertEqual(short_protocol_response.status_code, 400)
        self.assertEqual(forged_payload_response.status_code, 422)
        self.assertNotIn("Traceback", str(invalid_date_response.json()))
        self.assertEqual(detail_response.status_code, 200)
        self.assertEqual(
            detail_response.json()["institutional_status"],
            "SEM_ENCAMINHAMENTO_INSTITUCIONAL",
        )
        self.assertIsNone(detail_response.json()["institutional_forwarding"])

    def test_forwarding_requires_authentication_validator_profile_and_course_scope(
        self,
    ) -> None:
        course_id, grade_id = self._insert_course_with_grade()
        other_course_id, _other_grade_id = self._insert_course_with_grade()
        flow = self._create_certificate_flow(
            course_id=course_id,
            grade_id=grade_id,
            title=f"Atividade autorizacao encaminha {uuid4().hex[:8]}",
        )
        certificate_id = flow["submission"]["certificate_id"]
        validator = self._create_account(profile=UserProfile.VALIDADOR)
        self._assign_validator_course(validator, course_id)
        validator_client = self._login_client(validator)
        try:
            self._approve_certificate(validator_client, certificate_id)
        finally:
            validator_client.__exit__(None, None, None)

        with TestClient(self.app) as unauthenticated_client:
            unauthenticated_response = unauthenticated_client.post(
                f"/academic/validator-certificates/{certificate_id}/institutional-forwarding",
                json={"protocol_reference": "PROTO 2026/003"},
            )

        student_client = self._login_client(flow["student"])
        try:
            student_response = student_client.post(
                f"/academic/validator-certificates/{certificate_id}/institutional-forwarding",
                json={"protocol_reference": "PROTO 2026/003"},
            )
        finally:
            student_client.__exit__(None, None, None)

        admin = self._create_account(profile=UserProfile.ADMINISTRADOR)
        admin_client = self._login_client(admin)
        try:
            admin_response = admin_client.post(
                f"/academic/validator-certificates/{certificate_id}/institutional-forwarding",
                json={"protocol_reference": "PROTO 2026/003"},
            )
        finally:
            admin_client.__exit__(None, None, None)

        validator_without_scope = self._create_account(profile=UserProfile.VALIDADOR)
        no_scope_client = self._login_client(validator_without_scope)
        try:
            no_scope_response = no_scope_client.post(
                f"/academic/validator-certificates/{certificate_id}/institutional-forwarding",
                json={"protocol_reference": "PROTO 2026/003"},
            )
        finally:
            no_scope_client.__exit__(None, None, None)

        validator_other_scope = self._create_account(profile=UserProfile.VALIDADOR)
        self._assign_validator_course(validator_other_scope, other_course_id)
        other_scope_client = self._login_client(validator_other_scope)
        try:
            other_scope_response = other_scope_client.post(
                f"/academic/validator-certificates/{certificate_id}/institutional-forwarding",
                json={"protocol_reference": "PROTO 2026/003"},
            )
        finally:
            other_scope_client.__exit__(None, None, None)

        self.assertEqual(unauthenticated_response.status_code, 401)
        self.assertEqual(student_response.status_code, 403)
        self.assertEqual(admin_response.status_code, 403)
        self.assertEqual(no_scope_response.status_code, 403)
        self.assertEqual(other_scope_response.status_code, 404)

    def test_institutional_status_update_requires_validator_profile_and_course_scope(
        self,
    ) -> None:
        course_id, grade_id = self._insert_course_with_grade()
        other_course_id, _other_grade_id = self._insert_course_with_grade()
        flow = self._create_certificate_flow(
            course_id=course_id,
            grade_id=grade_id,
            title=f"Atividade autorizacao status {uuid4().hex[:8]}",
        )
        certificate_id = flow["submission"]["certificate_id"]
        validator = self._create_account(profile=UserProfile.VALIDADOR)
        self._assign_validator_course(validator, course_id)
        validator_client = self._login_client(validator)
        try:
            self._approve_certificate(validator_client, certificate_id)
            forwarding_response = validator_client.post(
                f"/academic/validator-certificates/{certificate_id}/institutional-forwarding",
                json={"protocol_reference": "PROTO 2026/AUTH"},
            )
        finally:
            validator_client.__exit__(None, None, None)
        self.assertEqual(forwarding_response.status_code, 200)

        with TestClient(self.app) as unauthenticated_client:
            unauthenticated_response = unauthenticated_client.patch(
                f"/academic/validator-certificates/{certificate_id}/institutional-forwarding",
                json={"status": "AGUARDANDO_CONFIRMACAO_IDUFF"},
            )

        student_client = self._login_client(flow["student"])
        try:
            student_response = student_client.patch(
                f"/academic/validator-certificates/{certificate_id}/institutional-forwarding",
                json={"status": "AGUARDANDO_CONFIRMACAO_IDUFF"},
            )
        finally:
            student_client.__exit__(None, None, None)

        admin = self._create_account(profile=UserProfile.ADMINISTRADOR)
        admin_client = self._login_client(admin)
        try:
            admin_response = admin_client.patch(
                f"/academic/validator-certificates/{certificate_id}/institutional-forwarding",
                json={"status": "AGUARDANDO_CONFIRMACAO_IDUFF"},
            )
        finally:
            admin_client.__exit__(None, None, None)

        validator_without_scope = self._create_account(profile=UserProfile.VALIDADOR)
        no_scope_client = self._login_client(validator_without_scope)
        try:
            no_scope_response = no_scope_client.patch(
                f"/academic/validator-certificates/{certificate_id}/institutional-forwarding",
                json={"status": "AGUARDANDO_CONFIRMACAO_IDUFF"},
            )
        finally:
            no_scope_client.__exit__(None, None, None)

        validator_other_scope = self._create_account(profile=UserProfile.VALIDADOR)
        self._assign_validator_course(validator_other_scope, other_course_id)
        other_scope_client = self._login_client(validator_other_scope)
        try:
            other_scope_response = other_scope_client.patch(
                f"/academic/validator-certificates/{certificate_id}/institutional-forwarding",
                json={"status": "AGUARDANDO_CONFIRMACAO_IDUFF"},
            )
        finally:
            other_scope_client.__exit__(None, None, None)

        self.assertEqual(unauthenticated_response.status_code, 401)
        self.assertEqual(student_response.status_code, 403)
        self.assertEqual(admin_response.status_code, 403)
        self.assertEqual(no_scope_response.status_code, 403)
        self.assertEqual(other_scope_response.status_code, 404)

    def test_forwarding_rejects_certificate_without_hour_generating_docente_decision(
        self,
    ) -> None:
        course_id, grade_id = self._insert_course_with_grade()
        flow = self._create_certificate_flow(
            course_id=course_id,
            grade_id=grade_id,
            title=f"Atividade sem aproveitamento {uuid4().hex[:8]}",
        )
        certificate_id = flow["submission"]["certificate_id"]
        validator = self._create_account(profile=UserProfile.VALIDADOR)
        self._assign_validator_course(validator, course_id)

        client = self._login_client(validator)
        try:
            submitted_response = client.post(
                f"/academic/validator-certificates/{certificate_id}/institutional-forwarding",
                json={"protocol_reference": "PROTO 2026/004"},
            )
            refused_response = client.post(
                f"/academic/validator-certificates/{certificate_id}/decision",
                json={
                    "decision": "RECUSADO",
                    "justification": "Certificado recusado.",
                },
            )
            refused_forwarding_response = client.post(
                f"/academic/validator-certificates/{certificate_id}/institutional-forwarding",
                json={"protocol_reference": "PROTO 2026/004"},
            )
            detail_response = client.get(
                f"/academic/validator-certificates/{certificate_id}"
            )
        finally:
            client.__exit__(None, None, None)

        self.assertEqual(submitted_response.status_code, 400)
        self.assertEqual(refused_response.status_code, 200)
        self.assertEqual(refused_forwarding_response.status_code, 400)
        self.assertEqual(
            refused_forwarding_response.json()["detail"],
            "Apenas certificado com decisão docente aproveitável pode ser encaminhado.",
        )
        self.assertEqual(detail_response.status_code, 200)
        self.assertEqual(detail_response.json()["docente_status"], "RECUSADO")
        self.assertEqual(
            detail_response.json()["institutional_status"],
            "SEM_ENCAMINHAMENTO_INSTITUCIONAL",
        )
        self.assertIsNone(detail_response.json()["institutional_forwarding"])

    def test_forwarding_rejects_second_manual_registration(self) -> None:
        course_id, grade_id = self._insert_course_with_grade()
        flow = self._create_certificate_flow(
            course_id=course_id,
            grade_id=grade_id,
            title=f"Atividade encaminha duplicado {uuid4().hex[:8]}",
        )
        certificate_id = flow["submission"]["certificate_id"]
        validator = self._create_account(profile=UserProfile.VALIDADOR)
        self._assign_validator_course(validator, course_id)

        client = self._login_client(validator)
        try:
            self._approve_certificate(client, certificate_id)
            first_response = client.post(
                f"/academic/validator-certificates/{certificate_id}/institutional-forwarding",
                json={"protocol_reference": "PROTO 2026/005"},
            )
            second_response = client.post(
                f"/academic/validator-certificates/{certificate_id}/institutional-forwarding",
                json={"protocol_reference": "PROTO 2026/006"},
            )
        finally:
            client.__exit__(None, None, None)

        self.assertEqual(first_response.status_code, 200)
        self.assertEqual(second_response.status_code, 400)
        self.assertEqual(
            second_response.json()["detail"],
            "Encaminhamento institucional já registrado para este certificado.",
        )


if __name__ == "__main__":
    unittest.main()
