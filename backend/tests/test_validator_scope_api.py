from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from threading import Barrier
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

import psycopg
from fastapi.testclient import TestClient

from backend.app.domain.accounts import UserProfile
from backend.app.domain.audit import AuditActor
from backend.app.domain.authorization import Capability
from backend.app.infrastructure.academic_repositories import PostgresAcademicRepository
from backend.app.infrastructure.audit_repositories import PostgresAuditEventRepository
from backend.app.infrastructure.privilege_repositories import (
    PostgresPrivilegeAdministrationRepository,
)
from backend.app.infrastructure.repositories import PostgresUserAccountRepository
from backend.app.main import create_app
from backend.app.services.audit import AuditService
from backend.app.services.local_identity import (
    CreateLocalIdentityCommand,
    LocalIdentityService,
)
from backend.app.services.validator_scope import (
    AssignValidatorCourseCommand,
    ValidatorCourseScopePermissionError,
    ValidatorCourseScopeService,
)
from backend.tests.postgres_support import PostgresTestCluster
from backend.tests.migration_support import apply_migrations, reset_reference_seed
from backend.tests.identity_test_support import (
    retain_active_capabilities,
    seed_confirmed_student_identity,
)


class ValidatorCourseScopeApiTests(unittest.TestCase):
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
        self.privilege_repository = PostgresPrivilegeAdministrationRepository(
            self.cluster.dsn,
            audit_event_writer=self.audit_repository,
        )
        apply_migrations(self.cluster.dsn)
        reset_reference_seed(self.cluster.dsn)
        self.audit_service = AuditService(repository=self.audit_repository)
        self.identity_service = LocalIdentityService(
            repository=self.repository,
            audit_service=self.audit_service,
        )
        self.scope_service = ValidatorCourseScopeService(
            repository=self.academic_repository,
            account_repository=self.repository,
            capability_repository=self.privilege_repository,
            audit_service=self.audit_service,
        )
        self.app = create_app(
            database_dsn=self.cluster.dsn,
            session_secret="test-session-secret",
        )

    def _create_account(
        self,
        *,
        profile: UserProfile = UserProfile.ALUNO,
        password: str = "SenhaEscopo12345",
    ):
        audit_actor = (
            AuditActor.system()
            if profile in {UserProfile.ADMINISTRADOR, UserProfile.VALIDADOR}
            else None
        )
        account = self.identity_service.create_local_identity(
            CreateLocalIdentityCommand(
                name=f"Usuario {profile.value}",
                email=f"escopo.{profile.value.lower()}.{uuid4().hex}@id.uff.br",
                plain_password=password,
                profile=profile,
            ),
            audit_actor=audit_actor,
            initial_capabilities=(
                (Capability.MANAGE_USERS_AND_DELEGATIONS,)
                if profile is UserProfile.ADMINISTRADOR
                else (
                    Capability.VALIDATE_CERTIFICATES,
                    Capability.PARAMETERIZE_COURSE_RULES,
                )
                if profile is UserProfile.VALIDADOR
                else ()
            ),
        )
        if profile is UserProfile.ALUNO:
            seed_confirmed_student_identity(self.cluster.dsn, account)
        return account

    def _run_concurrently(self, operation):
        barrier = Barrier(3)

        def synchronized_operation():
            barrier.wait(timeout=10)
            return operation()

        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = [executor.submit(synchronized_operation) for _ in range(2)]
            barrier.wait(timeout=10)
            return [future.result(timeout=20) for future in futures]

    def _scope_audit_operations(
        self,
        *,
        validator_user_id: str,
        course_id: str,
    ) -> list[str]:
        with psycopg.connect(self.cluster.dsn) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT detail
                    FROM sgi_audit_events
                    WHERE action_type = 'VALIDATOR_COURSE_ASSIGNMENT_UPDATED'
                      AND detail LIKE %s
                    ORDER BY occurred_at ASC, event_id ASC
                    """,
                    (
                        f"%validator_user_id={validator_user_id};"
                        f"course_id={course_id};%",
                    ),
                )
                return [
                    str(row[0]).rsplit("operation=", 1)[-1]
                    for row in cursor.fetchall()
                ]

    def _login_client(self, account, password: str = "SenhaEscopo12345") -> TestClient:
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
        if account.profile is UserProfile.ADMINISTRADOR:
            original_request = client.request
            versions: dict[str, str] = {}

            def versioned_request(method, url, **kwargs):
                url_text = str(url)
                parts = url_text.split("/")
                if (
                    method.upper() in {"PUT", "DELETE"}
                    and len(parts) > 5
                    and parts[1:3] == ["academic", "validators"]
                ):
                    target_user_id = parts[3]
                    if target_user_id not in versions:
                        state_response = original_request(
                            "GET",
                            f"/accounts/admin/users/{target_user_id}/privileges",
                        )
                        if state_response.status_code == 200:
                            versions[target_user_id] = state_response.headers.get(
                                "etag", '"1"'
                            )
                    headers = dict(kwargs.get("headers") or {})
                    headers.setdefault("If-Match", versions.get(target_user_id, '"1"'))
                    kwargs["headers"] = headers
                result = original_request(method, url, **kwargs)
                etag = result.headers.get("etag")
                if etag and len(parts) > 3:
                    versions[parts[3]] = etag
                return result

            client.request = versioned_request  # type: ignore[method-assign]
        return client

    def _insert_course(
        self,
        *,
        active: bool = True,
        administrative_status: str | None = None,
    ) -> str:
        course_id = f"curso-escopo-{uuid4().hex}"
        code = f"ESC{uuid4().hex[:8]}"
        status = administrative_status or ("ACTIVE" if active else "INACTIVE")
        with psycopg.connect(self.cluster.dsn) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    INSERT INTO sgi_courses (
                        course_id,
                        name,
                        code,
                        active,
                        administrative_status,
                        created_at,
                        updated_at
                    ) VALUES (
                        %s,
                        %s,
                        %s,
                        %s,
                        %s,
                        NOW(),
                        NOW()
                    )
                    """,
                    (course_id, f"Curso de Escopo {code}", code, active, status),
                )
            connection.commit()
        return course_id

    def test_admin_cannot_create_operational_delegation_for_draft_course(self) -> None:
        admin = self._create_account(profile=UserProfile.ADMINISTRADOR)
        validator = self._create_account(profile=UserProfile.VALIDADOR)
        draft_course_id = self._insert_course(
            active=False,
            administrative_status="DRAFT",
        )

        admin_client = self._login_client(admin)
        try:
            assign_response = admin_client.put(
                f"/academic/validators/{validator.user_id}/courses/{draft_course_id}",
                json={"can_parameterize_rules": False},
            )
            admin_scope = admin_client.get(
                f"/academic/validators/{validator.user_id}/courses"
            )
        finally:
            admin_client.__exit__(None, None, None)

        validator_client = self._login_client(validator)
        try:
            validator_scope = validator_client.get("/academic/validators/me/courses")
        finally:
            validator_client.__exit__(None, None, None)

        self.assertEqual(assign_response.status_code, 400, assign_response.text)
        self.assertIn("ativo", assign_response.json()["detail"].lower())
        self.assertEqual(admin_scope.status_code, 200)
        self.assertEqual(admin_scope.json(), [])
        self.assertEqual(validator_scope.status_code, 200)
        self.assertEqual(validator_scope.json(), [])
        self.assertFalse(self.scope_service.can_validate_course(validator, draft_course_id))
        self.assertFalse(
            self.scope_service.can_parameterize_rules_for_course(
                validator, draft_course_id
            )
        )

    def test_admin_assigns_validator_to_multiple_courses_and_duplicate_is_unique(
        self,
    ) -> None:
        admin = self._create_account(profile=UserProfile.ADMINISTRADOR)
        validator = self._create_account(profile=UserProfile.VALIDADOR)
        other_course_id = self._insert_course()

        client = self._login_client(admin)
        try:
            first_assignment = client.put(
                f"/academic/validators/{validator.user_id}/courses/"
                "curso-ciencia-computacao",
                json={"can_parameterize_rules": False},
            )
            second_assignment = client.put(
                f"/academic/validators/{validator.user_id}/courses/{other_course_id}",
                json={"can_parameterize_rules": False},
            )
            duplicate_assignment = client.put(
                f"/academic/validators/{validator.user_id}/courses/"
                "curso-ciencia-computacao",
                json={"can_parameterize_rules": True},
            )
            listed_courses = client.get(
                f"/academic/validators/{validator.user_id}/courses"
            )
        finally:
            client.__exit__(None, None, None)

        self.assertEqual(first_assignment.status_code, 200)
        self.assertEqual(second_assignment.status_code, 200)
        self.assertEqual(duplicate_assignment.status_code, 200)
        self.assertEqual(
            duplicate_assignment.json()["assignment_id"],
            first_assignment.json()["assignment_id"],
        )
        self.assertTrue(duplicate_assignment.json()["active"])
        self.assertTrue(duplicate_assignment.json()["can_parameterize_rules"])
        self.assertEqual(listed_courses.status_code, 200)
        self.assertEqual(
            {course["course_id"] for course in listed_courses.json()},
            {"curso-ciencia-computacao", other_course_id},
        )
        self.assertNotIn("password", str(listed_courses.json()).lower())

        with psycopg.connect(self.cluster.dsn) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT course_id, active, can_parameterize_rules
                    FROM sgi_validator_courses
                    WHERE user_id = %s
                    ORDER BY course_id
                    """,
                    (validator.user_id,),
                )
                rows = cursor.fetchall()

        self.assertEqual(len(rows), 2)
        default_row = next(row for row in rows if row[0] == "curso-ciencia-computacao")
        self.assertTrue(default_row[1])
        self.assertTrue(default_row[2])

    def test_validator_scope_is_deny_by_default_and_deactivation_removes_access(
        self,
    ) -> None:
        admin = self._create_account(profile=UserProfile.ADMINISTRADOR)
        validator = self._create_account(profile=UserProfile.VALIDADOR)

        validator_client = self._login_client(validator)
        try:
            empty_scope = validator_client.get("/academic/validators/me/courses")
        finally:
            validator_client.__exit__(None, None, None)

        admin_client = self._login_client(admin)
        try:
            assign_response = admin_client.put(
                f"/academic/validators/{validator.user_id}/courses/"
                "curso-ciencia-computacao",
                json={"can_parameterize_rules": True},
            )
        finally:
            admin_client.__exit__(None, None, None)

        validator_client = self._login_client(validator)
        try:
            assigned_scope = validator_client.get("/academic/validators/me/courses")
        finally:
            validator_client.__exit__(None, None, None)

        self.assertTrue(
            self.scope_service.can_parameterize_rules_for_course(
                validator,
                "curso-ciencia-computacao",
            )
        )

        admin_client = self._login_client(admin)
        try:
            deactivate_response = admin_client.delete(
                f"/academic/validators/{validator.user_id}/courses/"
                "curso-ciencia-computacao"
            )
        finally:
            admin_client.__exit__(None, None, None)

        validator_client = self._login_client(validator)
        try:
            deactivated_scope = validator_client.get("/academic/validators/me/courses")
        finally:
            validator_client.__exit__(None, None, None)

        self.assertEqual(empty_scope.status_code, 200)
        self.assertEqual(empty_scope.json(), [])
        self.assertEqual(assign_response.status_code, 200)
        self.assertEqual(assigned_scope.status_code, 200)
        self.assertEqual(
            [course["course_id"] for course in assigned_scope.json()],
            ["curso-ciencia-computacao"],
        )
        self.assertEqual(deactivate_response.status_code, 200)
        self.assertFalse(deactivate_response.json()["active"])
        self.assertFalse(
            self.scope_service.can_parameterize_rules_for_course(
                validator,
                "curso-ciencia-computacao",
            )
        )
        self.assertEqual(deactivated_scope.status_code, 200)
        self.assertEqual(deactivated_scope.json(), [])

        with psycopg.connect(self.cluster.dsn) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT detail
                    FROM sgi_audit_events
                    WHERE action_type = 'VALIDATOR_COURSE_ASSIGNMENT_UPDATED'
                      AND detail LIKE %s
                    ORDER BY occurred_at ASC
                    """,
                    (
                        f"%validator_user_id={validator.user_id};"
                        "course_id=curso-ciencia-computacao;%",
                    ),
                )
                audit_details = [row[0] for row in cursor.fetchall()]
        self.assertEqual(
            [detail.rsplit("=", 1)[-1] for detail in audit_details],
            ["ASSIGNED_WITH_DELEGATION", "DEACTIVATED"],
        )

    def test_non_admin_cannot_manage_scope_and_non_validator_target_is_rejected(
        self,
    ) -> None:
        admin = self._create_account(profile=UserProfile.ADMINISTRADOR)
        validator = self._create_account(profile=UserProfile.VALIDADOR)
        student = self._create_account(profile=UserProfile.ALUNO)

        admin_client = self._login_client(admin)
        try:
            delegated = admin_client.put(
                f"/academic/validators/{validator.user_id}/courses/"
                "curso-ciencia-computacao",
                json={"can_parameterize_rules": True},
            )
        finally:
            admin_client.__exit__(None, None, None)

        validator_client = self._login_client(validator)
        try:
            validator_self_revoke = validator_client.put(
                f"/academic/validators/{validator.user_id}/courses/"
                "curso-ciencia-computacao",
                json={"can_parameterize_rules": False},
            )
            validator_read = validator_client.get(
                f"/academic/validators/{validator.user_id}/courses/"
                "curso-ciencia-computacao"
            )
        finally:
            validator_client.__exit__(None, None, None)

        student_client = self._login_client(student)
        try:
            student_grant = student_client.put(
                f"/academic/validators/{validator.user_id}/courses/"
                "curso-ciencia-computacao",
                json={"can_parameterize_rules": True},
            )
            student_read = student_client.get(
                f"/academic/validators/{validator.user_id}/courses/"
                "curso-ciencia-computacao"
            )
        finally:
            student_client.__exit__(None, None, None)

        with TestClient(self.app) as unauthenticated_client:
            unauthenticated_grant = unauthenticated_client.put(
                f"/academic/validators/{validator.user_id}/courses/"
                "curso-ciencia-computacao",
                json={"can_parameterize_rules": True},
            )
            unauthenticated_read = unauthenticated_client.get(
                f"/academic/validators/{validator.user_id}/courses/"
                "curso-ciencia-computacao"
            )

        admin_client = self._login_client(admin)
        try:
            student_target = admin_client.put(
                f"/academic/validators/{student.user_id}/courses/"
                "curso-ciencia-computacao"
            )
        finally:
            admin_client.__exit__(None, None, None)

        persisted_assignment = self.academic_repository.get_validator_course_assignment(
            user_id=validator.user_id,
            course_id="curso-ciencia-computacao",
        )

        with psycopg.connect(self.cluster.dsn) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT profile, status, active
                    FROM sgi_user_accounts
                    WHERE user_id = %s
                    """,
                    (student.user_id,),
                )
                student_account = cursor.fetchone()
                cursor.execute(
                    """
                    SELECT capability, active
                    FROM sgi_user_capability_grants
                    WHERE user_id = %s
                    ORDER BY capability
                    """,
                    (student.user_id,),
                )
                student_grants = cursor.fetchall()
                cursor.execute(
                    """
                    SELECT version
                    FROM sgi_user_privilege_states
                    WHERE user_id = %s
                    """,
                    (student.user_id,),
                )
                student_privilege_state = cursor.fetchone()
                cursor.execute(
                    """
                    SELECT COUNT(*)
                    FROM sgi_validator_courses
                    WHERE user_id = %s
                    """,
                    (student.user_id,),
                )
                student_delegation_count = cursor.fetchone()[0]
                cursor.execute(
                    """
                    SELECT action_type, result, detail
                    FROM sgi_audit_events
                    WHERE actor_user_id = %s
                      AND entity_id = %s
                    ORDER BY occurred_at DESC, event_id DESC
                    """,
                    (admin.user_id, student.user_id),
                )
                student_target_audit_rows = cursor.fetchall()

        self.assertEqual(delegated.status_code, 200)
        self.assertEqual(validator_self_revoke.status_code, 403)
        self.assertEqual(validator_read.status_code, 403)
        self.assertEqual(student_grant.status_code, 403)
        self.assertEqual(student_read.status_code, 403)
        self.assertEqual(unauthenticated_grant.status_code, 401)
        self.assertEqual(unauthenticated_read.status_code, 401)
        self.assertEqual(student_target.status_code, 400)
        self.assertIn("perfil VALIDADOR", student_target.json()["detail"])
        self.assertIsNotNone(persisted_assignment)
        self.assertTrue(persisted_assignment.can_parameterize_rules)
        self.assertEqual(student_account, ("ALUNO", "ATIVA", True))
        self.assertEqual(
            {row[0] for row in student_grants},
            {
                "SUBMIT_OWN_CERTIFICATES",
                "VIEW_OPERATIONAL_REPORTS",
                "VIEW_DASHBOARDS",
            },
        )
        self.assertTrue(all(row[1] for row in student_grants))
        self.assertIsNone(student_privilege_state)
        self.assertEqual(student_delegation_count, 0)
        self.assertEqual(
            student_target_audit_rows,
            [("PRIVILEGE_CHANGE_DENIED", "DENIED", "entity=user_privilege;result=DENIED;reason=TARGET_PROFILE_NOT_PRIVILEGED")],
        )

        with psycopg.connect(self.cluster.dsn) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT actor_user_id, detail
                    FROM sgi_audit_events
                    WHERE action_type = 'VALIDATOR_COURSE_ASSIGNMENT_UPDATED'
                      AND detail LIKE %s
                    """,
                    (
                        f"%validator_user_id={validator.user_id};"
                        "course_id=curso-ciencia-computacao;%",
                    ),
                )
                audit_rows = cursor.fetchall()
        self.assertEqual(len(audit_rows), 1)
        self.assertEqual(audit_rows[0][0], admin.user_id)
        self.assertTrue(
            audit_rows[0][1].endswith("operation=ASSIGNED_WITH_DELEGATION")
        )

    def test_admin_grants_and_revokes_course_delegation_with_durable_read(
        self,
    ) -> None:
        admin = self._create_account(profile=UserProfile.ADMINISTRADOR)
        validator = self._create_account(profile=UserProfile.VALIDADOR)
        other_course_id = self._insert_course()

        admin_client = self._login_client(admin)
        try:
            first_grant = admin_client.put(
                f"/academic/validators/{validator.user_id}/courses/"
                "curso-ciencia-computacao",
                json={"can_parameterize_rules": True},
            )
            second_without_delegation = admin_client.put(
                f"/academic/validators/{validator.user_id}/courses/{other_course_id}",
                json={"can_parameterize_rules": False},
            )
            persisted_read = admin_client.get(
                f"/academic/validators/{validator.user_id}/courses/"
                "curso-ciencia-computacao"
            )
            idempotent_assignment = admin_client.put(
                f"/academic/validators/{validator.user_id}/courses/"
                "curso-ciencia-computacao"
            )
        finally:
            admin_client.__exit__(None, None, None)

        reloaded_repository = PostgresAcademicRepository(self.cluster.dsn)
        reloaded_account_repository = PostgresUserAccountRepository(self.cluster.dsn)
        reloaded_privilege_repository = PostgresPrivilegeAdministrationRepository(
            self.cluster.dsn,
            audit_event_writer=self.audit_repository,
        )
        reloaded_service = ValidatorCourseScopeService(
            repository=reloaded_repository,
            account_repository=reloaded_account_repository,
            capability_repository=reloaded_privilege_repository,
        )

        self.assertEqual(first_grant.status_code, 200)
        self.assertEqual(second_without_delegation.status_code, 200)
        self.assertEqual(persisted_read.status_code, 200)
        self.assertEqual(idempotent_assignment.status_code, 200)
        self.assertTrue(idempotent_assignment.json()["can_parameterize_rules"])
        self.assertEqual(
            set(persisted_read.json()),
            {
                "assignment_id",
                "validator_user_id",
                "course_id",
                "can_parameterize_rules",
                "active",
                "created_at",
                "updated_at",
            },
        )
        self.assertTrue(persisted_read.json()["can_parameterize_rules"])
        self.assertNotIn("password", str(persisted_read.json()).lower())
        self.assertNotIn("email", persisted_read.json())
        self.assertEqual(
            reloaded_account_repository.get(validator.user_id).profile,
            UserProfile.VALIDADOR,
        )
        self.assertTrue(
            reloaded_service.can_parameterize_rules_for_course(
                validator,
                "curso-ciencia-computacao",
            )
        )
        self.assertFalse(
            reloaded_service.can_parameterize_rules_for_course(
                validator,
                other_course_id,
            )
        )

        admin_client = self._login_client(admin)
        try:
            revoked = admin_client.put(
                f"/academic/validators/{validator.user_id}/courses/"
                "curso-ciencia-computacao",
                json={"can_parameterize_rules": False},
            )
            revoked_read = admin_client.get(
                f"/academic/validators/{validator.user_id}/courses/"
                "curso-ciencia-computacao"
            )
        finally:
            admin_client.__exit__(None, None, None)

        self.assertEqual(revoked.status_code, 200)
        self.assertFalse(revoked.json()["can_parameterize_rules"])
        self.assertEqual(revoked_read.status_code, 200)
        self.assertFalse(revoked_read.json()["can_parameterize_rules"])
        self.assertFalse(
            reloaded_service.can_parameterize_rules_for_course(
                validator,
                "curso-ciencia-computacao",
            )
        )

        with psycopg.connect(self.cluster.dsn) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT actor_user_id, detail
                    FROM sgi_audit_events
                    WHERE action_type = 'VALIDATOR_COURSE_ASSIGNMENT_UPDATED'
                      AND detail LIKE %s
                    ORDER BY occurred_at ASC
                    """,
                    (
                        f"%validator_user_id={validator.user_id};"
                        "course_id=curso-ciencia-computacao;%",
                    ),
                )
                audit_rows = cursor.fetchall()

        self.assertEqual([row[0] for row in audit_rows], [admin.user_id, admin.user_id])
        self.assertEqual(
            [row[1].rsplit("operation=", 1)[-1] for row in audit_rows],
            ["ASSIGNED_WITH_DELEGATION", "DELEGATION_REVOKED"],
        )
        self.assertTrue(all("before=" in row[1] and "after=" in row[1] for row in audit_rows))

    def test_concurrent_identical_scope_mutations_append_one_event_per_transition(
        self,
    ) -> None:
        admin = self._create_account(profile=UserProfile.ADMINISTRADOR)
        cases = (
            ("association", None, False, False, "ASSIGNED"),
            ("reactivation", "inactive", False, False, "ACTIVATED"),
            ("delegation_grant", "active_without", True, False, "DELEGATION_GRANTED"),
            ("delegation_revoke", "active_with", False, False, "DELEGATION_REVOKED"),
            ("deactivation", "active_without", None, True, "DEACTIVATED"),
        )

        for name, initial_state, requested_delegation, deactivate, expected in cases:
            with self.subTest(transition=name):
                validator = self._create_account(profile=UserProfile.VALIDADOR)
                course_id = self._insert_course()

                if initial_state is not None:
                    self.scope_service.assign_course_to_validator(
                        admin,
                        AssignValidatorCourseCommand(
                            validator_user_id=validator.user_id,
                            course_id=course_id,
                            can_parameterize_rules=initial_state == "active_with",
                        ),
                    )
                if initial_state == "inactive":
                    self.scope_service.deactivate_course_for_validator(
                        admin,
                        validator_user_id=validator.user_id,
                        course_id=course_id,
                    )

                operations_before = self._scope_audit_operations(
                    validator_user_id=validator.user_id,
                    course_id=course_id,
                )

                if deactivate:
                    operation = lambda: self.scope_service.deactivate_course_for_validator(
                        admin,
                        validator_user_id=validator.user_id,
                        course_id=course_id,
                    )
                else:
                    operation = lambda: self.scope_service.assign_course_to_validator(
                        admin,
                        AssignValidatorCourseCommand(
                            validator_user_id=validator.user_id,
                            course_id=course_id,
                            can_parameterize_rules=requested_delegation,
                        ),
                    )

                results = self._run_concurrently(operation)
                operations_after = self._scope_audit_operations(
                    validator_user_id=validator.user_id,
                    course_id=course_id,
                )

                self.assertEqual(results[0], results[1])
                self.assertEqual(operations_after[len(operations_before) :], [expected])
                self.assertEqual(results[0].active, not deactivate)
                if not deactivate:
                    self.assertEqual(
                        results[0].can_parameterize_rules,
                        bool(requested_delegation),
                    )

    def test_scope_mutations_fail_closed_without_audit_service(self) -> None:
        admin = self._create_account(profile=UserProfile.ADMINISTRADOR)
        validator = self._create_account(profile=UserProfile.VALIDADOR)
        assigned_course_id = self._insert_course()
        rejected_course_id = self._insert_course()
        self.scope_service.assign_course_to_validator(
            admin,
            AssignValidatorCourseCommand(
                validator_user_id=validator.user_id,
                course_id=assigned_course_id,
                can_parameterize_rules=False,
            ),
        )
        service_without_audit = ValidatorCourseScopeService(
            repository=self.academic_repository,
            account_repository=self.repository,
        )

        with self.assertRaisesRegex(RuntimeError, "Audit service is required"):
            service_without_audit.assign_course_to_validator(
                admin,
                AssignValidatorCourseCommand(
                    validator_user_id=validator.user_id,
                    course_id=rejected_course_id,
                    can_parameterize_rules=False,
                ),
            )
        with self.assertRaisesRegex(RuntimeError, "Audit service is required"):
            service_without_audit.deactivate_course_for_validator(
                admin,
                validator_user_id=validator.user_id,
                course_id=assigned_course_id,
            )

        self.assertIsNone(
            self.academic_repository.get_validator_course_assignment(
                user_id=validator.user_id,
                course_id=rejected_course_id,
            )
        )
        persisted = self.academic_repository.get_validator_course_assignment(
            user_id=validator.user_id,
            course_id=assigned_course_id,
        )
        self.assertIsNotNone(persisted)
        assert persisted is not None
        self.assertTrue(persisted.active)

    def test_parameterization_policy_requires_explicit_persisted_grant(
        self,
    ) -> None:
        """V1-H043/RNF; matriz PS-01/PS-02/PS-04: default-deny persistido."""
        admin = self._create_account(profile=UserProfile.ADMINISTRADOR)
        delegated_validator = self._create_account(profile=UserProfile.VALIDADOR)
        validator_without_link = self._create_account(profile=UserProfile.VALIDADOR)
        student = self._create_account(profile=UserProfile.ALUNO)
        other_course_id = self._insert_course()
        future_course_id = self._insert_course()
        expired_course_id = self._insert_course()

        retain_active_capabilities(
            self.cluster.dsn,
            validator_without_link,
            (Capability.VALIDATE_CERTIFICATES.value,),
        )

        self.scope_service.assign_course_to_validator(
            admin,
            AssignValidatorCourseCommand(
                validator_user_id=delegated_validator.user_id,
                course_id="curso-ciencia-computacao",
                can_parameterize_rules=True,
            ),
        )
        self.scope_service.assign_course_to_validator(
            admin,
            AssignValidatorCourseCommand(
                validator_user_id=delegated_validator.user_id,
                course_id=other_course_id,
                can_parameterize_rules=False,
            ),
        )
        now = datetime.now(UTC)
        self.scope_service.assign_course_to_validator(
            admin,
            AssignValidatorCourseCommand(
                validator_user_id=delegated_validator.user_id,
                course_id=future_course_id,
                can_parameterize_rules=True,
                valid_from=now + timedelta(minutes=5),
            ),
        )
        self.scope_service.assign_course_to_validator(
            admin,
            AssignValidatorCourseCommand(
                validator_user_id=delegated_validator.user_id,
                course_id=expired_course_id,
                can_parameterize_rules=True,
                valid_from=now - timedelta(minutes=10),
                valid_to=now - timedelta(minutes=5),
            ),
        )

        self.assertFalse(
            self.scope_service.can_parameterize_rules_for_course(
                admin,
                "curso-ciencia-computacao",
            )
        )
        self.assertFalse(
            self.scope_service.can_validate_course(
                admin,
                "curso-ciencia-computacao",
            )
        )
        self.assertTrue(
            self.scope_service.can_parameterize_rules_for_course(
                delegated_validator,
                "curso-ciencia-computacao",
            )
        )
        self.assertFalse(
            self.scope_service.can_parameterize_rules_for_course(
                delegated_validator,
                other_course_id,
            )
        )
        self.assertFalse(
            self.scope_service.can_parameterize_rules_for_course(
                delegated_validator,
                future_course_id,
            )
        )
        self.assertFalse(
            self.scope_service.can_parameterize_rules_for_course(
                delegated_validator,
                expired_course_id,
            )
        )
        self.assertFalse(
            self.scope_service.can_parameterize_rules_for_course(
                validator_without_link,
                "curso-ciencia-computacao",
            )
        )
        self.assertFalse(
            self.scope_service.can_parameterize_rules_for_course(
                student,
                "curso-ciencia-computacao",
            )
        )
        with self.assertRaises(ValidatorCourseScopePermissionError):
            protected_collaborator = Mock()
            self.scope_service.require_rule_parameterization_scope(
                validator_without_link,
                "curso-ciencia-computacao",
            )
            protected_collaborator()
        protected_collaborator.assert_not_called()

    def test_parameterization_policy_denies_inactive_state_and_read_failure(
        self,
    ) -> None:
        """V1-H043/RNF; matriz PS-02/PS-03: estados e leituras falham fechado."""
        admin = self._create_account(profile=UserProfile.ADMINISTRADOR)
        validator = self._create_account(profile=UserProfile.VALIDADOR)
        inactive_course_id = self._insert_course()

        self.scope_service.assign_course_to_validator(
            admin,
            AssignValidatorCourseCommand(
                validator_user_id=validator.user_id,
                course_id="curso-ciencia-computacao",
                can_parameterize_rules=True,
            ),
        )
        self.scope_service.assign_course_to_validator(
            admin,
            AssignValidatorCourseCommand(
                validator_user_id=validator.user_id,
                course_id=inactive_course_id,
                can_parameterize_rules=True,
            ),
        )

        persisted_assignment = self.academic_repository.get_validator_course_assignment(
            user_id=validator.user_id,
            course_id="curso-ciencia-computacao",
        )
        self.assertIsNotNone(persisted_assignment)
        with patch.object(
            self.academic_repository,
            "get_validator_course_assignment",
            return_value=replace(persisted_assignment, course_id="curso-inconsistente"),
        ):
            self.assertFalse(
                self.scope_service.can_parameterize_rules_for_course(
                    validator,
                    "curso-ciencia-computacao",
                )
            )

        with patch.object(
            self.academic_repository,
            "get_validator_course_assignment",
            side_effect=RuntimeError("read failure"),
        ):
            self.assertFalse(
                self.scope_service.can_parameterize_rules_for_course(
                    validator,
                    "curso-ciencia-computacao",
                )
            )

        with patch.object(
            self.repository,
            "get",
            side_effect=RuntimeError("account read failure"),
        ):
            self.assertFalse(
                self.scope_service.can_parameterize_rules_for_course(
                    validator,
                    "curso-ciencia-computacao",
                )
            )

        with patch.object(
            self.academic_repository,
            "get_course",
            side_effect=RuntimeError("course read failure"),
        ):
            self.assertFalse(
                self.scope_service.can_parameterize_rules_for_course(
                    validator,
                    "curso-ciencia-computacao",
                )
            )

        with psycopg.connect(self.cluster.dsn) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "UPDATE sgi_courses SET active = FALSE WHERE course_id = %s",
                    (inactive_course_id,),
                )
            connection.commit()

        self.assertFalse(
            self.scope_service.can_parameterize_rules_for_course(
                validator,
                inactive_course_id,
            )
        )

        with psycopg.connect(self.cluster.dsn) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "UPDATE sgi_user_accounts SET active = FALSE WHERE user_id = %s",
                    (validator.user_id,),
                )
            connection.commit()

        self.assertFalse(
            self.scope_service.can_parameterize_rules_for_course(
                validator,
                "curso-ciencia-computacao",
            )
        )

    def test_admin_cannot_assign_validator_to_missing_course(self) -> None:
        admin = self._create_account(profile=UserProfile.ADMINISTRADOR)
        validator = self._create_account(profile=UserProfile.VALIDADOR)
        missing_course_id = f"curso-inexistente-{uuid4().hex}"

        admin_client = self._login_client(admin)
        try:
            assign_response = admin_client.put(
                f"/academic/validators/{validator.user_id}/courses/{missing_course_id}"
            )
            admin_scope = admin_client.get(
                f"/academic/validators/{validator.user_id}/courses"
            )
        finally:
            admin_client.__exit__(None, None, None)

        validator_client = self._login_client(validator)
        try:
            validator_scope = validator_client.get("/academic/validators/me/courses")
        finally:
            validator_client.__exit__(None, None, None)

        persisted_assignment = (
            self.academic_repository.get_validator_course_assignment(
                user_id=validator.user_id,
                course_id=missing_course_id,
            )
        )

        self.assertEqual(assign_response.status_code, 404)
        self.assertEqual(admin_scope.status_code, 200)
        self.assertEqual(validator_scope.status_code, 200)
        self.assertIsNone(persisted_assignment)
        self.assertNotIn(
            missing_course_id,
            {course["course_id"] for course in admin_scope.json()},
        )
        self.assertNotIn(
            missing_course_id,
            {course["course_id"] for course in validator_scope.json()},
        )
        self.assertFalse(
            self.scope_service.can_validate_course(validator, missing_course_id)
        )
        with self.assertRaises(ValidatorCourseScopePermissionError):
            self.scope_service.require_validator_course_scope(
                validator,
                missing_course_id,
            )

    def test_admin_cannot_assign_validator_to_inactive_course(self) -> None:
        admin = self._create_account(profile=UserProfile.ADMINISTRADOR)
        validator = self._create_account(profile=UserProfile.VALIDADOR)
        inactive_course_id = self._insert_course(active=False)

        admin_client = self._login_client(admin)
        try:
            assign_response = admin_client.put(
                f"/academic/validators/{validator.user_id}/courses/"
                f"{inactive_course_id}"
            )
            admin_scope = admin_client.get(
                f"/academic/validators/{validator.user_id}/courses"
            )
        finally:
            admin_client.__exit__(None, None, None)

        validator_client = self._login_client(validator)
        try:
            validator_scope = validator_client.get("/academic/validators/me/courses")
        finally:
            validator_client.__exit__(None, None, None)

        persisted_assignment = (
            self.academic_repository.get_validator_course_assignment(
                user_id=validator.user_id,
                course_id=inactive_course_id,
            )
        )

        self.assertEqual(assign_response.status_code, 400)
        self.assertIn("Curso precisa estar ativo", assign_response.json()["detail"])
        self.assertEqual(admin_scope.status_code, 200)
        self.assertEqual(validator_scope.status_code, 200)
        self.assertIsNone(persisted_assignment)
        self.assertNotIn(
            inactive_course_id,
            {course["course_id"] for course in admin_scope.json()},
        )
        self.assertNotIn(
            inactive_course_id,
            {course["course_id"] for course in validator_scope.json()},
        )
        self.assertFalse(
            self.scope_service.can_validate_course(validator, inactive_course_id)
        )
        self.assertEqual(
            self.scope_service.restrict_course_ids_to_validator_scope(
                validator,
                (inactive_course_id,),
            ),
            (),
        )
        with self.assertRaises(ValidatorCourseScopePermissionError):
            self.scope_service.require_validator_course_scope(
                validator,
                inactive_course_id,
            )

    def test_service_restricts_course_ids_to_active_validator_scope(self) -> None:
        admin = self._create_account(profile=UserProfile.ADMINISTRADOR)
        validator = self._create_account(profile=UserProfile.VALIDADOR)
        other_course_id = self._insert_course()
        candidates = ("curso-ciencia-computacao", other_course_id)

        self.assertEqual(
            self.scope_service.restrict_course_ids_to_validator_scope(
                validator,
                candidates,
            ),
            (),
        )
        self.assertFalse(
            self.scope_service.can_validate_course(
                validator,
                "curso-ciencia-computacao",
            )
        )

        self.scope_service.assign_course_to_validator(
            admin,
            AssignValidatorCourseCommand(
                validator_user_id=validator.user_id,
                course_id="curso-ciencia-computacao",
            ),
        )

        self.assertEqual(
            self.scope_service.restrict_course_ids_to_validator_scope(
                validator,
                candidates,
            ),
            ("curso-ciencia-computacao",),
        )
        self.assertTrue(
            self.scope_service.can_validate_course(
                validator,
                "curso-ciencia-computacao",
            )
        )
        self.assertFalse(
            self.scope_service.can_validate_course(validator, other_course_id)
        )
        with self.assertRaises(ValidatorCourseScopePermissionError):
            self.scope_service.require_validator_course_scope(
                validator,
                other_course_id,
            )

        self.scope_service.deactivate_course_for_validator(
            admin,
            validator_user_id=validator.user_id,
            course_id="curso-ciencia-computacao",
        )

        self.assertEqual(
            self.scope_service.restrict_course_ids_to_validator_scope(
                validator,
                candidates,
            ),
            (),
        )


if __name__ == "__main__":
    unittest.main()
