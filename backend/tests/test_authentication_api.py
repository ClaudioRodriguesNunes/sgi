from __future__ import annotations

import unittest
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import parse_qs, urlparse
from unittest.mock import patch
from uuid import uuid4

import psycopg
from fastapi.testclient import TestClient

from backend.app.domain.accounts import AccountStatus, UserProfile
from backend.app.domain.audit import AuditActor
from backend.app.infrastructure.audit_repositories import PostgresAuditEventRepository
from backend.app.infrastructure.repositories import PostgresUserAccountRepository
from backend.app.infrastructure.settings import get_session_secret
from backend.app.main import create_app
from backend.app.services.local_identity import (
    CreateLocalIdentityCommand,
    LocalIdentityService,
)
from backend.app.services.audit import AuditService
from backend.app.services.password_recovery import (
    InMemoryPasswordRecoveryMessageSender,
    InvalidPasswordRecoveryTokenError,
    PASSWORD_RECOVERY_RESPONSE_MESSAGE,
    PasswordRecoveryService,
    ResetPasswordCommand,
    hash_password_recovery_token,
)
from backend.app.services.sessions import SESSION_COOKIE_NAME, SignedSessionService
from backend.tests.postgres_support import PostgresTestCluster
from backend.tests.migration_support import apply_migrations


class FailingPasswordRecoveryMessageSender:
    def send_password_recovery_message(self, message) -> None:
        raise RuntimeError("SMTP indisponível em teste.")


