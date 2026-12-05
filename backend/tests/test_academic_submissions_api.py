from __future__ import annotations

from datetime import UTC, datetime
import base64
import asyncio
import unittest
from unittest.mock import Mock
from uuid import uuid4

import psycopg
from fastapi.testclient import TestClient

from backend.app.domain.accounts import AccountStatus, UserAccount, UserProfile
from backend.app.domain.audit import AuditActor
from backend.app.domain.authorization import Capability
from backend.app.infrastructure.audit_repositories import PostgresAuditEventRepository
from backend.app.infrastructure.repositories import PostgresUserAccountRepository
from backend.app.services.audit import AuditService
from backend.app.services.evidence_storage import EvidenceIntegrity, StoredEvidence
from backend.app.services.local_identity import CreateLocalIdentityCommand, LocalIdentityService
from backend.app.services.submissions import AcademicSubmissionService, ComplementEvidenceCommand
from backend.app.domain.submissions import (
    AcademicSubmission,
    AcademicSubmissionStatus,
    SubmissionComplementRequest,
    SubmissionStateError,
)
from backend.app.main import create_app
from backend.app.api.submissions import UploadBodyTooLargeError, read_limited_upload_body
from backend.tests.identity_test_support import seed_confirmed_student_identity
from backend.tests.migration_support import apply_migrations, reset_reference_seed
from backend.tests.postgres_support import PostgresTestCluster


class AcademicSubmissionsApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.cluster = PostgresTestCluster.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.cluster.stop()

    def setUp(self) -> None:
        apply_migrations(self.cluster.dsn)
        reset_reference_seed(self.cluster.dsn)
        self.audit = PostgresAuditEventRepository(self.cluster.dsn)
        self.accounts = PostgresUserAccountRepository(self.cluster.dsn, audit_event_writer=self.audit)
        self.identity = LocalIdentityService(
            repository=self.accounts,
            audit_service=AuditService(repository=self.audit),
        )
        password = "SenhaPO004Submissao123"
        self.password = password
        self.admin = self._account(
            UserProfile.ADMINISTRADOR,
            (Capability.MANAGE_COURSES_AND_GRADES, Capability.MANAGE_USERS_AND_DELEGATIONS),
        )
        self.validator = self._account(
            UserProfile.VALIDADOR,
            (Capability.PUBLISH_COURSE_RULES, Capability.PARAMETERIZE_COURSE_RULES, Capability.VALIDATE_CERTIFICATES),
        )
        self.student = self._account(UserProfile.ALUNO, ())
        seed_confirmed_student_identity(self.cluster.dsn, self.student)
        self._delegate_validator()
        self.app = create_app(database_dsn=self.cluster.dsn, session_secret=f"po004-{uuid4().hex}")

    def _account(self, profile: UserProfile, capabilities: tuple[Capability, ...]):
        return self.identity.create_local_identity(
            CreateLocalIdentityCommand(
                name=f"PO004 {profile.value}",
                email=f"po004.{profile.value.lower()}.{uuid4().hex}@{'id.uff.br' if profile is UserProfile.ALUNO else 'example.org'}",
                plain_password=self.password,
                profile=profile,
            ),
            audit_actor=AuditActor.system() if profile is not UserProfile.ALUNO else None,
            initial_capabilities=capabilities,
        )

    def _delegate_validator(self) -> None:
        now = datetime.now(UTC)
        with psycopg.connect(self.cluster.dsn) as connection:
            connection.execute(
                """
                INSERT INTO sgi_validator_courses (
                    assignment_id,user_id,course_id,can_parameterize_rules,active,
                    created_at,updated_at,valid_from,valid_to
                ) VALUES (%s,%s,%s,TRUE,TRUE,%s,%s,%s,NULL)
                """,
                (str(uuid4()), self.validator.user_id, "curso-ciencia-computacao", now, now, now),
            )
            connection.commit()

    def _client(self, account) -> TestClient:
        client = TestClient(self.app)
        client.__enter__()
        login = client.post("/auth/login", json={"email": account.email, "plain_password": self.password})
        self.assertEqual(login.status_code, 200, login.text)
        return client

    def _activity(self) -> tuple[str, str]:
        with self._client(self.admin) as client:
            grade_id = "grade-ciencia-computacao-2023"
            response = client.post(
                f"/academic/admin/courses/curso-ciencia-computacao/grades/{grade_id}/activities",
                json={"name": f"AC PO004 {uuid4().hex[:8]}", "required_hours": 40},
            )
            self.assertEqual(response.status_code, 201, response.text)
            activity_id = response.json()["activity_id"]
        with self._client(self.validator) as client:
            approved = client.post(
                f"/academic/courses/curso-ciencia-computacao/grades/{grade_id}/activities/{activity_id}/approve",
                headers={"If-Match": '"1"'},
            )
            self.assertEqual(approved.status_code, 200, approved.text)
            version = client.post(
                f"/academic/courses/curso-ciencia-computacao/grades/{grade_id}/activities/{activity_id}/versions",
                json={"effective_from": "2020-01-01T00:00:00Z", "items": [{"name": "Certificado", "rules": []}]},
            )
            self.assertEqual(version.status_code, 201, version.text)
            version_id = version.json()["activity_version_id"]
            published = client.post(
                f"/academic/courses/curso-ciencia-computacao/grades/{grade_id}/activities/{activity_id}/versions/{version_id}/publish",
                headers={"If-Match": '"1"'},
            )
            self.assertEqual(published.status_code, 200, published.text)
        return activity_id, version_id

    def _confirm_student(self) -> None:
        with self._client(self.student) as client:
            submitted = client.post("/academic/binding", json={"enrollment": "202600001"})
            self.assertEqual(submitted.status_code, 200, submitted.text)
            binding_id = submitted.json()["binding_id"]
        with self._client(self.validator) as client:
            response = client.post(
                f"/academic/validators/bindings/{binding_id}/decision",
                json={
                    "decision": "CONFIRMED",
                    "course_id": "curso-ciencia-computacao",
                    "initial_grade_id": "grade-ciencia-computacao-2023",
                    "current_grade_id": "grade-ciencia-computacao-2023",
                },
            )
            self.assertEqual(response.status_code, 200, response.text)

    def test_structured_submission_states_snapshot_and_authorization(self) -> None:
        activity_id, version_id = self._activity()
        with self._client(self.student) as client:
            blocked = client.post(
                "/academic/submissions",
                json={"activity_id": activity_id, "activity_version_id": version_id, "form_data": {"declared_hours": 8}},
            )
            self.assertEqual(blocked.status_code, 400, blocked.text)
        self._confirm_student()

        with self._client(self.student) as client:
            created = client.post(
                "/academic/submissions",
                json={
                    "activity_id": activity_id,
                    "activity_version_id": version_id,
                    "form_data": {"activity_title": "Curso de teste", "declared_hours": 8, "institution": "UFF"},
                    "observations": "Observação preservada",
                },
            )
            self.assertEqual(created.status_code, 201, created.text)
            submission = created.json()
            self.assertEqual(submission["status"], "DRAFT")
            self.assertEqual(submission["observations"], "Observação preservada")
            uploaded = client.post(
                f"/academic/submissions/{submission['submission_id']}/evidence",
                headers={"X-SGI-Filename": "certificado.pdf", "Content-Type": "application/pdf"},
                content=b"%PDF-PO004 evidence",
            )
            self.assertEqual(uploaded.status_code, 201, uploaded.text)
            submitted = client.post(f"/academic/submissions/{submission['submission_id']}/submit")
            self.assertEqual(submitted.status_code, 200, submitted.text)
            self.assertEqual(submitted.json()["status"], "SUBMITTED")
            submission_id = submission["submission_id"]

        with self._client(self.validator) as client:
            queue = client.get("/academic/validator-submissions")
            self.assertEqual(queue.status_code, 200, queue.text)
            reviewed = client.post(f"/academic/validator-submissions/{submission_id}/review")
            self.assertEqual(reviewed.status_code, 200, reviewed.text)
            needs = client.post(
                f"/academic/validator-submissions/{submission_id}/request-information",
                json={
                    "requested_form_fields": ["institution"],
                    "request_observations": True,
                    "instruction": "Corrija a instituição e informe o contexto adicional da atividade.",
                },
            )
            self.assertEqual(needs.status_code, 200, needs.text)
            self.assertEqual(needs.json()["status"], "NEEDS_INFORMATION")

        with self._client(self.student) as client:
            complemented = client.post(
                f"/academic/submissions/{submission_id}/complement",
                json={
                    "request_id": needs.json()["complement_request"]["request_id"],
                    "form_data": {"institution": "UFF atualizada"},
                    "observations": "Complemento",
                },
            )
            self.assertEqual(complemented.status_code, 200, complemented.text)
            self.assertEqual(complemented.json()["status"], "UNDER_REVIEW")

        with self._client(self.validator) as client:
            decided = client.post(
                f"/academic/validator-submissions/{submission_id}/decision",
                json={"outcome": "APPROVED", "recognized_hours": 6, "reason": "Comprovante conferido."},
            )
            self.assertEqual(decided.status_code, 200, decided.text)
            self.assertEqual(decided.json()["status"], "APPROVED")
            overwritten = client.post(
                f"/academic/validator-submissions/{submission_id}/decision",
                json={"outcome": "REJECTED", "recognized_hours": 0, "reason": "Tentativa inválida."},
            )
            self.assertEqual(overwritten.status_code, 409, overwritten.text)
            snapshots = client.get(f"/academic/submissions/{submission_id}/snapshots")
            self.assertEqual(snapshots.status_code, 200, snapshots.text)
            self.assertEqual(len(snapshots.json()), 1)
            snapshot = snapshots.json()[0]["snapshot"]
            self.assertIn("Observação preservada", snapshot["observations"])
            self.assertIn("Complemento", snapshot["observations"])
            self.assertEqual(snapshot["form_data"]["institution"], "UFF atualizada")
            self.assertEqual(snapshot["activity_version"]["activity_version_id"], version_id)
            self.assertEqual(snapshot["recognized_hours"], 6)

        with self._client(self.admin) as client:
            denied = client.get(f"/academic/validator-submissions/{submission_id}")
            self.assertEqual(denied.status_code, 403, denied.text)

        with psycopg.connect(self.cluster.dsn) as connection:
            with self.assertRaises(psycopg.errors.RaiseException):
                connection.execute(
                    "UPDATE sgi_academic_submission_decision_snapshots SET recognized_hours=0 WHERE submission_id=%s",
                    (submission_id,),
                )

    def test_directed_complement_round_is_atomic_and_preserves_history(self) -> None:
        activity_id, version_id = self._activity()
        self._confirm_student()
        original_form = {
            "activity_title": "Semana Acadêmica",
            "declared_hours": 8,
            "realization_month": 4,
            "realization_year": 2026,
            "reference_semester": "2026.1",
            "institution": "UFF",
            "proof_type": "Certificado",
        }
        with self._client(self.student) as client:
            created = client.post(
                "/academic/submissions",
                json={"activity_id": activity_id, "activity_version_id": version_id, "form_data": original_form},
            )
            self.assertEqual(created.status_code, 201, created.text)
            submission_id = created.json()["submission_id"]
            first_evidence = client.post(
                f"/academic/submissions/{submission_id}/evidence",
                headers={"X-SGI-Filename": "certificado-ilegivel.pdf", "Content-Type": "application/pdf"},
                content=b"%PDF-1.7 original",
            )
            self.assertEqual(first_evidence.status_code, 201, first_evidence.text)
            first_evidence_id = first_evidence.json()["evidence_id"]
            submitted = client.post(f"/academic/submissions/{submission_id}/submit")
            self.assertEqual(submitted.status_code, 200, submitted.text)

        with self._client(self.validator) as client:
            self.assertEqual(client.post(f"/academic/validator-submissions/{submission_id}/review").status_code, 200)
            invalid_request = client.post(
                f"/academic/validator-submissions/{submission_id}/request-information",
                json={"instruction": "Pedido sem item."},
            )
            self.assertEqual(invalid_request.status_code, 400, invalid_request.text)
            requested = client.post(
                f"/academic/validator-submissions/{submission_id}/request-information",
                json={
                    "requested_form_fields": ["institution"],
                    "request_evidence": True,
                    "request_observations": True,
                    "instruction": "Corrija somente a instituição, anexe um certificado legível e explique a correção.",
                },
            )
            self.assertEqual(requested.status_code, 200, requested.text)
            request_id = requested.json()["complement_request"]["request_id"]

        with self._client(self.student) as client:
            requests = client.get(f"/academic/submissions/{submission_id}/complement-requests")
            self.assertEqual(requests.status_code, 200, requests.text)
            self.assertEqual(requests.json()[0]["requested_form_fields"], ["institution"])
            rejected_immutable_field = client.post(
                f"/academic/submissions/{submission_id}/complement",
                json={"request_id": request_id, "form_data": {"activity_title": "Título alterado"}},
            )
            self.assertEqual(rejected_immutable_field.status_code, 400, rejected_immutable_field.text)
            rejected_field = client.post(
                f"/academic/submissions/{submission_id}/complement",
                json={"request_id": request_id, "form_data": {"declared_hours": 9}},
            )
            self.assertEqual(rejected_field.status_code, 400, rejected_field.text)
            completed = client.post(
                f"/academic/submissions/{submission_id}/complement",
                json={
                    "request_id": request_id,
                    "form_data": {"institution": "UFF / Projeto atualizado"},
                    "observations": "O novo certificado está legível.",
                    "evidence": {
                        "original_filename": "certificado-legivel.pdf",
                        "content_type": "application/pdf",
                        "content_base64": base64.b64encode(b"%PDF-1.7 replacement").decode("ascii"),
                        "replaces_evidence_id": first_evidence_id,
                    },
                },
            )
            self.assertEqual(completed.status_code, 200, completed.text)
            self.assertEqual(completed.json()["submission_id"], submission_id)
            self.assertEqual(completed.json()["status"], "UNDER_REVIEW")
            self.assertEqual(completed.json()["form_data"]["declared_hours"], 8)
            self.assertEqual(completed.json()["form_data"]["institution"], "UFF / Projeto atualizado")
            self.assertIn("O novo certificado", completed.json()["observations"])
            duplicate = client.post(
                f"/academic/submissions/{submission_id}/complement",
                json={"request_id": request_id, "form_data": {"institution": "duplicado"}},
            )
            self.assertEqual(duplicate.status_code, 409, duplicate.text)
            evidence = client.get(f"/academic/submissions/{submission_id}/evidence")
            self.assertEqual(evidence.status_code, 200, evidence.text)
            self.assertEqual(len(evidence.json()), 2)
            self.assertEqual(evidence.json()[0]["evidence_id"], first_evidence_id)
            self.assertEqual(evidence.json()[1]["replaces_evidence_id"], first_evidence_id)
            history = client.get(f"/academic/submissions/{submission_id}/complement-requests")
            self.assertEqual(history.status_code, 200, history.text)
            self.assertEqual(history.json()[0]["response_evidence_id"], evidence.json()[1]["evidence_id"])
            self.assertEqual(history.json()[0]["previous_form_data"]["declared_hours"], 8)
            self.assertEqual(history.json()[0]["response_form_data"]["institution"], "UFF / Projeto atualizado")
            with self._client(self.validator) as validator_client:
                valid_transfer_request = validator_client.post(
                    f"/academic/validator-submissions/{submission_id}/request-information",
                    json={
                        "request_evidence": True,
                        "instruction": "Registrar uma segunda solicitação válida para a prova de imutabilidade.",
                    },
                )
                self.assertEqual(valid_transfer_request.status_code, 200, valid_transfer_request.text)
                valid_transfer_request_id = valid_transfer_request.json()["complement_request"]["request_id"]
            other_evidence_id = "evidence-other-valid"
            with psycopg.connect(self.cluster.dsn) as connection:
                connection.execute(
                    """
                    INSERT INTO sgi_academic_submission_evidence (
                        evidence_id, submission_id, position, original_filename,
                        storage_reference, content_hash_algorithm, content_hash,
                        extension, size_bytes, mime_type, uploaded_at, uploaded_by
                    ) VALUES (%s, %s, 3, 'outra.pdf', %s, 'sha256-v1', %s,
                              'pdf', 18, 'application/pdf', NOW(), %s)
                    """,
                    (
                        other_evidence_id,
                        submission_id,
                        "ev1_" + "2" * 32,
                        "b" * 64,
                        self.student.user_id,
                    ),
                )
                connection.commit()
            with psycopg.connect(self.cluster.dsn) as connection:
                with self.assertRaises(psycopg.errors.RaiseException):
                    connection.execute(
                        "UPDATE sgi_academic_submission_evidence SET complement_request_id=NULL WHERE evidence_id=%s",
                        (evidence.json()[1]["evidence_id"],),
                    )
                connection.rollback()
            with psycopg.connect(self.cluster.dsn) as connection:
                with self.assertRaises(psycopg.errors.RaiseException):
                    connection.execute(
                        "UPDATE sgi_academic_submission_evidence SET complement_request_id=%s WHERE evidence_id=%s",
                        (valid_transfer_request_id, evidence.json()[1]["evidence_id"]),
                    )
                connection.rollback()
            with psycopg.connect(self.cluster.dsn) as connection:
                with self.assertRaises(psycopg.errors.RaiseException):
                    connection.execute(
                        "UPDATE sgi_academic_submission_evidence SET replaces_evidence_id=NULL WHERE evidence_id=%s",
                        (evidence.json()[1]["evidence_id"],),
                    )
                connection.rollback()
            with psycopg.connect(self.cluster.dsn) as connection:
                with self.assertRaises(psycopg.errors.RaiseException):
                    connection.execute(
                        "UPDATE sgi_academic_submission_evidence SET replaces_evidence_id=%s WHERE evidence_id=%s",
                        (other_evidence_id, evidence.json()[1]["evidence_id"]),
                    )
                connection.rollback()
            with psycopg.connect(self.cluster.dsn) as connection:
                with self.assertRaises(psycopg.errors.RaiseException):
                    connection.execute(
                        "DELETE FROM sgi_academic_submission_evidence WHERE evidence_id=%s",
                        (evidence.json()[1]["evidence_id"],),
                    )
                connection.rollback()
            timeline = client.get(f"/academic/submissions/{submission_id}/timeline")
            self.assertEqual(timeline.status_code, 200, timeline.text)
            self.assertTrue(any(item["event_type"] == "COMPLEMENTED" for item in timeline.json()))

        with self._client(self.validator) as client:
            unsupported_activity_field = client.post(
                f"/academic/validator-submissions/{submission_id}/request-information",
                json={"requested_form_fields": ["activity_title"], "instruction": "Altere o nome."},
            )
            self.assertEqual(unsupported_activity_field.status_code, 400, unsupported_activity_field.text)
            unsupported_custom_field = client.post(
                f"/academic/validator-submissions/{submission_id}/request-information",
                json={"requested_form_fields": ["custom_field"], "instruction": "Altere o campo."},
            )
            self.assertEqual(unsupported_custom_field.status_code, 400, unsupported_custom_field.text)
            second_request_id = valid_transfer_request_id
        with self._client(self.student) as client:
            failed_upload = client.post(
                f"/academic/submissions/{submission_id}/complement",
                json={
                    "request_id": second_request_id,
                    "evidence": {
                        "original_filename": "fraude.pdf",
                        "content_type": "application/pdf",
                        "content_base64": base64.b64encode(b"texto sem assinatura").decode("ascii"),
                    },
                },
            )
            self.assertEqual(failed_upload.status_code, 400, failed_upload.text)
            detail = client.get(f"/academic/submissions/{submission_id}")
            self.assertEqual(detail.json()["status"], "NEEDS_INFORMATION")

        other_student = self._account(UserProfile.ALUNO, ())
        seed_confirmed_student_identity(self.cluster.dsn, other_student)
        with self._client(other_student) as client:
            forbidden = client.get(f"/academic/submissions/{submission_id}/complement-requests")
            self.assertEqual(forbidden.status_code, 404, forbidden.text)

    def test_complement_payload_is_rejected_before_base64_decode(self) -> None:
        with self._client(self.student) as client:
            response = client.post(
                "/academic/submissions/not-a-real-submission/complement",
                json={
                    "request_id": "request-too-large",
                    "evidence": {
                        "original_filename": "large.pdf",
                        "content_type": "application/pdf",
                        "content_base64": "A" * 2_700_000,
                    },
                },
            )
        self.assertEqual(response.status_code, 413, response.text)

    def test_binary_upload_stream_reader_rejects_forged_length_and_stops_at_limit(self) -> None:
        consumed: list[int] = []

        class FakeRequest:
            headers = {"content-length": "1"}

            async def stream(self):
                for chunk in (b"%PDF-" + b"a" * 95, b"b", b"c" * 20):
                    consumed.append(len(chunk))
                    yield chunk

        with self.assertRaises(UploadBodyTooLargeError):
            asyncio.run(read_limited_upload_body(FakeRequest(), 100))
        self.assertEqual(consumed, [100, 1])

    def test_binary_upload_rejects_one_byte_over_limit_without_persisting(self) -> None:
        activity_id, version_id = self._activity()
        self._confirm_student()
        exact_limit = b"%PDF-" + b"a" * (2_000_000 - 5)
        over_limit = b"%PDF-" + b"b" * (2_000_000 - 4)
        with self._client(self.student) as client:
            created = client.post(
                "/academic/submissions",
                json={"activity_id": activity_id, "activity_version_id": version_id, "form_data": {"institution": "UFF"}},
            )
            self.assertEqual(created.status_code, 201, created.text)
            submission_id = created.json()["submission_id"]
            accepted = client.post(
                f"/academic/submissions/{submission_id}/evidence",
                headers={"X-SGI-Filename": "limite.pdf", "Content-Type": "application/pdf"},
                content=exact_limit,
            )
            self.assertEqual(accepted.status_code, 201, accepted.text)
            rejected = client.post(
                f"/academic/submissions/{submission_id}/evidence",
                headers={
                    "X-SGI-Filename": "acima.pdf",
                    "Content-Type": "application/pdf",
                    "Content-Length": "1",
                },
                content=over_limit,
            )
            self.assertEqual(rejected.status_code, 413, rejected.text)
            evidence = client.get(f"/academic/submissions/{submission_id}/evidence")
            self.assertEqual(evidence.status_code, 200, evidence.text)
            self.assertEqual(len(evidence.json()), 1)

    def test_v30_allows_only_unprotected_draft_evidence_delete_in_transaction(self) -> None:
        activity_id, version_id = self._activity()
        self._confirm_student()
        with self._client(self.student) as client:
            created = client.post(
                "/academic/submissions",
                json={"activity_id": activity_id, "activity_version_id": version_id, "form_data": {"institution": "UFF"}},
            )
            self.assertEqual(created.status_code, 201, created.text)
            submission_id = created.json()["submission_id"]
            uploaded = client.post(
                f"/academic/submissions/{submission_id}/evidence",
                headers={"X-SGI-Filename": "rascunho.pdf", "Content-Type": "application/pdf"},
                content=b"%PDF-1.7 draft",
            )
            self.assertEqual(uploaded.status_code, 201, uploaded.text)
            evidence_id = uploaded.json()["evidence_id"]

        with psycopg.connect(self.cluster.dsn) as connection:
            deleted = connection.execute(
                "DELETE FROM sgi_academic_submission_evidence WHERE evidence_id=%s RETURNING evidence_id",
                (evidence_id,),
            ).fetchone()
            self.assertEqual(deleted[0], evidence_id)
            connection.rollback()

        with psycopg.connect(self.cluster.dsn) as connection:
            self.assertIsNotNone(
                connection.execute(
                    "SELECT 1 FROM sgi_academic_submission_evidence WHERE evidence_id=%s",
                    (evidence_id,),
                ).fetchone()
            )

    def test_complement_cleans_new_blob_when_repository_returns_none(self) -> None:
        now = datetime.now(UTC)
        account = UserAccount(
            user_id="student-none",
            name="Aluno synthetic",
            email="student-none@example.invalid",
            profile=UserProfile.ALUNO,
            password_hash="synthetic-test-hash",
            status=AccountStatus.ATIVA,
            active=True,
            created_at=now,
            updated_at=now,
        )
        submission = AcademicSubmission(
            submission_id="submission-none",
            student_user_id=account.user_id,
            binding_id="binding-none",
            course_id="course-none",
            grade_id="grade-none",
            activity_id="activity-none",
            activity_version_id="version-none",
            form_data={"institution": "UFF"},
            observations=None,
            status=AcademicSubmissionStatus.NEEDS_INFORMATION,
            state_version=2,
            created_at=now,
            updated_at=now,
        )
        request = SubmissionComplementRequest(
            request_id="request-none",
            submission_id=submission.submission_id,
            requested_by="validator-none",
            requested_at=now,
            requested_form_fields=("institution",),
            request_evidence=True,
            request_observations=False,
            instruction="Anexe um novo comprovante.",
            round_number=1,
        )
        repository = Mock()
        repository.get.return_value = submission
        repository.list_complement_requests.return_value = [request]
        repository.list_evidence.return_value = []
        repository.respond_complement.return_value = None
        evidence_storage = Mock()
        evidence_storage.store.return_value = StoredEvidence(
            reference="ev1_00000000000000000000000000000000",
            integrity=EvidenceIntegrity("sha256-v1", "a" * 64),
            size_bytes=18,
        )
        capability_repository = Mock()
        capability_repository.list_active_capabilities.return_value = frozenset(
            {Capability.SUBMIT_OWN_CERTIFICATES}
        )
        service = AcademicSubmissionService(
            repository=repository,
            binding_repository=Mock(),
            catalog_repository=Mock(),
            validator_scope_service=Mock(),
            evidence_storage=evidence_storage,
            max_upload_bytes=2_000_000,
            capability_repository=capability_repository,
        )
        with self.assertRaises(SubmissionStateError):
            service.respond_complement(
                account,
                submission_id=submission.submission_id,
                request_id=request.request_id,
                form_data={"institution": "UFF atualizada"},
                observations=None,
                evidence=ComplementEvidenceCommand(
                    original_filename="novo.pdf",
                    content=b"%PDF-1.7 evidence",
                    content_type="application/pdf",
                ),
            )
        evidence_storage.delete.assert_called_once_with("ev1_00000000000000000000000000000000")


if __name__ == "__main__":
    unittest.main()
