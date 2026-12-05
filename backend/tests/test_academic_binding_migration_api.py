from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
import unittest
from uuid import uuid4

import psycopg
from fastapi.testclient import TestClient

from backend.app.domain.accounts import UserProfile
from backend.app.domain.audit import AuditActor
from backend.app.domain.authorization import Capability
from backend.app.services.audit import AuditService
from backend.app.services.local_identity import (
    CreateLocalIdentityCommand,
    LocalIdentityService,
)
from backend.tests.migration_support import apply_migrations, reset_reference_seed
from backend.tests.identity_test_support import seed_confirmed_student_identity
from backend.tests.postgres_support import PostgresTestCluster
from backend.app.infrastructure.audit_repositories import PostgresAuditEventRepository
from backend.app.infrastructure.repositories import PostgresUserAccountRepository
from backend.app.main import create_app


class AcademicBindingMigrationApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.cluster = PostgresTestCluster.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.cluster.stop()

    def setUp(self) -> None:
        apply_migrations(self.cluster.dsn)
        reset_reference_seed(self.cluster.dsn)
        self.audit_repository = PostgresAuditEventRepository(self.cluster.dsn)
        self.account_repository = PostgresUserAccountRepository(
            self.cluster.dsn, audit_event_writer=self.audit_repository
        )
        self.identity_service = LocalIdentityService(
            repository=self.account_repository,
            audit_service=AuditService(repository=self.audit_repository),
        )
        self.app = create_app(
            database_dsn=self.cluster.dsn,
            session_secret="po003-test-session-secret",
        )

    def _create_account(self, profile: UserProfile, password: str) -> object:
        account = self.identity_service.create_local_identity(
            CreateLocalIdentityCommand(
                name=f"PO003 {profile.value}",
                email=f"po003.{profile.value.lower()}.{uuid4().hex}@id.uff.br",
                plain_password=password,
                profile=profile,
            ),
            audit_actor=(AuditActor.system() if profile is not UserProfile.ALUNO else None),
            initial_capabilities=(
                (Capability.VALIDATE_CERTIFICATES,)
                if profile is UserProfile.VALIDADOR
                else ()
            ),
        )
        if profile is UserProfile.ALUNO:
            seed_confirmed_student_identity(self.cluster.dsn, account)
        return account

    def _login(self, account: object, password: str) -> TestClient:
        client = TestClient(self.app)
        client.__enter__()
        response = client.post(
            "/auth/login",
            json={"email": account.email, "plain_password": password},
        )
        self.assertEqual(response.status_code, 200, response.text)
        return client

    def _delegate_validator(self, validator: object) -> None:
        with psycopg.connect(self.cluster.dsn) as connection:
            connection.execute(
                """
                INSERT INTO sgi_validator_courses (
                    assignment_id,user_id,course_id,can_parameterize_rules,active,
                    created_at,updated_at,valid_from,valid_to
                ) VALUES (%s,%s,%s,TRUE,TRUE,NOW(),NOW(),NOW(),NULL)
                """,
                (
                    str(uuid4()),
                    validator.user_id,
                    "curso-ciencia-computacao",
                ),
            )
            connection.commit()

    def _revoke_capability(self, account: object, capability: Capability) -> None:
        with psycopg.connect(self.cluster.dsn) as connection:
            connection.execute(
                """
                UPDATE sgi_user_capability_grants
                SET active=FALSE, revoked_at=NOW(), updated_at=NOW()
                WHERE user_id=%s AND capability=%s
                """,
                (account.user_id, capability.value),
            )
            connection.commit()

    def _insert_target_grade_and_succession(self, approved_by: str) -> str:
        target_grade_id = f"grade-po003-{uuid4().hex}"
        with psycopg.connect(self.cluster.dsn) as connection:
            connection.execute(
                """
                INSERT INTO sgi_curriculum_grades (
                    grade_id,course_id,name,active,admission_year_start,
                    admission_year_end,created_at,updated_at,administrative_status
                ) VALUES (%s,%s,%s,TRUE,NULL,NULL,NOW(),NOW(),'ACTIVE')
                """,
                (
                    target_grade_id,
                    "curso-ciencia-computacao",
                    f"Grade PO003 {target_grade_id[-8:]}",
                ),
            )
            connection.execute(
                """
                INSERT INTO sgi_curriculum_grade_successions (
                    succession_id,course_id,source_grade_id,target_grade_id,
                    effective_from,effective_to,source_reference,active,created_at,
                    state,state_version,approved_by,approved_at
                ) VALUES (%s,%s,%s,%s,CURRENT_DATE,NULL,%s,TRUE,NOW(),'APPROVED',1,%s,NOW())
                """,
                (
                    str(uuid4()),
                    "curso-ciencia-computacao",
                    "grade-ciencia-computacao-2023",
                    target_grade_id,
                    "PO003_TEST_INSTITUTIONAL_SUCCESSION",
                    approved_by,
                ),
            )
            connection.commit()
        return target_grade_id

    def _insert_foreign_course_grade(self) -> tuple[str, str]:
        course_id = f"curso-po003-foreign-{uuid4().hex}"
        grade_id = f"grade-po003-foreign-{uuid4().hex}"
        with psycopg.connect(self.cluster.dsn) as connection:
            connection.execute(
                """
                INSERT INTO sgi_courses (
                    course_id,name,code,active,created_at,updated_at
                ) VALUES (%s,%s,%s,TRUE,NOW(),NOW())
                """,
                (course_id, "Curso PO003 fora do escopo", f"PO{grade_id[-6:]}"),
            )
            connection.execute(
                """
                INSERT INTO sgi_curriculum_grades (
                    grade_id,course_id,name,active,admission_year_start,
                    admission_year_end,created_at,updated_at,administrative_status
                ) VALUES (%s,%s,%s,TRUE,NULL,NULL,NOW(),NOW(),'ACTIVE')
                """,
                (grade_id, course_id, "Grade PO003 fora do Curso delegado"),
            )
            connection.commit()
        return course_id, grade_id

    def test_indeterminate_binding_is_routed_to_authorized_validator_only(self) -> None:
        student = self._create_account(UserProfile.ALUNO, "SenhaPO003FilaAluno123")
        own_student = self._create_account(
            UserProfile.ALUNO, "SenhaPO003FilaAlunoProprio123"
        )
        validator = self._create_account(UserProfile.VALIDADOR, "SenhaPO003FilaValidador123")
        validator_without_capability = self._create_account(
            UserProfile.VALIDADOR,
            "SenhaPO003FilaSemCap123",
        )
        validator_without_delegation = self._create_account(
            UserProfile.VALIDADOR, "SenhaPO003FilaSemDelegacao123"
        )
        self._delegate_validator(validator)
        self._delegate_validator(validator_without_capability)
        self._revoke_capability(
            validator_without_capability, Capability.VALIDATE_CERTIFICATES
        )
        foreign_course_id, foreign_grade_id = self._insert_foreign_course_grade()

        student_client = self._login(student, "SenhaPO003FilaAluno123")
        own_student_client = self._login(
            own_student, "SenhaPO003FilaAlunoProprio123"
        )
        validator_client = self._login(validator, "SenhaPO003FilaValidador123")
        validator_without_capability_client = self._login(
            validator_without_capability, "SenhaPO003FilaSemCap123"
        )
        validator_without_delegation_client = self._login(
            validator_without_delegation, "SenhaPO003FilaSemDelegacao123"
        )
        try:
            binding_response = student_client.post(
                "/academic/binding", json={"enrollment": "MAT-SEM-LAYOUT"}
            )
            own_binding_response = own_student_client.post(
                "/academic/binding", json={"enrollment": "MAT-SEM-LAYOUT-OWN"}
            )
            self.assertEqual(binding_response.status_code, 200, binding_response.text)
            self.assertEqual(
                own_binding_response.status_code, 200, own_binding_response.text
            )
            binding = binding_response.json()
            own_binding = own_binding_response.json()
            self.assertEqual(binding["status"], "PENDING_CONFIRMATION")
            self.assertEqual(binding["derivation_status"], "INDETERMINATE")
            self.assertIsNone(binding["course_id"])

            pending = validator_client.get("/academic/validators/bindings")
            self.assertEqual(pending.status_code, 200, pending.text)
            self.assertEqual(
                {item["binding_id"] for item in pending.json()},
                {binding["binding_id"], own_binding["binding_id"]},
            )
            self.assertTrue(all(item["course_id"] is None for item in pending.json()))

            own_decision = own_student_client.post(
                f"/academic/validators/bindings/{own_binding['binding_id']}/decision",
                json={
                    "decision": "CONFIRMED",
                    "course_id": "curso-ciencia-computacao",
                    "initial_grade_id": "grade-ciencia-computacao-2023",
                    "current_grade_id": "grade-ciencia-computacao-2023",
                },
            )
            self.assertEqual(own_decision.status_code, 403)

            without_capability_list = validator_without_capability_client.get(
                "/academic/validators/bindings"
            )
            self.assertEqual(without_capability_list.status_code, 403)
            without_capability_decision = validator_without_capability_client.post(
                f"/academic/validators/bindings/{binding['binding_id']}/decision",
                json={
                    "decision": "CONFIRMED",
                    "course_id": "curso-ciencia-computacao",
                    "initial_grade_id": "grade-ciencia-computacao-2023",
                    "current_grade_id": "grade-ciencia-computacao-2023",
                },
            )
            self.assertEqual(without_capability_decision.status_code, 403)

            without_delegation_list = validator_without_delegation_client.get(
                "/academic/validators/bindings"
            )
            self.assertEqual(without_delegation_list.status_code, 200)
            self.assertEqual(without_delegation_list.json(), [])
            without_delegation_decision = validator_without_delegation_client.post(
                f"/academic/validators/bindings/{binding['binding_id']}/decision",
                json={
                    "decision": "CONFIRMED",
                    "course_id": "curso-ciencia-computacao",
                    "initial_grade_id": "grade-ciencia-computacao-2023",
                    "current_grade_id": "grade-ciencia-computacao-2023",
                },
            )
            self.assertEqual(without_delegation_decision.status_code, 403)

            out_of_course_grade = validator_client.post(
                f"/academic/validators/bindings/{binding['binding_id']}/decision",
                json={
                    "decision": "CONFIRMED",
                    "course_id": "curso-ciencia-computacao",
                    "initial_grade_id": foreign_grade_id,
                    "current_grade_id": foreign_grade_id,
                },
            )
            self.assertEqual(out_of_course_grade.status_code, 400)
            self.assertEqual(student_client.get("/academic/binding").json()["status"], "PENDING_CONFIRMATION")

            confirmed = validator_client.post(
                f"/academic/validators/bindings/{binding['binding_id']}/decision",
                json={
                    "decision": "CONFIRMED",
                    "course_id": "curso-ciencia-computacao",
                    "initial_grade_id": "grade-ciencia-computacao-2023",
                    "current_grade_id": "grade-ciencia-computacao-2023",
                },
            )
            self.assertEqual(confirmed.status_code, 200, confirmed.text)
            self.assertEqual(confirmed.json()["status"], "CONFIRMED")
            self.assertEqual(confirmed.json()["course_id"], "curso-ciencia-computacao")
            self.assertEqual(
                confirmed.json()["initial_grade_id"], "grade-ciencia-computacao-2023"
            )
            self.assertEqual(
                confirmed.json()["current_grade_id"], "grade-ciencia-computacao-2023"
            )
            self.assertNotEqual(foreign_course_id, confirmed.json()["course_id"])
        finally:
            student_client.__exit__(None, None, None)
            own_student_client.__exit__(None, None, None)
            validator_client.__exit__(None, None, None)
            validator_without_capability_client.__exit__(None, None, None)
            validator_without_delegation_client.__exit__(None, None, None)

    def test_partial_derivation_requires_validator_and_blocks_submission(self) -> None:
        student = self._create_account(UserProfile.ALUNO, "SenhaPO003Aluno123")
        validator = self._create_account(UserProfile.VALIDADOR, "SenhaPO003Validador123")
        self._delegate_validator(validator)
        student_client = self._login(student, "SenhaPO003Aluno123")
        validator_client = self._login(validator, "SenhaPO003Validador123")
        try:
            submitted = student_client.post(
                "/academic/binding", json={"enrollment": "202600001"}
            )
            self.assertEqual(submitted.status_code, 200, submitted.text)
            self.assertEqual(submitted.json()["status"], "PENDING_CONFIRMATION")
            self.assertEqual(submitted.json()["derivation_status"], "PARTIAL")
            self.assertIsNone(submitted.json()["course_id"])

            own_decision = student_client.post(
                f"/academic/validators/bindings/{submitted.json()['binding_id']}/decision",
                json={
                    "decision": "CONFIRMED",
                    "course_id": "curso-ciencia-computacao",
                    "initial_grade_id": "grade-ciencia-computacao-2023",
                    "current_grade_id": "grade-ciencia-computacao-2023",
                },
            )
            self.assertEqual(own_decision.status_code, 403)

            pending = validator_client.get("/academic/validators/bindings")
            self.assertEqual(pending.status_code, 200, pending.text)
            confirmed = validator_client.post(
                f"/academic/validators/bindings/{submitted.json()['binding_id']}/decision",
                json={
                    "decision": "CONFIRMED",
                    "course_id": "curso-ciencia-computacao",
                    "initial_grade_id": "grade-ciencia-computacao-2023",
                    "current_grade_id": "grade-ciencia-computacao-2023",
                },
            )
            self.assertEqual(confirmed.status_code, 200, confirmed.text)
            self.assertEqual(confirmed.json()["status"], "CONFIRMED")

            direct_grade_change = student_client.put(
                "/academic/profile",
                json={
                    "course_id": "curso-ciencia-computacao",
                    "grade_id": "grade-ciencia-computacao-v0",
                    "enrollment": "202600001",
                    "current_period": 2,
                    "academic_status": "ATIVO",
                    "admission_year": 2026,
                },
            )
            self.assertEqual(direct_grade_change.status_code, 400)
        finally:
            student_client.__exit__(None, None, None)
            validator_client.__exit__(None, None, None)

    def test_indeterminate_enrollment_is_preserved_without_guessing(self) -> None:
        student = self._create_account(UserProfile.ALUNO, "SenhaPO003Indeterminado123")
        client = self._login(student, "SenhaPO003Indeterminado123")
        try:
            response = client.post(
                "/academic/binding", json={"enrollment": "MAT-SEM-LAYOUT"}
            )
        finally:
            client.__exit__(None, None, None)
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertEqual(payload["derivation_status"], "INDETERMINATE")
        self.assertEqual(payload["enrollment_raw"], "MAT-SEM-LAYOUT")
        self.assertIsNone(payload["course_id"])
        self.assertIsNone(payload["derived_data"]["admission_year"])
        self.assertIsNone(payload["derived_data"]["semester"])
        self.assertIsNone(payload["derived_data"]["check_digit_valid"])

    def test_rejection_is_human_decision_and_administrator_cannot_substitute_validator(self) -> None:
        student = self._create_account(UserProfile.ALUNO, "SenhaPO003RejeicaoAluno123")
        validator = self._create_account(UserProfile.VALIDADOR, "SenhaPO003RejeicaoValidador123")
        administrator = self._create_account(UserProfile.ADMINISTRADOR, "SenhaPO003RejeicaoAdmin123")
        self._delegate_validator(validator)
        student_client = self._login(student, "SenhaPO003RejeicaoAluno123")
        validator_client = self._login(validator, "SenhaPO003RejeicaoValidador123")
        administrator_client = self._login(administrator, "SenhaPO003RejeicaoAdmin123")
        try:
            binding = student_client.post(
                "/academic/binding", json={"enrollment": "202600003"}
            ).json()
            admin_decision = administrator_client.post(
                f"/academic/validators/bindings/{binding['binding_id']}/decision",
                json={
                    "decision": "REJECTED",
                    "course_id": "curso-ciencia-computacao",
                    "reason": "Administração não decide vínculo pedagógico.",
                },
            )
            self.assertEqual(admin_decision.status_code, 403)
            rejected = validator_client.post(
                f"/academic/validators/bindings/{binding['binding_id']}/decision",
                json={
                    "decision": "REJECTED",
                    "course_id": "curso-ciencia-computacao",
                    "reason": "Dados insuficientes para confirmação humana.",
                },
            )
            self.assertEqual(rejected.status_code, 200, rejected.text)
            self.assertEqual(rejected.json()["status"], "REJECTED")
            self.assertEqual(
                rejected.json()["rejection_reason"],
                "Dados insuficientes para confirmação humana.",
            )
        finally:
            student_client.__exit__(None, None, None)
            validator_client.__exit__(None, None, None)
            administrator_client.__exit__(None, None, None)

    def test_individual_migration_requires_succession_and_preserves_initial_grade(self) -> None:
        student = self._create_account(UserProfile.ALUNO, "SenhaPO003MigracaoAluno123")
        validator = self._create_account(UserProfile.VALIDADOR, "SenhaPO003MigracaoValidador123")
        self._delegate_validator(validator)
        target_grade_id = self._insert_target_grade_and_succession(validator.user_id)
        student_client = self._login(student, "SenhaPO003MigracaoAluno123")
        validator_client = self._login(validator, "SenhaPO003MigracaoValidador123")
        try:
            binding = student_client.post(
                "/academic/binding", json={"enrollment": "202600002"}
            ).json()
            confirmed = validator_client.post(
                f"/academic/validators/bindings/{binding['binding_id']}/decision",
                json={
                    "decision": "CONFIRMED",
                    "course_id": "curso-ciencia-computacao",
                    "initial_grade_id": "grade-ciencia-computacao-2023",
                    "current_grade_id": "grade-ciencia-computacao-2023",
                },
            )
            self.assertEqual(confirmed.status_code, 200, confirmed.text)
            request = student_client.post(
                "/academic/migrations",
                json={"target_grade_id": target_grade_id, "justification": "Mudança individual"},
            )
            self.assertEqual(request.status_code, 200, request.text)
            request_id = request.json()["request_id"]
            needs_info = validator_client.post(
                f"/academic/validators/migrations/{request_id}/decision",
                json={"state": "NEEDS_INFORMATION", "justification": "Informe o ato."},
            )
            self.assertEqual(needs_info.status_code, 200, needs_info.text)
            complement = student_client.post(
                f"/academic/migrations/{request_id}/complement",
                json={"complement": "Ato institucional anexado em análise humana."},
            )
            self.assertEqual(complement.status_code, 200, complement.text)
            with psycopg.connect(self.cluster.dsn) as connection:
                connection.execute(
                    "UPDATE sgi_curriculum_grades SET administrative_status='INACTIVE' WHERE grade_id=%s",
                    (target_grade_id,),
                )
                connection.commit()
            blocked_by_target_state = validator_client.post(
                f"/academic/validators/migrations/{request_id}/decision",
                json={"state": "APPROVED", "justification": "Tentativa durante inativação."},
            )
            self.assertEqual(blocked_by_target_state.status_code, 409, blocked_by_target_state.text)
            self.assertIn("Sucessão institucional", blocked_by_target_state.text)
            with psycopg.connect(self.cluster.dsn) as connection:
                connection.execute(
                    "UPDATE sgi_curriculum_grades SET administrative_status='ACTIVE' WHERE grade_id=%s",
                    (target_grade_id,),
                )
                connection.commit()
            approved = validator_client.post(
                f"/academic/validators/migrations/{request_id}/decision",
                json={"state": "APPROVED", "justification": "Sucessão conferida."},
            )
            self.assertEqual(approved.status_code, 200, approved.text)
            self.assertEqual(approved.json()["state"], "APPROVED")

            current = student_client.get("/academic/binding")
            self.assertEqual(current.status_code, 200, current.text)
            self.assertEqual(current.json()["initial_grade_id"], "grade-ciencia-computacao-2023")
            self.assertEqual(current.json()["current_grade_id"], target_grade_id)
            with psycopg.connect(self.cluster.dsn) as connection:
                event_count = connection.execute(
                    "SELECT COUNT(*) FROM sgi_curriculum_migration_events WHERE request_id=%s",
                    (request_id,),
                ).fetchone()[0]
            self.assertGreaterEqual(event_count, 3)
        finally:
            student_client.__exit__(None, None, None)
            validator_client.__exit__(None, None, None)

    def test_student_migration_list_is_owned_and_preserves_historical_states(self) -> None:
        student = self._create_account(UserProfile.ALUNO, "SenhaPO003ListaAluno123")
        other_student = self._create_account(UserProfile.ALUNO, "SenhaPO003ListaOutro123")
        validator = self._create_account(UserProfile.VALIDADOR, "SenhaPO003ListaValidador123")
        self._delegate_validator(validator)
        target_grade_id = self._insert_target_grade_and_succession(validator.user_id)
        student_client = self._login(student, "SenhaPO003ListaAluno123")
        other_client = self._login(other_student, "SenhaPO003ListaOutro123")
        validator_client = self._login(validator, "SenhaPO003ListaValidador123")
        try:
            binding = student_client.post(
                "/academic/binding", json={"enrollment": "202600004"}
            ).json()
            confirmed = validator_client.post(
                f"/academic/validators/bindings/{binding['binding_id']}/decision",
                json={
                    "decision": "CONFIRMED",
                    "course_id": "curso-ciencia-computacao",
                    "initial_grade_id": "grade-ciencia-computacao-2023",
                    "current_grade_id": "grade-ciencia-computacao-2023",
                },
            )
            self.assertEqual(confirmed.status_code, 200, confirmed.text)

            requested = student_client.post(
                "/academic/migrations",
                json={"target_grade_id": target_grade_id, "justification": "Solicitação inicial"},
            )
            self.assertEqual(requested.status_code, 200, requested.text)
            requested_id = requested.json()["request_id"]
            listed = student_client.get("/academic/migrations?student_id=outra-conta")
            self.assertEqual(listed.status_code, 200, listed.text)
            self.assertEqual([item["state"] for item in listed.json()], ["REQUESTED"])

            needs_information = validator_client.post(
                f"/academic/validators/migrations/{requested_id}/decision",
                json={"state": "NEEDS_INFORMATION", "justification": "Informe o ato."},
            )
            self.assertEqual(needs_information.status_code, 200, needs_information.text)
            listed = student_client.get("/academic/migrations")
            self.assertEqual([item["state"] for item in listed.json()], ["NEEDS_INFORMATION"])

            complemented = student_client.post(
                f"/academic/migrations/{requested_id}/complement",
                json={"complement": "Ato anexado."},
            )
            self.assertEqual(complemented.status_code, 200, complemented.text)
            rejected = validator_client.post(
                f"/academic/validators/migrations/{requested_id}/decision",
                json={"state": "REJECTED", "justification": "Rejeitada após análise."},
            )
            self.assertEqual(rejected.status_code, 200, rejected.text)

            cancelled_request = student_client.post(
                "/academic/migrations",
                json={"target_grade_id": target_grade_id, "justification": "Segunda solicitação"},
            )
            self.assertEqual(cancelled_request.status_code, 200, cancelled_request.text)
            cancelled = student_client.post(
                f"/academic/migrations/{cancelled_request.json()['request_id']}/cancel"
            )
            self.assertEqual(cancelled.status_code, 200, cancelled.text)

            approved_request = student_client.post(
                "/academic/migrations",
                json={"target_grade_id": target_grade_id, "justification": "Terceira solicitação"},
            )
            self.assertEqual(approved_request.status_code, 200, approved_request.text)
            approved = validator_client.post(
                f"/academic/validators/migrations/{approved_request.json()['request_id']}/decision",
                json={"state": "APPROVED", "justification": "Sucessão conferida."},
            )
            self.assertEqual(approved.status_code, 200, approved.text)

            all_own = student_client.get("/academic/migrations")
            self.assertEqual(all_own.status_code, 200, all_own.text)
            self.assertEqual(
                {item["state"] for item in all_own.json()},
                {"APPROVED", "REJECTED", "CANCELLED"},
            )
            cross_access = other_client.get(f"/academic/migrations/{requested_id}")
            self.assertEqual(cross_access.status_code, 404, cross_access.text)
            self.assertEqual(other_client.get("/academic/migrations").json(), [])
        finally:
            student_client.__exit__(None, None, None)
            other_client.__exit__(None, None, None)
            validator_client.__exit__(None, None, None)

    def test_student_request_lists_and_accepts_only_current_approved_active_succession(self) -> None:
        student = self._create_account(UserProfile.ALUNO, "SenhaPO003ElegibilidadeAluno123")
        validator = self._create_account(UserProfile.VALIDADOR, "SenhaPO003ElegibilidadeValidador123")
        self._delegate_validator(validator)
        source = "grade-ciencia-computacao-2023"

        def insert_grade_and_succession(*, name: str, effective_from: date, active: bool, state: str = "APPROVED") -> str:
            target = f"grade-po003-elig-{uuid4().hex}"
            with psycopg.connect(self.cluster.dsn) as connection:
                connection.execute(
                    """
                    INSERT INTO sgi_curriculum_grades (
                        grade_id,course_id,name,active,admission_year_start,
                        admission_year_end,created_at,updated_at,administrative_status
                    ) VALUES (%s,%s,%s,TRUE,NULL,NULL,NOW(),NOW(),'ACTIVE')
                    """,
                    (target, "curso-ciencia-computacao", name),
                )
                connection.execute(
                    """
                    INSERT INTO sgi_curriculum_grade_successions (
                        succession_id,course_id,source_grade_id,target_grade_id,
                        effective_from,effective_to,source_reference,active,created_at,
                        state,state_version,approved_by,approved_at
                    ) VALUES (%s,%s,%s,%s,%s,NULL,'SYNTHETIC_ELIGIBILITY',%s,NOW(),%s,1,%s,NOW())
                    """,
                    (
                        str(uuid4()),
                        "curso-ciencia-computacao",
                        source,
                        target,
                        effective_from,
                        active,
                        state,
                        validator.user_id,
                    ),
                )
                connection.commit()
            return target

        no_succession_target = f"grade-po003-no-succession-{uuid4().hex}"
        with psycopg.connect(self.cluster.dsn) as connection:
            connection.execute(
                """
                INSERT INTO sgi_curriculum_grades (
                    grade_id,course_id,name,active,admission_year_start,
                    admission_year_end,created_at,updated_at,administrative_status
                ) VALUES (%s,%s,%s,TRUE,NULL,NULL,NOW(),NOW(),'ACTIVE')
                """,
                (no_succession_target, "curso-ciencia-computacao", "Grade sem sucessão"),
            )
            connection.commit()
        future_target = insert_grade_and_succession(
            name="Grade futura", effective_from=date.today() + timedelta(days=1), active=True
        )
        inactive_target = insert_grade_and_succession(
            name="Grade inativa", effective_from=date.today(), active=False, state="INACTIVE"
        )
        valid_target = self._insert_target_grade_and_succession(validator.user_id)
        student_client = self._login(student, "SenhaPO003ElegibilidadeAluno123")
        validator_client = self._login(validator, "SenhaPO003ElegibilidadeValidador123")
        try:
            binding = student_client.post(
                "/academic/binding", json={"enrollment": "MAT-SEM-ELEGIBILIDADE"}
            ).json()
            confirmed = validator_client.post(
                f"/academic/validators/bindings/{binding['binding_id']}/decision",
                json={
                    "decision": "CONFIRMED",
                    "course_id": "curso-ciencia-computacao",
                    "initial_grade_id": source,
                    "current_grade_id": source,
                },
            )
            self.assertEqual(confirmed.status_code, 200, confirmed.text)

            eligible = student_client.get("/academic/migrations/eligible-destinations")
            self.assertEqual(eligible.status_code, 200, eligible.text)
            eligible_ids = {item["grade_id"] for item in eligible.json()}
            self.assertIn(valid_target, eligible_ids)
            self.assertNotIn(no_succession_target, eligible_ids)
            self.assertNotIn(future_target, eligible_ids)
            self.assertNotIn(inactive_target, eligible_ids)

            for target in (no_succession_target, future_target, inactive_target):
                rejected = student_client.post(
                    "/academic/migrations",
                    json={"target_grade_id": target, "justification": "Teste de elegibilidade"},
                )
                self.assertEqual(rejected.status_code, 400, rejected.text)
                self.assertEqual(
                    rejected.json()["detail"],
                    "Não existe uma nova grade disponível para migração neste momento.",
                )

            accepted = student_client.post(
                "/academic/migrations",
                json={"target_grade_id": valid_target, "justification": "Destino elegível"},
            )
            self.assertEqual(accepted.status_code, 200, accepted.text)
        finally:
            student_client.__exit__(None, None, None)
            validator_client.__exit__(None, None, None)


if __name__ == "__main__":
    unittest.main()
