from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
import hmac
import unittest
from uuid import uuid4

import psycopg
from psycopg.rows import dict_row
from fastapi.testclient import TestClient

from backend.app.domain.accounts import UserProfile
from backend.app.infrastructure.repositories import PostgresUserAccountRepository
from backend.app.main import create_app
from backend.app.services.identity_confirmation import (
    ConfirmationState,
    IdentityConfirmationService,
    InMemoryIdentityConfirmationSender,
)
from backend.app.services.local_identity import CreateLocalIdentityCommand, LocalIdentityService
from backend.tests.migration_support import apply_migrations
from backend.tests.postgres_support import PostgresTestCluster


class IdentityConfirmationPostgresTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.cluster = PostgresTestCluster.start()
        apply_migrations(cls.cluster.dsn)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.cluster.stop()

    def setUp(self) -> None:
        self.environment_id = f"test-{uuid4()}"
        self.sender = InMemoryIdentityConfirmationSender()
        self.service = IdentityConfirmationService(
            self.cluster.dsn,
            self.sender,
            environment_id=self.environment_id,
            release_identity="test-release",
            origin_secret="test-origin-secret",
        )

    def _new_student(self, email: str):
        return self.service.register_student(
            name="Aluno de Teste",
            email=email,
            plain_password="SenhaTesteSegura123",
        )

    def test_origin_resolution_uses_direct_peer_without_a_trusted_proxy(self) -> None:
        service = IdentityConfirmationService(
            "unused",
            self.sender,
            environment_id="origin-direct",
            release_identity="test-release",
            origin_secret="test-origin-secret",
        )
        self.assertEqual(
            service.resolve_origin(
                direct_ip="198.51.100.10",
                forwarded_for="203.0.113.10",
            ),
            "198.51.100.10",
        )

    def test_origin_resolution_accepts_first_untrusted_ipv4_after_trusted_chain(self) -> None:
        service = IdentityConfirmationService(
            "unused",
            self.sender,
            environment_id="origin-chain",
            release_identity="test-release",
            origin_secret="test-origin-secret",
            trusted_proxy_addresses=frozenset({"127.0.0.1", "10.0.0.2", "10.0.0.3"}),
        )
        self.assertEqual(
            service.resolve_origin(
                direct_ip="127.0.0.1",
                forwarded_for="198.51.100.10, 10.0.0.2, 10.0.0.3",
            ),
            "198.51.100.10",
        )

    def test_origin_resolution_rejects_forged_leftmost_header_value(self) -> None:
        service = IdentityConfirmationService(
            "unused",
            self.sender,
            environment_id="origin-forged",
            release_identity="test-release",
            origin_secret="test-origin-secret",
            trusted_proxy_addresses=frozenset({"127.0.0.1"}),
        )
        self.assertEqual(
            service.resolve_origin(
                direct_ip="127.0.0.1",
                forwarded_for="203.0.113.99, 198.51.100.10",
            ),
            "198.51.100.10",
        )

    def test_origin_resolution_falls_back_for_missing_or_invalid_chain(self) -> None:
        service = IdentityConfirmationService(
            "unused",
            self.sender,
            environment_id="origin-fallback",
            release_identity="test-release",
            origin_secret="test-origin-secret",
            trusted_proxy_addresses=frozenset({"127.0.0.1"}),
        )
        self.assertEqual(
            service.resolve_origin(direct_ip="127.0.0.1", forwarded_for=None),
            "127.0.0.1",
        )
        self.assertEqual(
            service.resolve_origin(
                direct_ip="127.0.0.1",
                forwarded_for="198.51.100.10, not-an-ip",
            ),
            "127.0.0.1",
        )
        self.assertEqual(
            service.resolve_origin(
                direct_ip="127.0.0.1",
                forwarded_for="10.0.0.2",
            ),
            "10.0.0.2",
        )

    def test_origin_resolution_supports_ipv6(self) -> None:
        service = IdentityConfirmationService(
            "unused",
            self.sender,
            environment_id="origin-ipv6",
            release_identity="test-release",
            origin_secret="test-origin-secret",
            trusted_proxy_addresses=frozenset({"::1", "2001:db8::2"}),
        )
        self.assertEqual(
            service.resolve_origin(
                direct_ip="0:0:0:0:0:0:0:1",
                forwarded_for="2001:db8::7, 2001:0db8:0:0:0:0:0:2",
            ),
            "2001:db8::7",
        )

    def test_cutover_is_idempotent_and_does_not_reclassify_post_cutover_account(self) -> None:
        repository = PostgresUserAccountRepository(self.cluster.dsn)
        legacy = LocalIdentityService(repository).create_local_identity(
            CreateLocalIdentityCommand(
                name="Legado",
                email=f"legado-{uuid4().hex}@id.uff.br",
                plain_password="SenhaLegada123",
                profile=UserProfile.ALUNO,
            )
        )
        self.service.activate_legacy_cutover("first")
        first = self.service.authentication_decision(legacy)
        self.service.activate_legacy_cutover("second")
        new_account = self._new_student(f"novo-{uuid4().hex}@id.uff.br")

        with psycopg.connect(self.cluster.dsn, row_factory=dict_row) as connection:
            ledgers = connection.execute(
                "SELECT * FROM sgi_identity_activations WHERE environment_id=%s",
                (self.environment_id,),
            ).fetchall()

        self.assertEqual(len(ledgers), 1)
        self.assertEqual(first.state, ConfirmationState.DESCONHECIDO)
        self.assertTrue(first.eligible)
        self.assertEqual(
            self.service.authentication_decision(new_account).state,
            ConfirmationState.PENDENTE,
        )

    def test_new_account_requires_confirmation_and_token_is_single_use(self) -> None:
        self.service.activate_legacy_cutover("registration")
        account = self._new_student(f"pendente-{uuid4().hex}@id.uff.br")
        token = self.sender.deliveries[-1]["token"]

        self.assertFalse(self.service.authentication_decision(account).eligible)
        self.assertTrue(self.service.confirm(token=token, origin="127.0.0.1"))
        self.assertFalse(self.service.confirm(token=token, origin="127.0.0.1"))
        decision = self.service.authentication_decision(account)
        self.assertTrue(decision.eligible)
        self.assertEqual(decision.state, ConfirmationState.CONFIRMADO)
        self.assertEqual(decision.identity_version, 2)

    def test_two_concurrent_consumptions_have_only_one_success(self) -> None:
        self.service.activate_legacy_cutover("concurrency")
        self._new_student(f"corrida-{uuid4().hex}@id.uff.br")
        token = self.sender.deliveries[-1]["token"]
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: self.service.confirm(token=token, origin="127.0.0.2"), range(2)))
        self.assertEqual(results.count(True), 1)
        self.assertEqual(results.count(False), 1)

    def test_fifth_associated_invalid_token_blocks_challenge(self) -> None:
        self.service.activate_legacy_cutover("attempts")
        self._new_student(f"tentativas-{uuid4().hex}@id.uff.br")
        token = self.sender.deliveries[-1]["token"]
        challenge_id, _ = token.split(".", 1)
        for _ in range(5):
            self.assertFalse(
                self.service.confirm(
                    token=f"{challenge_id}.segredo-incorreto",
                    origin="127.0.0.3",
                )
            )
        with psycopg.connect(self.cluster.dsn, row_factory=dict_row) as connection:
            row = connection.execute(
                "SELECT status,invalid_attempts FROM sgi_identity_challenges WHERE challenge_id=%s",
                (challenge_id,),
            ).fetchone()
        self.assertEqual(row["status"], "BLOQUEADO_POR_TENTATIVAS")
        self.assertEqual(row["invalid_attempts"], 5)

    def test_email_is_immutable_in_postgresql(self) -> None:
        self.service.activate_legacy_cutover("immutable")
        account = self._new_student(f"imutavel-{uuid4().hex}@id.uff.br")
        with self.assertRaises(psycopg.errors.CheckViolation):
            with psycopg.connect(self.cluster.dsn) as connection:
                connection.execute(
                    "UPDATE sgi_user_accounts SET email=%s WHERE user_id=%s",
                    (f"outro-{uuid4().hex}@id.uff.br", account.user_id),
                )

    def test_internal_contract_fails_closed_and_returns_no_challenge_data(self) -> None:
        self.service.activate_legacy_cutover("contract")
        account = self._new_student(f"contrato-{uuid4().hex}@id.uff.br")
        result = self.service.query_contract(
            contract_version="1.0",
            account_id=account.user_id,
            normalized_email=account.email,
        )
        self.assertEqual(result.confirmation_state, ConfirmationState.PENDENTE)
        self.assertEqual(result.identity_version, 1)
        self.assertFalse(hasattr(result, "token"))

    def test_public_api_blocks_login_until_confirmation(self) -> None:
        environment_id = f"api-{uuid4()}"
        sender = InMemoryIdentityConfirmationSender()
        app = create_app(
            database_dsn=self.cluster.dsn,
            session_secret="identity-api-session-secret",
            identity_confirmation_sender=sender,
            identity_environment_id=environment_id,
            identity_release_id="api-test-release",
        )
        email = f"api-{uuid4().hex}@id.uff.br"
        with TestClient(app) as client:
            created = client.post(
                "/accounts/local-identity",
                json={
                    "name": "Aluno API",
                    "email": email,
                    "plain_password": "SenhaApiSegura123",
                },
            )
            blocked = client.post(
                "/auth/login",
                json={"email": email, "plain_password": "SenhaApiSegura123"},
            )
            token = sender.deliveries[-1]["token"]
            confirmed = client.post(
                "/accounts/confirmation/confirm",
                json={"token": token},
            )
            authenticated = client.post(
                "/auth/login",
                json={"email": email, "plain_password": "SenhaApiSegura123"},
            )

        self.assertEqual(created.status_code, 201)
        self.assertEqual(blocked.status_code, 401)
        self.assertEqual(confirmed.status_code, 200)
        self.assertEqual(authenticated.status_code, 200)

    def test_origin_budget_stops_at_thirty_confirmation_presentations(self) -> None:
        self.service.activate_legacy_cutover("origin-budget")
        for _ in range(31):
            self.assertFalse(self.service.confirm(token="malformed", origin="198.51.100.7"))
        origin_hash = hmac.new(
            b"test-origin-secret", b"198.51.100.7", hashlib.sha256
        ).hexdigest()
        with psycopg.connect(self.cluster.dsn, row_factory=dict_row) as connection:
            count = connection.execute(
                """SELECT COUNT(*) AS n FROM sgi_identity_origin_events
                   WHERE event_scope='CONFIRMATION' AND origin_hash=%s""",
                (origin_hash,),
            ).fetchone()["n"]
        self.assertEqual(count, 30)

    def test_public_request_budget_is_ten_and_exhaustion_keeps_neutral_response(self) -> None:
        self.service.activate_legacy_cutover("request-origin-budget")
        origin = "198.51.100.8"
        for _ in range(11):
            self.service.request_confirmation(
                email="inexistente-para-rate-limit@id.uff.br",
                origin=origin,
            )
        origin_hash = hmac.new(
            b"test-origin-secret", origin.encode("utf-8"), hashlib.sha256
        ).hexdigest()
        with psycopg.connect(self.cluster.dsn, row_factory=dict_row) as connection:
            count = connection.execute(
                """SELECT COUNT(*) AS n FROM sgi_identity_origin_events
                   WHERE event_scope='PUBLIC_REQUEST' AND origin_hash=%s""",
                (origin_hash,),
            ).fetchone()["n"]
        self.assertEqual(count, 10)

    def test_legacy_cookie_is_rejected_when_collective_window_ends(self) -> None:
        repository = PostgresUserAccountRepository(self.cluster.dsn)
        legacy = LocalIdentityService(repository).create_local_identity(
            CreateLocalIdentityCommand(
                name="Legado com sessão",
                email=f"sessao-{uuid4().hex}@id.uff.br",
                plain_password="SenhaLegada123",
                profile=UserProfile.ALUNO,
            )
        )
        environment_id = f"session-{uuid4()}"
        app = create_app(
            database_dsn=self.cluster.dsn,
            session_secret="legacy-session-secret",
            identity_confirmation_sender=InMemoryIdentityConfirmationSender(),
            identity_environment_id=environment_id,
            identity_release_id="session-test-release",
        )
        with TestClient(app) as client:
            login = client.post(
                "/auth/login",
                json={"email": legacy.email, "plain_password": "SenhaLegada123"},
            )
            self.assertEqual(login.status_code, 200)
            with psycopg.connect(self.cluster.dsn) as connection:
                connection.execute(
                    """UPDATE sgi_identity_activations
                       SET t0_legacy=CURRENT_TIMESTAMP-INTERVAL '24 hours',
                           legacy_ends_at=CURRENT_TIMESTAMP
                       WHERE environment_id=%s""",
                    (environment_id,),
                )
                connection.commit()
            after_cutoff = client.get("/auth/me")
        self.assertEqual(after_cutoff.status_code, 401)


if __name__ == "__main__":
    unittest.main()
