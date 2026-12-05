from __future__ import annotations

from datetime import date
import unittest
from uuid import uuid4

import psycopg
from fastapi.testclient import TestClient

from backend.app.domain.accounts import UserProfile
from backend.app.domain.audit import AuditActor
from backend.app.domain.authorization import Capability
from backend.app.infrastructure.audit_repositories import PostgresAuditEventRepository
from backend.app.infrastructure.repositories import PostgresUserAccountRepository
from backend.app.main import create_app
from backend.app.services.audit import AuditService
from backend.app.services.local_identity import (
    CreateLocalIdentityCommand,
    LocalIdentityService,
)
from backend.tests.identity_test_support import seed_confirmed_student_identity
from backend.tests.identity_test_support import retain_active_capabilities
from backend.tests.migration_support import apply_migrations, reset_reference_seed
from backend.tests.postgres_support import PostgresTestCluster


class AcademicGradeSuccessionApiTests(unittest.TestCase):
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
        self.password = "SenhaSucessao12345"
        self.manager = self._create_account(
            UserProfile.ADMINISTRADOR,
            (
                Capability.MANAGE_COURSES_AND_GRADES,
                Capability.PUBLISH_COURSE_RULES,
            ),
        )
        self.manager_without_capability = self._create_account(
            UserProfile.ADMINISTRADOR,
            (),
        )
        self.validator = self._create_account(
            UserProfile.VALIDADOR,
            (
                Capability.VALIDATE_CERTIFICATES,
                Capability.MANAGE_COURSES_AND_GRADES,
                Capability.PUBLISH_COURSE_RULES,
            ),
        )
        self.app = create_app(
            database_dsn=self.cluster.dsn,
            session_secret=f"succession-{uuid4().hex}",
        )

    def _create_account(
        self,
        profile: UserProfile,
        capabilities: tuple[Capability, ...] = (),
    ):
        account = self.identity_service.create_local_identity(
            CreateLocalIdentityCommand(
                name=f"Sucessão {profile.value}",
                email=(
                    f"sucessao.{profile.value.lower()}.{uuid4().hex}@id.uff.br"
                    if profile is UserProfile.ALUNO
                    else f"sucessao.{profile.value.lower()}.{uuid4().hex}@example.org"
                ),
                plain_password=self.password,
                profile=profile,
            ),
            audit_actor=AuditActor.system(),
            initial_capabilities=capabilities,
        )
        retain_active_capabilities(
            self.cluster.dsn,
            account,
            tuple(capability.value for capability in capabilities),
        )
        return account

    def _logged_client(self, account) -> TestClient:
        client = TestClient(self.app)
        client.__enter__()
        response = client.post(
            "/auth/login",
            json={"email": account.email, "plain_password": self.password},
        )
        self.assertEqual(response.status_code, 200, response.text)
        return client

    def _insert_grade(
        self,
        *,
        course_id: str = "curso-ciencia-computacao",
        name: str | None = None,
        active: bool = True,
        administrative_status: str = "ACTIVE",
    ) -> str:
        grade_id = f"grade-succession-{uuid4().hex}"
        with psycopg.connect(self.cluster.dsn) as connection:
            connection.execute(
                """
                INSERT INTO sgi_curriculum_grades (
                    grade_id, course_id, name, active, admission_year_start,
                    admission_year_end, created_at, updated_at, administrative_status
                ) VALUES (%s, %s, %s, %s, NULL, NULL, NOW(), NOW(), %s)
                """,
                (
                    grade_id,
                    course_id,
                    name or f"Grade sucessão {grade_id[-8:]}",
                    active,
                    administrative_status,
                ),
            )
            connection.commit()
        return grade_id

    def _insert_foreign_course_and_grade(self) -> tuple[str, str]:
        course_id = f"course-foreign-{uuid4().hex}"
        grade_id = f"grade-foreign-{uuid4().hex}"
        with psycopg.connect(self.cluster.dsn) as connection:
            connection.execute(
                """
                INSERT INTO sgi_courses (
                    course_id, name, code, active, created_at, updated_at,
                    administrative_status
                ) VALUES (%s, %s, %s, TRUE, NOW(), NOW(), 'ACTIVE')
                """,
                (course_id, "Curso estrangeiro sintético", f"F-{uuid4().hex[:8]}"),
            )
            connection.execute(
                """
                INSERT INTO sgi_curriculum_grades (
                    grade_id, course_id, name, active, created_at, updated_at,
                    administrative_status
                ) VALUES (%s, %s, %s, TRUE, NOW(), NOW(), 'ACTIVE')
                """,
                (grade_id, course_id, "Grade estrangeira sintética"),
            )
            connection.commit()
        return course_id, grade_id

    def _succession_path(self, source_grade_id: str) -> str:
        return (
            "/academic/admin/courses/curso-ciencia-computacao/grades/"
            f"{source_grade_id}/successions"
        )

    def test_authorized_admin_creates_reads_and_audits_succession(self) -> None:
        source = "grade-ciencia-computacao-2023"
        target = self._insert_grade(name="Grade destino sintética")
        inactive_target = self._insert_grade(
            name="Grade inativa sintética", active=False, administrative_status="INACTIVE"
        )
        foreign_course, foreign_grade = self._insert_foreign_course_and_grade()

        with self._logged_client(self.manager) as client:
            options = client.get(
                f"/academic/admin/courses/curso-ciencia-computacao/grades/{source}/succession-options"
            )
            self.assertEqual(options.status_code, 200, options.text)
            option_ids = {item["grade_id"] for item in options.json()}
            self.assertIn(target, option_ids)
            self.assertNotIn(source, option_ids)
            self.assertNotIn(inactive_target, option_ids)
            self.assertNotIn(foreign_grade, option_ids)

            created = client.post(
                self._succession_path(source),
                json={
                    "target_grade_id": target,
                    "effective_from": "2027-01-01",
                    "source_reference": "Resolução institucional sintética",
                },
            )
            self.assertEqual(created.status_code, 201, created.text)
            payload = created.json()
            self.assertEqual(payload["source_grade_id"], source)
            self.assertEqual(payload["target_grade_id"], target)
            self.assertFalse(payload["active"])
            self.assertEqual(payload["state"], "PREPARATION")

            reread = client.get(self._succession_path(source))
            self.assertEqual(reread.status_code, 200, reread.text)
            self.assertEqual([item["succession_id"] for item in reread.json()], [payload["succession_id"]])

            duplicate = client.post(
                self._succession_path(source),
                json={
                    "target_grade_id": target,
                    "effective_from": "2026-01-01",
                    "source_reference": "Duplicada",
                },
            )
            self.assertEqual(duplicate.status_code, 409, duplicate.text)
            self.assertEqual(duplicate.json()["detail"]["code"], "UNIQUE_CONFLICT")

        with psycopg.connect(self.cluster.dsn) as connection:
            persisted = connection.execute(
                """
                SELECT course_id, source_grade_id, target_grade_id, active, state
                FROM sgi_curriculum_grade_successions
                WHERE succession_id = %s
                """,
                (payload["succession_id"],),
            ).fetchone()
            audit = connection.execute(
                """
                SELECT actor_user_id, course_id, action_type, detail, result
                FROM sgi_audit_events
                WHERE entity_id = %s
                """,
                (payload["succession_id"],),
            ).fetchone()
        self.assertEqual(persisted, ("curso-ciencia-computacao", source, target, False, "PREPARATION"))
        self.assertEqual(audit[0], self.manager.user_id)
        self.assertEqual(audit[1], "curso-ciencia-computacao")
        self.assertEqual(
            audit[2:],
            (
                "ACADEMIC_GRADE_SUCCESSION_CREATED",
                "source_grade_id=" + source + ";target_grade_id=" + target + ";result=CREATED",
                "CREATED",
            ),
        )

    def test_backend_authorization_and_domain_rules_are_enforced(self) -> None:
        source = self._insert_grade(name="Grade A", active=True)
        target = self._insert_grade(name="Grade B", active=True)
        third = self._insert_grade(name="Grade C", active=True)
        inactive = self._insert_grade(
            name="Grade inativa", active=False, administrative_status="INACTIVE"
        )
        _, foreign_grade = self._insert_foreign_course_and_grade()

        with self._logged_client(self.manager_without_capability) as client:
            denied = client.post(
                self._succession_path(source),
                json={
                    "target_grade_id": target,
                    "effective_from": "2026-01-01",
                    "source_reference": "Negada",
                },
            )
            self.assertEqual(denied.status_code, 403)

        with self._logged_client(self.validator) as client:
            denied = client.get(self._succession_path(source))
            self.assertEqual(denied.status_code, 403)

        with self._logged_client(self.manager) as client:
            same = client.post(
                self._succession_path(source),
                json={
                    "target_grade_id": source,
                    "effective_from": "2026-01-01",
                    "source_reference": "Identidade",
                },
            )
            self.assertEqual(same.status_code, 409)
            self.assertEqual(same.json()["detail"]["code"], "DOMAIN_CONFLICT")

            missing = client.post(
                self._succession_path(source),
                json={
                    "target_grade_id": "grade-does-not-exist",
                    "effective_from": "2026-01-01",
                    "source_reference": "Destino ausente",
                },
            )
            self.assertEqual(missing.status_code, 404)

            foreign = client.post(
                self._succession_path(source),
                json={
                    "target_grade_id": foreign_grade,
                    "effective_from": "2026-01-01",
                    "source_reference": "Curso diferente",
                },
            )
            self.assertEqual(foreign.status_code, 404)

            inactive_response = client.post(
                self._succession_path(source),
                json={
                    "target_grade_id": inactive,
                    "effective_from": "2026-01-01",
                    "source_reference": "Estado inválido",
                },
            )
            self.assertEqual(inactive_response.status_code, 409)
            self.assertEqual(inactive_response.json()["detail"]["code"], "DOMAIN_CONFLICT")

            invalid_range = client.post(
                self._succession_path(source),
                json={
                    "target_grade_id": target,
                    "effective_from": "2027-01-01",
                    "effective_to": "2026-01-01",
                    "source_reference": "Vigência inválida",
                },
            )
            self.assertEqual(invalid_range.status_code, 400)

            self.assertEqual(
                client.post(
                    self._succession_path(source),
                    json={
                        "target_grade_id": target,
                        "effective_from": "2026-01-01",
                        "source_reference": "A para B",
                    },
                ).status_code,
                201,
            )
            self.assertEqual(
                client.post(
                    self._succession_path(target),
                    json={
                        "target_grade_id": third,
                        "effective_from": "2027-01-01",
                        "source_reference": "B para C",
                    },
                ).status_code,
                201,
            )
            cycle = client.post(
                self._succession_path(third),
                json={
                    "target_grade_id": source,
                    "effective_from": "2028-01-01",
                    "source_reference": "C para A",
                },
            )
            self.assertEqual(cycle.status_code, 409, cycle.text)
            self.assertEqual(cycle.json()["detail"]["code"], "DOMAIN_CONFLICT")

    def test_lifecycle_separates_submission_approval_activation_and_inactivation_authority(self) -> None:
        source = self._insert_grade(name="Grade origem lifecycle")
        target = self._insert_grade(name="Grade destino lifecycle")
        self._delegate_validator()
        with self._logged_client(self.manager) as admin_client:
            created = admin_client.post(
                self._succession_path(source),
                json={
                    "target_grade_id": target,
                    "effective_from": "2026-01-01",
                    "source_reference": "Lifecycle sintético",
                },
            )
            self.assertEqual(created.status_code, 201, created.text)
            succession_id = created.json()["succession_id"]
            self.assertEqual(created.json()["state"], "PREPARATION")
            self.assertEqual(
                admin_client.post(
                    f"/academic/admin/courses/curso-ciencia-computacao/grades/{source}/successions/{succession_id}/remove",
                    json={"expected_state_version": 1},
                ).status_code,
                404,
            )
            submitted = admin_client.post(
                f"/academic/admin/courses/curso-ciencia-computacao/grades/{source}/successions/{succession_id}/submit",
                json={"expected_state_version": 1},
            )
            self.assertEqual(submitted.status_code, 200, submitted.text)
            self.assertEqual(submitted.json()["state"], "SUBMITTED")
            approved_by_admin = admin_client.post(
                f"/academic/admin/courses/curso-ciencia-computacao/grades/{source}/successions/{succession_id}/approve",
                json={"expected_state_version": 2},
            )
            self.assertEqual(approved_by_admin.status_code, 200, approved_by_admin.text)
            self.assertEqual(approved_by_admin.json()["state"], "SUBMITTED")
            self.assertFalse(approved_by_admin.json()["active"])
            admin_activation_attempt = admin_client.post(
                f"/academic/validators/courses/curso-ciencia-computacao/grades/{source}/successions/{succession_id}/activate",
                json={"expected_state_version": 3},
            )
            self.assertEqual(admin_activation_attempt.status_code, 403)

        with psycopg.connect(self.cluster.dsn) as connection:
            persisted_after_approval = connection.execute(
                """
                SELECT state, active, approved_by
                FROM sgi_curriculum_grade_successions
                WHERE succession_id = %s
                """,
                (succession_id,),
            ).fetchone()
        self.assertEqual(
            persisted_after_approval,
            ("SUBMITTED", False, self.manager.user_id),
        )

        with self._logged_client(self.validator) as validator_client:
            listed = validator_client.get(
                f"/academic/validators/courses/curso-ciencia-computacao/grades/{source}/successions"
            )
            self.assertEqual(listed.status_code, 200, listed.text)
            self.assertEqual(listed.json()[0]["state"], "SUBMITTED")
            approved = validator_client.post(
                f"/academic/validators/courses/curso-ciencia-computacao/grades/{source}/successions/{succession_id}/approve",
                json={"expected_state_version": 3},
            )
            self.assertEqual(approved.status_code, 412, approved.text)
            activated = validator_client.post(
                f"/academic/validators/courses/curso-ciencia-computacao/grades/{source}/successions/{succession_id}/activate",
                json={"expected_state_version": 3},
            )
            self.assertEqual(activated.status_code, 200, activated.text)
            self.assertEqual(activated.json()["state"], "APPROVED")
            self.assertTrue(activated.json()["active"])
            repeated = validator_client.post(
                f"/academic/validators/courses/curso-ciencia-computacao/grades/{source}/successions/{succession_id}/activate",
                json={"expected_state_version": 4},
            )
            self.assertEqual(repeated.status_code, 412, repeated.text)
            remove_approved = validator_client.post(
                f"/academic/validators/courses/curso-ciencia-computacao/grades/{source}/successions/{succession_id}/remove",
                json={"expected_state_version": 4},
            )
            self.assertEqual(remove_approved.status_code, 412, remove_approved.text)

        with self._logged_client(self.manager) as admin_client:
            inactivated = admin_client.post(
                f"/academic/admin/courses/curso-ciencia-computacao/grades/{source}/successions/{succession_id}/inactivate",
                json={"expected_state_version": 4},
            )
            self.assertEqual(inactivated.status_code, 200, inactivated.text)
            self.assertEqual(inactivated.json()["state"], "INACTIVE")
            self.assertFalse(inactivated.json()["active"])

        with psycopg.connect(self.cluster.dsn) as connection:
            event_rows = connection.execute(
                """
                SELECT event_type, previous_state, new_state, actor_user_id,
                       snapshot->>'active'
                FROM sgi_curriculum_grade_succession_events
                WHERE succession_id=%s
                ORDER BY state_version
                """,
                (succession_id,),
            ).fetchall()
            audit_rows = connection.execute(
                """
                SELECT action_type, result
                FROM sgi_audit_events
                WHERE entity_id=%s
                ORDER BY occurred_at, event_id
                """,
                (succession_id,),
            ).fetchall()
            denial_rows = connection.execute(
                """
                SELECT action_type, result
                FROM sgi_audit_events
                WHERE course_id=%s AND action_type='ACADEMIC_CATALOG_ACCESS_DENIED'
                """,
                ("curso-ciencia-computacao",),
            ).fetchall()
        self.assertEqual(len(event_rows), 5)
        self.assertEqual(
            [(row[0], row[1], row[2], row[4]) for row in event_rows],
            [
                ("CREATED", None, "PREPARATION", None),
                ("SUBMITTED", "PREPARATION", "SUBMITTED", "false"),
                ("APPROVED", "SUBMITTED", "SUBMITTED", "false"),
                ("APPROVED", "SUBMITTED", "APPROVED", "true"),
                ("INACTIVATED", "APPROVED", "INACTIVE", "false"),
            ],
        )
        self.assertEqual(
            [row[0] for row in audit_rows],
            [
                "ACADEMIC_GRADE_SUCCESSION_CREATED",
                "ACADEMIC_GRADE_SUCCESSION_SUBMIT",
                "ACADEMIC_GRADE_SUCCESSION_APPROVE",
                "ACADEMIC_GRADE_SUCCESSION_ACTIVATE",
                "ACADEMIC_GRADE_SUCCESSION_INACTIVATE",
            ],
        )
        self.assertIn(
            ("ACADEMIC_CATALOG_ACCESS_DENIED", "DENIED"),
            denial_rows,
        )

    def test_admin_can_approve_but_only_delegated_validator_can_activate_submitted_succession(self) -> None:
        source = self._insert_grade(name="Grade origem admin aprovador")
        target = self._insert_grade(name="Grade destino admin aprovador")
        path = self._succession_path(source)
        with self._logged_client(self.manager) as client:
            created = client.post(
                path,
                json={
                    "target_grade_id": target,
                    "effective_from": "2026-01-01",
                    "source_reference": "Aprovação administrativa sintética",
                },
            )
            self.assertEqual(created.status_code, 201, created.text)
            succession_id = created.json()["succession_id"]
            submitted = client.post(
                f"{path}/{succession_id}/submit",
                json={"expected_state_version": 1},
            )
            self.assertEqual(submitted.status_code, 200, submitted.text)
            approved = client.post(
                f"{path}/{succession_id}/approve",
                json={"expected_state_version": 2},
            )
            self.assertEqual(approved.status_code, 200, approved.text)
            self.assertEqual(approved.json()["state"], "SUBMITTED")
            self.assertFalse(approved.json()["active"])
        self._delegate_validator()
        with self._logged_client(self.validator) as client:
            activated = client.post(
                f"/academic/validators/courses/curso-ciencia-computacao/grades/{source}"
                f"/successions/{succession_id}/activate",
                json={"expected_state_version": 3},
            )
        self.assertEqual(activated.status_code, 200, activated.text)
        self.assertEqual(activated.json()["state"], "APPROVED")
        self.assertTrue(activated.json()["active"])

    def test_preparation_can_be_configured_by_admin_and_validator_with_auditable_history(self) -> None:
        source = self._insert_grade(name="Grade origem configuração")
        target = self._insert_grade(name="Grade destino configuração")
        path = self._succession_path(source)

        with self._logged_client(self.manager) as admin_client:
            created = admin_client.post(
                path,
                json={
                    "target_grade_id": target,
                    "effective_from": "2026-01-01",
                    "source_reference": "Referência inicial",
                },
            )
            self.assertEqual(created.status_code, 201, created.text)
            succession_id = created.json()["succession_id"]

            updated = admin_client.put(
                f"{path}/{succession_id}",
                json={
                    "target_grade_id": target,
                    "effective_from": "2027-02-01",
                    "effective_to": "2029-11-01",
                    "source_reference": "Referência corrigida",
                    "expected_state_version": 1,
                },
            )
            self.assertEqual(updated.status_code, 200, updated.text)
            self.assertEqual(updated.json()["state"], "PREPARATION")
            self.assertEqual(updated.json()["state_version"], 2)
            self.assertFalse(updated.json()["active"])
            self.assertEqual(updated.json()["effective_from"], "2027-02-01")
            self.assertEqual(updated.json()["source_reference"], "Referência corrigida")

            stale = admin_client.put(
                f"{path}/{succession_id}",
                json={
                    "target_grade_id": target,
                    "effective_from": "2028-01-01",
                    "source_reference": "Versão obsoleta",
                    "expected_state_version": 1,
                },
            )
            self.assertEqual(stale.status_code, 412, stale.text)

            history = admin_client.get(f"{path}/{succession_id}/history")
            self.assertEqual(history.status_code, 200, history.text)
            events = history.json()
            self.assertEqual([event["event_type"] for event in events], ["CREATED", "CONFIGURED"])
            self.assertEqual(events[1]["state_version"], 2)
            self.assertEqual(events[1]["snapshot"]["before"]["source_reference"], "Referência inicial")
            self.assertEqual(events[1]["snapshot"]["after"]["source_reference"], "Referência corrigida")

            identity_change = admin_client.put(
                f"{path}/{succession_id}",
                json={
                    "target_grade_id": "another-grade-id",
                    "effective_from": "2027-02-01",
                    "source_reference": "Identidade adulterada",
                    "expected_state_version": 2,
                },
            )
            self.assertEqual(identity_change.status_code, 409, identity_change.text)

            submitted = admin_client.post(
                f"{path}/{succession_id}/submit",
                json={"expected_state_version": 2},
            )
            self.assertEqual(submitted.status_code, 200, submitted.text)
            self.assertEqual(submitted.json()["state"], "SUBMITTED")

            invalid_edit = admin_client.put(
                f"{path}/{succession_id}",
                json={
                    "target_grade_id": target,
                    "effective_from": "2030-01-01",
                    "source_reference": "Não permitida",
                    "expected_state_version": 3,
                },
            )
            self.assertEqual(invalid_edit.status_code, 412, invalid_edit.text)

            for statement in (
                "UPDATE sgi_curriculum_grade_succession_events SET event_type='APPROVED' WHERE succession_id=%s",
                "DELETE FROM sgi_curriculum_grade_succession_events WHERE succession_id=%s",
            ):
                with self.assertRaises(psycopg.errors.RaiseException):
                    with psycopg.connect(self.cluster.dsn) as connection:
                        connection.execute(statement, (succession_id,))
                        connection.commit()

    def test_validator_can_configure_only_delegated_course_and_history_is_read_only_scoped(self) -> None:
        source = self._insert_grade(name="Grade origem validador")
        target = self._insert_grade(name="Grade destino validador")
        self._delegate_validator()

        with self._logged_client(self.manager) as admin_client:
            created = admin_client.post(
                self._succession_path(source),
                json={
                    "target_grade_id": target,
                    "effective_from": "2026-01-01",
                    "source_reference": "Configuração para validador",
                },
            )
            self.assertEqual(created.status_code, 201, created.text)
            succession_id = created.json()["succession_id"]

        with self._logged_client(self.validator) as validator_client:
            updated = validator_client.put(
                f"/academic/validators/courses/curso-ciencia-computacao/grades/{source}/successions/{succession_id}",
                json={
                    "target_grade_id": target,
                    "effective_from": "2026-03-01",
                    "source_reference": "Ajuste do validador",
                    "expected_state_version": 1,
                },
            )
            self.assertEqual(updated.status_code, 200, updated.text)
            self.assertFalse(updated.json()["active"])
            history = validator_client.get(
                f"/academic/validators/courses/curso-ciencia-computacao/grades/{source}/successions/{succession_id}/history"
            )
            self.assertEqual(history.status_code, 200, history.text)
            self.assertEqual(history.json()[-1]["event_type"], "CONFIGURED")

            forged = validator_client.get(
                f"/academic/validators/courses/curso-ciencia-computacao/grades/{source}/successions/not-a-real-id/history"
            )
            self.assertEqual(forged.status_code, 200, forged.text)
            self.assertEqual(forged.json(), [])

        with self._logged_client(self.validator) as validator_client:
            self.assertEqual(
                validator_client.get(
                    f"/academic/validators/courses/curso-ciencia-computacao/grades/{source}/successions/{succession_id}/history"
                ).status_code,
                200,
            )

    def test_created_succession_is_consumed_by_individual_migration(self) -> None:
        source = "grade-ciencia-computacao-2023"
        target = self._insert_grade(name="Grade destino da migração")
        student = self._create_account(UserProfile.ALUNO)
        seed_confirmed_student_identity(self.cluster.dsn, student)
        self._delegate_validator()

        with self._logged_client(self.manager) as admin_client:
            created = admin_client.post(
                self._succession_path(source),
                json={
                    "target_grade_id": target,
                    "effective_from": date.today().isoformat(),
                    "source_reference": "Pré-condição institucional sintética",
                },
            )
            self.assertEqual(created.status_code, 201, created.text)
            succession_id = created.json()["succession_id"]
            submitted = admin_client.post(
                f"/academic/admin/courses/curso-ciencia-computacao/grades/{source}/successions/{succession_id}/submit",
                json={"expected_state_version": 1},
            )
            self.assertEqual(submitted.status_code, 200, submitted.text)

        with self._logged_client(student) as student_client, self._logged_client(self.validator) as validator_client:
            binding_response = student_client.post(
                "/academic/binding", json={"enrollment": "MAT-SEM-LAYOUT"}
            )
            self.assertEqual(binding_response.status_code, 200, binding_response.text)
            binding_id = binding_response.json()["binding_id"]

            pending = validator_client.get("/academic/validators/bindings")
            self.assertEqual(pending.status_code, 200, pending.text)
            confirmed = validator_client.post(
                f"/academic/validators/bindings/{binding_id}/decision",
                json={
                    "decision": "CONFIRMED",
                    "course_id": "curso-ciencia-computacao",
                    "initial_grade_id": source,
                    "current_grade_id": source,
                },
            )
            self.assertEqual(confirmed.status_code, 200, confirmed.text)

            approved_succession = validator_client.post(
                f"/academic/validators/courses/curso-ciencia-computacao/grades/{source}/successions/{succession_id}/approve",
                json={"expected_state_version": 2},
            )
            self.assertEqual(approved_succession.status_code, 200, approved_succession.text)
            self.assertEqual(approved_succession.json()["state"], "SUBMITTED")
            self.assertFalse(approved_succession.json()["active"])
            activated_succession = validator_client.post(
                f"/academic/validators/courses/curso-ciencia-computacao/grades/{source}/successions/{succession_id}/activate",
                json={"expected_state_version": 3},
            )
            self.assertEqual(activated_succession.status_code, 200, activated_succession.text)
            self.assertEqual(activated_succession.json()["state"], "APPROVED")
            self.assertTrue(activated_succession.json()["active"])
            self.assertEqual(
                student_client.get("/academic/binding").json()["current_grade_id"],
                source,
            )
            eligible = student_client.get("/academic/migrations/eligible-destinations")
            self.assertEqual(eligible.status_code, 200, eligible.text)
            self.assertEqual([item["grade_id"] for item in eligible.json()], [target])

            requested = student_client.post(
                "/academic/migrations",
                json={
                    "target_grade_id": target,
                    "justification": "Atualização curricular sintética.",
                },
            )
            self.assertEqual(requested.status_code, 200, requested.text)
            request_id = requested.json()["request_id"]
            approved = validator_client.post(
                f"/academic/validators/migrations/{request_id}/decision",
                json={
                    "state": "APPROVED",
                    "justification": "Sucessão institucional confirmada.",
                },
            )
            self.assertEqual(approved.status_code, 200, approved.text)
            self.assertEqual(approved.json()["state"], "APPROVED")

            binding_after = student_client.get("/academic/binding")
            self.assertEqual(binding_after.status_code, 200, binding_after.text)
            self.assertEqual(binding_after.json()["initial_grade_id"], source)
            self.assertEqual(binding_after.json()["current_grade_id"], target)

    def _delegate_validator(self) -> None:
        with psycopg.connect(self.cluster.dsn) as connection:
            connection.execute(
                """
                INSERT INTO sgi_validator_courses (
                    assignment_id, user_id, course_id, can_parameterize_rules,
                    active, created_at, updated_at, valid_from, valid_to
                ) VALUES (%s, %s, %s, TRUE, TRUE, NOW(), NOW(), NOW(), NULL)
                """,
                (
                    str(uuid4()),
                    self.validator.user_id,
                    "curso-ciencia-computacao",
                ),
            )
            connection.commit()
