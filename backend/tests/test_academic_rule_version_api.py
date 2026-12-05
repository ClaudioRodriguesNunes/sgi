from __future__ import annotations

from datetime import UTC, datetime, timedelta
import unittest
from uuid import uuid4

import psycopg
from fastapi.testclient import TestClient

from backend.app.domain.accounts import UserProfile
from backend.app.domain.audit import AuditActor
from backend.app.domain.authorization import Capability
from backend.app.infrastructure.academic_catalog_repositories import (
    PostgresAcademicCatalogRepository,
)
from backend.app.infrastructure.audit_repositories import PostgresAuditEventRepository
from backend.app.infrastructure.privilege_repositories import (
    PostgresPrivilegeAdministrationRepository,
)
from backend.app.infrastructure.repositories import PostgresUserAccountRepository
from backend.app.main import create_app
from backend.app.services.academic_rule_versions import AcademicRuleVersionService
from backend.app.services.audit import AuditService
from backend.app.services.local_identity import CreateLocalIdentityCommand, LocalIdentityService
from backend.tests.identity_test_support import retain_active_capabilities
from backend.tests.migration_support import apply_migrations, reset_reference_seed
from backend.tests.postgres_support import PostgresTestCluster


class _FailingAuditWriter:
    def append_event_in_transaction(self, event, connection) -> None:
        raise RuntimeError("injected audit failure")


