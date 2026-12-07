from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from threading import Barrier
import unittest
from uuid import uuid4

import psycopg
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb

from backend.app.domain.accounts import UserProfile
from backend.app.domain.audit import AuditActor
from backend.app.domain.authorization import Capability
from backend.app.infrastructure.audit_repositories import PostgresAuditEventRepository
from backend.app.infrastructure.repositories import PostgresUserAccountRepository
from backend.app.services.audit import AuditService
from backend.app.services.local_identity import CreateLocalIdentityCommand, LocalIdentityService
from backend.app.infrastructure.privilege_repositories import PostgresPrivilegeAdministrationRepository
from backend.app.main import create_app
from backend.tests.identity_test_support import (
    retain_active_capabilities,
    seed_confirmed_student_identity,
)
from backend.tests.migration_support import apply_migrations, reset_reference_seed
from backend.tests.postgres_support import PostgresTestCluster


class AcademicActivityCatalogApiTests(unittest.TestCase):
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
        self.privileges = PostgresPrivilegeAdministrationRepository(
            self.cluster.dsn, audit_event_writer=self.audit
        )
        self.identity = LocalIdentityService(
            repository=self.accounts, audit_service=AuditService(repository=self.audit)
        )
        self.password = "SenhaActivityCatalog123"
        self.admin = self._account(
            UserProfile.ADMINISTRADOR,
            (Capability.MANAGE_COURSES_AND_GRADES, Capability.MANAGE_USERS_AND_DELEGATIONS),
        )
        self.validator = self._account(
            UserProfile.VALIDADOR,
            (
                Capability.PUBLISH_COURSE_RULES,
                Capability.PARAMETERIZE_COURSE_RULES,
                Capability.MANAGE_COURSES_AND_GRADES,
            ),
        )
        self.app = create_app(
            database_dsn=self.cluster.dsn,
            session_secret=f"activity-catalog-{uuid4().hex}",
        )

    def _account(self, profile: UserProfile, capabilities: tuple[Capability, ...]):
        domain = "id.uff.br" if profile is UserProfile.ALUNO else "example.org"
        account = self.identity.create_local_identity(
            CreateLocalIdentityCommand(
                name=f"Catalog {profile.value}",
                email=f"activity.{profile.value.lower()}.{uuid4().hex}@{domain}",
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
        response = client.post(
            "/auth/login",
            json={"email": account.email, "plain_password": self.password},
        )
        self.assertEqual(response.status_code, 200, response.text)
        return client

    def _delegate_validator(
        self,
        course_id: str,
        *,
        validator=None,
        can_parameterize_rules: bool = True,
    ) -> None:
        assigned_validator = validator or self.validator
        now = datetime.now(UTC)
        with psycopg.connect(self.cluster.dsn) as connection:
            connection.execute(
                """
                INSERT INTO sgi_validator_courses (
                    assignment_id, user_id, course_id, can_parameterize_rules,
                    active, created_at, updated_at, valid_from, valid_to
                ) VALUES (%s, %s, %s, %s, TRUE, %s, %s, %s, NULL)
                """,
                (
                    f"assignment-{uuid4()}",
                    assigned_validator.user_id,
                    course_id,
                    can_parameterize_rules,
                    now,
                    now,
                    now,
                ),
            )
            connection.commit()

    def _create_grade_and_activity(self) -> tuple[str, str]:
        with self._client(self.admin) as client:
            grade = client.post(
                "/academic/admin/courses/curso-ciencia-computacao/grades",
                json={"name": f"Grade AC {uuid4().hex[:8]}", "admission_year_start": 2026},
            )
            self.assertEqual(grade.status_code, 201, grade.text)
            grade_data = grade.json()
            activity = client.post(
                f"/academic/admin/courses/curso-ciencia-computacao/grades/{grade_data['grade_id']}/activities",
                json={"name": f"AC {uuid4().hex[:8]}", "required_hours": 40},
            )
            self.assertEqual(activity.status_code, 201, activity.text)
            return grade_data["grade_id"], activity.json()["activity_id"]

    def _confirm_student_binding(self, student, grade_id: str) -> None:
        now = datetime.now(UTC)
        with psycopg.connect(self.cluster.dsn) as connection:
            connection.execute(
                """
                INSERT INTO sgi_academic_bindings (
                    binding_id, student_user_id, enrollment_raw, status,
                    derivation_status, derivation_rule, derived_data,
                    course_id, initial_grade_id, current_grade_id, confirmed_by,
                    confirmed_at, state_version, created_at, updated_at
                ) VALUES (%s, %s, %s, 'CONFIRMED', 'PARTIAL', %s, %s,
                          'curso-ciencia-computacao', %s, %s, %s, %s, 1, %s, %s)
                """,
                (
                    f"binding-{uuid4()}",
                    student.user_id,
                    "E2E-STUDENT-RAW",
                    "SYNTHETIC_TEST_BINDING",
                    Jsonb({"synthetic": True}),
                    grade_id,
                    grade_id,
                    self.validator.user_id,
                    now,
                    now,
                    now,
                ),
            )
            connection.commit()

    def test_student_reads_published_catalog_without_publisher_authority(self) -> None:
        self._delegate_validator("curso-ciencia-computacao")
        grade_id, activity_id = self._create_grade_and_activity()
        base = f"/academic/courses/curso-ciencia-computacao/grades/{grade_id}"
        payload = {
            "effective_from": "2020-01-01T00:00:00Z",
            "items": [{"name": "Pesquisa", "rules": []}],
            "global_rules": [],
        }
        with self._client(self.validator) as validator_client:
            self.assertEqual(
                validator_client.post(f"{base}/approve", headers={"If-Match": '"1"'}).status_code,
                200,
            )
            self.assertEqual(
                validator_client.post(
                    f"{base}/activities/{activity_id}/approve", headers={"If-Match": '"1"'}
                ).status_code,
                200,
            )
            created = validator_client.post(f"{base}/activities/{activity_id}/versions", json=payload)
            self.assertEqual(created.status_code, 201, created.text)
            version = created.json()
            published = validator_client.post(
                f"{base}/activities/{activity_id}/versions/{version['activity_version_id']}/publish",
                headers={"If-Match": f'"{version["state_version"]}"'},
            )
            self.assertEqual(published.status_code, 200, published.text)

        student = self._account(UserProfile.ALUNO, (Capability.SUBMIT_OWN_CERTIFICATES,))
        seed_confirmed_student_identity(self.cluster.dsn, student)
        self._confirm_student_binding(student, grade_id)
        with self._client(student) as student_client:
            activities = student_client.get(f"{base}/activities")
            self.assertEqual(activities.status_code, 200, activities.text)
            self.assertEqual([item["activity_id"] for item in activities.json()], [activity_id])
            catalog = student_client.get(f"{base}/activities/{activity_id}/catalog")
            self.assertEqual(catalog.status_code, 200, catalog.text)
            self.assertEqual(catalog.json()["version"]["status"], "ACTIVE")

            self.assertEqual(
                student_client.post(f"{base}/activities/{activity_id}/versions", json=payload).status_code,
                403,
            )
            self.assertEqual(
                student_client.put(
                    f"{base}/activities/{activity_id}/versions/{version['activity_version_id']}",
                    headers={"If-Match": '"1"'},
                    json=payload,
                ).status_code,
                403,
            )
            self.assertEqual(
                student_client.post(
                    f"{base}/activities/{activity_id}/versions/{version['activity_version_id']}/publish",
                    headers={"If-Match": '"1"'},
                ).status_code,
                403,
            )
            self.assertEqual(
                student_client.get(f"{base}/activities/{activity_id}/versions").status_code,
                403,
            )

        unauthorized = self._account(UserProfile.ALUNO, (Capability.SUBMIT_OWN_CERTIFICATES,))
        seed_confirmed_student_identity(self.cluster.dsn, unauthorized)
        with self._client(unauthorized) as unauthorized_client:
            denied = unauthorized_client.get(f"{base}/activities")
        self.assertEqual(denied.status_code, 403, denied.text)

        with self._client(self.validator) as validator_client:
            self.assertEqual(validator_client.get(f"{base}/activities").status_code, 200)
            self.assertEqual(validator_client.get(f"{base}/activities/{activity_id}/catalog").status_code, 200)
            versions = validator_client.get(f"{base}/activities/{activity_id}/versions")
            self.assertEqual(versions.status_code, 200, versions.text)
            self.assertEqual([item["status"] for item in versions.json()], ["ACTIVE"])

    def test_admin_can_activate_course_without_approving_pedagogy_and_delegate_it(self) -> None:
        limited_admin = self._account(
            UserProfile.ADMINISTRADOR,
            (Capability.MANAGE_USERS_AND_DELEGATIONS,),
        )
        other_manager = self._account(
            UserProfile.ADMINISTRADOR,
            (Capability.MANAGE_COURSES_AND_GRADES,),
        )
        with self._client(self.admin) as client:
            created = client.post(
                "/academic/admin/courses",
                json={"name": f"Curso de ativação {uuid4().hex[:8]}", "code": f"ATV-{uuid4().hex[:6]}"},
            )
            self.assertEqual(created.status_code, 201, created.text)
            course = created.json()
            self.assertEqual(course["administrative_status"], "DRAFT")
            self.assertFalse(course["active"])
            grade_response = client.post(
                f"/academic/admin/courses/{course['course_id']}/grades",
                json={"name": "Grade pedagógica DRAFT", "admission_year_start": 2025},
            )
            self.assertEqual(grade_response.status_code, 201, grade_response.text)
            grade = grade_response.json()
            activity_response = client.post(
                f"/academic/admin/courses/{course['course_id']}/grades/{grade['grade_id']}/activities",
                json={"name": "AC pedagógica DRAFT", "required_hours": 60},
            )
            self.assertEqual(activity_response.status_code, 201, activity_response.text)

            with self._client(other_manager) as other_manager_client:
                denied_creator = other_manager_client.post(
                    f"/academic/admin/courses/{course['course_id']}/activate",
                    headers={"If-Match": '"1"'},
                )
                self.assertEqual(denied_creator.status_code, 403, denied_creator.text)

            activated = client.post(
                f"/academic/admin/courses/{course['course_id']}/activate",
                headers={"If-Match": '"1"'},
            )
            self.assertEqual(activated.status_code, 200, activated.text)
            self.assertTrue(activated.json()["active"])
            self.assertEqual(activated.json()["administrative_status"], "ACTIVE")
            self.assertEqual(activated.json()["version"], 2)

            reread = client.get(f"/academic/admin/courses/{course['course_id']}")
            self.assertEqual(reread.status_code, 200, reread.text)
            self.assertEqual(reread.json()["administrative_status"], "ACTIVE")
            self.assertTrue(reread.json()["active"])

            listed = client.get("/academic/admin/courses")
            self.assertEqual(listed.status_code, 200, listed.text)
            self.assertEqual(
                next(item for item in listed.json() if item["course_id"] == course["course_id"])["administrative_status"],
                "ACTIVE",
            )

            state_before_grant = client.get(
                f"/accounts/admin/users/{self.validator.user_id}/privileges"
            )
            self.assertEqual(state_before_grant.status_code, 200, state_before_grant.text)
            granted = client.patch(
                f"/accounts/admin/users/{self.validator.user_id}/privileges",
                headers={"If-Match": f'"{state_before_grant.json()["version"]}"'},
                json={
                    "operation": "GRANT",
                    "kind": "COURSE",
                    "value": course["course_id"],
                },
            )
            self.assertEqual(granted.status_code, 200, granted.text)
            self.assertIn(course["course_id"], granted.json()["course_ids"])

            pedagogical_approval = client.post(
                f"/academic/courses/{course['course_id']}/grades/{grade['grade_id']}/approve",
                headers={"If-Match": '"1"'},
            )
            self.assertEqual(pedagogical_approval.status_code, 403, pedagogical_approval.text)

        with self._client(self.validator) as validator_client:
            denied = validator_client.post(
                f"/academic/admin/courses/{course['course_id']}/activate",
                headers={"If-Match": '"1"'},
            )
            self.assertEqual(denied.status_code, 403, denied.text)

        with self._client(limited_admin) as limited_client:
            denied = limited_client.post(
                f"/academic/admin/courses/{course['course_id']}/activate",
                headers={"If-Match": '"2"'},
            )
            self.assertEqual(denied.status_code, 403, denied.text)

        with self._client(self.admin) as client:
            invalid_transition = client.post(
                f"/academic/admin/courses/{course['course_id']}/activate",
                headers={"If-Match": '"2"'},
            )
            self.assertEqual(invalid_transition.status_code, 400, invalid_transition.text)
            self.assertIn("rascunho", invalid_transition.json()["detail"])

        with psycopg.connect(self.cluster.dsn) as connection:
            course_state = connection.execute(
                "SELECT active, administrative_status FROM sgi_courses WHERE course_id = %s",
                (course["course_id"],),
            ).fetchone()
            grade_state = connection.execute(
                "SELECT active, administrative_status FROM sgi_curriculum_grades WHERE grade_id = %s",
                (grade["grade_id"],),
            ).fetchone()
            activity_state = connection.execute(
                "SELECT state, approved_by FROM sgi_academic_activities WHERE activity_id = %s",
                (activity_response.json()["activity_id"],),
            ).fetchone()
            audit = connection.execute(
                """
                SELECT action_type, result
                FROM sgi_audit_events
                WHERE entity_id = %s AND action_type = 'ACADEMIC_COURSE_ACTIVATED'
                """,
                (course["course_id"],),
            ).fetchone()
        self.assertEqual(course_state, (True, "ACTIVE"))
        self.assertEqual(grade_state, (False, "DRAFT"))
        self.assertEqual(activity_state, ("DRAFT", None))
        self.assertEqual(audit, ("ACADEMIC_COURSE_ACTIVATED", "ACTIVATED"))

    def test_admin_structural_validator_pedagogical_and_independent_versions(self) -> None:
        self._delegate_validator("curso-ciencia-computacao")
        grade_id, activity_id = self._create_grade_and_activity()
        base = f"/academic/courses/curso-ciencia-computacao/grades/{grade_id}"

        with self._client(self.validator) as validator_client:
            approved_grade = validator_client.post(
                f"{base}/approve", headers={"If-Match": '"1"'}
            )
            self.assertEqual(approved_grade.status_code, 200, approved_grade.text)
            approved_activity = validator_client.post(
                f"{base}/activities/{activity_id}/approve", headers={"If-Match": '"1"'}
            )
            self.assertEqual(approved_activity.status_code, 200, approved_activity.text)
            payload = {
                "effective_from": "2020-01-01T00:00:00Z",
                "items": [
                    {
                        "name": "Monitoria",
                        "rules": [
                            {"rule_kind": "MAX_HOURS", "rule_content": {"value": 20}},
                            {"rule_kind": "REQUIRES_PROOF", "rule_content": {"value": True}},
                        ],
                    },
                    {"name": "Pesquisa", "taxonomy_id": None, "rules": []},
                ],
                "global_rules": [
                    {"rule_kind": "TOTAL_HOURS", "rule_content": {"value": 40}}
                ],
            }
            created = validator_client.post(f"{base}/activities/{activity_id}/versions", json=payload)
            self.assertEqual(created.status_code, 201, created.text)
            version = created.json()
            published = validator_client.post(
                f"{base}/activities/{activity_id}/versions/{version['activity_version_id']}/publish",
                headers={"If-Match": f'"{version["state_version"]}"'},
            )
            self.assertEqual(published.status_code, 200, published.text)
            catalog = validator_client.get(f"{base}/activities/{activity_id}/catalog")
            self.assertEqual(catalog.status_code, 200, catalog.text)
            self.assertEqual(catalog.json()["version"]["status"], "ACTIVE")
            monitoria = next(item for item in catalog.json()["items"] if item["name"] == "Monitoria")
            self.assertEqual(len(monitoria["rules"]), 2)
            self.assertEqual(len(catalog.json()["global_rules"]), 1)
            duplicate_version = validator_client.post(
                f"{base}/activities/{activity_id}/versions", json=payload
            )
            self.assertEqual(duplicate_version.status_code, 409, duplicate_version.text)
            self.assertEqual(duplicate_version.json()["detail"]["code"], "UNIQUE_CONFLICT")
            draft_payload = {
                "effective_from": "2021-01-01T00:00:00Z",
                "items": [{"name": "Extensão", "rules": []}],
                "global_rules": [],
            }
            draft = validator_client.post(
                f"{base}/activities/{activity_id}/versions", json=draft_payload
            )
            self.assertEqual(draft.status_code, 201, draft.text)
            saved_draft = validator_client.put(
                f"{base}/activities/{activity_id}/versions/{draft.json()['activity_version_id']}",
                headers={"If-Match": f'"{draft.json()["state_version"]}"'},
                json={
                    **draft_payload,
                    "items": [{"name": "Extensão revisada", "rules": []}],
                },
            )
            self.assertEqual(saved_draft.status_code, 200, saved_draft.text)
            stale_update = validator_client.put(
                f"{base}/activities/{activity_id}/versions/{draft.json()['activity_version_id']}",
                headers={"If-Match": '"999"'},
                json=draft_payload,
            )
            self.assertEqual(stale_update.status_code, 412, stale_update.text)
            self.assertEqual(stale_update.json()["detail"]["code"], "VERSION_CONFLICT")

        with psycopg.connect(self.cluster.dsn) as connection:
            with self.assertRaises(psycopg.errors.RaiseException):
                connection.execute(
                    """
                    UPDATE sgi_academic_activity_versions
                    SET canonical_content = canonical_content || '{"tampered": true}'::jsonb
                    WHERE activity_version_id = %s
                    """,
                    (version["activity_version_id"],),
                )

        with self._client(self.admin) as admin_client:
            activities = admin_client.get(f"{base}/activities")
            self.assertEqual(activities.status_code, 200, activities.text)
            self.assertEqual(
                [item["activity_id"] for item in activities.json()],
                [activity_id],
            )
            denied = admin_client.post(f"{base}/activities/{activity_id}/versions", json=payload)
            self.assertEqual(denied.status_code, 403, denied.text)
            publish_denied = admin_client.post(
                f"{base}/activities/{activity_id}/versions/{draft.json()['activity_version_id']}/publish",
                headers={"If-Match": f'"{saved_draft.json()["state_version"]}"'},
            )
            self.assertEqual(publish_denied.status_code, 403, publish_denied.text)

    def test_delegated_validator_loads_catalog_before_creating_a_pedagogical_draft(self) -> None:
        self._delegate_validator("curso-ciencia-computacao", can_parameterize_rules=True)
        grade_id, activity_id = self._create_grade_and_activity()
        base = f"/academic/courses/curso-ciencia-computacao/grades/{grade_id}"
        with self._client(self.validator) as client:
            contexts = client.get("/academic/admin/rule-version-contexts")
            self.assertEqual(contexts.status_code, 200, contexts.text)
            self.assertTrue(
                any(
                    course["course_id"] == "curso-ciencia-computacao"
                    and any(grade["grade_id"] == grade_id for grade in course["grades"])
                    for course in contexts.json()
                )
            )
            self.assertEqual(client.post(f"{base}/approve", headers={"If-Match": '"1"'}).status_code, 200)
            self.assertEqual(
                client.post(
                    f"{base}/activities/{activity_id}/approve", headers={"If-Match": '"1"'}
                ).status_code,
                200,
            )
            activities = client.get(f"{base}/activities")
            self.assertEqual(activities.status_code, 200, activities.text)
            self.assertEqual(
                [(item["activity_id"], item["state"]) for item in activities.json()],
                [(activity_id, "ACTIVE")],
            )
            self.assertEqual(client.get(f"{base}/rule-types").status_code, 200)
            self.assertEqual(client.get(f"{base}/taxonomies").status_code, 200)
            versions = client.get(f"{base}/activities/{activity_id}/versions")
            self.assertEqual(versions.status_code, 200, versions.text)
            self.assertEqual(versions.json(), [])
            created = client.post(
                f"{base}/activities/{activity_id}/versions",
                json={
                    "effective_from": "2026-01-01T00:00:00Z",
                    "items": [{"name": "Monitoria", "rules": []}],
                    "global_rules": [],
                },
            )
            self.assertEqual(created.status_code, 201, created.text)
            self.assertEqual(created.json()["status"], "DRAFT")

    def test_parameterization_requires_capability_current_delegation_and_flag(self) -> None:
        grade_id, activity_id = self._create_grade_and_activity()
        base = f"/academic/courses/curso-ciencia-computacao/grades/{grade_id}"
        no_parameterization = self._account(
            UserProfile.VALIDADOR,
            (
                Capability.PARAMETERIZE_COURSE_RULES,
                Capability.PUBLISH_COURSE_RULES,
                Capability.MANAGE_COURSES_AND_GRADES,
            ),
        )
        no_delegation = self._account(
            UserProfile.VALIDADOR,
            (
                Capability.PARAMETERIZE_COURSE_RULES,
                Capability.PUBLISH_COURSE_RULES,
                Capability.MANAGE_COURSES_AND_GRADES,
            ),
        )
        no_capability = self._account(
            UserProfile.VALIDADOR,
            (Capability.PUBLISH_COURSE_RULES,),
        )
        no_catalog_capability = self._account(
            UserProfile.VALIDADOR,
            (Capability.PARAMETERIZE_COURSE_RULES,),
        )
        self._delegate_validator("curso-ciencia-computacao")
        self._delegate_validator(
            "curso-ciencia-computacao",
            validator=no_parameterization,
            can_parameterize_rules=False,
        )
        self._delegate_validator(
            "curso-ciencia-computacao",
            validator=no_capability,
            can_parameterize_rules=True,
        )
        self._delegate_validator(
            "curso-ciencia-computacao",
            validator=no_catalog_capability,
            can_parameterize_rules=True,
        )

        payload = {
            "effective_from": "2022-01-01T00:00:00Z",
            "items": [{"name": "Monitoria", "rules": []}],
            "global_rules": [],
        }
        with self._client(self.validator) as validator_client:
            approved_grade = validator_client.post(
                f"{base}/approve", headers={"If-Match": '"1"'}
            )
            self.assertEqual(approved_grade.status_code, 200, approved_grade.text)
            approved_activity = validator_client.post(
                f"{base}/activities/{activity_id}/approve",
                headers={"If-Match": '"1"'},
            )
            self.assertEqual(approved_activity.status_code, 200, approved_activity.text)
            created = validator_client.post(
                f"{base}/activities/{activity_id}/versions", json=payload
            )
            self.assertEqual(created.status_code, 201, created.text)
            draft = created.json()
            saved = validator_client.put(
                f"{base}/activities/{activity_id}/versions/{draft['activity_version_id']}",
                headers={"If-Match": f'"{draft["state_version"]}"'},
                json={
                    **payload,
                    "items": [{"name": "Monitoria atualizada", "rules": []}],
                },
            )
            self.assertEqual(saved.status_code, 200, saved.text)

        path = f"{base}/activities/{activity_id}/versions/{draft['activity_version_id']}"
        for account, expected_metadata_status in (
            (no_parameterization, 200),
            (no_delegation, 403),
            (no_capability, 403),
        ):
            with self._client(account) as client:
                metadata = client.get(f"{base}/rule-types")
                denied = client.put(
                    path,
                    headers={"If-Match": f'"{saved.json()["state_version"]}"'},
                    json=payload,
                )
            self.assertEqual(
                metadata.status_code,
                expected_metadata_status,
                metadata.text,
            )
            self.assertEqual(denied.status_code, 403, denied.text)

        with self._client(no_parameterization) as client:
            activities = client.get(f"{base}/activities")
        self.assertEqual(activities.status_code, 200, activities.text)
        self.assertEqual([item["activity_id"] for item in activities.json()], [activity_id])

        for account in (no_delegation, no_catalog_capability):
            with self._client(account) as client:
                activities = client.get(f"{base}/activities")
            self.assertEqual(activities.status_code, 403, activities.text)

        with self._client(no_parameterization) as client:
            versions_readable = client.get(f"{base}/activities/{activity_id}/versions")
        self.assertEqual(versions_readable.status_code, 200, versions_readable.text)

        with self._client(no_delegation) as client:
            versions_out_of_scope = client.get(f"{base}/activities/{activity_id}/versions")
        self.assertEqual(versions_out_of_scope.status_code, 403, versions_out_of_scope.text)

        with self._client(no_catalog_capability) as client:
            versions_without_publish = client.get(f"{base}/activities/{activity_id}/versions")
        self.assertEqual(versions_without_publish.status_code, 403, versions_without_publish.text)

    def test_rule_metadata_is_authoritative_and_unknown_rule_is_rejected(self) -> None:
        self._delegate_validator("curso-ciencia-computacao")
        grade_id, activity_id = self._create_grade_and_activity()
        base = f"/academic/courses/curso-ciencia-computacao/grades/{grade_id}"
        with self._client(self.validator) as client:
            metadata = client.get(f"{base}/rule-types")
            self.assertEqual(metadata.status_code, 200, metadata.text)
            metadata_by_code = {item["code"]: item for item in metadata.json()}
            self.assertEqual(
                set(metadata_by_code), {"MIN_HOURS", "MAX_HOURS", "REQUIRES_PROOF", "TOTAL_HOURS"}
            )
            self.assertEqual(metadata_by_code["MAX_HOURS"]["parameters"][0]["parameter_type"], "number")
            self.assertTrue(metadata_by_code["MAX_HOURS"]["allows_multiple"])

            taxonomy_root = f"taxonomy-root-{uuid4().hex}"
            taxonomy_child = f"taxonomy-child-{uuid4().hex}"
            with psycopg.connect(self.cluster.dsn) as connection:
                connection.execute(
                    """
                    INSERT INTO sgi_academic_activity_taxonomies
                        (taxonomy_id, course_id, parent_taxonomy_id, name, active, created_at)
                    VALUES (%s, %s, NULL, %s, TRUE, %s),
                           (%s, %s, %s, %s, TRUE, %s)
                    """,
                    (
                        taxonomy_root,
                        "curso-ciencia-computacao",
                        "Pesquisa",
                        datetime.now(UTC),
                        taxonomy_child,
                        "curso-ciencia-computacao",
                        taxonomy_root,
                        "Iniciação científica",
                        datetime.now(UTC),
                    ),
                )
                connection.commit()
            taxonomies = client.get(f"{base}/taxonomies")
            self.assertEqual(taxonomies.status_code, 200, taxonomies.text)
            self.assertEqual(
                [(item["taxonomy_id"], item["parent_taxonomy_id"]) for item in taxonomies.json()],
                [(taxonomy_root, None), (taxonomy_child, taxonomy_root)],
            )

            self.assertEqual(client.post(f"{base}/approve", headers={"If-Match": '"1"'}).status_code, 200)
            self.assertEqual(
                client.post(
                    f"{base}/activities/{activity_id}/approve", headers={"If-Match": '"1"'}
                ).status_code,
                200,
            )
            rejected = client.post(
                f"{base}/activities/{activity_id}/versions",
                json={
                    "effective_from": "2026-01-01T00:00:00Z",
                    "items": [
                        {
                            "name": "Monitoria",
                            "rules": [{"rule_kind": "UNSUPPORTED", "rule_content": {"value": 1}}],
                        }
                    ],
                    "global_rules": [],
                },
            )
            self.assertEqual(rejected.status_code, 400, rejected.text)
            self.assertIn("não é suportado", rejected.json()["detail"])

    def test_replace_draft_version_replaces_all_content_and_active_content_remains_immutable(self) -> None:
        self._delegate_validator("curso-ciencia-computacao")
        grade_id, activity_id = self._create_grade_and_activity()
        base = f"/academic/courses/curso-ciencia-computacao/grades/{grade_id}"
        with self._client(self.validator) as client:
            self.assertEqual(client.post(f"{base}/approve", headers={"If-Match": '"1"'}).status_code, 200)
            self.assertEqual(
                client.post(
                    f"{base}/activities/{activity_id}/approve",
                    headers={"If-Match": '"1"'},
                ).status_code,
                200,
            )
            draft_payload = {
                "effective_from": "2024-01-01T00:00:00Z",
                "items": [
                    {
                        "name": "Item original",
                        "rules": [
                            {"rule_kind": "MAX_HOURS", "rule_content": {"value": 20}}
                        ],
                    }
                ],
                "global_rules": [
                    {"rule_kind": "TOTAL_HOURS", "rule_content": {"value": 20}}
                ],
            }
            draft_response = client.post(
                f"{base}/activities/{activity_id}/versions", json=draft_payload
            )
            self.assertEqual(draft_response.status_code, 201, draft_response.text)
            draft = draft_response.json()
            replaced = client.put(
                f"{base}/activities/{activity_id}/versions/{draft['activity_version_id']}",
                headers={"If-Match": f'"{draft["state_version"]}"'},
                json={
                    **draft_payload,
                    "items": [
                        {
                            "name": "Item substituido",
                            "rules": [
                                {"rule_kind": "MIN_HOURS", "rule_content": {"value": 10}}
                            ],
                        }
                    ],
                    "global_rules": [
                        {"rule_kind": "TOTAL_HOURS", "rule_content": {"value": 10}}
                    ],
                },
            )
            self.assertEqual(replaced.status_code, 200, replaced.text)
            self.assertEqual(replaced.json()["status"], "DRAFT")

            with psycopg.connect(self.cluster.dsn) as connection:
                content_rows = connection.execute(
                    """
                    SELECT item.name, rule.rule_kind, rule.rule_content,
                           global_rule.rule_kind, global_rule.rule_content
                    FROM sgi_academic_activity_items AS item
                    JOIN sgi_academic_activity_rules AS rule
                      ON rule.item_id = item.item_id
                    JOIN sgi_academic_activity_global_rules AS global_rule
                      ON global_rule.activity_version_id = item.activity_version_id
                    WHERE item.activity_version_id = %s
                    """,
                    (replaced.json()["activity_version_id"],),
                ).fetchall()
            self.assertEqual(
                content_rows,
                [("Item substituido", "MIN_HOURS", {"value": 10}, "TOTAL_HOURS", {"value": 10})],
            )
            self.assertNotIn(
                "Item original",
                {row[0] for row in content_rows},
            )

            published = client.post(
                f"{base}/activities/{activity_id}/versions/{replaced.json()['activity_version_id']}/publish",
                headers={"If-Match": f'"{replaced.json()["state_version"]}"'},
            )
            self.assertEqual(published.status_code, 200, published.text)

        with psycopg.connect(self.cluster.dsn) as connection:
            version_id = replaced.json()["activity_version_id"]
            item_id, rule_id, global_rule_id = connection.execute(
                """
                SELECT item.item_id, rule.activity_rule_id, global_rule.global_rule_id
                FROM sgi_academic_activity_items AS item
                JOIN sgi_academic_activity_rules AS rule ON rule.item_id = item.item_id
                JOIN sgi_academic_activity_global_rules AS global_rule
                  ON global_rule.activity_version_id = item.activity_version_id
                WHERE item.activity_version_id = %s
                """,
                (version_id,),
            ).fetchone()
            for statement, parameters in (
                (
                    "UPDATE sgi_academic_activity_items SET name = 'tampered' WHERE item_id = %s",
                    (item_id,),
                ),
                (
                    "UPDATE sgi_academic_activity_rules SET rule_content = '{}'::jsonb WHERE activity_rule_id = %s",
                    (rule_id,),
                ),
                (
                    "UPDATE sgi_academic_activity_global_rules SET rule_content = '{}'::jsonb WHERE global_rule_id = %s",
                    (global_rule_id,),
                ),
            ):
                with self.assertRaises(psycopg.errors.RaiseException):
                    connection.execute(statement, parameters)
                connection.rollback()

    def test_validator_context_exposes_real_grade_state_version_for_optimistic_approval(self) -> None:
        self._delegate_validator("curso-ciencia-computacao")
        grade_id, _ = self._create_grade_and_activity()
        with self._client(self.validator) as validator_client:
            initial_context = validator_client.get("/academic/admin/rule-version-contexts")
            self.assertEqual(initial_context.status_code, 200, initial_context.text)
            initial_grade = next(
                grade
                for course in initial_context.json()
                for grade in course["grades"]
                if grade["grade_id"] == grade_id
            )
            self.assertEqual(initial_grade["state_version"], 1)

        with self._client(self.admin) as admin_client:
            changed = admin_client.put(
                f"/academic/admin/courses/curso-ciencia-computacao/grades/{grade_id}",
                headers={"If-Match": '"1"'},
                json={"name": "Grade AC atualizada", "admission_year_start": 2026},
            )
            self.assertEqual(changed.status_code, 200, changed.text)
            self.assertEqual(changed.json()["state_version"], 2)

        with self._client(self.validator) as validator_client:
            current_context = validator_client.get("/academic/admin/rule-version-contexts")
            self.assertEqual(current_context.status_code, 200, current_context.text)
            current_grade = next(
                grade
                for course in current_context.json()
                for grade in course["grades"]
                if grade["grade_id"] == grade_id
            )
            self.assertEqual(current_grade["state_version"], 2)

            stale = validator_client.post(
                f"/academic/courses/curso-ciencia-computacao/grades/{grade_id}/approve",
                headers={"If-Match": '"1"'},
            )
            self.assertEqual(stale.status_code, 412, stale.text)
            self.assertEqual(stale.json()["detail"]["code"], "VERSION_CONFLICT")

            approved = validator_client.post(
                f"/academic/courses/curso-ciencia-computacao/grades/{grade_id}/approve",
                headers={"If-Match": '"2"'},
            )
            self.assertEqual(approved.status_code, 200, approved.text)
            self.assertEqual(approved.json()["state_version"], 3)

    def test_conflict_classes_and_active_immutability_are_distinct(self) -> None:
        self._delegate_validator("curso-ciencia-computacao")
        grade_id, activity_id = self._create_grade_and_activity()
        base = f"/academic/courses/curso-ciencia-computacao/grades/{grade_id}"
        with self._client(self.admin) as client:
            duplicate = client.post(
                f"/academic/admin/courses/curso-ciencia-computacao/grades/{grade_id}/activities",
                json={"name": "Duplicada", "required_hours": 10},
            )
            self.assertEqual(duplicate.status_code, 201)
            duplicate_again = client.post(
                f"/academic/admin/courses/curso-ciencia-computacao/grades/{grade_id}/activities",
                json={"name": "Duplicada", "required_hours": 10},
            )
            self.assertEqual(duplicate_again.status_code, 409)
            self.assertEqual(duplicate_again.json()["detail"]["code"], "UNIQUE_CONFLICT")

        with self._client(self.validator) as client:
            client.post(f"{base}/approve", headers={"If-Match": '"1"'})
            client.post(f"{base}/activities/{activity_id}/approve", headers={"If-Match": '"1"'})
            created = client.post(
                f"{base}/activities/{activity_id}/versions",
                json={"effective_from": "2020-01-01T00:00:00Z"},
            )
            self.assertEqual(created.status_code, 201, created.text)
            version = created.json()
            published = client.post(
                f"{base}/activities/{activity_id}/versions/{version['activity_version_id']}/publish",
                headers={"If-Match": '"1"'},
            )
            self.assertEqual(published.status_code, 200, published.text)
            stale = client.post(
                f"{base}/activities/{activity_id}/versions/{version['activity_version_id']}/publish",
                headers={"If-Match": '"1"'},
            )
            self.assertEqual(stale.status_code, 409)
            self.assertEqual(stale.json()["detail"]["code"], "DOMAIN_CONFLICT")

    def test_concurrent_draft_update_has_one_winner_and_persists_winner(self) -> None:
        self._delegate_validator("curso-ciencia-computacao")
        grade_id, activity_id = self._create_grade_and_activity()
        base = f"/academic/courses/curso-ciencia-computacao/grades/{grade_id}"
        payload = {
            "effective_from": "2020-01-01T00:00:00Z",
            "items": [{"name": "Item DRAFT inicial", "rules": []}],
            "global_rules": [],
        }

        with self._client(self.validator) as validator_client:
            self.assertEqual(
                validator_client.post(f"{base}/approve", headers={"If-Match": '"1"'}).status_code,
                200,
            )
            self.assertEqual(
                validator_client.post(
                    f"{base}/activities/{activity_id}/approve",
                    headers={"If-Match": '"1"'},
                ).status_code,
                200,
            )
            created = validator_client.post(f"{base}/activities/{activity_id}/versions", json=payload)
            self.assertEqual(created.status_code, 201, created.text)
            version = created.json()

        barrier = Barrier(3)

        def update(name: str) -> int:
            with TestClient(self.app) as client:
                login = client.post(
                    "/auth/login",
                    json={"email": self.validator.email, "plain_password": self.password},
                )
                self.assertEqual(login.status_code, 200, login.text)
                barrier.wait(timeout=10)
                response = client.put(
                    f"{base}/activities/{activity_id}/versions/{version['activity_version_id']}",
                    headers={"If-Match": f"\"{version['state_version']}\""},
                    json={
                        **payload,
                        "items": [{"name": name, "rules": []}],
                    },
                )
                return response.status_code

        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = [
                executor.submit(update, "Item DRAFT concorrente"),
                executor.submit(update, "Item DRAFT concorrente"),
            ]
            barrier.wait(timeout=10)
            statuses = [future.result(timeout=30) for future in futures]

        self.assertEqual(sorted(statuses), [200, 412])
        with self._client(self.validator) as validator_client:
            persisted = validator_client.get(
                f"{base}/activities/{activity_id}/catalog",
                params={"version_id": version["activity_version_id"]},
            )
        self.assertEqual(persisted.status_code, 200, persisted.text)
        self.assertEqual(persisted.json()["items"][0]["name"], "Item DRAFT concorrente")


if __name__ == "__main__":
    unittest.main()
