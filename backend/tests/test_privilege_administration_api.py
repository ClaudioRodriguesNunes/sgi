from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC
import unittest
from uuid import uuid4

import psycopg
from fastapi.testclient import TestClient

from backend.app.domain.accounts import UserProfile
from backend.app.domain.audit import AuditActor
from backend.app.domain.authorization import (
    Capability,
    default_capabilities_for_profile,
)
from backend.app.infrastructure.audit_repositories import PostgresAuditEventRepository
from backend.app.infrastructure.privilege_repositories import (
    PostgresPrivilegeAdministrationRepository,
)
from backend.app.infrastructure.repositories import PostgresUserAccountRepository
from backend.app.main import create_app
from backend.app.services.audit import AuditService
from backend.app.services.local_identity import CreateLocalIdentityCommand, LocalIdentityService
from backend.app.services.privilege_administration import (
    PrivilegeAdministrationService,
    PrivilegeCommand,
    PrivilegeKind,
    PrivilegeOperation,
)
from backend.tests.identity_test_support import retain_active_capabilities
from backend.tests.migration_support import apply_migrations, reset_reference_seed
from backend.tests.postgres_support import PostgresTestCluster


class _FailingTransactionalAuditWriter:
    def append_event_in_transaction(self, event, connection):
        raise RuntimeError("injected audit failure")


class PrivilegeAdministrationApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.cluster = PostgresTestCluster.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.cluster.stop()

    def setUp(self) -> None:
        apply_migrations(self.cluster.dsn)
        reset_reference_seed(self.cluster.dsn)
        self.suffix = uuid4().hex
        self.audit_repository = PostgresAuditEventRepository(self.cluster.dsn)
        self.account_repository = PostgresUserAccountRepository(
            self.cluster.dsn,
            audit_event_writer=self.audit_repository,
        )
        self.identity_service = LocalIdentityService(
            repository=self.account_repository,
            audit_service=AuditService(repository=self.audit_repository),
        )
        self.manager_password = "SenhaGestoraExplicita123"
        self.manager = self._create_account(
            UserProfile.ADMINISTRADOR,
            password=self.manager_password,
            capabilities=(Capability.MANAGE_USERS_AND_DELEGATIONS,),
        )
        self.validator = self._create_account(UserProfile.VALIDADOR)
        self.other_admin = self._create_account(
            UserProfile.ADMINISTRADOR,
            capabilities=(),
        )
        self.student = self._create_account(UserProfile.ALUNO)
        self.app = create_app(
            database_dsn=self.cluster.dsn,
            session_secret=f"privilege-secret-{self.suffix}",
        )

    def test_admin_without_explicit_grant_and_wrong_capability_are_denied(self) -> None:
        wrong_capability_admin = self._create_account(
            UserProfile.ADMINISTRADOR,
            capabilities=(Capability.VIEW_AUDIT,),
        )
        for account in (self.other_admin, wrong_capability_admin, self.validator, self.student):
            with self._logged_client(account) as client:
                response = client.get("/accounts/admin/privileged-identities")
            self.assertEqual(response.status_code, 403)

        with TestClient(self.app) as client:
            self.assertEqual(
                client.get("/accounts/admin/privileged-identities").status_code,
                401,
            )

    def test_capability_grant_revoke_precondition_conflict_and_idempotency(self) -> None:
        with self._logged_client(self.manager, self.manager_password) as client:
            state = client.get(
                f"/accounts/admin/users/{self.other_admin.user_id}/privileges"
            )
            self.assertEqual(state.status_code, 200)
            self.assertEqual(state.headers["etag"], '"1"')
            self.assertEqual(state.json()["capabilities"], [])

            missing_precondition = client.patch(
                f"/accounts/admin/users/{self.other_admin.user_id}/privileges",
                json={
                    "operation": "GRANT",
                    "kind": "CAPABILITY",
                    "value": "VIEW_AUDIT",
                },
            )
            self.assertEqual(missing_precondition.status_code, 428)

            granted = client.patch(
                f"/accounts/admin/users/{self.other_admin.user_id}/privileges",
                headers={"If-Match": '"1"'},
                json={
                    "operation": "GRANT",
                    "kind": "CAPABILITY",
                    "value": "VIEW_AUDIT",
                },
            )
            self.assertEqual(granted.status_code, 200)
            self.assertEqual(granted.json()["version"], 2)
            self.assertEqual(granted.json()["capabilities"], ["VIEW_AUDIT"])

            stale = client.patch(
                f"/accounts/admin/users/{self.other_admin.user_id}/privileges",
                headers={"If-Match": '"1"'},
                json={
                    "operation": "GRANT",
                    "kind": "CAPABILITY",
                    "value": "MANAGE_RETENTION",
                },
            )
            self.assertEqual(stale.status_code, 412)

            idempotent = client.patch(
                f"/accounts/admin/users/{self.other_admin.user_id}/privileges",
                headers={"If-Match": '"2"'},
                json={
                    "operation": "GRANT",
                    "kind": "CAPABILITY",
                    "value": "VIEW_AUDIT",
                },
            )
            self.assertEqual(idempotent.status_code, 200)
            self.assertEqual(idempotent.json()["version"], 2)

            revoked = client.patch(
                f"/accounts/admin/users/{self.other_admin.user_id}/privileges",
                headers={"If-Match": '"2"'},
                json={
                    "operation": "REVOKE",
                    "kind": "CAPABILITY",
                    "value": "VIEW_AUDIT",
                },
            )
            self.assertEqual(revoked.status_code, 200)
            self.assertEqual(revoked.json()["capabilities"], [])

        with psycopg.connect(self.cluster.dsn) as connection:
            rows = connection.execute(
                """
                SELECT action_type, result, detail, correlation_id
                FROM sgi_audit_events
                WHERE entity_id = %s
                  AND action_type IN (
                    'CAPABILITY_GRANTED', 'CAPABILITY_REVOKED',
                    'PRIVILEGE_CHANGE_CONFLICT'
                  )
                ORDER BY occurred_at, event_id
                """,
                (self.other_admin.user_id,),
            ).fetchall()
        self.assertEqual(
            [row[0] for row in rows].count("CAPABILITY_GRANTED"),
            len(default_capabilities_for_profile(UserProfile.ADMINISTRADOR)) + 1,
        )
        self.assertEqual([row[0] for row in rows].count("CAPABILITY_REVOKED"), 1)
        self.assertEqual([row[0] for row in rows].count("PRIVILEGE_CHANGE_CONFLICT"), 1)
        self.assertTrue(all(row[3] for row in rows))
        self.assertTrue(all("password" not in row[2].lower() for row in rows))

    def test_two_course_scope_profile_transition_and_self_change_denial(self) -> None:
        second_course = self._insert_course()
        with self._logged_client(self.manager, self.manager_password) as client:
            self_change = client.patch(
                f"/accounts/admin/users/{self.manager.user_id}/privileges",
                headers={"If-Match": '"1"'},
                json={
                    "operation": "GRANT",
                    "kind": "CAPABILITY",
                    "value": "VIEW_AUDIT",
                },
            )
            self.assertEqual(self_change.status_code, 403)

            version = 1
            for course_id in ("curso-ciencia-computacao", second_course):
                granted = client.patch(
                    f"/accounts/admin/users/{self.validator.user_id}/privileges",
                    headers={"If-Match": f'"{version}"'},
                    json={"operation": "GRANT", "kind": "COURSE", "value": course_id},
                )
                self.assertEqual(granted.status_code, 200)
                version = granted.json()["version"]
            self.assertEqual(
                set(granted.json()["course_ids"]),
                {"curso-ciencia-computacao", second_course},
            )

            promoted = client.patch(
                f"/accounts/admin/users/{self.validator.user_id}/privileges",
                headers={"If-Match": f'"{version}"'},
                json={
                    "operation": "GRANT",
                    "kind": "PROFILE",
                    "value": "ADMINISTRADOR",
                },
            )
            self.assertEqual(promoted.status_code, 200)
            self.assertEqual(promoted.json()["profile"], "ADMINISTRADOR")
            self.assertEqual(promoted.json()["course_ids"], [])
            self.assertEqual(
                promoted.json()["capabilities"],
                sorted(
                    capability.value
                    for capability in default_capabilities_for_profile(
                        UserProfile.ADMINISTRADOR
                    )
                ),
            )

            demoted = client.patch(
                f"/accounts/admin/users/{self.validator.user_id}/privileges",
                headers={"If-Match": f'"{promoted.json()["version"]}"'},
                json={
                    "operation": "REVOKE",
                    "kind": "PROFILE",
                    "value": "ADMINISTRADOR",
                    "replacement_profile": "VALIDADOR",
                },
            )
            self.assertEqual(demoted.status_code, 200)
            self.assertEqual(demoted.json()["profile"], "VALIDADOR")
            self.assertEqual(
                demoted.json()["capabilities"],
                sorted(
                    capability.value
                    for capability in default_capabilities_for_profile(
                        UserProfile.VALIDADOR
                    )
                ),
            )

        with psycopg.connect(self.cluster.dsn) as connection:
            denied = connection.execute(
                """
                SELECT result, detail
                FROM sgi_audit_events
                WHERE action_type = 'PRIVILEGE_CHANGE_DENIED'
                  AND entity_id = %s
                """,
                (self.manager.user_id,),
            ).fetchall()
            profile_event = connection.execute(
                """
                SELECT result, detail, occurred_at, correlation_id
                FROM sgi_audit_events
                WHERE action_type = 'PROFILE_GRANTED'
                  AND entity_id = %s
                """,
                (self.validator.user_id,),
            ).fetchone()
            profile_revoked_event = connection.execute(
                """
                SELECT result, detail
                FROM sgi_audit_events
                WHERE action_type = 'PROFILE_REVOKED'
                  AND entity_id = %s
                """,
                (self.validator.user_id,),
            ).fetchone()
        self.assertTrue(any("SELF_PRIVILEGE_CHANGE" in row[1] for row in denied))
        assert profile_event is not None
        self.assertEqual(profile_event[0], "SUCCESS")
        self.assertIn("before=VALIDADOR;after=ADMINISTRADOR", profile_event[1])
        self.assertEqual(
            profile_event[2].astimezone(UTC).utcoffset().total_seconds(),
            0,
        )
        self.assertTrue(profile_event[3])
        assert profile_revoked_event is not None
        self.assertEqual(profile_revoked_event[0], "SUCCESS")
        self.assertIn(
            "before=ADMINISTRADOR;after=VALIDADOR",
            profile_revoked_event[1],
        )

    def test_course_delegation_state_exposes_and_persists_parameterization_flag(self) -> None:
        course_id = self._insert_course()
        other_course_id = self._insert_course()
        path = f"/accounts/admin/users/{self.validator.user_id}/privileges"

        with psycopg.connect(self.cluster.dsn) as connection:
            connection.execute(
                """
                INSERT INTO sgi_validator_courses (
                    assignment_id, user_id, course_id, can_parameterize_rules,
                    active, created_at, updated_at, valid_from, valid_to
                ) VALUES (%s, %s, %s, FALSE, TRUE,
                          TIMESTAMPTZ '2020-01-01 00:00:00+00',
                          TIMESTAMPTZ '2020-01-01 00:00:00+00',
                          TIMESTAMPTZ '2020-01-01 00:00:00+00', NULL)
                """,
                (str(uuid4()), self.validator.user_id, course_id),
            )
            connection.commit()
            before = connection.execute(
                """
                SELECT assignment_id, active, can_parameterize_rules,
                       updated_at, valid_from, valid_to
                FROM sgi_validator_courses
                WHERE user_id = %s AND course_id = %s
                """,
                (self.validator.user_id, course_id),
            ).fetchone()
        assert before is not None

        with self._logged_client(self.manager, self.manager_password) as client:
            initially_false = client.get(path)
            self.assertEqual(initially_false.status_code, 200, initially_false.text)
            self.assertEqual(initially_false.headers["etag"], '"1"')
            delegation = next(
                item
                for item in initially_false.json()["course_delegations"]
                if item["course_id"] == course_id
            )
            self.assertTrue(delegation["active"])
            self.assertFalse(delegation["can_parameterize_rules"])

            second_initially_false = client.patch(
                path,
                headers={"If-Match": '"1"'},
                json={
                    "operation": "GRANT",
                    "kind": "COURSE",
                    "value": other_course_id,
                },
            )
            self.assertEqual(
                second_initially_false.status_code,
                200,
                second_initially_false.text,
            )
            self.assertFalse(
                next(
                    item
                    for item in second_initially_false.json()["course_delegations"]
                    if item["course_id"] == other_course_id
                )["can_parameterize_rules"]
            )

            enabled = client.patch(
                path,
                headers={"If-Match": '"2"'},
                json={
                    "operation": "GRANT",
                    "kind": "COURSE",
                    "value": course_id,
                    "can_parameterize_rules": True,
                },
            )
            self.assertEqual(enabled.status_code, 200, enabled.text)
            self.assertTrue(
                next(
                    item
                    for item in enabled.json()["course_delegations"]
                    if item["course_id"] == course_id
                )["can_parameterize_rules"]
            )
            self.assertFalse(
                next(
                    item
                    for item in enabled.json()["course_delegations"]
                    if item["course_id"] == other_course_id
                )["can_parameterize_rules"]
            )

            with psycopg.connect(self.cluster.dsn) as connection:
                persisted = connection.execute(
                    """
                    SELECT course_id, assignment_id, active, can_parameterize_rules,
                           updated_at, valid_from, valid_to
                    FROM sgi_validator_courses
                    WHERE user_id = %s AND course_id IN (%s, %s)
                    ORDER BY course_id
                    """,
                    (self.validator.user_id, course_id, other_course_id),
                ).fetchall()
            persisted_by_course = {row[0]: row for row in persisted}
            self.assertEqual(persisted_by_course[course_id][1], before[0])
            self.assertEqual(persisted_by_course[course_id][2:4], (True, True))
            self.assertGreater(persisted_by_course[course_id][4], before[3])
            self.assertEqual(persisted_by_course[course_id][5:], before[4:])
            self.assertEqual(
                persisted_by_course[other_course_id][2:4],
                (True, False),
            )

            reread = client.get(path)
            self.assertEqual(reread.status_code, 200, reread.text)
            reread_delegation = next(
                item
                for item in reread.json()["course_delegations"]
                if item["course_id"] == course_id
            )
            self.assertTrue(reread_delegation["active"])
            self.assertTrue(reread_delegation["can_parameterize_rules"])
            self.assertFalse(
                next(
                    item
                    for item in reread.json()["course_delegations"]
                    if item["course_id"] == other_course_id
                )["can_parameterize_rules"]
            )

            disabled = client.patch(
                path,
                headers={"If-Match": '"3"'},
                json={
                    "operation": "GRANT",
                    "kind": "COURSE",
                    "value": course_id,
                    "can_parameterize_rules": False,
                },
            )
            self.assertEqual(disabled.status_code, 200, disabled.text)
            self.assertFalse(
                next(
                    item
                    for item in disabled.json()["course_delegations"]
                    if item["course_id"] == course_id
                )["can_parameterize_rules"]
            )
            self.assertFalse(
                next(
                    item
                    for item in disabled.json()["course_delegations"]
                    if item["course_id"] == other_course_id
                )["can_parameterize_rules"]
            )

            with psycopg.connect(self.cluster.dsn) as connection:
                reverted = connection.execute(
                    """
                    SELECT assignment_id, active, can_parameterize_rules, updated_at,
                           valid_from, valid_to
                    FROM sgi_validator_courses
                    WHERE user_id = %s AND course_id = %s
                    """,
                    (self.validator.user_id, course_id),
                ).fetchone()
            assert reverted is not None
            self.assertEqual(reverted[0], before[0])
            self.assertEqual(reverted[1:3], (True, False))
            self.assertGreater(reverted[3], persisted_by_course[course_id][4])
            self.assertEqual(reverted[4:], before[4:])

            revoked = client.patch(
                path,
                headers={"If-Match": '"4"'},
                json={
                    "operation": "REVOKE",
                    "kind": "COURSE",
                    "value": course_id,
                },
            )
            self.assertEqual(revoked.status_code, 200, revoked.text)
            revoked_delegation = next(
                item
                for item in revoked.json()["course_delegations"]
                if item["course_id"] == course_id
            )
            self.assertFalse(revoked_delegation["active"])
            self.assertFalse(revoked_delegation["can_parameterize_rules"])
            self.assertNotIn(course_id, revoked.json()["course_ids"])
            other_delegation = next(
                item
                for item in revoked.json()["course_delegations"]
                if item["course_id"] == other_course_id
            )
            self.assertTrue(other_delegation["active"])
            self.assertFalse(other_delegation["can_parameterize_rules"])

    def test_invalid_target_command_and_inactive_target_are_denied_without_effect(self) -> None:
        inactive_validator = self._create_account(UserProfile.VALIDADOR)
        with psycopg.connect(self.cluster.dsn) as connection:
            connection.execute(
                """
                UPDATE sgi_user_accounts
                SET status = 'INATIVA', active = FALSE, updated_at = NOW()
                WHERE user_id = %s
                """,
                (inactive_validator.user_id,),
            )
            connection.commit()

        with self._logged_client(self.manager, self.manager_password) as client:
            cases = (
                (
                    f"/accounts/admin/users/{uuid4()}/privileges",
                    {"operation": "GRANT", "kind": "CAPABILITY", "value": "VIEW_AUDIT"},
                    404,
                ),
                (
                    f"/accounts/admin/users/{self.student.user_id}/privileges",
                    {"operation": "GRANT", "kind": "CAPABILITY", "value": "VIEW_AUDIT"},
                    409,
                ),
                (
                    f"/accounts/admin/users/{self.other_admin.user_id}/privileges",
                    {"operation": "GRANT", "kind": "CAPABILITY", "value": "UNKNOWN"},
                    409,
                ),
                (
                    f"/accounts/admin/users/{self.other_admin.user_id}/privileges",
                    {
                        "operation": "GRANT",
                        "kind": "CAPABILITY",
                        "value": "VIEW_AUDIT",
                        "replacement_profile": "VALIDADOR",
                    },
                    409,
                ),
                (
                    f"/accounts/admin/users/{inactive_validator.user_id}/privileges",
                    {"operation": "GRANT", "kind": "CAPABILITY", "value": "VIEW_AUDIT"},
                    409,
                ),
            )
            for path, command, expected_status in cases:
                with self.subTest(path=path, command=command):
                    response = client.patch(
                        path,
                        headers={"If-Match": '"1"'},
                        json=command,
                    )
                    self.assertEqual(response.status_code, expected_status)

        repository = PostgresPrivilegeAdministrationRepository(
            self.cluster.dsn,
            audit_event_writer=self.audit_repository,
        )
        unchanged = repository.get_state(self.other_admin.user_id)
        assert unchanged is not None
        self.assertEqual(unchanged.version, 1)
        self.assertEqual(unchanged.capabilities, ())
        with psycopg.connect(self.cluster.dsn) as connection:
            denied_count = connection.execute(
                """
                SELECT COUNT(*)
                FROM sgi_audit_events
                WHERE action_type = 'PRIVILEGE_CHANGE_DENIED'
                  AND result = 'DENIED'
                """
            ).fetchone()
        assert denied_count is not None
        self.assertGreaterEqual(denied_count[0], 4)

    def test_concurrent_writes_have_one_winner_and_one_conflict(self) -> None:
        target_path = f"/accounts/admin/users/{self.other_admin.user_id}/privileges"

        def write(capability: str) -> int:
            with self._logged_client(self.manager, self.manager_password) as client:
                return client.patch(
                    target_path,
                    headers={"If-Match": '"1"'},
                    json={
                        "operation": "GRANT",
                        "kind": "CAPABILITY",
                        "value": capability,
                    },
                ).status_code

        with ThreadPoolExecutor(max_workers=2) as executor:
            statuses = list(
                executor.map(write, ["VIEW_AUDIT", "MANAGE_RETENTION"])
            )
        self.assertEqual(sorted(statuses), [200, 412])

        repository = PostgresPrivilegeAdministrationRepository(
            self.cluster.dsn,
            audit_event_writer=self.audit_repository,
        )
        state = repository.get_state(self.other_admin.user_id)
        assert state is not None
        self.assertEqual(state.version, 2)
        self.assertEqual(len(state.capabilities), 1)

    def test_audit_failure_rolls_back_capability_and_version(self) -> None:
        read_repository = PostgresPrivilegeAdministrationRepository(
            self.cluster.dsn,
            audit_event_writer=self.audit_repository,
        )
        failing_repository = PostgresPrivilegeAdministrationRepository(
            self.cluster.dsn,
            audit_event_writer=_FailingTransactionalAuditWriter(),
        )
        service = PrivilegeAdministrationService(
            repository=failing_repository,
            audit_service=AuditService(repository=self.audit_repository),
        )
        before = read_repository.get_state(self.other_admin.user_id)
        assert before is not None
        with self.assertRaisesRegex(RuntimeError, "injected audit failure"):
            service.execute(
                self.manager,
                target_user_id=self.other_admin.user_id,
                expected_version=before.version,
                command=PrivilegeCommand(
                    operation=PrivilegeOperation.GRANT,
                    kind=PrivilegeKind.CAPABILITY,
                    value=Capability.VIEW_AUDIT.value,
                ),
            )
        after = read_repository.get_state(self.other_admin.user_id)
        self.assertEqual(after, before)

    def _create_account(
        self,
        profile: UserProfile,
        *,
        password: str = "SenhaPrivilegio12345",
        capabilities: tuple[Capability, ...] | None = None,
    ):
        account = self.identity_service.create_local_identity(
            CreateLocalIdentityCommand(
                name=f"Usuário {profile.value} {self.suffix[:6]}",
                email=(
                    f"priv.{profile.value.lower()}.{uuid4().hex}@id.uff.br"
                    if profile is UserProfile.ALUNO
                    else f"priv.{profile.value.lower()}.{uuid4().hex}@example.org"
                ),
                plain_password=password,
                profile=profile,
            ),
            audit_actor=(None if profile is UserProfile.ALUNO else AuditActor.system()),
            initial_capabilities=capabilities or (),
        )
        if capabilities is not None:
            retain_active_capabilities(
                self.cluster.dsn,
                account,
                tuple(capability.value for capability in capabilities),
            )
        return account

    def _logged_client(self, account, password: str = "SenhaPrivilegio12345"):
        client = TestClient(self.app)
        client.__enter__()
        response = client.post(
            "/auth/login",
            json={"email": account.email, "plain_password": password},
        )
        self.assertEqual(response.status_code, 200)
        return client

    def _insert_course(self) -> str:
        course_id = f"curso-priv-{uuid4().hex}"
        with psycopg.connect(self.cluster.dsn) as connection:
            connection.execute(
                """
                INSERT INTO sgi_courses (
                    course_id, name, code, active, created_at, updated_at
                ) VALUES (%s, %s, %s, TRUE, NOW(), NOW())
                """,
                (
                    course_id,
                    "Curso sintético OV1-07",
                    f"OV7-{self.suffix[:4]}-{course_id[-6:]}",
                ),
            )
            connection.commit()
        return course_id


if __name__ == "__main__":
    unittest.main()