class AcademicRuleVersionApiTests(unittest.TestCase):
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
        self.privilege_repository = PostgresPrivilegeAdministrationRepository(
            self.cluster.dsn, audit_event_writer=self.audit_repository
        )
        self.identity_service = LocalIdentityService(
            repository=self.account_repository,
            audit_service=AuditService(repository=self.audit_repository),
        )
        self.password = "SenhaVersaoRegra123"
        self.admin = self._account(
            UserProfile.ADMINISTRADOR,
            (
                Capability.MANAGE_COURSES_AND_GRADES,
                Capability.PARAMETERIZE_COURSE_RULES,
                Capability.PUBLISH_COURSE_RULES,
                Capability.MANAGE_USERS_AND_DELEGATIONS,
            ),
        )
        self.validator = self._account(
            UserProfile.VALIDADOR,
            (
                Capability.PUBLISH_COURSE_RULES,
                Capability.VALIDATE_CERTIFICATES,
                Capability.MANAGE_COURSES_AND_GRADES,
            ),
        )
        self.outside_validator = self._account(
            UserProfile.VALIDADOR, (Capability.PUBLISH_COURSE_RULES,)
        )
        self.validator_without_capability = self._account(UserProfile.VALIDADOR, ())
        self.admin_without_capability = self._account(UserProfile.ADMINISTRADOR, ())
        self.student = self._account(UserProfile.ALUNO, ())
        self.app = create_app(
            database_dsn=self.cluster.dsn,
            session_secret=f"rule-version-{uuid4().hex}",
        )

    def _account(self, profile: UserProfile, capabilities: tuple[Capability, ...]):
        domain = "id.uff.br" if profile is UserProfile.ALUNO else "example.org"
        account = self.identity_service.create_local_identity(
            CreateLocalIdentityCommand(
                name=f"Versão {profile.value}",
                email=f"version.{profile.value.lower()}.{uuid4().hex}@{domain}",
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

    def _client(self, account) -> TestClient:
        client = TestClient(self.app)
        client.__enter__()
        login = client.post(
            "/auth/login",
            json={"email": account.email, "plain_password": self.password},
        )
        self.assertEqual(login.status_code, 200, login.text)
        return client

    def _activate_course(self, course_id: str, grade_id: str | None = None) -> None:
        with self._client(self.admin) as client:
            response = client.post(
                f"/academic/admin/courses/{course_id}/activate",
                headers={"If-Match": '"1"'},
            )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["administrative_status"], "ACTIVE")
        if grade_id is not None:
            self._assign_validator(course_id)
            with self._client(self.validator) as client:
                requirements = client.get(
                    f"/academic/admin/courses/{course_id}/grades/{grade_id}/requirements"
                )
                self.assertEqual(requirements.status_code, 200, requirements.text)
                for requirement in requirements.json():
                    if not requirement["active"]:
                        activated_requirement = client.post(
                            f"/academic/admin/courses/{course_id}/grades/{grade_id}"
                            f"/requirements/{requirement['requirement_id']}/activate"
                        )
                        self.assertEqual(
                            activated_requirement.status_code,
                            200,
                            activated_requirement.text,
                        )

    def _configuration(self) -> tuple[str, str]:
        with self._client(self.admin) as client:
            course = client.post(
                "/academic/admin/courses",
                json={"name": "Curso sintético OV1-09", "code": f"O9-{uuid4().hex[:6]}"},
            ).json()
            grade = client.post(
                f"/academic/admin/courses/{course['course_id']}/grades",
                json={"name": "Grade sintética OV1-09", "admission_year_start": 2020},
            ).json()
            base = f"/academic/admin/courses/{course['course_id']}/grades/{grade['grade_id']}"
            category_response = client.post(
                f"{base}/categories",
                json={"name": "Pesquisa sintética", "nature": "AC"},
            )
            self.assertEqual(category_response.status_code, 201, category_response.text)
            category = category_response.json()
            subcategory_response = client.post(
                f"{base}/categories/{category['category_id']}/subcategories",
                json={"name": "Iniciação científica sintética"},
            )
            self.assertEqual(
                subcategory_response.status_code, 201, subcategory_response.text
            )
            subcategory = subcategory_response.json()
            rule_response = client.post(
                f"{base}/rules",
                json={
                    "category_id": category["category_id"],
                    "subcategory_id": subcategory["subcategory_id"],
                    "limit_type": "OCCURRENCE",
                    "limit_value": 20,
                    "limit_unit": "HOURS",
                },
            )
            self.assertEqual(rule_response.status_code, 201, rule_response.text)
        with psycopg.connect(self.cluster.dsn) as connection:
            connection.execute(
                """
                INSERT INTO sgi_curricular_requirements (
                    requirement_id, grade_id, nature, required_hours, mandatory,
                    active, created_at, updated_at
                ) VALUES (%s, %s, 'AC', 40, TRUE, TRUE, NOW(), NOW())
                """,
                (f"requirement-{uuid4()}", grade["grade_id"]),
            )
            connection.commit()

        with self._client(self.admin) as client:
            activation = client.post(
                f"/academic/admin/courses/{course['course_id']}/activate",
                headers={"If-Match": '"1"'},
            )
            self.assertEqual(activation.status_code, 200, activation.text)

        with psycopg.connect(self.cluster.dsn) as connection:
            connection.execute(
                """
                INSERT INTO sgi_validator_courses (
                    assignment_id, user_id, course_id, can_parameterize_rules,
                    active, created_at, updated_at
                ) VALUES (%s, %s, %s, FALSE, TRUE, NOW(), NOW())
                ON CONFLICT DO NOTHING
                """,
                (f"assignment-{uuid4()}", self.validator.user_id, course["course_id"]),
            )
            connection.execute(
                """
                INSERT INTO sgi_validator_courses (
                    assignment_id, user_id, course_id, can_parameterize_rules,
                    active, created_at, updated_at
                ) VALUES (%s, %s, %s, FALSE, TRUE, NOW(), NOW())
                ON CONFLICT DO NOTHING
                """,
                (
                    f"assignment-{uuid4()}",
                    self.validator_without_capability.user_id,
                    course["course_id"],
                ),
            )
            connection.commit()
        return course["course_id"], grade["grade_id"]

    def _active_source_configuration(self) -> tuple[str, str, dict[str, object]]:
        course_id, grade_id = self._configuration()
        path = f"/academic/admin/courses/{course_id}/grades/{grade_id}/rule-versions"
        effective_from = (datetime.now(UTC) - timedelta(minutes=1)).isoformat()
        with self._client(self.validator) as validator_client:
            published = validator_client.post(
                path, json={"effective_from": effective_from}
            )
        self.assertEqual(published.status_code, 201, published.text)
        with self._client(self.validator) as validator_client:
            activated = validator_client.post(
                f"{path}/{published.json()['rule_version_id']}/activate",
                headers={"If-Match": '"1"'},
                json={},
            )
        self.assertEqual(activated.status_code, 200, activated.text)
        self.assertEqual(activated.json()["status"], "ACTIVE")
        return course_id, grade_id, activated.json()

    def test_course_activation_precedes_normal_validator_rule_publication(self) -> None:
        with self._client(self.admin) as admin_client:
            course_response = admin_client.post(
                "/academic/admin/courses",
                json={"name": "Curso ativação sintético", "code": f"ACT-{uuid4().hex[:6]}"},
            )
            self.assertEqual(course_response.status_code, 201, course_response.text)
            course = course_response.json()
            course_id = course["course_id"]

            grade_response = admin_client.post(
                f"/academic/admin/courses/{course_id}/grades",
                json={"name": "Grade ativação", "admission_year_start": 2020},
            )
            self.assertEqual(grade_response.status_code, 201, grade_response.text)
            grade = grade_response.json()
            grade_id = grade["grade_id"]
            base = f"/academic/admin/courses/{course_id}/grades/{grade_id}"

            category_response = admin_client.post(
                f"{base}/categories",
                json={"name": "Categoria ativação", "nature": "AC"},
            )
            self.assertEqual(category_response.status_code, 201, category_response.text)
            category = category_response.json()
            subcategory_response = admin_client.post(
                f"{base}/categories/{category['category_id']}/subcategories",
                json={"name": "Subcategoria ativação"},
            )
            self.assertEqual(subcategory_response.status_code, 201, subcategory_response.text)
            subcategory = subcategory_response.json()
            rule_response = admin_client.post(
                f"{base}/rules",
                json={
                    "category_id": category["category_id"],
                    "subcategory_id": subcategory["subcategory_id"],
                    "limit_type": "OCCURRENCE",
                    "limit_value": 20,
                    "limit_unit": "HOURS",
                },
            )
            self.assertEqual(rule_response.status_code, 201, rule_response.text)
            requirement_response = admin_client.post(
                f"{base}/requirements",
                json={"required_hours": 32, "mandatory": True},
            )
            self.assertEqual(requirement_response.status_code, 201, requirement_response.text)
            requirement = requirement_response.json()
            requirement_activation = admin_client.post(
                f"{base}/requirements/{requirement['requirement_id']}/activate"
            )
            self.assertEqual(
                requirement_activation.status_code,
                403,
                requirement_activation.text,
            )

        with self._client(self.admin_without_capability) as unauthorized_client:
            unauthorized_activation = unauthorized_client.post(
                f"/academic/admin/courses/{course_id}/activate",
                headers={"If-Match": '"1"'},
            )
        self.assertEqual(unauthorized_activation.status_code, 403)

        with self._client(self.admin) as admin_client:
            course_activation = admin_client.post(
                f"/academic/admin/courses/{course_id}/activate",
                headers={"If-Match": '"1"'},
            )
            self.assertEqual(course_activation.status_code, 200, course_activation.text)
            self.assertEqual(course_activation.json()["administrative_status"], "ACTIVE")
            self.assertTrue(course_activation.json()["active"])
            reread = admin_client.get("/academic/admin/courses")
            self.assertEqual(reread.status_code, 200, reread.text)
            persisted_course = next(
                item for item in reread.json() if item["course_id"] == course_id
            )
            self.assertEqual(persisted_course["administrative_status"], "ACTIVE")

            delegation_response = admin_client.put(
                f"/academic/validators/{self.validator.user_id}/courses/{course_id}",
                headers={"If-Match": '"1"'},
                json={"can_parameterize_rules": False},
            )
            self.assertEqual(delegation_response.status_code, 200, delegation_response.text)

        with self._client(self.validator) as validator_client:
            requirement_activation = validator_client.post(
                f"{base}/requirements/{requirement['requirement_id']}/activate"
            )
            self.assertEqual(
                requirement_activation.status_code,
                200,
                requirement_activation.text,
            )
            publish_response = validator_client.post(
                f"{base}/rule-versions",
                json={"effective_from": (datetime.now(UTC) - timedelta(minutes=1)).isoformat()},
            )
            self.assertEqual(publish_response.status_code, 201, publish_response.text)
            self.assertEqual(publish_response.json()["status"], "PENDING_ACTIVATION")
            operational_courses = validator_client.get("/academic/validators/me/courses")
            self.assertEqual(operational_courses.status_code, 200, operational_courses.text)
            self.assertIn(course_id, {item["course_id"] for item in operational_courses.json()})

    def _assign_validator(self, course_id: str, account=None) -> None:
        assigned_account = account or self.validator
        with psycopg.connect(self.cluster.dsn) as connection:
            connection.execute(
                """
                INSERT INTO sgi_validator_courses (
                    assignment_id, user_id, course_id, can_parameterize_rules,
                    active, created_at, updated_at
                ) VALUES (%s, %s, %s, FALSE, TRUE, NOW(), NOW())
                ON CONFLICT DO NOTHING
                """,
                (f"assignment-{uuid4()}", assigned_account.user_id, course_id),
            )
            connection.commit()

    def _failing_rule_version_service(self) -> AcademicRuleVersionService:
        return AcademicRuleVersionService(
            repository=PostgresAcademicCatalogRepository(
                self.cluster.dsn, audit_event_writer=_FailingAuditWriter()
            ),
            account_repository=self.account_repository,
            privilege_repository=self.privilege_repository,
            audit_service=AuditService(repository=self.audit_repository),
        )

    def test_copied_configuration_records_shared_approval_and_validator_activation(self) -> None:
        source_course_id, source_grade_id, source = self._active_source_configuration()
        copy_path = (
            f"/academic/admin/rule-versions/{source['rule_version_id']}"
            "/copy-to-new-course"
        )
        operational_tables = (
            "sgi_academic_profiles",
            "sgi_submitted_certificates",
            "sgi_notification_events",
            "sgi_notification_outbox",
            "sgi_task_queue",
        )
        with psycopg.connect(self.cluster.dsn) as connection:
            operation_id = uuid4().hex
            connection.execute(
                """
                INSERT INTO sgi_notification_outbox (
                    outbox_id, event_type, related_entity_type, related_entity_id,
                    course_id, recipient_user_id, channel, status, idempotency_key,
                    correlation_id, title, message, attempt_count, created_at, updated_at
                ) VALUES (
                    %s, 'CERTIFICATE_SUBMITTED', 'synthetic-source', %s,
                    %s, %s, 'INTERNAL', 'PENDING', %s, %s,
                    'Evento de origem', 'Não deve ser copiado', 0, NOW(), NOW()
                )
                """,
                (
                    f"outbox-{operation_id}",
                    f"source-{operation_id}",
                    source_course_id,
                    self.student.user_id,
                    f"outbox-idempotency-{operation_id}",
                    f"outbox-correlation-{operation_id}",
                ),
            )
            connection.execute(
                """
                INSERT INTO sgi_task_queue (
                    task_id, task_type, idempotency_key, status, priority,
                    attempt_count, max_attempts, next_attempt_at, timeout_seconds,
                    correlation_id, related_entity_type, related_entity_id,
                    course_id, metadata, created_at, updated_at
                ) VALUES (
                    %s, 'DELIVER_INTERNAL_NOTIFICATION', %s, 'PENDING', 100,
                    0, 3, NOW(), 60, %s, 'synthetic-source', %s,
                    %s, '{}'::jsonb, NOW(), NOW()
                )
                """,
                (
                    f"task-{operation_id}",
                    f"task-idempotency-{operation_id}",
                    f"task-correlation-{operation_id}",
                    f"source-{operation_id}",
                    source_course_id,
                ),
            )
            connection.commit()
            operational_before = {
                table: connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                for table in operational_tables
            }
            source_component_ids = {
                "categories": {
                    row[0]
                    for row in connection.execute(
                        "SELECT category_id FROM sgi_activity_categories WHERE course_id = %s",
                        (source_course_id,),
                    ).fetchall()
                },
                "subcategories": {
                    row[0]
                    for row in connection.execute(
                        "SELECT subcategory_id FROM sgi_activity_subcategories WHERE course_id = %s",
                        (source_course_id,),
                    ).fetchall()
                },
                "rules": {
                    row[0]
                    for row in connection.execute(
                        "SELECT rule_id FROM sgi_curricular_rules WHERE course_id = %s",
                        (source_course_id,),
                    ).fetchall()
                },
                "requirements": {
                    row[0]
                    for row in connection.execute(
                        "SELECT requirement_id FROM sgi_curricular_requirements WHERE grade_id = %s",
                        (source_grade_id,),
                    ).fetchall()
                },
            }

        with self._client(self.validator) as validator_client:
            forbidden_copy = validator_client.post(
                copy_path,
                json={
                    "destination_course_name": "Destino sem autoridade",
                    "destination_course_code": f"NO-{uuid4().hex[:8]}",
                },
            )
        self.assertEqual(forbidden_copy.status_code, 403)

        destination_code = f"CP-{uuid4().hex[:8]}"
        with self._client(self.admin) as admin_client:
            copied = admin_client.post(
                copy_path,
                json={
                    "destination_course_name": "Curso copiado sintético",
                    "destination_course_code": destination_code,
                },
            )
        self.assertEqual(copied.status_code, 201, copied.text)
        copied_payload = copied.json()
        destination_course_id = copied_payload["course_id"]
        destination_grade_id = copied_payload["grade_id"]
        destination_version_id = copied_payload["rule_version_id"]
        self.assertEqual(copied_payload["status"], "PENDING_REVIEW")
        self.assertEqual(copied_payload["state_version"], 1)
        self.assertIsNone(copied_payload["approved_by"])
        self.assertIsNone(copied_payload["approved_at"])
        self.assertNotEqual(destination_course_id, source_course_id)
        self.assertNotEqual(destination_grade_id, source_grade_id)
        self.assertNotEqual(destination_version_id, source["rule_version_id"])

        with psycopg.connect(self.cluster.dsn) as connection:
            operational_after = {
                table: connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                for table in operational_tables
            }
            provenance = connection.execute(
                """
                SELECT source_rule_version_id, destination_course_id,
                       destination_grade_id, destination_rule_version_id,
                       copied_by, copied_at
                FROM sgi_course_configuration_copies
                WHERE destination_rule_version_id = %s
                """,
                (destination_version_id,),
            ).fetchone()
            persisted_pending = connection.execute(
                """
                SELECT status, state_version, approved_by, approved_at,
                       copied_from_rule_version_id
                FROM sgi_academic_rule_versions
                WHERE rule_version_id = %s
                """,
                (destination_version_id,),
            ).fetchone()
            destination_components = {
                "categories": {
                    row[0]
                    for row in connection.execute(
                        "SELECT category_id FROM sgi_activity_categories WHERE course_id = %s",
                        (destination_course_id,),
                    ).fetchall()
                },
                "subcategories": {
                    row[0]
                    for row in connection.execute(
                        "SELECT subcategory_id FROM sgi_activity_subcategories WHERE course_id = %s",
                        (destination_course_id,),
                    ).fetchall()
                },
                "rules": {
                    row[0]
                    for row in connection.execute(
                        "SELECT rule_id FROM sgi_curricular_rules WHERE course_id = %s",
                        (destination_course_id,),
                    ).fetchall()
                },
                "requirements": {
                    row[0]
                    for row in connection.execute(
                        "SELECT requirement_id FROM sgi_curricular_requirements WHERE grade_id = %s",
                        (destination_grade_id,),
                    ).fetchall()
                },
            }
            destination_states = connection.execute(
                """
                SELECT
                    (SELECT active FROM sgi_courses WHERE course_id = %s),
                    (SELECT administrative_status FROM sgi_courses WHERE course_id = %s),
                    (SELECT active FROM sgi_curriculum_grades WHERE grade_id = %s),
                    (SELECT administrative_status FROM sgi_curriculum_grades WHERE grade_id = %s),
                    (SELECT COUNT(*) FROM sgi_validator_courses WHERE course_id = %s),
                    (SELECT COUNT(*) FROM sgi_academic_profiles WHERE course_id = %s),
                    (SELECT COUNT(*) FROM sgi_submitted_certificates WHERE course_id = %s),
                    (SELECT COUNT(*) FROM sgi_notification_outbox WHERE course_id = %s),
                    (SELECT COUNT(*) FROM sgi_task_queue WHERE course_id = %s),
                    (SELECT bool_and(NOT active AND administrative_status = 'DRAFT')
                       FROM sgi_activity_categories WHERE course_id = %s),
                    (SELECT bool_and(NOT active AND administrative_status = 'DRAFT')
                       FROM sgi_activity_subcategories WHERE course_id = %s),
                    (SELECT bool_and(NOT active AND administrative_status = 'DRAFT')
                       FROM sgi_curricular_rules WHERE course_id = %s),
                    (SELECT bool_and(NOT active)
                       FROM sgi_curricular_requirements WHERE grade_id = %s)
                """,
                (
                    destination_course_id,
                    destination_course_id,
                    destination_grade_id,
                    destination_grade_id,
                    destination_course_id,
                    destination_course_id,
                    destination_course_id,
                    destination_course_id,
                    destination_course_id,
                    destination_course_id,
                    destination_course_id,
                    destination_course_id,
                    destination_grade_id,
                ),
            ).fetchone()

        self.assertEqual(operational_after, operational_before)
        self.assertEqual(provenance[0], source["rule_version_id"])
        self.assertEqual(provenance[1:4], (
            destination_course_id,
            destination_grade_id,
            destination_version_id,
        ))
        self.assertEqual(provenance[4], self.admin.user_id)
        self.assertIsNotNone(provenance[5])
        self.assertEqual(
            persisted_pending,
            ("PENDING_REVIEW", 1, None, None, source["rule_version_id"]),
        )
        self.assertEqual(
            {key: len(value) for key, value in destination_components.items()},
            {key: len(value) for key, value in source_component_ids.items()},
        )
        for component, source_ids in source_component_ids.items():
            self.assertTrue(source_ids)
            self.assertTrue(source_ids.isdisjoint(destination_components[component]))
        self.assertEqual(
            destination_states,
            (False, "DRAFT", False, "DRAFT", 0, 0, 0, 0, 0, True, True, True, True),
        )
        self._activate_course(destination_course_id, destination_grade_id)

        review_path = (
            f"/academic/admin/courses/{destination_course_id}/grades/"
            f"{destination_grade_id}/rule-versions/{destination_version_id}/review"
        )
        activate_path = review_path.removesuffix("/review") + "/activate"
        with self._client(self.admin) as admin_client:
            admin_approval = admin_client.post(
                review_path,
                headers={"If-Match": '"1"'},
                json={"approve": True},
            )
            forbidden_admin_activation = admin_client.post(
                activate_path, headers={"If-Match": '"2"'}, json={}
            )
        self.assertEqual(admin_approval.status_code, 200, admin_approval.text)
        self.assertEqual(forbidden_admin_activation.status_code, 403)

        with self._client(self.outside_validator) as outside_client:
            outside_scope = outside_client.post(
                review_path,
                headers={"If-Match": '"1"'},
                json={"approve": True},
            )
        self.assertEqual(outside_scope.status_code, 403)

        self._assign_validator(destination_course_id, self.validator_without_capability)
        with self._client(self.validator_without_capability) as no_capability_client:
            missing_capability = no_capability_client.post(
                review_path,
                headers={"If-Match": '"1"'},
                json={"approve": True},
            )
        self.assertEqual(missing_capability.status_code, 403)

        with self._client(self.validator) as validator_client:
            stale_review = validator_client.post(
                review_path,
                headers={"If-Match": '"1"'},
                json={"approve": True},
            )
            self.assertEqual(stale_review.status_code, 412)
        approved_payload = admin_approval.json()
        self.assertEqual(approved_payload["status"], "PENDING_ACTIVATION")
        self.assertEqual(approved_payload["state_version"], 2)
        self.assertEqual(approved_payload["approved_by"], self.admin.user_id)
        approved_at = datetime.fromisoformat(approved_payload["approved_at"])

        with psycopg.connect(self.cluster.dsn) as connection:
            persisted_approval = connection.execute(
                """
                SELECT status, state_version, approved_by, approved_at
                FROM sgi_academic_rule_versions WHERE rule_version_id = %s
                """,
                (destination_version_id,),
            ).fetchone()
        self.assertEqual(persisted_approval[:3], (
            "PENDING_ACTIVATION", 2, self.admin.user_id
        ))
        self.assertEqual(persisted_approval[3], approved_at)

        with self._client(self.admin) as admin_client:
            forbidden_admin_activation = admin_client.post(
                activate_path, headers={"If-Match": '"2"'}, json={}
            )
        self.assertEqual(forbidden_admin_activation.status_code, 403)
        with self._client(self.validator) as validator_client:
            activated = validator_client.post(
                activate_path, headers={"If-Match": '"2"'}, json={}
            )
        self.assertEqual(activated.status_code, 200, activated.text)
        activated_payload = activated.json()
        self.assertEqual(activated_payload["status"], "ACTIVE")
        self.assertEqual(activated_payload["approved_by"], self.admin.user_id)
        self.assertEqual(activated_payload["approved_at"], approved_payload["approved_at"])
        self.assertEqual(activated_payload["activated_by"], self.validator.user_id)

        with psycopg.connect(self.cluster.dsn) as connection:
            persisted_active = connection.execute(
                """
                SELECT approved_by, approved_at, activated_by, activated_at
                FROM sgi_academic_rule_versions WHERE rule_version_id = %s
                """,
                (destination_version_id,),
            ).fetchone()
            audit_rows = connection.execute(
                """
                SELECT action_type, actor_user_id, result
                FROM sgi_audit_events
                WHERE entity_id = %s
                ORDER BY occurred_at
                """,
                (destination_version_id,),
            ).fetchall()
        self.assertEqual(persisted_active[0], self.admin.user_id)
        self.assertEqual(persisted_active[1], approved_at)
        self.assertEqual(persisted_active[2], self.validator.user_id)
        self.assertIsNotNone(persisted_active[3])
        self.assertIn(
            ("COURSE_CONFIGURATION_COPIED", self.admin.user_id, "PENDING_REVIEW"),
            audit_rows,
        )
        self.assertIn(
            (
                "ACADEMIC_RULE_VERSION_REVIEWED",
                self.admin.user_id,
                "PENDING_ACTIVATION",
            ),
            audit_rows,
        )
        self.assertIn(
            ("ACADEMIC_RULE_VERSION_ACTIVATED", self.validator.user_id, "ACTIVE"),
            audit_rows,
        )

    def test_review_without_approval_keeps_approval_attribution_empty(self) -> None:
        _, _, source = self._active_source_configuration()
        copy_path = (
            f"/academic/admin/rule-versions/{source['rule_version_id']}"
            "/copy-to-new-course"
        )
        with self._client(self.admin) as admin_client:
            copied = admin_client.post(
                copy_path,
                json={
                    "destination_course_name": "Curso com pendência sintética",
                    "destination_course_code": f"PD-{uuid4().hex[:8]}",
                },
            )
        self.assertEqual(copied.status_code, 201, copied.text)
        payload = copied.json()
        self._activate_course(payload["course_id"], payload["grade_id"])
        base = (
            f"/academic/admin/courses/{payload['course_id']}/grades/{payload['grade_id']}"
            f"/rule-versions/{payload['rule_version_id']}"
        )
        with self._client(self.validator) as validator_client:
            changes_requested = validator_client.post(
                f"{base}/review",
                headers={"If-Match": '"1"'},
                json={"approve": False, "note": "Ajustar os limites acadêmicos."},
            )
        self.assertEqual(changes_requested.status_code, 200, changes_requested.text)
        reviewed = changes_requested.json()
        self.assertEqual(reviewed["status"], "CHANGES_REQUESTED")
        self.assertIsNone(reviewed["approved_by"])
        self.assertIsNone(reviewed["approved_at"])

        with self._client(self.admin) as admin_client:
            activation = admin_client.post(
                f"{base}/activate", headers={"If-Match": '"2"'}, json={}
            )
            self.assertEqual(activation.status_code, 403)
        with psycopg.connect(self.cluster.dsn) as connection:
            persisted = connection.execute(
                """
                SELECT status, approved_by, approved_at
                FROM sgi_academic_rule_versions WHERE rule_version_id = %s
                """,
                (payload["rule_version_id"],),
            ).fetchone()
        self.assertEqual(persisted, ("CHANGES_REQUESTED", None, None))

    def test_deep_copy_rolls_back_without_residue_when_audit_fails(self) -> None:
        _, _, source = self._active_source_configuration()
        tables = (
            "sgi_courses",
            "sgi_curriculum_grades",
            "sgi_curricular_requirements",
            "sgi_activity_categories",
            "sgi_activity_subcategories",
            "sgi_curricular_rules",
            "sgi_academic_rule_versions",
            "sgi_course_configuration_copies",
        )
        with psycopg.connect(self.cluster.dsn) as connection:
            before = {
                table: connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                for table in tables
            }
        destination_code = f"RB-{uuid4().hex[:8]}"
        with self.assertRaisesRegex(RuntimeError, "injected audit failure"):
            self._failing_rule_version_service().copy_to_new_course(
                self.admin,
                source_rule_version_id=source["rule_version_id"],
                destination_course_name="Rollback de cópia sintético",
                destination_course_code=destination_code,
            )
        with psycopg.connect(self.cluster.dsn) as connection:
            after = {
                table: connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                for table in tables
            }
            destination_count = connection.execute(
                "SELECT COUNT(*) FROM sgi_courses WHERE code = %s",
                (destination_code,),
            ).fetchone()[0]
        self.assertEqual(after, before)
        self.assertEqual(destination_count, 0)

    def test_approval_rolls_back_when_transactional_audit_fails(self) -> None:
        _, _, source = self._active_source_configuration()
        with self._client(self.admin) as admin_client:
            copied = admin_client.post(
                f"/academic/admin/rule-versions/{source['rule_version_id']}"
                "/copy-to-new-course",
                json={
                    "destination_course_name": "Rollback de aprovação sintético",
                    "destination_course_code": f"RA-{uuid4().hex[:8]}",
                },
            )
        self.assertEqual(copied.status_code, 201, copied.text)
        payload = copied.json()
        self._activate_course(payload["course_id"], payload["grade_id"])
        with self.assertRaisesRegex(RuntimeError, "injected audit failure"):
            self._failing_rule_version_service().review(
                self.validator,
                course_id=payload["course_id"],
                grade_id=payload["grade_id"],
                rule_version_id=payload["rule_version_id"],
                expected_state_version=1,
                approve=True,
                note=None,
            )
        with psycopg.connect(self.cluster.dsn) as connection:
            persisted = connection.execute(
                """
                SELECT status, state_version, approved_by, approved_at
                FROM sgi_academic_rule_versions WHERE rule_version_id = %s
                """,
                (payload["rule_version_id"],),
            ).fetchone()
            review_audits = connection.execute(
                """
                SELECT COUNT(*) FROM sgi_audit_events
                WHERE entity_id = %s
                  AND action_type = 'ACADEMIC_RULE_VERSION_REVIEWED'
                """,
                (payload["rule_version_id"],),
            ).fetchone()[0]
        self.assertEqual(persisted, ("PENDING_REVIEW", 1, None, None))
        self.assertEqual(review_audits, 0)

    def test_approval_activation_authority_immutability_and_audit(self) -> None:
        course_id, grade_id = self._configuration()
        path = f"/academic/admin/courses/{course_id}/grades/{grade_id}/rule-versions"
        effective_from = (datetime.now(UTC) - timedelta(minutes=1)).isoformat()

        with TestClient(self.app) as unauthenticated_client:
            unauthenticated = unauthenticated_client.post(
                path, json={"effective_from": effective_from}
            )
        self.assertEqual(unauthenticated.status_code, 401)

        with self._client(self.student) as student_client:
            improper_actor = student_client.post(
                path, json={"effective_from": effective_from}
            )
        self.assertEqual(improper_actor.status_code, 403)

        with self._client(self.validator_without_capability) as no_cap_client:
            missing_capability = no_cap_client.post(
                path, json={"effective_from": effective_from}
            )
        self.assertEqual(missing_capability.status_code, 403)

        with self._client(self.admin) as admin_client:
            admin_publication = admin_client.post(
                path, json={"effective_from": effective_from}
            )
        self.assertEqual(admin_publication.status_code, 201, admin_publication.text)
        published_payload = admin_publication.json()
        self.assertEqual(published_payload["status"], "PENDING_ACTIVATION")

        with self._client(self.outside_validator) as outsider_client:
            outside_scope = outsider_client.post(
                path, json={"effective_from": effective_from}
            )
        self.assertEqual(outside_scope.status_code, 403)

        with self._client(self.validator) as validator_client:
            invalid_range = validator_client.post(
                path,
                json={
                    "effective_from": effective_from,
                    "effective_to": (
                        datetime.now(UTC) - timedelta(minutes=2)
                    ).isoformat(),
                },
            )
            self.assertEqual(invalid_range.status_code, 400)
            duplicate = validator_client.post(
                path, json={"effective_from": effective_from}
            )
            self.assertEqual(duplicate.status_code, 412)
        self.assertEqual(len(published_payload["checksum"]), 64)

        activate_path = f"{path}/{published_payload['rule_version_id']}/activate"
        with self._client(self.admin_without_capability) as no_cap_admin_client:
            missing_admin_capability = no_cap_admin_client.post(
                activate_path, headers={"If-Match": '"1"'}, json={}
            )
        self.assertEqual(missing_admin_capability.status_code, 403)

        with self._client(self.admin) as admin_client:
            admin_activation = admin_client.post(
                activate_path, headers={"If-Match": '"1"'}, json={}
            )
        self.assertEqual(admin_activation.status_code, 403)
        with self._client(self.validator) as validator_client:
            activated = validator_client.post(
                activate_path, headers={"If-Match": '"1"'}, json={}
            )
            self.assertEqual(activated.status_code, 200, activated.text)
            self.assertEqual(activated.json()["status"], "ACTIVE")
            self.assertEqual(activated.json()["state_version"], 2)
            stale = validator_client.post(
                activate_path, headers={"If-Match": '"1"'}, json={}
            )
            self.assertEqual(stale.status_code, 412)
        with self._client(self.admin) as admin_client:
            rules = admin_client.get(
                f"/academic/admin/courses/{course_id}/grades/{grade_id}/rules"
            ).json()
            changed_draft = admin_client.post(
                f"/academic/admin/courses/{course_id}/grades/{grade_id}/rules",
                json={
                    "category_id": rules[0]["category_id"],
                    "subcategory_id": None,
                    "limit_type": "TOTAL_CATEGORY",
                    "limit_value": 30,
                    "limit_unit": "HOURS",
                },
            )
            self.assertEqual(changed_draft.status_code, 201, changed_draft.text)

        with self._client(self.validator) as validator_client:
            second_publication = validator_client.post(
                path, json={"effective_from": effective_from}
            )
        self.assertEqual(second_publication.status_code, 201, second_publication.text)
        second_payload = second_publication.json()
        self.assertEqual(second_payload["version_number"], 2)
        self.assertNotEqual(second_payload["checksum"], published_payload["checksum"])

        with self._client(self.validator) as validator_client:
            second_activation = validator_client.post(
                f"{path}/{second_payload['rule_version_id']}/activate",
                headers={"If-Match": '"1"'},
                json={},
            )
        self.assertEqual(second_activation.status_code, 200, second_activation.text)

        with psycopg.connect(self.cluster.dsn) as connection:
            with self.assertRaises(psycopg.errors.RaiseException):
                connection.execute(
                    """
                    UPDATE sgi_academic_rule_versions
                    SET canonical_content = canonical_content || '{"tampered": true}'::jsonb
                    WHERE rule_version_id = %s
                    """,
                    (published_payload["rule_version_id"],),
                )
            connection.rollback()
            connection.execute("SET TIME ZONE 'UTC'")
            audit_actions = [
                row[0]
                for row in connection.execute(
                    """
                    SELECT action_type FROM sgi_audit_events
                    WHERE course_id = %s
                      AND action_type LIKE 'ACADEMIC_RULE_VERSION%%'
                    ORDER BY occurred_at
                    """,
                    (course_id,),
                ).fetchall()
            ]
            audit_evidence = connection.execute(
                """
                SELECT actor_user_id, course_id, entity_id, result,
                       occurred_at, correlation_id
                FROM sgi_audit_events
                WHERE course_id = %s
                  AND action_type IN (
                      'ACADEMIC_RULE_VERSION_APPROVED',
                      'ACADEMIC_RULE_VERSION_ACTIVATED'
                  )
                ORDER BY occurred_at
                """,
                (course_id,),
            ).fetchall()
            version_rows = connection.execute(
                """
                SELECT version_number, checksum, canonical_content, status
                FROM sgi_academic_rule_versions
                WHERE course_id = %s AND grade_id = %s
                ORDER BY version_number
                """,
                (course_id, grade_id),
            ).fetchall()
        self.assertIn("ACADEMIC_RULE_VERSION_APPROVED", audit_actions)
        self.assertIn("ACADEMIC_RULE_VERSION_ACTIVATED", audit_actions)
        self.assertIn("ACADEMIC_RULE_VERSION_OPERATION_REFUSED", audit_actions)
        self.assertEqual(len(version_rows), 2)
        self.assertEqual(version_rows[0][1], published_payload["checksum"])
        self.assertEqual(version_rows[0][2], published_payload["canonical_content"])
        self.assertEqual(version_rows[0][3], "SUPERSEDED")
        self.assertEqual(version_rows[1][1], second_payload["checksum"])
        self.assertEqual(version_rows[1][3], "ACTIVE")
        self.assertGreaterEqual(len(audit_evidence), 4)
        self.assertTrue(all(row[0] for row in audit_evidence))
        self.assertTrue(all(row[1] == course_id for row in audit_evidence))
        self.assertTrue(all(row[2] for row in audit_evidence))
        self.assertTrue(all(row[3] in {"PENDING_ACTIVATION", "ACTIVE"} for row in audit_evidence))
        self.assertTrue(all(row[4].utcoffset() == timedelta(0) for row in audit_evidence))
        self.assertTrue(all(row[5] for row in audit_evidence))


if __name__ == "__main__":
    unittest.main()
