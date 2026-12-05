from __future__ import annotations

import os
import unittest
from io import StringIO
from unittest.mock import patch

import psycopg
from fastapi.testclient import TestClient

from backend.app.domain.accounts import AccountStatus, DuplicateEmailError, UserProfile
from backend.app.domain.audit import AuditActor
from backend.app.domain.security import PasswordPolicyError
from backend.app.infrastructure.audit_repositories import PostgresAuditEventRepository
from backend.app.infrastructure.repositories import PostgresUserAccountRepository
from backend.app.main import create_app
from backend.app.services.admin_bootstrap import (
    AdministratorAlreadyExistsError,
    AdminBootstrapService,
    BootstrapAdminCommand,
)
from backend.app.services.local_identity import (
    CreateLocalIdentityCommand,
    LocalIdentityService,
)
from backend.app.services.audit import AuditService
from backend.scripts.bootstrap_admin import (
    AdminBootstrapInputError,
    AdminBootstrapPasswordMismatchError,
    main,
    read_bootstrap_admin_command,
)
from backend.tests.postgres_support import PostgresTestCluster
from backend.tests.migration_support import apply_migrations


class AdminBootstrapScriptInputTests(unittest.TestCase):
    def test_read_command_rejects_empty_required_fields_before_service_call(self) -> None:
        with self.assertRaises(AdminBootstrapInputError):
            read_bootstrap_admin_command(
                input_reader=lambda _prompt: "",
                password_reader=lambda _prompt: "SenhaBootstrap123",
            )

    def test_read_command_rejects_empty_email_before_service_call(self) -> None:
        text_values = iter(["Admin Inicial", ""])

        with self.assertRaises(AdminBootstrapInputError):
            read_bootstrap_admin_command(
                input_reader=lambda _prompt: next(text_values),
                password_reader=lambda _prompt: "SenhaBootstrap123",
            )

    def test_read_command_rejects_empty_password_before_service_call(self) -> None:
        text_values = iter(["Admin Inicial", "admin.bootstrap@example.org"])
        password_values = iter(["", ""])

        with self.assertRaises(AdminBootstrapInputError):
            read_bootstrap_admin_command(
                input_reader=lambda _prompt: next(text_values),
                password_reader=lambda _prompt: next(password_values),
            )

    def test_read_command_rejects_password_mismatch_before_service_call(self) -> None:
        text_values = iter(["Admin Inicial", "admin.bootstrap@example.org"])
        password_values = iter(["SenhaBootstrap123", "OutraSenhaBootstrap123"])

        with self.assertRaises(AdminBootstrapPasswordMismatchError):
            read_bootstrap_admin_command(
                input_reader=lambda _prompt: next(text_values),
                password_reader=lambda _prompt: next(password_values),
            )

    def test_main_fails_before_prompt_when_database_dsn_is_missing(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            with patch("sys.stderr", new_callable=StringIO) as stderr:
                result = main()

        self.assertEqual(result, 2)
        self.assertIn("SGI_DATABASE_URL", stderr.getvalue())


class AdminBootstrapServiceTests(unittest.TestCase):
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
        apply_migrations(self.cluster.dsn)
        self._clear_accounts()
        self.identity_service = LocalIdentityService(
            repository=self.repository,
            audit_service=AuditService(repository=self.audit_repository),
        )
        self.service = AdminBootstrapService(
            dsn=self.cluster.dsn,
            repository=self.repository,
            local_identity_service=self.identity_service,
        )

    def test_creates_first_administrator_active_with_hash_and_login_redirect(
        self,
    ) -> None:
        account = self.service.bootstrap_first_administrator(
            BootstrapAdminCommand(
                name="Admin Inicial",
                email="admin.bootstrap@example.org",
                plain_password="SenhaBootstrap123",
            )
        )

        persisted_account = PostgresUserAccountRepository(self.cluster.dsn).get_by_email(
            "admin.bootstrap@example.org"
        )

        self.assertIsNotNone(persisted_account)
        assert persisted_account is not None
        self.assertEqual(account.user_id, persisted_account.user_id)
        self.assertEqual(persisted_account.profile, UserProfile.ADMINISTRADOR)
        self.assertEqual(persisted_account.status, AccountStatus.ATIVA)
        self.assertTrue(persisted_account.active)
        self.assertIsNotNone(persisted_account.password_hash)
        assert persisted_account.password_hash is not None
        self.assertTrue(persisted_account.password_hash.startswith("scrypt$"))
        self.assertNotEqual(persisted_account.password_hash, "SenhaBootstrap123")

        with psycopg.connect(self.cluster.dsn) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT actor_kind, actor_user_id, action_type, detail
                    FROM sgi_audit_events
                    WHERE action_type = 'PRIVILEGED_ACCOUNT_PROVISIONED'
                      AND detail LIKE %s
                    """,
                    (f"%user_id={account.user_id};%",),
                )
                audit_rows = cursor.fetchall()
                cursor.execute(
                    """
                    SELECT capability, active
                    FROM sgi_user_capability_grants
                    WHERE user_id = %s
                    """,
                    (account.user_id,),
                )
                capability_rows = cursor.fetchall()
                cursor.execute(
                    """
                    SELECT actor_kind, actor_user_id, action_type, detail, result
                    FROM sgi_audit_events
                    WHERE action_type = 'CAPABILITY_GRANTED'
                      AND entity_id = %s
                    """,
                    (account.user_id,),
                )
                grant_audit_rows = cursor.fetchall()
        self.assertEqual(
            audit_rows,
            [
                (
                    "SYSTEM",
                    None,
                    "PRIVILEGED_ACCOUNT_PROVISIONED",
                    (
                        f"entity=user_account;user_id={account.user_id};"
                        "profile=ADMINISTRADOR;operation=PROVISIONED"
                    ),
                )
            ],
        )
        self.assertEqual(len(capability_rows), 8)
        self.assertEqual(
            {capability for capability, active in capability_rows if active},
            {
                "MANAGE_USERS_AND_DELEGATIONS",
                "MANAGE_COURSES_AND_GRADES",
                "PARAMETERIZE_COURSE_RULES",
                "PUBLISH_COURSE_RULES",
                "VIEW_DASHBOARDS",
                "VIEW_OPERATIONAL_REPORTS",
                "VIEW_AUDIT",
                "REPROCESS_TASKS",
            },
        )
        self.assertEqual(len(grant_audit_rows), 8)
        self.assertTrue(all(row[:3] == ("SYSTEM", None, "CAPABILITY_GRANTED") for row in grant_audit_rows))
        self.assertTrue(all("before=INACTIVE;after=ACTIVE" in row[3] for row in grant_audit_rows))
        self.assertTrue(all(row[4] == "SUCCESS" for row in grant_audit_rows))

        app = create_app(
            database_dsn=self.cluster.dsn,
            session_secret="test-session-secret",
        )
        with TestClient(app) as client:
            response = client.post(
                "/auth/login",
                json={
                    "email": "ADMIN.BOOTSTRAP@EXAMPLE.ORG",
                    "plain_password": "SenhaBootstrap123",
                },
            )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["profile"], "ADMINISTRADOR")
        self.assertEqual(payload["redirect_to"], "/admin")
        self.assertNotIn("plain_password", payload)
        self.assertNotIn("password_hash", payload)

    def test_rejects_when_any_administrator_already_exists_even_if_inactive(
        self,
    ) -> None:
        existing_admin = self.identity_service.create_local_identity(
            CreateLocalIdentityCommand(
                name="Admin Existente",
                email="admin.existente@example.org",
                plain_password="SenhaAdminExistente123",
                profile=UserProfile.ADMINISTRADOR,
            ),
            audit_actor=AuditActor.system(),
        )
        existing_admin.status = AccountStatus.INATIVA
        existing_admin.active = False
        self.repository.save(existing_admin)

        with self.assertRaises(AdministratorAlreadyExistsError):
            self.service.bootstrap_first_administrator(
                BootstrapAdminCommand(
                    name="Novo Admin",
                    email="novo.admin@example.org",
                    plain_password="SenhaNovoAdmin123",
                )
            )

        self.assertIsNone(self.repository.get_by_email("novo.admin@example.org"))
        self.assertEqual(self._administrator_count(), 1)

    def test_rejects_duplicate_email_without_creating_administrator(self) -> None:
        self.identity_service.create_local_identity(
            CreateLocalIdentityCommand(
                name="Aluno Existente",
                email="email.existente@id.uff.br",
                plain_password="SenhaAlunoExistente123",
                profile=UserProfile.ALUNO,
            )
        )

        with self.assertRaises(DuplicateEmailError):
            self.service.bootstrap_first_administrator(
                BootstrapAdminCommand(
                    name="Admin Com Email Repetido",
                    email="EMAIL.EXISTENTE@ID.UFF.BR",
                    plain_password="SenhaAdminDuplicado123",
                )
            )

        persisted_account = self.repository.get_by_email("email.existente@id.uff.br")
        self.assertIsNotNone(persisted_account)
        assert persisted_account is not None
        self.assertEqual(persisted_account.profile, UserProfile.ALUNO)
        self.assertEqual(self._administrator_count(), 0)

    def test_rejects_password_below_current_policy_without_creating_admin(self) -> None:
        with self.assertRaises(PasswordPolicyError):
            self.service.bootstrap_first_administrator(
                BootstrapAdminCommand(
                    name="Admin Senha Curta",
                    email="admin.senha.curta@example.org",
                    plain_password="curta",
                )
            )

        self.assertIsNone(self.repository.get_by_email("admin.senha.curta@example.org"))
        self.assertEqual(self._administrator_count(), 0)

    def test_script_main_uses_configured_database_url_without_printing_secret(
        self,
    ) -> None:
        command = BootstrapAdminCommand(
            name="Admin Via Script",
            email="admin.script@example.org",
            plain_password="SenhaScriptBootstrap123",
        )

        with patch.dict(os.environ, {"SGI_DATABASE_URL": self.cluster.dsn}, clear=True):
            with patch(
                "backend.scripts.bootstrap_admin.read_bootstrap_admin_command",
                return_value=command,
            ):
                with patch("sys.stdout", new_callable=StringIO) as stdout:
                    with patch("sys.stderr", new_callable=StringIO) as stderr:
                        result = main()

        combined_output = stdout.getvalue() + stderr.getvalue()
        persisted_account = self.repository.get_by_email("admin.script@example.org")

        self.assertEqual(result, 0)
        self.assertIsNotNone(persisted_account)
        assert persisted_account is not None
        self.assertEqual(persisted_account.profile, UserProfile.ADMINISTRADOR)
        self.assertEqual(persisted_account.status, AccountStatus.ATIVA)
        self.assertTrue(persisted_account.active)
        self.assertIsNotNone(persisted_account.password_hash)
        assert persisted_account.password_hash is not None
        self.assertTrue(persisted_account.password_hash.startswith("scrypt$"))
        self.assertNotEqual(
            persisted_account.password_hash,
            "SenhaScriptBootstrap123",
        )
        self.assertNotIn("SenhaScriptBootstrap123", combined_output)
        self.assertNotIn(persisted_account.password_hash, combined_output)
        self.assertIn("Administrador inicial criado", combined_output)
        self.assertIn("admin.script@example.org", combined_output)
        self.assertEqual(self._administrator_count(), 1)

    def _administrator_count(self) -> int:
        with psycopg.connect(self.cluster.dsn) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT COUNT(*)
                    FROM sgi_user_accounts
                    WHERE profile = %s
                    """,
                    (UserProfile.ADMINISTRADOR.value,),
                )
                row = cursor.fetchone()
        assert row is not None
        return int(row[0])

    def _clear_accounts(self) -> None:
        with psycopg.connect(self.cluster.dsn) as connection:
            with connection.cursor() as cursor:
                cursor.execute("TRUNCATE TABLE sgi_user_accounts CASCADE")
            connection.commit()


if __name__ == "__main__":
    unittest.main()
