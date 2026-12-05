from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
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
from backend.app.services.academic_catalog import (
    AcademicCatalogConflictError,
    AcademicCatalogService,
    CourseCommand,
)
from backend.app.services.audit import AuditService
from backend.app.services.local_identity import CreateLocalIdentityCommand, LocalIdentityService
from backend.tests.identity_test_support import retain_active_capabilities
from backend.tests.migration_support import apply_migrations, reset_reference_seed
from backend.tests.postgres_support import PostgresTestCluster


class _FailingAuditWriter:
    def append_event_in_transaction(self, event, connection) -> None:
        raise RuntimeError("injected audit failure")


class AcademicCatalogAdministrationApiTests(unittest.TestCase):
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
            self.cluster.dsn,
            audit_event_writer=self.audit_repository,
        )
        self.privilege_repository = PostgresPrivilegeAdministrationRepository(
            self.cluster.dsn,
            audit_event_writer=self.audit_repository,
        )
        self.identity_service = LocalIdentityService(
            repository=self.account_repository,
            audit_service=AuditService(repository=self.audit_repository),
        )
        self.password = "SenhaCatalogo12345"
        self.manager = self._create_account(
            UserProfile.ADMINISTRADOR,
            (
                Capability.MANAGE_COURSES_AND_GRADES,
                Capability.PARAMETERIZE_COURSE_RULES,
            ),
        )
        self.admin_without_grants = self._create_account(UserProfile.ADMINISTRADOR)
        retain_active_capabilities(self.cluster.dsn, self.admin_without_grants)
        self.validator = self._create_account(
            UserProfile.VALIDADOR,
            (
                Capability.VALIDATE_CERTIFICATES,
                Capability.PARAMETERIZE_COURSE_RULES,
            ),
        )
        self.catalog_repository = PostgresAcademicCatalogRepository(
            self.cluster.dsn,
            audit_event_writer=self.audit_repository,
        )
        self.catalog_service = AcademicCatalogService(
            repository=self.catalog_repository,
            account_repository=self.account_repository,
            privilege_repository=self.privilege_repository,
            audit_service=AuditService(repository=self.audit_repository),
        )
        self.app = create_app(
            database_dsn=self.cluster.dsn,
            session_secret=f"catalog-{uuid4().hex}",
        )

    def _create_account(
        self,
        profile: UserProfile,
        capabilities: tuple[Capability, ...] = (),
    ):
        return self.identity_service.create_local_identity(
            CreateLocalIdentityCommand(
                name=f"Catálogo {profile.value}",
                email=f"catalogo.{profile.value.lower()}.{uuid4().hex}@example.org",
                plain_password=self.password,
                profile=profile,
            ),
            audit_actor=AuditActor.system(),
            initial_capabilities=capabilities,
        )

    def _logged_client(self, account) -> TestClient:
        client = TestClient(self.app)
        client.__enter__()
        response = client.post(
            "/auth/login",
            json={"email": account.email, "plain_password": self.password},
        )
        self.assertEqual(response.status_code, 200)
        return client

    def _draft_course_and_grade(self, client: TestClient) -> tuple[dict, dict]:
        course_response = client.post(
            "/academic/admin/courses",
            json={"name": "Curso Sintético Onda 08", "code": f"OV8-{uuid4().hex[:6]}"},
        )
        self.assertEqual(course_response.status_code, 201, course_response.text)
        course = course_response.json()
        grade_response = client.post(
            f"/academic/admin/courses/{course['course_id']}/grades",
            json={
                "name": "Grade sintética 2026",
                "admission_year_start": 2026,
                "admission_year_end": 2028,
            },
        )
        self.assertEqual(grade_response.status_code, 201, grade_response.text)
        return course, grade_response.json()

    def test_course_grade_drafts_history_and_optimistic_concurrency(self) -> None:
        with self._logged_client(self.manager) as client:
            course, grade = self._draft_course_and_grade(client)
            self.assertFalse(course["active"])
            self.assertEqual(course["administrative_status"], "DRAFT")
            self.assertFalse(grade["active"])
            self.assertEqual(grade["administrative_status"], "DRAFT")

            missing = client.put(
                f"/academic/admin/courses/{course['course_id']}",
                json={"name": "Sem precondição", "code": course["code"]},
            )
            self.assertEqual(missing.status_code, 428)

            updated = client.put(
                f"/academic/admin/courses/{course['course_id']}",
                headers={"If-Match": '"1"'},
                json={"name": "Curso sintético revisado", "code": course["code"]},
            )
            self.assertEqual(updated.status_code, 200)
            self.assertEqual(updated.json()["version"], 2)

            stale = client.put(
                f"/academic/admin/courses/{course['course_id']}",
                headers={"If-Match": '"1"'},
                json={"name": "Sobrescrita obsoleta", "code": course["code"]},
            )
            self.assertEqual(stale.status_code, 412)

            history = client.get(
                f"/academic/admin/catalog-history/COURSE/{course['course_id']}"
            )
            self.assertEqual(history.status_code, 200)
            self.assertEqual([item["action"] for item in history.json()], ["CREATED", "UPDATED"])
            self.assertTrue(all(item["actor_user_id"] == self.manager.user_id for item in history.json()))

        with psycopg.connect(self.cluster.dsn) as connection:
            persisted = connection.execute(
                "SELECT name, version, active FROM sgi_courses WHERE course_id = %s",
                (course["course_id"],),
            ).fetchone()
            audit = connection.execute(
                "SELECT entity_id, result FROM sgi_audit_events WHERE entity_id = %s ORDER BY occurred_at",
                (course["course_id"],),
            ).fetchall()
        self.assertEqual(persisted, ("Curso sintético revisado", 2, False))
        self.assertEqual([row[1] for row in audit], ["CREATED", "UPDATED", "CONFLICT"])

    def test_ac_catalog_and_closed_rule_types(self) -> None:
        with self._logged_client(self.manager) as client:
            course, grade = self._draft_course_and_grade(client)
            base = (
                f"/academic/admin/courses/{course['course_id']}"
                f"/grades/{grade['grade_id']}"
            )
            rejected_acex = client.post(
                f"{base}/categories",
                json={"name": "Extensão", "nature": "ACEX"},
            )
            self.assertEqual(rejected_acex.status_code, 400)

            category_response = client.post(
                f"{base}/categories",
                json={"name": "Pesquisa", "nature": "AC", "requires_manual_review": False},
            )
            self.assertEqual(category_response.status_code, 201, category_response.text)
            category = category_response.json()
            subcategory_response = client.post(
                f"{base}/categories/{category['category_id']}/subcategories",
                json={"name": "Iniciação científica"},
            )
            self.assertEqual(subcategory_response.status_code, 201)
            subcategory = subcategory_response.json()

            rule_types = ("OCCURRENCE", "SEMESTER", "TOTAL_CATEGORY", "EQUIVALENCE")
            for rule_type in rule_types:
                response = client.post(
                    f"{base}/rules",
                    json={
                        "category_id": category["category_id"],
                        "subcategory_id": subcategory["subcategory_id"],
                        "limit_type": rule_type,
                        "limit_value": 8,
                        "limit_unit": "HOURS" if rule_type != "EQUIVALENCE" else "UNIT",
                        "effective_from": "2026-01-01T00:00:00Z",
                        "effective_to": "2028-12-31T23:59:59Z",
                    },
                )
                self.assertEqual(response.status_code, 201, response.text)

            manual = client.post(
                f"{base}/rules",
                json={
                    "category_id": category["category_id"],
                    "limit_type": "MANUAL_REVIEW",
                    "limit_value": 0,
                    "limit_unit": "HOURS",
                    "requires_manual_review": True,
                },
            )
            self.assertEqual(manual.status_code, 201, manual.text)
            self.assertTrue(manual.json()["requires_manual_review"])

            formula = client.post(
                f"{base}/rules",
                json={
                    "category_id": category["category_id"],
                    "limit_type": "OCCURRENCE",
                    "limit_value": 1,
                    "limit_unit": "HOURS",
                    "formula": "hours * 2",
                },
            )
            self.assertEqual(formula.status_code, 422)
            incoherent = client.post(
                f"{base}/rules",
                json={
                    "category_id": category["category_id"],
                    "limit_type": "SEMESTER",
                    "limit_value": 1,
                    "limit_unit": "HOURS",
                    "effective_from": "2028-01-01T00:00:00Z",
                    "effective_to": "2026-01-01T00:00:00Z",
                },
            )
            self.assertEqual(incoherent.status_code, 400)

            listed = client.get(f"{base}/rules")
            self.assertEqual(listed.status_code, 200)
            self.assertEqual({item["limit_type"] for item in listed.json()}, set(rule_types) | {"MANUAL_REVIEW"})

    def test_curricular_ac_requirement_can_be_created_read_and_activated(self) -> None:
        with self._logged_client(self.manager) as client:
            course, grade = self._draft_course_and_grade(client)
            base = (
                f"/academic/admin/courses/{course['course_id']}"
                f"/grades/{grade['grade_id']}/requirements"
            )

            invalid_payload = client.post(
                base,
                json={"nature": "AC", "required_hours": 0, "mandatory": True},
            )
            self.assertEqual(invalid_payload.status_code, 422)

            rejected_acex = client.post(
                base,
                json={"nature": "ACEX", "required_hours": 32, "mandatory": True},
            )
            self.assertEqual(rejected_acex.status_code, 400)

            created_response = client.post(
                base,
                json={"nature": "AC", "required_hours": 32, "mandatory": True},
            )
            self.assertEqual(created_response.status_code, 201, created_response.text)
            created = created_response.json()
            self.assertEqual(created["nature"], "AC")
            self.assertEqual(created["required_hours"], 32)
            self.assertFalse(created["active"])

            reread = client.get(base)
            self.assertEqual(reread.status_code, 200)
            self.assertEqual(reread.json(), [created])

            activated_course = client.post(
                f"/academic/admin/courses/{course['course_id']}/activate",
                headers={"If-Match": '"1"'},
            )
            self.assertEqual(activated_course.status_code, 200, activated_course.text)

        with psycopg.connect(self.cluster.dsn) as connection:
            connection.execute(
                """
                INSERT INTO sgi_validator_courses (
                    assignment_id, user_id, course_id, can_parameterize_rules,
                    active, created_at, updated_at
                ) VALUES (%s, %s, %s, TRUE, TRUE, NOW(), NOW())
                """,
                (f"assign-{uuid4()}", self.validator.user_id, course["course_id"]),
            )
            connection.commit()

        with self._logged_client(self.validator) as client:
            activated_response = client.post(
                f"{base}/{created['requirement_id']}/activate"
            )
            self.assertEqual(activated_response.status_code, 200, activated_response.text)
            self.assertTrue(activated_response.json()["active"])

            active_reread = client.get(base)
            self.assertEqual(active_reread.status_code, 200)
            self.assertTrue(active_reread.json()[0]["active"])

        with psycopg.connect(self.cluster.dsn) as connection:
            persisted = connection.execute(
                """
                SELECT grade_id, nature, required_hours, mandatory, active
                FROM sgi_curricular_requirements
                WHERE requirement_id = %s
                """,
                (created["requirement_id"],),
            ).fetchone()
            audit_actions = connection.execute(
                """
                SELECT action_type
                FROM sgi_audit_events
                WHERE entity_id = %s
                ORDER BY occurred_at, event_id
                """,
                (created["requirement_id"],),
            ).fetchall()
        self.assertEqual(
            persisted,
            (grade["grade_id"], "AC", 32, True, True),
        )
        self.assertEqual(
            [row[0] for row in audit_actions],
            ["ACADEMIC_REQUIREMENT_CREATED", "ACADEMIC_REQUIREMENT_ACTIVATED"],
        )

    def test_curricular_ac_requirement_rejects_missing_grade_and_unauthorized_actor(self) -> None:
        with self._logged_client(self.admin_without_grants) as client:
            self.assertEqual(
                client.get(
                    "/academic/admin/courses/course-missing/grades/grade-missing/requirements"
                ).status_code,
                403,
            )

        with self._logged_client(self.manager) as client:
            course, grade = self._draft_course_and_grade(client)
            base = (
                f"/academic/admin/courses/{course['course_id']}"
                f"/grades/{grade['grade_id']}/requirements"
            )
            missing_grade = client.post(
                f"/academic/admin/courses/{course['course_id']}"
                "/grades/grade-missing/requirements",
                json={"required_hours": 32, "mandatory": True},
            )
            self.assertEqual(missing_grade.status_code, 404)
            duplicate = client.post(
                base,
                json={"required_hours": 32, "mandatory": True},
            )
            self.assertEqual(duplicate.status_code, 201)
            duplicate_again = client.post(
                base,
                json={"required_hours": 40, "mandatory": True},
            )
            self.assertEqual(duplicate_again.status_code, 412)

    def test_catalog_history_is_scoped_to_the_authorized_course(self) -> None:
        def create_catalog_entities(client: TestClient, label: str) -> tuple[dict, dict, dict, dict, dict]:
            course, grade = self._draft_course_and_grade(client)
            base = (
                f"/academic/admin/courses/{course['course_id']}"
                f"/grades/{grade['grade_id']}"
            )
            category_response = client.post(
                f"{base}/categories",
                json={"name": f"Categoria {label}", "nature": "AC"},
            )
            self.assertEqual(category_response.status_code, 201, category_response.text)
            category = category_response.json()
            subcategory_response = client.post(
                f"{base}/categories/{category['category_id']}/subcategories",
                json={"name": f"Subcategoria {label}"},
            )
            self.assertEqual(subcategory_response.status_code, 201, subcategory_response.text)
            subcategory = subcategory_response.json()
            rule_response = client.post(
                f"{base}/rules",
                json={
                    "category_id": category["category_id"],
                    "subcategory_id": subcategory["subcategory_id"],
                    "limit_type": "OCCURRENCE",
                    "limit_value": 8,
                    "limit_unit": "HOURS",
                },
            )
            self.assertEqual(rule_response.status_code, 201, rule_response.text)
            return course, grade, category, subcategory, rule_response.json()

        with self._logged_client(self.manager) as manager_client:
            course_a, grade_a, category_a, subcategory_a, rule_a = create_catalog_entities(
                manager_client, "A"
            )
            course_b, _, category_b, subcategory_b, rule_b = create_catalog_entities(
                manager_client, "B"
            )

        with psycopg.connect(self.cluster.dsn) as connection:
            connection.execute(
                """
                INSERT INTO sgi_validator_courses (
                    assignment_id, user_id, course_id, can_parameterize_rules,
                    active, created_at, updated_at
                ) VALUES (%s, %s, %s, FALSE, TRUE, NOW(), NOW())
                """,
                (f"assign-{uuid4()}", self.validator.user_id, course_a["course_id"]),
            )
            connection.commit()

        scoped_entities = (
            ("CATEGORY", category_a["category_id"], category_b["category_id"]),
            ("SUBCATEGORY", subcategory_a["subcategory_id"], subcategory_b["subcategory_id"]),
            ("RULE", rule_a["rule_id"], rule_b["rule_id"]),
        )
        with self._logged_client(self.validator) as validator_client:
            for entity_type, entity_a_id, entity_b_id in scoped_entities:
                with self.subTest(entity_type=entity_type, access="same-course"):
                    draft_access = validator_client.get(
                        f"/academic/admin/catalog-history/{entity_type}/{entity_a_id}",
                        params={"course_id": course_a["course_id"]},
                    )
                    self.assertEqual(draft_access.status_code, 403, draft_access.text)

                with self.subTest(entity_type=entity_type, access="cross-course"):
                    denied_without_disclosure = validator_client.get(
                        f"/academic/admin/catalog-history/{entity_type}/{entity_b_id}",
                        params={"course_id": course_a["course_id"]},
                    )
                    self.assertEqual(denied_without_disclosure.status_code, 403)

            missing_scope = validator_client.get(
                f"/academic/admin/catalog-history/CATEGORY/{category_a['category_id']}"
            )
            self.assertEqual(missing_scope.status_code, 400)
            unauthorized_scope = validator_client.get(
                f"/academic/admin/catalog-history/CATEGORY/{category_b['category_id']}",
                params={"course_id": course_b["course_id"]},
            )
            self.assertEqual(unauthorized_scope.status_code, 403)

    def test_permissions_and_course_scope_are_current(self) -> None:
        with self._logged_client(self.admin_without_grants) as denied_client:
            self.assertEqual(denied_client.get("/academic/admin/courses").status_code, 403)

        with self._logged_client(self.manager) as manager_client:
            course, grade = self._draft_course_and_grade(manager_client)
            base = (
                f"/academic/admin/courses/{course['course_id']}"
                f"/grades/{grade['grade_id']}/categories"
            )

        with self._logged_client(self.validator) as validator_client:
            self.assertEqual(validator_client.get(base).status_code, 403)

        with psycopg.connect(self.cluster.dsn) as connection:
            connection.execute(
                """
                INSERT INTO sgi_validator_courses (
                    assignment_id, user_id, course_id, can_parameterize_rules,
                    active, created_at, updated_at
                ) VALUES (%s, %s, %s, FALSE, TRUE, NOW(), NOW())
                """,
                (f"assign-{uuid4()}", self.validator.user_id, course["course_id"]),
            )
            connection.commit()

        with self._logged_client(self.validator) as validator_client:
            self.assertEqual(validator_client.get(base).status_code, 403)

        with psycopg.connect(self.cluster.dsn) as connection:
            connection.execute(
                """
                UPDATE sgi_user_capability_grants
                SET active = FALSE, revoked_at = NOW(), updated_at = NOW()
                WHERE user_id = %s AND capability = %s
                """,
                (self.validator.user_id, Capability.PARAMETERIZE_COURSE_RULES.value),
            )
            connection.commit()

        with self._logged_client(self.validator) as validator_client:
            self.assertEqual(validator_client.get(base).status_code, 403)

    def test_concurrent_update_confirms_one_state_and_one_history_entry(self) -> None:
        course = self.catalog_service.create_course(
            self.manager,
            CourseCommand(name="Concorrência sintética", code=f"CONC-{uuid4().hex[:6]}"),
        )
        barrier = Barrier(3)

        def update(name: str):
            barrier.wait(timeout=10)
            try:
                return self.catalog_service.update_course(
                    self.manager,
                    course_id=course.course_id,
                    expected_version=1,
                    command=CourseCommand(name=name, code=course.code),
                )
            except AcademicCatalogConflictError as exc:
                return exc

        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = [executor.submit(update, name) for name in ("Estado A", "Estado B")]
            barrier.wait(timeout=10)
            results = [future.result(timeout=20) for future in futures]

        self.assertEqual(sum(not isinstance(item, Exception) for item in results), 1)
        self.assertEqual(sum(isinstance(item, AcademicCatalogConflictError) for item in results), 1)
        history = self.catalog_repository.list_history(entity_type="COURSE", entity_id=course.course_id)
        self.assertEqual([entry.action for entry in history], ["CREATED", "UPDATED"])
        self.assertEqual(self.catalog_repository.get_course(course.course_id).version, 2)

    def test_catalog_write_rolls_back_when_transactional_audit_fails(self) -> None:
        repository = PostgresAcademicCatalogRepository(
            self.cluster.dsn,
            audit_event_writer=_FailingAuditWriter(),
        )
        service = AcademicCatalogService(
            repository=repository,
            account_repository=self.account_repository,
            privilege_repository=self.privilege_repository,
            audit_service=AuditService(repository=self.audit_repository),
        )
        code = f"ROLL-{uuid4().hex[:8]}"
        with self.assertRaisesRegex(RuntimeError, "injected audit failure"):
            service.create_course(self.manager, CourseCommand("Rollback sintético", code))
        with psycopg.connect(self.cluster.dsn) as connection:
            count = connection.execute(
                "SELECT COUNT(*) FROM sgi_courses WHERE code = %s", (code,)
            ).fetchone()[0]
        self.assertEqual(count, 0)


if __name__ == "__main__":
    unittest.main()
