from __future__ import annotations

from datetime import datetime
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
from backend.app.services.certificate_metadata import CertificateMetadataService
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


class ValidatorCertificateDecisionApiTests(unittest.TestCase):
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
        self.upload_dir = Path(tempfile.mkdtemp(prefix="sgi_validator_decision_"))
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
        password: str = "SenhaDecisao123456",
        name: str | None = None,
    ):
        account = self.identity_service.create_local_identity(
            CreateLocalIdentityCommand(
                name=name or f"Usuario {profile.value} {uuid4().hex[:8]}",
                email=f"decisao.{profile.value.lower()}.{uuid4().hex}@id.uff.br",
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

    def _login_client(
        self,
        account,
        password: str = "SenhaDecisao123456",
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
        course_id = f"curso-decisao-{suffix}"
        grade_id = f"grade-decisao-{suffix}"
        course_code = f"DEC{suffix[:6]}"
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
                    (course_id, f"Curso Decisao {course_code}", course_code),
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
                    (grade_id, course_id, f"Grade Decisao {course_code}"),
                )
                cursor.executemany(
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
                    [
                        (
                            course_id,
                            "ATIVIDADE_AC",
                            "Atividades Complementares",
                            "AC",
                        ),
                        (
                            course_id,
                            "ATIVIDADE_AC_RECLASSIFICADA",
                            "Atividade AC reclassificada",
                            "AC",
                        ),
                    ],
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
                cursor.executemany(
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
                        %s, %s, %s, 'AC', %s, NULL, NULL, NULL,
                        'OCCURRENCE', %s, 'HOURS', TRUE, FALSE, TRUE,
                        NOW(), NOW()
                    )
                    """,
                    [
                        (
                            f"rule-{grade_id}-ac",
                            course_id,
                            grade_id,
                            "ATIVIDADE_AC",
                            100,
                        ),
                        (
                            f"rule-{grade_id}-ac-reclassificada",
                            course_id,
                            grade_id,
                            "ATIVIDADE_AC_RECLASSIFICADA",
                            4,
                        ),
                    ],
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
        student=None,
    ) -> dict[str, object]:
        student = student or self._create_account(profile=UserProfile.ALUNO)
        client = self._login_client(student)
        try:
            profile_response = client.put(
                "/academic/profile",
                json=self._profile_payload(
                    course_id=course_id,
                    grade_id=grade_id,
                ),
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
                    "X-SGI-Filename": "comprovante-decisao.pdf",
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

    def test_validator_registers_each_valid_decision_and_preserves_institutional_axis(
        self,
    ) -> None:
        course_id, grade_id = self._insert_course_with_grade()
        validator = self._create_account(profile=UserProfile.VALIDADOR)
        self._assign_validator_course(validator, course_id)
        cases = [
            ("VALIDADO", None, 12, "APROVACAO_DOCENTE_REGISTRADA"),
            ("VALIDADO_PARCIAL", 5, 5, "APROVACAO_DOCENTE_REGISTRADA"),
            ("RECUSADO", None, 0, "REPROVACAO_DOCENTE_REGISTRADA"),
            ("DEVOLVIDO_PARA_CORRECAO", None, 0, "CORRECAO_SOLICITADA"),
            ("REDUNDANTE", None, 0, None),
            ("ARQUIVADO", None, 0, None),
        ]

        client = self._login_client(validator)
        try:
            for decision, manual_hours, expected_hours, expected_event in cases:
                with self.subTest(decision=decision):
                    flow = self._create_certificate_flow(
                        course_id=course_id,
                        grade_id=grade_id,
                        title=f"Atividade decisao {decision} {uuid4().hex[:8]}",
                    )
                    certificate_id = flow["submission"]["certificate_id"]
                    justification = f"Justificativa docente para {decision}."
                    request_payload: dict[str, object] = {
                        "decision": decision,
                        "justification": justification,
                    }
                    if manual_hours is not None:
                        request_payload["homologated_hours"] = manual_hours

                    decision_response = client.post(
                        f"/academic/validator-certificates/{certificate_id}/decision",
                        json=request_payload,
                    )
                    detail_response = client.get(
                        f"/academic/validator-certificates/{certificate_id}"
                    )

                    self.assertEqual(decision_response.status_code, 200)
                    payload = decision_response.json()
                    self.assertEqual(payload["certificate_id"], certificate_id)
                    self.assertEqual(payload["docente_status"], decision)
                    self.assertEqual(payload["homologated_hours"], expected_hours)
                    self.assertEqual(payload["decision_justification"], justification)
                    self.assertEqual(payload["decision_author_name"], validator.name)
                    self.assertIsNotNone(payload["decided_at"])
                    datetime.fromisoformat(payload["decided_at"])
                    self.assertEqual(len(payload["decision_history"]), 1)
                    self.assertEqual(
                        payload["decision_history"][0]["status_type"],
                        "docente",
                    )
                    self.assertEqual(
                        payload["decision_history"][0]["previous_value"],
                        "SUBMETIDO",
                    )
                    self.assertEqual(
                        payload["decision_history"][0]["new_value"],
                        decision,
                    )
                    self.assertEqual(
                        payload["decision_history"][0]["responsible_name"],
                        validator.name,
                    )
                    self.assertEqual(
                        payload["decision_history"][0]["reason"],
                        justification,
                    )
                    datetime.fromisoformat(
                        payload["decision_history"][0]["changed_at"]
                    )
                    self.assertEqual(
                        payload["decision_history"][0]["homologated_hours"],
                        expected_hours if expected_hours > 0 else None,
                    )
                    self.assertEqual(
                        payload["institutional_status"],
                        "SEM_ENCAMINHAMENTO_INSTITUCIONAL",
                    )
                    self.assertEqual(detail_response.status_code, 200)
                    self.assertEqual(
                        detail_response.json()["docente_status"],
                        decision,
                    )
                    self.assertEqual(
                        detail_response.json()["homologated_hours"],
                        expected_hours,
                    )
                    self.assertEqual(
                        detail_response.json()["decision_justification"],
                        justification,
                    )
                    self.assertEqual(
                        detail_response.json()["decision_author_name"],
                        validator.name,
                    )
                    self.assertEqual(
                        detail_response.json()["decided_at"],
                        payload["decided_at"],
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
                                SELECT actor_kind, actor_user_id, detail
                                FROM sgi_audit_events
                                WHERE action_type = 'TEACHER_DECISION_RECORDED'
                                  AND detail LIKE %s
                                """,
                                (f"%certificate_id={certificate_id};%",),
                            )
                            audit_rows = cursor.fetchall()
                            cursor.execute(
                                """
                                SELECT outbox.event_type, outbox.status, task.status,
                                       outbox.correlation_id, task.correlation_id
                                FROM sgi_notification_outbox AS outbox
                                INNER JOIN sgi_task_queue AS task
                                  ON task.metadata->>'outbox_id' = outbox.outbox_id
                                WHERE outbox.related_entity_id = %s
                                  AND outbox.event_type = ANY(%s)
                                  AND outbox.channel = 'INTERNAL'
                                """,
                                (
                                    certificate_id,
                                    [
                                        "APROVACAO_DOCENTE_REGISTRADA",
                                        "REPROVACAO_DOCENTE_REGISTRADA",
                                        "CORRECAO_SOLICITADA",
                                    ],
                                ),
                            )
                            operational_rows = cursor.fetchall()
                    self.assertEqual(
                        audit_rows,
                        [
                            (
                                "USER",
                                validator.user_id,
                                (
                                    f"entity=certificate;certificate_id={certificate_id};"
                                    f"docente_status={decision};"
                                    "proposed_category_id=ATIVIDADE_AC;"
                                    "final_category_id=ATIVIDADE_AC"
                                ),
                            )
                        ],
                    )
                    if expected_event is None:
                        self.assertEqual(operational_rows, [])
                    else:
                        self.assertEqual(len(operational_rows), 1)
                        self.assertEqual(
                            operational_rows[0][0:3],
                            (expected_event, "DELIVERED", "SUCCEEDED"),
                        )
                        self.assertEqual(
                            operational_rows[0][3], operational_rows[0][4]
                        )
        finally:
            client.__exit__(None, None, None)

    def test_generic_decision_rejects_duplicate_without_persisting_change(self) -> None:
        course_id, grade_id = self._insert_course_with_grade()
        flow = self._create_certificate_flow(
            course_id=course_id,
            grade_id=grade_id,
            title=f"Atividade duplicidade generica {uuid4().hex[:8]}",
        )
        certificate_id = flow["submission"]["certificate_id"]
        validator = self._create_account(profile=UserProfile.VALIDADOR)
        self._assign_validator_course(validator, course_id)

        client = self._login_client(validator)
        try:
            response = client.post(
                f"/academic/validator-certificates/{certificate_id}/decision",
                json={
                    "decision": "DUPLICADO",
                    "justification": "Tentativa no endpoint genérico.",
                },
            )
            detail_response = client.get(
                f"/academic/validator-certificates/{certificate_id}"
            )
        finally:
            client.__exit__(None, None, None)

        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            response.json()["detail"]["code"],
            "USE_DUPLICATE_DECISION_ENDPOINT",
        )
        self.assertEqual(
            response.json()["detail"]["field_errors"],
            [{"field": "decision", "code": "DUPLICADO_NOT_ALLOWED"}],
        )
        self.assertEqual(detail_response.status_code, 200)
        self.assertEqual(detail_response.json()["docente_status"], "SUBMETIDO")
        self.assertEqual(detail_response.json()["decision_history"], [])

    def test_duplicate_decision_endpoint_confirms_distances_and_replays(self) -> None:
        course_id, grade_id = self._insert_course_with_grade()
        first = self._create_certificate_flow(
            course_id=course_id,
            grade_id=grade_id,
            title=f"Atividade original {uuid4().hex[:8]}",
        )
        student = first["student"]
        confirmed = self._create_certificate_flow(
            course_id=course_id,
            grade_id=grade_id,
            title=f"Atividade duplicada {uuid4().hex[:8]}",
            student=student,
        )
        distant = self._create_certificate_flow(
            course_id=course_id,
            grade_id=grade_id,
            title=f"Atividade nao duplicada {uuid4().hex[:8]}",
            student=student,
        )
        validator = self._create_account(profile=UserProfile.VALIDADOR)
        self._assign_validator_course(validator, course_id)
        client = self._login_client(validator)

        def comparison(base: dict[str, object]) -> dict[str, object]:
            response = client.get(
                "/academic/validator-certificates/"
                f"{base['certificate_id']}/comparisons/{first['submission']['certificate_id']}",
                params={
                    "base_revision_id": base["revision_id"],
                    "target_revision_id": first["submission"]["revision_id"],
                },
            )
            self.assertEqual(response.status_code, 200, response.text)
            return response.json()

        try:
            confirmed_submission = confirmed["submission"]
            confirmed_evidence = comparison(confirmed_submission)
            confirmed_payload = {
                "outcome": "CONFIRMADA",
                "candidate_certificate_id": first["submission"]["certificate_id"],
                "candidate_revision_id": first["submission"]["revision_id"],
                "justification": "Duplicidade confirmada pela comparação humana.",
                "evidence_snapshot_id": confirmed_evidence["evidence_snapshot_id"],
                "evidence_snapshot_digest_sha256": confirmed_evidence[
                    "evidence_snapshot_digest_sha256"
                ],
            }
            confirmed_headers = {
                "If-Match": f'"revision:{confirmed_submission["revision_id"]}"',
                "Idempotency-Key": f"duplicate-confirmed-{uuid4()}",
            }
            missing_precondition_response = client.post(
                "/academic/validator-certificates/"
                f"{confirmed_submission['certificate_id']}/duplicate-decision",
                json=confirmed_payload,
            )
            stale_revision_response = client.post(
                "/academic/validator-certificates/"
                f"{confirmed_submission['certificate_id']}/duplicate-decision",
                json=confirmed_payload,
                headers={
                    "If-Match": '"revision:stale-revision"',
                    "Idempotency-Key": f"duplicate-stale-{uuid4()}",
                },
            )
            mismatched_evidence_response = client.post(
                "/academic/validator-certificates/"
                f"{confirmed_submission['certificate_id']}/duplicate-decision",
                json={
                    **confirmed_payload,
                    "evidence_snapshot_digest_sha256": "0" * 64,
                },
                headers={
                    **confirmed_headers,
                    "Idempotency-Key": f"duplicate-evidence-{uuid4()}",
                },
            )
            confirmed_response = client.post(
                "/academic/validator-certificates/"
                f"{confirmed_submission['certificate_id']}/duplicate-decision",
                json=confirmed_payload,
                headers=confirmed_headers,
            )
            replay_response = client.post(
                "/academic/validator-certificates/"
                f"{confirmed_submission['certificate_id']}/duplicate-decision",
                json=confirmed_payload,
                headers=confirmed_headers,
            )
            reused_key_response = client.post(
                "/academic/validator-certificates/"
                f"{confirmed_submission['certificate_id']}/duplicate-decision",
                json={
                    **confirmed_payload,
                    "justification": "Payload divergente para a mesma chave.",
                },
                headers=confirmed_headers,
            )
            conflict_response = client.post(
                "/academic/validator-certificates/"
                f"{confirmed_submission['certificate_id']}/duplicate-decision",
                json=confirmed_payload,
                headers={
                    **confirmed_headers,
                    "Idempotency-Key": f"duplicate-conflict-{uuid4()}",
                },
            )

            distant_submission = distant["submission"]
            distant_evidence = comparison(distant_submission)
            distant_response = client.post(
                "/academic/validator-certificates/"
                f"{distant_submission['certificate_id']}/duplicate-decision",
                json={
                    "outcome": "AFASTADA",
                    "candidate_certificate_id": first["submission"]["certificate_id"],
                    "candidate_revision_id": first["submission"]["revision_id"],
                    "justification": "Duplicidade afastada pela análise humana.",
                    "evidence_snapshot_id": distant_evidence["evidence_snapshot_id"],
                    "evidence_snapshot_digest_sha256": distant_evidence[
                        "evidence_snapshot_digest_sha256"
                    ],
                },
                headers={
                    "If-Match": f'"revision:{distant_submission["revision_id"]}"',
                    "Idempotency-Key": f"duplicate-dismissed-{uuid4()}",
                },
            )
        finally:
            client.__exit__(None, None, None)

        self.assertEqual(missing_precondition_response.status_code, 428)
        self.assertEqual(
            missing_precondition_response.json()["detail"]["code"],
            "PRECONDITION_REQUIRED",
        )
        self.assertEqual(stale_revision_response.status_code, 412)
        self.assertEqual(
            stale_revision_response.json()["detail"]["code"],
            "REVISION_PRECONDITION_FAILED",
        )
        self.assertEqual(mismatched_evidence_response.status_code, 422)
        self.assertEqual(
            mismatched_evidence_response.json()["detail"]["code"],
            "EVIDENCE_MISMATCH",
        )
        self.assertEqual(confirmed_response.status_code, 201, confirmed_response.text)
        self.assertEqual(confirmed_response.json()["outcome"], "CONFIRMADA")
        self.assertEqual(confirmed_response.json()["docente_status"], "DUPLICADO")
        self.assertEqual(
            confirmed_response.json()["original"]["certificate_id"],
            first["submission"]["certificate_id"],
        )
        self.assertEqual(replay_response.status_code, 200)
        self.assertEqual(replay_response.headers["idempotent-replay"], "true")
        self.assertEqual(
            replay_response.json()["assessment_id"],
            confirmed_response.json()["assessment_id"],
        )
        self.assertEqual(reused_key_response.status_code, 409)
        self.assertEqual(
            reused_key_response.json()["detail"]["code"],
            "IDEMPOTENCY_KEY_REUSED",
        )
        self.assertEqual(conflict_response.status_code, 409)
        self.assertEqual(
            conflict_response.json()["detail"]["code"],
            "DUPLICATE_DECISION_LOCKED",
        )
        self.assertEqual(distant_response.status_code, 201, distant_response.text)
        self.assertEqual(distant_response.json()["outcome"], "AFASTADA")
        self.assertIsNone(distant_response.json()["original"])
        self.assertEqual(distant_response.json()["docente_status"], "SUBMETIDO")

    def test_validator_reclassifies_and_recalculates_the_final_category_cap(self) -> None:
        course_id, grade_id = self._insert_course_with_grade()
        validator = self._create_account(profile=UserProfile.VALIDADOR)
        self._assign_validator_course(validator, course_id)
        flow = self._create_certificate_flow(
            course_id=course_id,
            grade_id=grade_id,
            title=f"Atividade reclassificada {uuid4().hex[:8]}",
            declared_hours=12,
        )
        certificate_id = flow["submission"]["certificate_id"]

        client = self._login_client(validator)
        try:
            before = client.get(
                f"/academic/validator-certificates/{certificate_id}"
            )
            above_cap = client.post(
                f"/academic/validator-certificates/{certificate_id}/decision",
                json={
                    "decision": "VALIDADO_PARCIAL",
                    "homologated_hours": 5,
                    "justification": "Carga acima do teto reclassificado.",
                    "final_category_id": "ATIVIDADE_AC_RECLASSIFICADA",
                },
            )
            accepted = client.post(
                f"/academic/validator-certificates/{certificate_id}/decision",
                json={
                    "decision": "VALIDADO_PARCIAL",
                    "homologated_hours": 4,
                    "justification": "Reclassificação docente dentro do teto.",
                    "final_category_id": "ATIVIDADE_AC_RECLASSIFICADA",
                },
            )
        finally:
            client.__exit__(None, None, None)

        self.assertEqual(before.status_code, 200)
        self.assertEqual(before.json()["proposed_category_id"], "ATIVIDADE_AC")
        self.assertIsNone(before.json()["final_category_id"])
        self.assertIn(
            "ATIVIDADE_AC_RECLASSIFICADA",
            {
                option["category_id"]
                for option in before.json()["final_category_options"]
            },
        )
        self.assertEqual(above_cap.status_code, 400)
        self.assertEqual(accepted.status_code, 200)
        payload = accepted.json()
        self.assertEqual(payload["proposed_category_id"], "ATIVIDADE_AC")
        self.assertEqual(
            payload["final_category_id"], "ATIVIDADE_AC_RECLASSIFICADA"
        )
        self.assertEqual(payload["maximum_allowed_hours"], 4)
        self.assertEqual(payload["homologated_hours"], 4)
        self.assertEqual(
            payload["decision_history"][0]["final_category_id"],
            "ATIVIDADE_AC_RECLASSIFICADA",
        )

    def test_decision_preserves_modality_validation_and_exposes_functional_names(
        self,
    ) -> None:
        course_id, grade_id = self._insert_course_with_grade()
        flow = self._create_certificate_flow(
            course_id=course_id,
            grade_id=grade_id,
            title=f"Atividade com modalidade {uuid4().hex[:8]}",
        )
        certificate_id = flow["submission"]["certificate_id"]
        validator = self._create_account(profile=UserProfile.VALIDADOR)
        self._assign_validator_course(validator, course_id)

        with psycopg.connect(self.cluster.dsn) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    INSERT INTO sgi_activity_subcategories (
                        course_id,
                        category_id,
                        subcategory_id,
                        name,
                        description,
                        active,
                        created_at,
                        updated_at
                    ) VALUES (%s, %s, %s, %s, NULL, TRUE, NOW(), NOW())
                    """,
                    (
                        course_id,
                        "ATIVIDADE_AC",
                        "MODALIDADE_INTERNA",
                        "Curso Interno",
                    ),
                )
            connection.commit()

        client = self._login_client(validator)
        try:
            before = client.get(
                f"/academic/validator-certificates/{certificate_id}"
            )
            missing_modality = client.post(
                f"/academic/validator-certificates/{certificate_id}/decision",
                json={
                    "decision": "VALIDADO",
                    "justification": "Classificação compatível.",
                    "final_category_id": "ATIVIDADE_AC",
                    "final_subtype": None,
                },
            )
            incompatible_modality = client.post(
                f"/academic/validator-certificates/{certificate_id}/decision",
                json={
                    "decision": "VALIDADO",
                    "justification": "Classificação incompatível rejeitada.",
                    "final_category_id": "ATIVIDADE_AC",
                    "final_subtype": "MODALIDADE_INEXISTENTE",
                },
            )
            accepted = client.post(
                f"/academic/validator-certificates/{certificate_id}/decision",
                json={
                    "decision": "VALIDADO",
                    "justification": "Classificação compatível.",
                    "final_category_id": "ATIVIDADE_AC",
                    "final_subtype": "MODALIDADE_INTERNA",
                },
            )
        finally:
            client.__exit__(None, None, None)

        self.assertEqual(before.status_code, 200)
        category = next(
            item
            for item in before.json()["final_category_options"]
            if item["category_id"] == "ATIVIDADE_AC"
        )
        self.assertEqual(
            category["subtype_options"],
            [{"subtype_id": "MODALIDADE_INTERNA", "name": "Curso Interno"}],
        )
        self.assertEqual(missing_modality.status_code, 400)
        self.assertIn("Selecione a modalidade", missing_modality.json()["detail"])
        self.assertEqual(incompatible_modality.status_code, 400)
        self.assertIn("Selecione a modalidade", incompatible_modality.json()["detail"])
        self.assertEqual(accepted.status_code, 200, accepted.text)
        self.assertEqual(accepted.json()["final_subtype"], "MODALIDADE_INTERNA")

    def test_teacher_decision_fails_closed_without_audit_service(self) -> None:
        course_id, grade_id = self._insert_course_with_grade()
        flow = self._create_certificate_flow(
            course_id=course_id,
            grade_id=grade_id,
            title=f"Atividade sem auditoria {uuid4().hex[:8]}",
        )
        certificate_id = flow["submission"]["certificate_id"]
        validator = self._create_account(profile=UserProfile.VALIDADOR)
        self._assign_validator_course(validator, course_id)
        service_without_audit = CertificateMetadataService(
            repository=self.academic_repository,
            evidence_storage=self.app.state.evidence_storage,
            max_upload_bytes=2_000_000,
            current_capability_repository=self.app.state.privilege_repository,
            current_account_repository=self.repository,
        )

        with self.assertRaisesRegex(RuntimeError, "Audit service is required"):
            service_without_audit.decide_validator_certificate(
                validator,
                certificate_id=certificate_id,
                course_ids=(course_id,),
                decision="VALIDADO",
                homologated_hours=None,
                justification="Decisão não deve persistir sem auditoria.",
            )

        with psycopg.connect(self.cluster.dsn) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT docente_status
                    FROM sgi_submitted_certificates
                    WHERE certificate_id = %s
                    """,
                    (certificate_id,),
                )
                self.assertEqual(cursor.fetchone(), ("SUBMETIDO",))
                cursor.execute(
                    """
                    SELECT COUNT(*)
                    FROM sgi_audit_events
                    WHERE action_type = 'TEACHER_DECISION_RECORDED'
                      AND detail LIKE %s
                    """,
                    (f"%certificate_id={certificate_id};%",),
                )
                self.assertEqual(cursor.fetchone(), (0,))

    def test_validator_decision_journey_persists_after_reloading_detail(self) -> None:
        course_id, grade_id = self._insert_course_with_grade()
        flow = self._create_certificate_flow(
            course_id=course_id,
            grade_id=grade_id,
            title=f"Atividade jornada decisao {uuid4().hex[:8]}",
            declared_hours=10,
        )
        certificate_id = flow["submission"]["certificate_id"]
        validator = self._create_account(profile=UserProfile.VALIDADOR)
        self._assign_validator_course(validator, course_id)

        client = self._login_client(validator)
        try:
            initial_detail_response = client.get(
                f"/academic/validator-certificates/{certificate_id}"
            )
            file_response = client.get(
                f"/academic/validator-certificates/{certificate_id}/file"
            )
            decision_response = client.post(
                f"/academic/validator-certificates/{certificate_id}/decision",
                json={
                    "decision": "VALIDADO",
                    "justification": "Certificado aceito integralmente.",
                },
            )
            reloaded_detail_response = client.get(
                f"/academic/validator-certificates/{certificate_id}"
            )
        finally:
            client.__exit__(None, None, None)

        self.assertEqual(initial_detail_response.status_code, 200)
        self.assertEqual(
            initial_detail_response.json()["docente_status"],
            "SUBMETIDO",
        )
        self.assertEqual(
            initial_detail_response.json()["institutional_status"],
            "SEM_ENCAMINHAMENTO_INSTITUCIONAL",
        )
        self.assertIsNone(initial_detail_response.json()["decision_justification"])
        self.assertIsNone(initial_detail_response.json()["decision_author_name"])
        self.assertIsNone(initial_detail_response.json()["decided_at"])
        self.assertEqual(initial_detail_response.json()["decision_history"], [])
        self.assertEqual(file_response.status_code, 200)
        self.assertEqual(decision_response.status_code, 200)
        self.assertEqual(decision_response.json()["docente_status"], "VALIDADO")
        self.assertEqual(decision_response.json()["homologated_hours"], 10)
        self.assertEqual(
            decision_response.json()["decision_justification"],
            "Certificado aceito integralmente.",
        )
        self.assertEqual(decision_response.json()["decision_author_name"], validator.name)
        self.assertIsNotNone(decision_response.json()["decided_at"])
        self.assertEqual(
            decision_response.json()["institutional_status"],
            "SEM_ENCAMINHAMENTO_INSTITUCIONAL",
        )
        self.assertEqual(reloaded_detail_response.status_code, 200)
        self.assertEqual(
            reloaded_detail_response.json()["docente_status"],
            "VALIDADO",
        )
        self.assertEqual(reloaded_detail_response.json()["homologated_hours"], 10)
        self.assertEqual(
            reloaded_detail_response.json()["decision_justification"],
            "Certificado aceito integralmente.",
        )
        self.assertEqual(
            reloaded_detail_response.json()["decision_author_name"],
            validator.name,
        )
        self.assertEqual(
            reloaded_detail_response.json()["decided_at"],
            decision_response.json()["decided_at"],
        )
        self.assertEqual(len(reloaded_detail_response.json()["decision_history"]), 1)
        self.assertEqual(
            reloaded_detail_response.json()["decision_history"][0]["previous_value"],
            "SUBMETIDO",
        )
        self.assertEqual(
            reloaded_detail_response.json()["decision_history"][0]["new_value"],
            "VALIDADO",
        )
        self.assertEqual(
            reloaded_detail_response.json()["decision_history"][0][
                "homologated_hours"
            ],
            10,
        )
        self.assertEqual(
            reloaded_detail_response.json()["institutional_status"],
            "SEM_ENCAMINHAMENTO_INSTITUCIONAL",
        )

        with psycopg.connect(self.cluster.dsn) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT
                        decision_justification,
                        decision_author_user_id,
                        decided_at,
                        homologated_hours
                    FROM sgi_submitted_certificates
                    WHERE certificate_id = %s
                    """,
                    (certificate_id,),
                )
                row = cursor.fetchone()

        self.assertIsNotNone(row)
        self.assertEqual(row[0], "Certificado aceito integralmente.")
        self.assertEqual(row[1], validator.user_id)
        self.assertIsNotNone(row[2])
        self.assertEqual(row[3], 10)

    def test_validator_decision_appends_history_without_overwriting_previous_events(
        self,
    ) -> None:
        course_id, grade_id = self._insert_course_with_grade()
        flow = self._create_certificate_flow(
            course_id=course_id,
            grade_id=grade_id,
            title=f"Atividade historico decisao {uuid4().hex[:8]}",
            declared_hours=12,
        )
        certificate_id = flow["submission"]["certificate_id"]
        validator = self._create_account(
            profile=UserProfile.VALIDADOR,
            name="Validadora Historico",
        )
        self._assign_validator_course(validator, course_id)

        client = self._login_client(validator)
        try:
            partial_response = client.post(
                f"/academic/validator-certificates/{certificate_id}/decision",
                json={
                    "decision": "VALIDADO_PARCIAL",
                    "homologated_hours": 5,
                    "justification": "Carga aceita parcialmente.",
                },
            )
            refused_response = client.post(
                f"/academic/validator-certificates/{certificate_id}/decision",
                json={
                    "decision": "RECUSADO",
                    "justification": "Revisão docente posterior recusou o comprovante.",
                },
            )
            detail_response = client.get(
                f"/academic/validator-certificates/{certificate_id}"
            )
        finally:
            client.__exit__(None, None, None)

        self.assertEqual(partial_response.status_code, 200)
        self.assertEqual(refused_response.status_code, 200)
        self.assertEqual(detail_response.status_code, 200)
        payload = detail_response.json()
        self.assertEqual(payload["docente_status"], "RECUSADO")
        self.assertEqual(payload["homologated_hours"], 0)
        self.assertEqual(
            payload["decision_justification"],
            "Revisão docente posterior recusou o comprovante.",
        )
        self.assertEqual(len(payload["decision_history"]), 2)

        latest_history = payload["decision_history"][0]
        first_history = payload["decision_history"][1]
        self.assertEqual(latest_history["previous_value"], "VALIDADO_PARCIAL")
        self.assertEqual(latest_history["new_value"], "RECUSADO")
        self.assertIsNone(latest_history["homologated_hours"])
        self.assertEqual(
            latest_history["reason"],
            "Revisão docente posterior recusou o comprovante.",
        )
        self.assertEqual(latest_history["responsible_name"], "Validadora Historico")

        self.assertEqual(first_history["previous_value"], "SUBMETIDO")
        self.assertEqual(first_history["new_value"], "VALIDADO_PARCIAL")
        self.assertEqual(first_history["homologated_hours"], 5)
        self.assertEqual(first_history["reason"], "Carga aceita parcialmente.")

        with psycopg.connect(self.cluster.dsn) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT
                        status_type,
                        previous_value,
                        new_value,
                        responsible_user_id,
                        reason,
                        homologated_hours
                    FROM sgi_certificate_status_history
                    WHERE certificate_id = %s
                    ORDER BY changed_at ASC
                    """,
                    (certificate_id,),
                )
                rows = cursor.fetchall()

        self.assertEqual(len(rows), 2)
        self.assertEqual(
            rows[0],
            (
                "docente",
                "SUBMETIDO",
                "VALIDADO_PARCIAL",
                validator.user_id,
                "Carga aceita parcialmente.",
                5,
            ),
        )
        self.assertEqual(
            rows[1],
            (
                "docente",
                "VALIDADO_PARCIAL",
                "RECUSADO",
                validator.user_id,
                "Revisão docente posterior recusou o comprovante.",
                None,
            ),
        )

    def test_decision_rejects_invalid_decision_and_invalid_partial_hours(self) -> None:
        course_id, grade_id = self._insert_course_with_grade()
        flow = self._create_certificate_flow(
            course_id=course_id,
            grade_id=grade_id,
            title=f"Atividade carga invalida {uuid4().hex[:8]}",
            declared_hours=8,
        )
        certificate_id = flow["submission"]["certificate_id"]
        validator = self._create_account(profile=UserProfile.VALIDADOR)
        self._assign_validator_course(validator, course_id)

        client = self._login_client(validator)
        try:
            invalid_decision_response = client.post(
                f"/academic/validator-certificates/{certificate_id}/decision",
                json={
                    "decision": "DECISAO_INVALIDA",
                    "justification": "Decisão inválida.",
                },
            )
            intermediate_status_response = client.post(
                f"/academic/validator-certificates/{certificate_id}/decision",
                json={
                    "decision": "EM_ANALISE",
                    "justification": "Estado intermediário inválido.",
                },
            )
            missing_hours_response = client.post(
                f"/academic/validator-certificates/{certificate_id}/decision",
                json={
                    "decision": "VALIDADO_PARCIAL",
                    "justification": "Faltou carga parcial.",
                },
            )
            zero_hours_response = client.post(
                f"/academic/validator-certificates/{certificate_id}/decision",
                json={
                    "decision": "VALIDADO_PARCIAL",
                    "homologated_hours": 0,
                    "justification": "Carga parcial zerada.",
                },
            )
            over_hours_response = client.post(
                f"/academic/validator-certificates/{certificate_id}/decision",
                json={
                    "decision": "VALIDADO_PARCIAL",
                    "homologated_hours": 9,
                    "justification": "Carga parcial acima da declarada.",
                },
            )
            non_partial_hours_response = client.post(
                f"/academic/validator-certificates/{certificate_id}/decision",
                json={
                    "decision": "RECUSADO",
                    "homologated_hours": 2,
                    "justification": "Horas indevidas em decisão não parcial.",
                },
            )
            detail_response = client.get(
                f"/academic/validator-certificates/{certificate_id}"
            )
        finally:
            client.__exit__(None, None, None)

        self.assertEqual(invalid_decision_response.status_code, 400)
        self.assertEqual(intermediate_status_response.status_code, 400)
        self.assertEqual(missing_hours_response.status_code, 400)
        self.assertEqual(zero_hours_response.status_code, 400)
        self.assertEqual(over_hours_response.status_code, 400)
        self.assertEqual(non_partial_hours_response.status_code, 400)
        self.assertEqual(detail_response.status_code, 200)
        self.assertEqual(detail_response.json()["docente_status"], "SUBMETIDO")
        self.assertEqual(detail_response.json()["homologated_hours"], 0)
        self.assertIsNone(detail_response.json()["decision_justification"])
        self.assertIsNone(detail_response.json()["decision_author_name"])
        self.assertIsNone(detail_response.json()["decided_at"])
        self.assertEqual(detail_response.json()["decision_history"], [])

        with psycopg.connect(self.cluster.dsn) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT COUNT(*)
                    FROM sgi_certificate_status_history
                    WHERE certificate_id = %s
                    """,
                    (certificate_id,),
                )
                history_count = cursor.fetchone()[0]

        self.assertEqual(history_count, 0)

    def test_decision_requires_justification_and_normalizes_it(self) -> None:
        course_id, grade_id = self._insert_course_with_grade()
        flow = self._create_certificate_flow(
            course_id=course_id,
            grade_id=grade_id,
            title=f"Atividade justificativa {uuid4().hex[:8]}",
        )
        certificate_id = flow["submission"]["certificate_id"]
        validator = self._create_account(profile=UserProfile.VALIDADOR)
        self._assign_validator_course(validator, course_id)

        client = self._login_client(validator)
        try:
            missing_justification_response = client.post(
                f"/academic/validator-certificates/{certificate_id}/decision",
                json={"decision": "VALIDADO"},
            )
            empty_justification_response = client.post(
                f"/academic/validator-certificates/{certificate_id}/decision",
                json={"decision": "VALIDADO", "justification": ""},
            )
            blank_justification_response = client.post(
                f"/academic/validator-certificates/{certificate_id}/decision",
                json={"decision": "VALIDADO", "justification": "   \n\t   "},
            )
            long_justification_response = client.post(
                f"/academic/validator-certificates/{certificate_id}/decision",
                json={"decision": "VALIDADO", "justification": "a" * 2001},
            )
            valid_response = client.post(
                f"/academic/validator-certificates/{certificate_id}/decision",
                json={
                    "decision": "VALIDADO",
                    "justification": "  Certificado   aceito\nintegralmente.  ",
                },
            )
        finally:
            client.__exit__(None, None, None)

        self.assertEqual(missing_justification_response.status_code, 400)
        self.assertEqual(empty_justification_response.status_code, 400)
        self.assertEqual(blank_justification_response.status_code, 400)
        self.assertEqual(long_justification_response.status_code, 400)
        self.assertIn(
            "Informe a justificativa",
            missing_justification_response.json()["detail"],
        )
        self.assertEqual(valid_response.status_code, 200)
        self.assertEqual(
            valid_response.json()["decision_justification"],
            "Certificado aceito integralmente.",
        )

    def test_decision_rejects_client_supplied_author_and_timestamp(self) -> None:
        course_id, grade_id = self._insert_course_with_grade()
        flow = self._create_certificate_flow(
            course_id=course_id,
            grade_id=grade_id,
            title=f"Atividade autoria forjada {uuid4().hex[:8]}",
        )
        certificate_id = flow["submission"]["certificate_id"]
        validator = self._create_account(profile=UserProfile.VALIDADOR)
        self._assign_validator_course(validator, course_id)

        client = self._login_client(validator)
        try:
            forged_response = client.post(
                f"/academic/validator-certificates/{certificate_id}/decision",
                json={
                    "decision": "VALIDADO",
                    "justification": "Tentativa com autoria forjada.",
                    "decision_author_user_id": "usuario-forjado",
                    "decision_author_name": "Pessoa Forjada",
                    "decided_at": "2000-01-01T00:00:00+00:00",
                },
            )
            detail_response = client.get(
                f"/academic/validator-certificates/{certificate_id}"
            )
        finally:
            client.__exit__(None, None, None)

        self.assertEqual(forged_response.status_code, 422)
        self.assertEqual(detail_response.status_code, 200)
        self.assertEqual(detail_response.json()["docente_status"], "SUBMETIDO")
        self.assertIsNone(detail_response.json()["decision_justification"])
        self.assertIsNone(detail_response.json()["decision_author_name"])
        self.assertIsNone(detail_response.json()["decided_at"])

    def test_decision_requires_authentication_and_validator_profile(self) -> None:
        course_id, grade_id = self._insert_course_with_grade()
        flow = self._create_certificate_flow(
            course_id=course_id,
            grade_id=grade_id,
            title=f"Atividade perfil decisao {uuid4().hex[:8]}",
        )
        certificate_id = flow["submission"]["certificate_id"]

        with TestClient(self.app) as unauthenticated_client:
            unauthenticated_response = unauthenticated_client.post(
                f"/academic/validator-certificates/{certificate_id}/decision",
                json={
                    "decision": "VALIDADO",
                    "justification": "Certificado aceito integralmente.",
                },
            )

        student_client = self._login_client(flow["student"])
        try:
            student_response = student_client.post(
                f"/academic/validator-certificates/{certificate_id}/decision",
                json={
                    "decision": "VALIDADO",
                    "justification": "Certificado aceito integralmente.",
                },
            )
        finally:
            student_client.__exit__(None, None, None)

        admin = self._create_account(profile=UserProfile.ADMINISTRADOR)
        admin_client = self._login_client(admin)
        try:
            admin_response = admin_client.post(
                f"/academic/validator-certificates/{certificate_id}/decision",
                json={
                    "decision": "VALIDADO",
                    "justification": "Certificado aceito integralmente.",
                },
            )
        finally:
            admin_client.__exit__(None, None, None)

        self.assertEqual(unauthenticated_response.status_code, 401)
        self.assertEqual(student_response.status_code, 403)
        self.assertEqual(admin_response.status_code, 403)

    def test_decision_enforces_active_course_scope(self) -> None:
        course_id, grade_id = self._insert_course_with_grade()
        other_course_id, _other_grade_id = self._insert_course_with_grade()
        flow = self._create_certificate_flow(
            course_id=course_id,
            grade_id=grade_id,
            title=f"Atividade escopo decisao {uuid4().hex[:8]}",
        )
        certificate_id = flow["submission"]["certificate_id"]

        validator_without_scope = self._create_account(profile=UserProfile.VALIDADOR)
        no_scope_client = self._login_client(validator_without_scope)
        try:
            no_scope_response = no_scope_client.post(
                f"/academic/validator-certificates/{certificate_id}/decision",
                json={
                    "decision": "VALIDADO",
                    "justification": "Certificado aceito integralmente.",
                },
            )
        finally:
            no_scope_client.__exit__(None, None, None)

        validator_other_scope = self._create_account(profile=UserProfile.VALIDADOR)
        self._assign_validator_course(validator_other_scope, other_course_id)
        other_scope_client = self._login_client(validator_other_scope)
        try:
            other_scope_response = other_scope_client.post(
                f"/academic/validator-certificates/{certificate_id}/decision",
                json={
                    "decision": "VALIDADO",
                    "justification": "Certificado aceito integralmente.",
                },
            )
        finally:
            other_scope_client.__exit__(None, None, None)

        self.assertEqual(no_scope_response.status_code, 403)
        self.assertEqual(other_scope_response.status_code, 404)


if __name__ == "__main__":
    unittest.main()
