from __future__ import annotations

import unittest
from datetime import UTC, datetime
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
from backend.tests.postgres_support import PostgresTestCluster
from backend.tests.migration_support import apply_migrations


class AdminProfileManagementApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.cluster = PostgresTestCluster.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.cluster.stop()

    def test_integrated_privileged_account_and_validator_scope_flow(self) -> None:
        suffix = uuid4().hex
        audit_repository = PostgresAuditEventRepository(self.cluster.dsn)
        account_repository = PostgresUserAccountRepository(
            self.cluster.dsn,
            audit_event_writer=audit_repository,
        )
        apply_migrations(self.cluster.dsn)
        identity_service = LocalIdentityService(
            repository=account_repository,
            audit_service=AuditService(repository=audit_repository),
        )
        initial_admin_password = "SenhaAdminInicial123"
        validator_password = "SenhaValidadorNova123"
        second_admin_password = "SenhaSegundoAdmin123"
        initial_admin = identity_service.create_local_identity(
            CreateLocalIdentityCommand(
                name="Admin Integrado",
                email=f"admin.integrado.{suffix}@example.org",
                plain_password=initial_admin_password,
                profile=UserProfile.ADMINISTRADOR,
            ),
            audit_actor=AuditActor.system(),
            initial_capabilities=(Capability.MANAGE_USERS_AND_DELEGATIONS,),
        )

        app = create_app(
            database_dsn=self.cluster.dsn,
            session_secret=f"session-secret-{suffix}",
        )
        with TestClient(app) as client:
            self._assert_login(
                client,
                initial_admin.email,
                initial_admin_password,
                "ADMINISTRADOR",
            )
            course_ids = [
                self._insert_active_course(suffix=suffix, position=position)
                for position in range(1, 4)
            ]
            courses_response = client.get("/academic/courses")
            self.assertEqual(courses_response.status_code, 200)
            self.assertTrue(
                set(course_ids).issubset(
                    {course["course_id"] for course in courses_response.json()}
                )
            )

            validator_response = client.post(
                "/accounts/admin/local-identity",
                json={
                    "name": "Validadora Integrada",
                    "email": f"validadora.integrada.{suffix}@example.org",
                    "plain_password": validator_password,
                    "profile": "VALIDADOR",
                },
            )
            second_admin_response = client.post(
                "/accounts/admin/local-identity",
                json={
                    "name": "Segunda Admin Integrada",
                    "email": f"segunda.admin.{suffix}@example.org",
                    "plain_password": second_admin_password,
                    "profile": "ADMINISTRADOR",
                },
            )
            self.assertEqual(validator_response.status_code, 201)
            self.assertEqual(second_admin_response.status_code, 201)
            validator_payload = validator_response.json()
            second_admin_payload = second_admin_response.json()
            for payload in (validator_payload, second_admin_payload):
                self.assertEqual(
                    set(payload),
                    {"user_id", "name", "email", "profile", "status", "active"},
                )
                self.assertNotIn("password", str(payload).lower())
                self.assertNotIn("hash", str(payload).lower())

            validator_id = validator_payload["user_id"]
            second_admin_id = second_admin_payload["user_id"]
            validator_state = client.get(
                f"/accounts/admin/users/{validator_id}/privileges"
            ).json()
            self.assertEqual(
                validator_state["capabilities"],
                [
                    "MANAGE_COURSES_AND_GRADES",
                    "MANAGE_INSTITUTIONAL_FOLLOWUP",
                    "PARAMETERIZE_COURSE_RULES",
                    "PUBLISH_COURSE_RULES",
                    "VALIDATE_CERTIFICATES",
                    "VIEW_DASHBOARDS",
                    "VIEW_OPERATIONAL_REPORTS",
                ],
            )
            validator_version = validator_state["version"]
            grant_validator = client.patch(
                f"/accounts/admin/users/{validator_id}/privileges",
                headers={"If-Match": f'"{validator_version}"'},
                json={
                    "operation": "GRANT",
                    "kind": "CAPABILITY",
                    "value": "VIEW_AUDIT",
                },
            )
            self.assertEqual(grant_validator.status_code, 200)
            validator_version = int(grant_validator.headers["etag"].strip('"'))
            for course_id in course_ids[:2]:
                response = client.put(
                    f"/academic/validators/{validator_id}/courses/{course_id}",
                    json={"can_parameterize_rules": False},
                    headers={"If-Match": f'"{validator_version}"'},
                )
                self.assertEqual(response.status_code, 200)
                validator_version = int(response.headers["etag"].strip('"'))

            deactivate_response = client.delete(
                f"/academic/validators/{validator_id}/courses/{course_ids[0]}",
                headers={"If-Match": f'"{validator_version}"'},
            )
            validator_version = int(deactivate_response.headers["etag"].strip('"'))
            reactivate_response = client.put(
                f"/academic/validators/{validator_id}/courses/{course_ids[0]}",
                json={"can_parameterize_rules": False},
                headers={"If-Match": f'"{validator_version}"'},
            )
            self.assertEqual(deactivate_response.status_code, 200)
            self.assertFalse(deactivate_response.json()["active"])
            self.assertEqual(reactivate_response.status_code, 200)
            self.assertTrue(reactivate_response.json()["active"])

            second_admin_state = client.get(
                f"/accounts/admin/users/{second_admin_id}/privileges"
            ).json()
            grant_second_admin = client.patch(
                f"/accounts/admin/users/{second_admin_id}/privileges",
                headers={"If-Match": f'"{second_admin_state["version"]}"'},
                json={
                    "operation": "GRANT",
                    "kind": "CAPABILITY",
                    "value": "MANAGE_USERS_AND_DELEGATIONS",
                },
            )
            self.assertEqual(grant_second_admin.status_code, 200)

            listed_accounts = client.get(
                "/accounts/admin/privileged-identities?profile=VALIDADOR"
            )
            listed_scope = client.get(
                f"/academic/validators/{validator_id}/courses"
            )
            self.assertEqual(listed_accounts.status_code, 200)
            self.assertIn(
                validator_id,
                {account["user_id"] for account in listed_accounts.json()},
            )
            self.assertEqual(listed_scope.status_code, 200)
            self.assertEqual(
                {course["course_id"] for course in listed_scope.json()},
                set(course_ids[:2]),
            )

            client.post("/auth/logout")
            self._assert_login(
                client,
                validator_payload["email"],
                validator_password,
                "VALIDADOR",
            )
            own_scope = client.get("/academic/validators/me/courses")
            forbidden_list = client.get("/accounts/admin/privileged-identities")
            forbidden_self_grant = client.put(
                f"/academic/validators/{validator_id}/courses/{course_ids[2]}"
            )
            self.assertEqual(own_scope.status_code, 200)
            self.assertEqual(
                {course["course_id"] for course in own_scope.json()},
                set(course_ids[:2]),
            )
            self.assertNotIn(
                course_ids[2],
                {course["course_id"] for course in own_scope.json()},
            )
            self.assertEqual(forbidden_list.status_code, 403)
            self.assertEqual(forbidden_self_grant.status_code, 403)

            client.post("/auth/logout")
            self._assert_login(
                client,
                second_admin_payload["email"],
                second_admin_password,
                "ADMINISTRADOR",
            )
            self.assertEqual(
                client.get("/accounts/admin/privileged-identities").status_code,
                200,
            )

        fresh_app = create_app(
            database_dsn=self.cluster.dsn,
            session_secret=f"fresh-session-secret-{suffix}",
        )
        with TestClient(fresh_app) as fresh_client:
            self._assert_login(
                fresh_client,
                validator_payload["email"],
                validator_password,
                "VALIDADOR",
            )
            persisted_scope = fresh_client.get("/academic/validators/me/courses")
            self.assertEqual(persisted_scope.status_code, 200)
            self.assertEqual(
                {course["course_id"] for course in persisted_scope.json()},
                set(course_ids[:2]),
            )

        with TestClient(fresh_app) as public_client:
            privileged_public_attempt = public_client.post(
                "/accounts/local-identity",
                json={
                    "name": "Validador Público Bloqueado",
                    "email": f"publico.{suffix}@id.uff.br",
                    "plain_password": "SenhaPublica123",
                    "profile": "VALIDADOR",
                },
            )
            student_response = public_client.post(
                "/accounts/local-identity",
                json={
                    "name": "Aluno Público Integrado",
                    "email": f"aluno.publico.{suffix}@id.uff.br",
                    "plain_password": "SenhaAlunoPublico123",
                },
            )
            self.assertEqual(privileged_public_attempt.status_code, 400)
            self.assertEqual(student_response.status_code, 201)
            self.assertEqual(student_response.json()["profile"], "ALUNO")

        with psycopg.connect(self.cluster.dsn) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT COUNT(*)
                    FROM sgi_audit_events
                    WHERE actor_user_id = %s
                      AND action_type = 'PRIVILEGED_ACCOUNT_PROVISIONED'
                      AND (
                        detail LIKE %s
                        OR detail LIKE %s
                      )
                    """,
                    (
                        initial_admin.user_id,
                        f"%user_id={validator_id};%",
                        f"%user_id={second_admin_id};%",
                    ),
                )
                privileged_audit_count = cursor.fetchone()[0]
                cursor.execute(
                    """
                    SELECT detail
                    FROM sgi_audit_events
                    WHERE actor_user_id = %s
                      AND action_type = 'VALIDATOR_COURSE_ASSIGNMENT_UPDATED'
                      AND detail LIKE %s
                    ORDER BY occurred_at, event_id
                    """,
                    (initial_admin.user_id, f"%validator_user_id={validator_id};%"),
                )
                scope_operations = [
                    row[0].rsplit("operation=", 1)[-1]
                    for row in cursor.fetchall()
                    if any(course_id in row[0] for course_id in course_ids[:2])
                ]

        self.assertEqual(privileged_audit_count, 2)
        self.assertEqual(
            scope_operations,
            ["ASSIGNED", "ASSIGNED", "DEACTIVATED", "ACTIVATED"],
        )

    def test_existing_course_delegation_parameterization_flag_round_trips_without_touching_other_courses(self) -> None:
        suffix = uuid4().hex
        apply_migrations(self.cluster.dsn)
        audit_repository = PostgresAuditEventRepository(self.cluster.dsn)
        account_repository = PostgresUserAccountRepository(
            self.cluster.dsn,
            audit_event_writer=audit_repository,
        )
        identity_service = LocalIdentityService(
            repository=account_repository,
            audit_service=AuditService(repository=audit_repository),
        )
        password = "SenhaDelegacaoFocal123"
        admin = identity_service.create_local_identity(
            CreateLocalIdentityCommand(
                name="Admin de regressão focal",
                email=f"admin.delegacao.{suffix}@example.org",
                plain_password=password,
                profile=UserProfile.ADMINISTRADOR,
            ),
            audit_actor=AuditActor.system(),
            initial_capabilities=(Capability.MANAGE_USERS_AND_DELEGATIONS,),
        )
        validator = identity_service.create_local_identity(
            CreateLocalIdentityCommand(
                name="Professor Validador de regressão focal",
                email=f"validator.delegacao.{suffix}@example.org",
                plain_password=password,
                profile=UserProfile.VALIDADOR,
            ),
            audit_actor=AuditActor.system(),
            initial_capabilities=(
                Capability.PARAMETERIZE_COURSE_RULES,
                Capability.PUBLISH_COURSE_RULES,
            ),
        )
        course_ids = [
            self._insert_active_course(suffix=suffix, position=position)
            for position in (1, 2)
        ]
        now = datetime.now(UTC)
        with psycopg.connect(self.cluster.dsn) as connection:
            for course_id in course_ids:
                connection.execute(
                    """
                    INSERT INTO sgi_validator_courses (
                        assignment_id, user_id, course_id, can_parameterize_rules,
                        active, created_at, updated_at, valid_from, valid_to
                    ) VALUES (%s, %s, %s, FALSE, TRUE, %s, %s, %s, NULL)
                    """,
                    (
                        f"assignment-{uuid4()}",
                        validator.user_id,
                        course_id,
                        now,
                        now,
                        now,
                    ),
                )
            connection.commit()

        app = create_app(
            database_dsn=self.cluster.dsn,
            session_secret=f"delegation-regression-{suffix}",
        )
        with TestClient(app) as client:
            self._assert_login(client, admin.email, password, "ADMINISTRADOR")
            before = client.get(
                f"/accounts/admin/users/{validator.user_id}/privileges"
            )
            self.assertEqual(before.status_code, 200, before.text)
            self.assertEqual(
                {
                    item["course_id"]: item["can_parameterize_rules"]
                    for item in before.json()["course_delegations"]
                },
                {course_ids[0]: False, course_ids[1]: False},
            )
            before_version = before.json()["version"]

            with psycopg.connect(self.cluster.dsn) as connection:
                timestamps_before = dict(
                    connection.execute(
                        """
                        SELECT course_id, updated_at
                        FROM sgi_validator_courses
                        WHERE user_id = %s AND course_id = ANY(%s)
                        """,
                        (validator.user_id, course_ids),
                    ).fetchall()
                )

            granted = client.put(
                f"/academic/validators/{validator.user_id}/courses/{course_ids[0]}",
                headers={"If-Match": f'"{before_version}"'},
                json={"can_parameterize_rules": True},
            )
            self.assertEqual(granted.status_code, 200, granted.text)
            self.assertTrue(granted.json()["can_parameterize_rules"])
            granted_version = int(granted.headers["etag"].strip('"'))

            with psycopg.connect(self.cluster.dsn) as connection:
                target_after_grant, other_after_grant = connection.execute(
                    """
                    SELECT can_parameterize_rules, updated_at
                    FROM sgi_validator_courses
                    WHERE user_id = %s AND course_id = %s
                    UNION ALL
                    SELECT can_parameterize_rules, updated_at
                    FROM sgi_validator_courses
                    WHERE user_id = %s AND course_id = %s
                    """,
                    (
                        validator.user_id,
                        course_ids[0],
                        validator.user_id,
                        course_ids[1],
                    ),
                ).fetchall()
            self.assertTrue(target_after_grant[0])
            self.assertGreater(
                target_after_grant[1], timestamps_before[course_ids[0]]
            )
            self.assertFalse(other_after_grant[0])
            self.assertEqual(other_after_grant[1], timestamps_before[course_ids[1]])

            reread_granted = client.get(
                f"/accounts/admin/users/{validator.user_id}/privileges"
            )
            self.assertEqual(reread_granted.status_code, 200, reread_granted.text)
            self.assertEqual(
                {
                    item["course_id"]: item["can_parameterize_rules"]
                    for item in reread_granted.json()["course_delegations"]
                },
                {course_ids[0]: True, course_ids[1]: False},
            )

            revoked = client.put(
                f"/academic/validators/{validator.user_id}/courses/{course_ids[0]}",
                headers={"If-Match": f'"{granted_version}"'},
                json={"can_parameterize_rules": False},
            )
            self.assertEqual(revoked.status_code, 200, revoked.text)
            self.assertFalse(revoked.json()["can_parameterize_rules"])

            with psycopg.connect(self.cluster.dsn) as connection:
                target_after_revoke, other_after_revoke = connection.execute(
                    """
                    SELECT can_parameterize_rules, updated_at
                    FROM sgi_validator_courses
                    WHERE user_id = %s AND course_id = %s
                    UNION ALL
                    SELECT can_parameterize_rules, updated_at
                    FROM sgi_validator_courses
                    WHERE user_id = %s AND course_id = %s
                    """,
                    (
                        validator.user_id,
                        course_ids[0],
                        validator.user_id,
                        course_ids[1],
                    ),
                ).fetchall()
            self.assertFalse(target_after_revoke[0])
            self.assertGreater(target_after_revoke[1], target_after_grant[1])
            self.assertFalse(other_after_revoke[0])
            self.assertEqual(other_after_revoke[1], other_after_grant[1])

            reread_revoked = client.get(
                f"/accounts/admin/users/{validator.user_id}/privileges"
            )
            self.assertEqual(reread_revoked.status_code, 200, reread_revoked.text)
            self.assertEqual(
                {
                    item["course_id"]: item["can_parameterize_rules"]
                    for item in reread_revoked.json()["course_delegations"]
                },
                {course_ids[0]: False, course_ids[1]: False},
            )

    def _insert_active_course(self, *, suffix: str, position: int) -> str:
        course_id = f"curso-admin-{position}-{suffix}"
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
                    (
                        course_id,
                        f"Curso administrativo {position}",
                        f"ADM{position}-{suffix[:8]}",
                    ),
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
                        f"grade-admin-{position}-{suffix}",
                        course_id,
                        f"Grade administrativa {position}",
                    ),
                )
            connection.commit()
        return course_id

    def _assert_login(
        self,
        client: TestClient,
        email: str,
        password: str,
        expected_profile: str,
    ) -> None:
        response = client.post(
            "/auth/login",
            json={"email": email, "plain_password": password},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["profile"], expected_profile)


if __name__ == "__main__":
    unittest.main()