class LocalAuthenticationApiTests(unittest.TestCase):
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
        self.identity_service = LocalIdentityService(
            repository=self.repository,
            audit_service=AuditService(repository=self.audit_repository),
        )
        self.recovery_sender = InMemoryPasswordRecoveryMessageSender()
        self.app = create_app(
            database_dsn=self.cluster.dsn,
            session_secret="test-session-secret",
            password_recovery_sender=self.recovery_sender,
            password_recovery_public_base_url="http://localhost:3000",
        )

    def _create_account(
        self,
        *,
        profile: UserProfile = UserProfile.ALUNO,
        password: str = "SenhaLoginSegura123",
    ):
        email = f"{profile.value.lower()}.{uuid4().hex}@id.uff.br"
        account = self.identity_service.create_local_identity(
            CreateLocalIdentityCommand(
                name=f"Usuario {profile.value}",
                email=email,
                plain_password=password,
                profile=profile,
            ),
            audit_actor=(
                AuditActor.system()
                if profile in {UserProfile.ADMINISTRADOR, UserProfile.VALIDADOR}
                else None
            ),
        )
        if profile == UserProfile.ALUNO:
            # Authentication tests use a pre-proven identity fixture; pending-account
            # behavior is covered by test_identity_confirmation.py.
            with psycopg.connect(self.cluster.dsn) as connection:
                connection.execute(
                    """
                    INSERT INTO sgi_account_identity_states (
                        user_id,email_normalized,confirmation_state,identity_version,
                        is_legacy,confirmed_at,created_at,updated_at
                    ) VALUES (%s,%s,'CONFIRMADO',1,FALSE,NOW(),NOW(),NOW())
                    ON CONFLICT (user_id) DO UPDATE SET
                        confirmation_state='CONFIRMADO', confirmed_at=NOW(), updated_at=NOW()
                    """,
                    (account.user_id, account.email),
                )
                connection.commit()
        return account

    def test_login_success_opens_cookie_session_and_me_uses_it(self) -> None:
        account = self._create_account()

        with TestClient(self.app) as client:
            response = client.post(
                "/auth/login",
                json={
                    "email": account.email.upper(),
                    "plain_password": "SenhaLoginSegura123",
                },
            )
            current_response = client.get("/auth/me")

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["user_id"], account.user_id)
        self.assertEqual(payload["email"], account.email)
        self.assertEqual(payload["profile"], "ALUNO")
        self.assertEqual(payload["redirect_to"], "/aluno")
        self.assertNotIn("plain_password", payload)
        self.assertNotIn("password_hash", payload)
        self.assertIn(SESSION_COOKIE_NAME, response.cookies)
        self.assertIn("httponly", response.headers["set-cookie"].lower())

        self.assertEqual(current_response.status_code, 200)
        current_payload = current_response.json()
        self.assertEqual(current_payload["user_id"], account.user_id)
        self.assertEqual(current_payload["profile"], "ALUNO")
        self.assertNotIn("plain_password", current_payload)
        self.assertNotIn("password_hash", current_payload)

    def test_login_rejects_invalid_password(self) -> None:
        account = self._create_account()

        with TestClient(self.app) as client:
            response = client.post(
                "/auth/login",
                json={
                    "email": account.email,
                    "plain_password": "SenhaErrada",
                },
            )

        self.assertEqual(response.status_code, 401)
        self.assertIn("E-mail ou senha", response.json()["detail"])
        self.assertNotIn(SESSION_COOKIE_NAME, response.cookies)

    def test_login_rejects_unknown_account(self) -> None:
        with TestClient(self.app) as client:
            response = client.post(
                "/auth/login",
                json={
                    "email": f"inexistente.{uuid4().hex}@id.uff.br",
                    "plain_password": "SenhaLoginSegura123",
                },
            )

        self.assertEqual(response.status_code, 401)
        self.assertIn("E-mail ou senha", response.json()["detail"])

    def test_login_rejects_inactive_account(self) -> None:
        account = self._create_account()
        account.status = AccountStatus.INATIVA
        account.active = False
        self.repository.save(account)

        with TestClient(self.app) as client:
            response = client.post(
                "/auth/login",
                json={
                    "email": account.email,
                    "plain_password": "SenhaLoginSegura123",
                },
            )

        self.assertEqual(response.status_code, 401)
        self.assertIn("E-mail ou senha", response.json()["detail"])

    def test_login_redirects_by_persisted_profile(self) -> None:
        expectations = {
            UserProfile.ALUNO: "/aluno",
            UserProfile.VALIDADOR: "/validador",
            UserProfile.ADMINISTRADOR: "/admin",
        }

        with TestClient(self.app) as client:
            for profile, expected_redirect in expectations.items():
                with self.subTest(profile=profile.value):
                    account = self._create_account(profile=profile)
                    response = client.post(
                        "/auth/login",
                        json={
                            "email": account.email,
                            "plain_password": "SenhaLoginSegura123",
                        },
                    )

                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(response.json()["profile"], profile.value)
                    self.assertEqual(response.json()["redirect_to"], expected_redirect)

    def test_login_accepts_privileged_accounts_without_institutional_domain(self) -> None:
        expectations = {
            UserProfile.VALIDADOR: (
                "validador.operacional@example.org",
                "/validador",
            ),
            UserProfile.ADMINISTRADOR: (
                "admin.operacional@example.org",
                "/admin",
            ),
        }

        with TestClient(self.app) as client:
            for profile, (email, expected_redirect) in expectations.items():
                with self.subTest(profile=profile.value):
                    account = self.identity_service.create_local_identity(
                        CreateLocalIdentityCommand(
                            name=f"Usuario {profile.value}",
                            email=email,
                            plain_password="SenhaPrivilegiada123",
                            profile=profile,
                        ),
                        audit_actor=AuditActor.system(),
                    )

                    response = client.post(
                        "/auth/login",
                        json={
                            "email": account.email.upper(),
                            "plain_password": "SenhaPrivilegiada123",
                        },
                    )

                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(response.json()["email"], account.email)
                    self.assertEqual(response.json()["profile"], profile.value)
                    self.assertEqual(response.json()["redirect_to"], expected_redirect)

    def test_me_rejects_missing_session_cookie(self) -> None:
        with TestClient(self.app) as client:
            response = client.get("/auth/me")

        self.assertEqual(response.status_code, 401)
        self.assertIn("Sessão", response.json()["detail"])

    def test_logout_clears_cookie_and_me_rejects_after_logout(self) -> None:
        account = self._create_account()

        with TestClient(self.app) as client:
            login_response = client.post(
                "/auth/login",
                json={
                    "email": account.email,
                    "plain_password": "SenhaLoginSegura123",
                },
            )
            logout_response = client.post("/auth/logout")
            current_response = client.get("/auth/me")

        self.assertEqual(login_response.status_code, 200)
        self.assertEqual(logout_response.status_code, 200)
        self.assertIn("encerrada", logout_response.json()["message"])
        self.assertIn(SESSION_COOKIE_NAME, logout_response.headers["set-cookie"])
        self.assertIn("Max-Age=0", logout_response.headers["set-cookie"])
        self.assertEqual(current_response.status_code, 401)

    def test_logout_without_session_is_controlled(self) -> None:
        with TestClient(self.app) as client:
            response = client.post("/auth/logout")

        self.assertEqual(response.status_code, 200)
        self.assertIn("encerrada", response.json()["message"])

    def test_me_rejects_tampered_session(self) -> None:
        with TestClient(self.app) as client:
            client.cookies.set(SESSION_COOKIE_NAME, "payload.assinatura-adulterada")
            response = client.get("/auth/me")

        self.assertEqual(response.status_code, 401)
        self.assertIn("Sessão inválida", response.json()["detail"])

    def test_me_rejects_expired_session(self) -> None:
        account = self._create_account()
        app = create_app(
            database_dsn=self.cluster.dsn,
            session_secret="test-session-secret",
            session_ttl_seconds=-1,
            password_recovery_sender=InMemoryPasswordRecoveryMessageSender(),
        )
        token = SignedSessionService("test-session-secret").create_session_token(
            account.user_id
        )

        with TestClient(app) as client:
            client.cookies.set(SESSION_COOKIE_NAME, token)
            response = client.get("/auth/me")

        self.assertEqual(response.status_code, 401)
        self.assertIn("Sessão expirada", response.json()["detail"])

    def test_login_cookie_secure_policy_can_be_enabled_by_configuration(self) -> None:
        account = self._create_account()
        app = create_app(
            database_dsn=self.cluster.dsn,
            session_secret="test-session-secret",
            session_cookie_secure=True,
            password_recovery_sender=InMemoryPasswordRecoveryMessageSender(),
        )

        with TestClient(app) as client:
            response = client.post(
                "/auth/login",
                json={
                    "email": account.email,
                    "plain_password": "SenhaLoginSegura123",
                },
            )

        self.assertEqual(response.status_code, 200)
        self.assertIn("secure", response.headers["set-cookie"].lower())

    def test_non_local_environment_requires_configured_session_secret(self) -> None:
        with patch.dict(
            "os.environ",
            {"SGI_ENVIRONMENT": "production"},
            clear=True,
        ):
            with self.assertRaises(RuntimeError):
                get_session_secret()

    def test_password_recovery_request_is_neutral_for_existing_and_unknown_email(self) -> None:
        account = self._create_account()

        with TestClient(self.app) as client:
            existing_response = client.post(
                "/auth/password-recovery/request",
                json={"email": account.email.upper()},
            )
            unknown_response = client.post(
                "/auth/password-recovery/request",
                json={"email": f"nao.existe.{uuid4().hex}@id.uff.br"},
            )

        self.assertEqual(existing_response.status_code, 200)
        self.assertEqual(unknown_response.status_code, 200)
        self.assertEqual(
            existing_response.json(),
            {"message": PASSWORD_RECOVERY_RESPONSE_MESSAGE},
        )
        self.assertEqual(existing_response.json(), unknown_response.json())
        self.assertEqual(len(self.recovery_sender.messages), 1)
        self.assertEqual(self.recovery_sender.messages[0].recipient_email, account.email)

    def test_password_recovery_request_keeps_neutral_response_when_sender_fails(self) -> None:
        account = self._create_account()
        app = create_app(
            database_dsn=self.cluster.dsn,
            session_secret="test-session-secret",
            password_recovery_sender=FailingPasswordRecoveryMessageSender(),
        )

        with TestClient(app) as client:
            response = client.post(
                "/auth/password-recovery/request",
                json={"email": account.email},
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"message": PASSWORD_RECOVERY_RESPONSE_MESSAGE})

    def test_password_recovery_reset_updates_hash_without_opening_session(self) -> None:
        account = self._create_account()
        old_hash = account.password_hash

        with TestClient(self.app) as client:
            client.post(
                "/auth/password-recovery/request",
                json={"email": account.email},
            )
            raw_token = self._last_recovery_token()
            response = client.post(
                "/auth/password-recovery/reset",
                json={
                    "token": raw_token,
                    "plain_password": "NovaSenhaSegura123",
                },
            )

            old_password_response = client.post(
                "/auth/login",
                json={
                    "email": account.email,
                    "plain_password": "SenhaLoginSegura123",
                },
            )
            new_password_response = client.post(
                "/auth/login",
                json={
                    "email": account.email,
                    "plain_password": "NovaSenhaSegura123",
                },
            )

        self.assertEqual(response.status_code, 200)
        self.assertNotIn("set-cookie", response.headers)
        self.assertNotIn("plain_password", response.json())
        self.assertNotIn("password_hash", response.json())
        persisted_account = self.repository.get(account.user_id)
        self.assertIsNotNone(persisted_account)
        assert persisted_account is not None
        self.assertNotEqual(persisted_account.password_hash, old_hash)
        self.assertNotEqual(persisted_account.password_hash, "NovaSenhaSegura123")
        self.assertTrue(persisted_account.password_hash.startswith("scrypt$"))
        self.assertEqual(old_password_response.status_code, 401)
        self.assertEqual(new_password_response.status_code, 200)

    def test_password_recovery_token_is_not_persisted_in_plain_text(self) -> None:
        account = self._create_account()

        with TestClient(self.app) as client:
            response = client.post(
                "/auth/password-recovery/request",
                json={"email": account.email},
            )

        raw_token = self._last_recovery_token()
        recovery_record = self.repository.get_password_recovery_token_by_hash(
            hash_password_recovery_token(raw_token)
        )

        self.assertEqual(response.status_code, 200)
        self.assertNotIn(raw_token, str(response.json()))
        self.assertIsNotNone(recovery_record)
        assert recovery_record is not None
        self.assertNotEqual(recovery_record.token_hash, raw_token)
        self.assertEqual(recovery_record.user_id, account.user_id)

    def test_password_recovery_rejects_reused_token(self) -> None:
        account = self._create_account()

        with TestClient(self.app) as client:
            client.post(
                "/auth/password-recovery/request",
                json={"email": account.email},
            )
            raw_token = self._last_recovery_token()
            first_response = client.post(
                "/auth/password-recovery/reset",
                json={
                    "token": raw_token,
                    "plain_password": "PrimeiraSenha123",
                },
            )
            second_response = client.post(
                "/auth/password-recovery/reset",
                json={
                    "token": raw_token,
                    "plain_password": "SegundaSenha123",
                },
            )

        self.assertEqual(first_response.status_code, 200)
        self.assertEqual(second_response.status_code, 400)
        self.assertIn("inválida ou expirada", second_response.json()["detail"])

    def test_password_recovery_allows_only_one_concurrent_reset_per_token(self) -> None:
        account = self._create_account()

        with TestClient(self.app) as client:
            client.post(
                "/auth/password-recovery/request",
                json={"email": account.email},
            )
            raw_token = self._last_recovery_token()

        def attempt_reset(new_password: str) -> bool:
            repository = PostgresUserAccountRepository(self.cluster.dsn)
            service = PasswordRecoveryService(
                account_repository=repository,
                token_repository=repository,
                message_sender=InMemoryPasswordRecoveryMessageSender(),
                public_base_url="http://localhost:3000",
            )
            try:
                service.reset_password(
                    ResetPasswordCommand(
                        token=raw_token,
                        plain_password=new_password,
                    )
                )
            except InvalidPasswordRecoveryTokenError:
                return False
            return True

        passwords = ["SenhaConcorrenteA123", "SenhaConcorrenteB123"]
        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(attempt_reset, passwords))

        self.assertEqual(results.count(True), 1)
        self.assertEqual(results.count(False), 1)

        with TestClient(self.app) as client:
            login_responses = [
                client.post(
                    "/auth/login",
                    json={
                        "email": account.email,
                        "plain_password": password,
                    },
                )
                for password in passwords
            ]

        self.assertEqual(
            sum(response.status_code == 200 for response in login_responses),
            1,
        )

    def test_password_recovery_request_is_neutral_for_inactive_account(self) -> None:
        account = self._create_account()
        account.status = AccountStatus.INATIVA
        account.active = False
        self.repository.save(account)

        with TestClient(self.app) as client:
            response = client.post(
                "/auth/password-recovery/request",
                json={"email": account.email},
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"message": PASSWORD_RECOVERY_RESPONSE_MESSAGE})
        self.assertEqual(self.recovery_sender.messages, [])

    def test_password_recovery_reset_rejects_account_inactivated_after_request(
        self,
    ) -> None:
        account = self._create_account()
        old_hash = account.password_hash

        with TestClient(self.app) as client:
            client.post(
                "/auth/password-recovery/request",
                json={"email": account.email},
            )
            raw_token = self._last_recovery_token()

            account.status = AccountStatus.INATIVA
            account.active = False
            self.repository.save(account)

            response = client.post(
                "/auth/password-recovery/reset",
                json={
                    "token": raw_token,
                    "plain_password": "NovaSenhaInativa123",
                },
            )

        self.assertEqual(response.status_code, 400)
        self.assertIn("inválida ou expirada", response.json()["detail"])
        persisted_account = self.repository.get(account.user_id)
        self.assertIsNotNone(persisted_account)
        assert persisted_account is not None
        self.assertEqual(persisted_account.password_hash, old_hash)
        recovery_record = self.repository.get_password_recovery_token_by_hash(
            hash_password_recovery_token(raw_token)
        )
        self.assertIsNotNone(recovery_record)
        assert recovery_record is not None
        self.assertIsNone(recovery_record.used_at)

    def test_password_recovery_reset_rolls_back_when_token_consumption_fails(
        self,
    ) -> None:
        account = self._create_account()
        old_hash = account.password_hash

        with TestClient(self.app) as client:
            client.post(
                "/auth/password-recovery/request",
                json={"email": account.email},
            )
            raw_token = self._last_recovery_token()

        self._install_password_recovery_token_update_failure_trigger()
        try:
            service = PasswordRecoveryService(
                account_repository=self.repository,
                token_repository=self.repository,
                message_sender=InMemoryPasswordRecoveryMessageSender(),
                public_base_url="http://localhost:3000",
            )
            with self.assertRaises(psycopg.Error):
                service.reset_password(
                    ResetPasswordCommand(
                        token=raw_token,
                        plain_password="SenhaRollback123",
                    )
                )
        finally:
            self._drop_password_recovery_token_update_failure_trigger()

        persisted_account = self.repository.get(account.user_id)
        self.assertIsNotNone(persisted_account)
        assert persisted_account is not None
        self.assertEqual(persisted_account.password_hash, old_hash)
        recovery_record = self.repository.get_password_recovery_token_by_hash(
            hash_password_recovery_token(raw_token)
        )
        self.assertIsNotNone(recovery_record)
        assert recovery_record is not None
        self.assertIsNone(recovery_record.used_at)

    def test_password_recovery_rejects_tampered_token(self) -> None:
        account = self._create_account()

        with TestClient(self.app) as client:
            client.post(
                "/auth/password-recovery/request",
                json={"email": account.email},
            )
            response = client.post(
                "/auth/password-recovery/reset",
                json={
                    "token": f"{self._last_recovery_token()}adulterado",
                    "plain_password": "NovaSenhaValida123",
                },
            )

        self.assertEqual(response.status_code, 400)
        self.assertIn("inválida ou expirada", response.json()["detail"])

    def test_password_recovery_reset_rejects_password_below_policy_minimum(self) -> None:
        with TestClient(self.app) as client:
            response = client.post(
                "/auth/password-recovery/reset",
                json={
                    "token": "token-qualquer",
                    "plain_password": "curta",
                },
            )

        self.assertEqual(response.status_code, 422)
        self.assertIn("plain_password", str(response.json()))

    def test_password_recovery_rejects_expired_token(self) -> None:
        account = self._create_account()
        sender = InMemoryPasswordRecoveryMessageSender()
        app = create_app(
            database_dsn=self.cluster.dsn,
            session_secret="test-session-secret",
            password_recovery_sender=sender,
            password_recovery_token_ttl_seconds=-1,
        )

        with TestClient(app) as client:
            client.post(
                "/auth/password-recovery/request",
                json={"email": account.email},
            )
            raw_token = self._recovery_token_from_sender(sender)
            response = client.post(
                "/auth/password-recovery/reset",
                json={
                    "token": raw_token,
                    "plain_password": "NovaSenhaValida123",
                },
            )

        self.assertEqual(response.status_code, 400)
        self.assertIn("inválida ou expirada", response.json()["detail"])

    def _last_recovery_token(self) -> str:
        return self._recovery_token_from_sender(self.recovery_sender)

    def _recovery_token_from_sender(
        self,
        sender: InMemoryPasswordRecoveryMessageSender,
    ) -> str:
        self.assertGreater(len(sender.messages), 0)
        parsed_url = urlparse(sender.messages[-1].reset_url)
        values = parse_qs(parsed_url.query).get("token")
        self.assertIsNotNone(values)
        assert values is not None
        self.assertEqual(len(values), 1)
        return values[0]

    def _install_password_recovery_token_update_failure_trigger(self) -> None:
        with psycopg.connect(self.cluster.dsn) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    CREATE OR REPLACE FUNCTION
                        sgi_fail_password_recovery_token_used_at_update()
                    RETURNS trigger AS $$
                    BEGIN
                        RAISE EXCEPTION
                            'simulated password recovery token update failure';
                    END;
                    $$ LANGUAGE plpgsql
                    """
                )
                cursor.execute(
                    """
                    DROP TRIGGER IF EXISTS
                        sgi_fail_password_recovery_token_used_at_update_trigger
                    ON sgi_password_recovery_tokens
                    """
                )
                cursor.execute(
                    """
                    CREATE TRIGGER
                        sgi_fail_password_recovery_token_used_at_update_trigger
                    BEFORE UPDATE OF used_at
                    ON sgi_password_recovery_tokens
                    FOR EACH ROW
                    WHEN (OLD.used_at IS NULL AND NEW.used_at IS NOT NULL)
                    EXECUTE FUNCTION
                        sgi_fail_password_recovery_token_used_at_update()
                    """
                )
            connection.commit()

    def _drop_password_recovery_token_update_failure_trigger(self) -> None:
        with psycopg.connect(self.cluster.dsn) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    DROP TRIGGER IF EXISTS
                        sgi_fail_password_recovery_token_used_at_update_trigger
                    ON sgi_password_recovery_tokens
                    """
                )
                cursor.execute(
                    """
                    DROP FUNCTION IF EXISTS
                        sgi_fail_password_recovery_token_used_at_update()
                    """
                )
            connection.commit()


if __name__ == "__main__":
    unittest.main()
