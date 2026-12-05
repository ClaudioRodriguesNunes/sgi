from __future__ import annotations

import unittest
from uuid import uuid4

import psycopg
from fastapi.testclient import TestClient

from backend.app.api.accounts import PUBLIC_REGISTRATION_FAILURE_DETAIL
from backend.app.domain.accounts import AccountStatus, DuplicateEmailError, UserAccount, UserProfile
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


class DurableLocalIdentityTests(unittest.TestCase):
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

    def test_persists_local_identity_beyond_immediate_memory_cycle(self) -> None:
        service = self.identity_service

        created_account = service.create_local_identity(
            CreateLocalIdentityCommand(
                name="Marina Teixeira",
                email="marina.teixeira@id.uff.br",
                plain_password="SenhaPersistida123",
                profile=UserProfile.ALUNO,
            )
        )

        fresh_repository = PostgresUserAccountRepository(self.cluster.dsn)
        persisted_account = fresh_repository.get(created_account.user_id)

        self.assertIsNotNone(persisted_account)
        assert persisted_account is not None
        self.assertEqual(persisted_account.user_id, created_account.user_id)
        self.assertEqual(persisted_account.status, AccountStatus.ATIVA)
        self.assertTrue(persisted_account.active)
        self.assertEqual(persisted_account.profile, UserProfile.ALUNO)
        self.assertNotEqual(
            persisted_account.password_hash,
            "SenhaPersistida123",
        )
        self.assertTrue(persisted_account.password_hash.startswith("scrypt$"))

        with psycopg.connect(self.cluster.dsn) as connection:
            grants = connection.execute(
                """
                SELECT capability
                FROM sgi_user_capability_grants
                WHERE user_id = %s AND active
                ORDER BY capability
                """,
                (created_account.user_id,),
            ).fetchall()
        self.assertEqual(
            [row[0] for row in grants],
            [
                "SUBMIT_OWN_CERTIFICATES",
                "VIEW_DASHBOARDS",
                "VIEW_OPERATIONAL_REPORTS",
            ],
        )

    def test_privileged_provisioning_requires_actor_and_audit_service(self) -> None:
        missing_actor_email = "admin.sem.ator@example.org"
        with self.assertRaisesRegex(RuntimeError, "Audit actor is required"):
            self.identity_service.create_local_identity(
                CreateLocalIdentityCommand(
                    name="Admin Sem Ator",
                    email=missing_actor_email,
                    plain_password="SenhaAdminSemAtor123",
                    profile=UserProfile.ADMINISTRADOR,
                )
            )
        self.assertIsNone(self.repository.get_by_email(missing_actor_email))

        missing_service_email = "validador.sem.auditoria@example.org"
        service_without_audit = LocalIdentityService(repository=self.repository)
        with self.assertRaisesRegex(RuntimeError, "Audit service is required"):
            service_without_audit.create_local_identity(
                CreateLocalIdentityCommand(
                    name="Validador Sem Auditoria",
                    email=missing_service_email,
                    plain_password="SenhaValidadorSemAuditoria123",
                    profile=UserProfile.VALIDADOR,
                ),
                audit_actor=AuditActor.system(),
            )
        self.assertIsNone(self.repository.get_by_email(missing_service_email))

    def test_route_contract_keeps_sensitive_data_out_of_response(self) -> None:
        app = create_app(database_dsn=self.cluster.dsn)

        with TestClient(app) as client:
            response = client.post(
                "/accounts/local-identity",
                json={
                    "name": "Bruno Rocha",
                    "email": "bruno.rocha@id.uff.br",
                    "plain_password": "SenhaApiValida456",
                },
            )

        self.assertEqual(response.status_code, 201)
        payload = response.json()
        self.assertEqual(payload["status"], "ATIVA")
        self.assertTrue(payload["active"])
        self.assertEqual(payload["profile"], "ALUNO")
        self.assertNotIn("plain_password", payload)
        self.assertNotIn("password_hash", payload)

        fresh_repository = PostgresUserAccountRepository(self.cluster.dsn)
        persisted_account = fresh_repository.get(payload["user_id"])

        self.assertIsNotNone(persisted_account)
        assert persisted_account is not None
        self.assertEqual(persisted_account.email, "bruno.rocha@id.uff.br")
        self.assertEqual(persisted_account.profile, UserProfile.ALUNO)
        self.assertEqual(persisted_account.status, AccountStatus.ATIVA)
        self.assertTrue(persisted_account.active)
        self.assertNotEqual(persisted_account.password_hash, "SenhaApiValida456")
        self.assertTrue(persisted_account.password_hash.startswith("scrypt$"))

        with psycopg.connect(self.cluster.dsn) as connection:
            grants = connection.execute(
                """
                SELECT capability
                FROM sgi_user_capability_grants
                WHERE user_id = %s AND active
                ORDER BY capability
                """,
                (payload["user_id"],),
            ).fetchall()
            self.assertEqual(
                [row[0] for row in grants],
                [
                    "SUBMIT_OWN_CERTIFICATES",
                    "VIEW_DASHBOARDS",
                    "VIEW_OPERATIONAL_REPORTS",
                ],
            )
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT event_type, channel, title, message, related_entity_type
                    FROM sgi_notification_events
                    WHERE recipient_user_id = %s
                    """,
                    (payload["user_id"],),
                )
                row = cursor.fetchone()

        # A conta permanece pendente até o token ser consumido; não se materializa
        # a notificação legada e semanticamente incorreta "Cadastro confirmado".
        self.assertIsNone(row)

    def test_route_rejects_email_outside_institutional_domain(self) -> None:
        app = create_app(database_dsn=self.cluster.dsn)

        with TestClient(app) as client:
            response = client.post(
                "/accounts/local-identity",
                json={
                    "name": "Aluno Sem Dominio",
                    "email": "aluno@example.com",
                    "plain_password": "SenhaDominioValida123",
                },
            )

        self.assertEqual(response.status_code, 400)
        self.assertIn("id.uff.br", response.json()["detail"])

    def test_route_rejects_password_below_policy_minimum(self) -> None:
        app = create_app(database_dsn=self.cluster.dsn)

        with TestClient(app) as client:
            response = client.post(
                "/accounts/local-identity",
                json={
                    "name": "Senha Curta",
                    "email": "senha.curta.api@id.uff.br",
                    "plain_password": "curta",
                },
            )

        self.assertEqual(response.status_code, 422)
        self.assertIn("plain_password", str(response.json()))

    def test_public_route_masks_duplicate_email(self) -> None:
        app = create_app(database_dsn=self.cluster.dsn)

        with TestClient(app) as client:
            first_response = client.post(
                "/accounts/local-identity",
                json={
                    "name": "Primeira Conta",
                    "email": "email.unico@id.uff.br",
                    "plain_password": "SenhaUnicaValida123",
                },
            )
            duplicate_response = client.post(
                "/accounts/local-identity",
                json={
                    "name": "Segunda Conta",
                    "email": "EMAIL.UNICO@id.uff.br",
                    "plain_password": "OutraSenhaUnica123",
                },
            )

        self.assertEqual(first_response.status_code, 201)
        self.assertEqual(duplicate_response.status_code, 400)
        duplicate_payload = duplicate_response.json()
        self.assertEqual(
            duplicate_payload,
            {"detail": PUBLIC_REGISTRATION_FAILURE_DETAIL},
        )
        public_response_text = str(duplicate_payload).lower()
        for sensitive_fragment in (
            "já está cadastrado",
            "ja esta cadastrado",
            "conta existente",
            "usuário existente",
            "usuario existente",
            "e-mail em uso",
            "email em uso",
        ):
            self.assertNotIn(sensitive_fragment, public_response_text)

        persisted_account = self.repository.get_by_email("email.unico@id.uff.br")
        self.assertIsNotNone(persisted_account)
        assert persisted_account is not None
        self.assertEqual(persisted_account.user_id, first_response.json()["user_id"])
        with psycopg.connect(self.cluster.dsn) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT COUNT(*)
                    FROM sgi_user_accounts
                    WHERE email = %s
                    """,
                    ("email.unico@id.uff.br",),
                )
                duplicate_count = cursor.fetchone()[0]
        self.assertEqual(duplicate_count, 1)

    def test_persistence_layer_rejects_duplicate_email_without_service_precheck(self) -> None:
        first_account = UserAccount.start_pre_registration(
            name="Conta Persistida",
            email="persistencia.unica@id.uff.br",
        )
        first_account.assign_profile(UserProfile.ALUNO)
        first_account.store_password_hash("scrypt$hash1")
        first_account.activate()
        self.repository.save(first_account)

        duplicate_account = UserAccount.start_pre_registration(
            name="Conta Duplicada",
            email="PERSISTENCIA.UNICA@id.uff.br",
        )
        duplicate_account.assign_profile(UserProfile.ALUNO)
        duplicate_account.store_password_hash("scrypt$hash2")
        duplicate_account.activate()

        with self.assertRaises(DuplicateEmailError):
            self.repository.save(duplicate_account)

    def test_route_rejects_public_registration_for_privileged_profile(self) -> None:
        app = create_app(database_dsn=self.cluster.dsn)

        with TestClient(app) as client:
            response = client.post(
                "/accounts/local-identity",
                json={
                    "name": "Validador Publico",
                    "email": "validador.publico@id.uff.br",
                    "plain_password": "SenhaPublicaValida123",
                    "profile": "VALIDADOR",
                },
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn("contas de aluno", response.json()["detail"])

    def test_route_rejects_prohibited_identity_capabilities(self) -> None:
        app = create_app(database_dsn=self.cluster.dsn)

        with TestClient(app) as client:
            response = client.post(
                "/accounts/local-identity",
                json={
                    "name": "Clara Souza",
                    "email": "clara.souza@id.uff.br",
                    "plain_password": "SenhaBloqueada789",
                    "profile": "ALUNO",
                    "request_magic_link": True,
                },
            )

        self.assertEqual(response.status_code, 400)
        self.assertIn("Magic link", response.json()["detail"])

    def test_admin_route_creates_validator_with_non_institutional_email(self) -> None:
        app = create_app(database_dsn=self.cluster.dsn)
        service = self.identity_service
        admin = service.create_local_identity(
            CreateLocalIdentityCommand(
                name="Admin Responsavel",
                email="admin.responsavel@example.org",
                plain_password="SenhaAdminValida123",
                profile=UserProfile.ADMINISTRADOR,
            ),
            audit_actor=AuditActor.system(),
            initial_capabilities=(Capability.MANAGE_USERS_AND_DELEGATIONS,),
        )

        with TestClient(app) as client:
            login_response = client.post(
                "/auth/login",
                json={
                    "email": admin.email,
                    "plain_password": "SenhaAdminValida123",
                },
            )
            response = client.post(
                "/accounts/admin/local-identity",
                json={
                    "name": "Validador Externo",
                    "email": "validador.externo@parceiro.org",
                    "plain_password": "SenhaValidadorForte123",
                    "profile": "VALIDADOR",
                },
            )

        self.assertEqual(login_response.status_code, 200)
        self.assertEqual(response.status_code, 201)
        payload = response.json()
        self.assertEqual(payload["profile"], "VALIDADOR")
        self.assertEqual(payload["email"], "validador.externo@parceiro.org")

        with psycopg.connect(self.cluster.dsn) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT actor_kind, actor_user_id, action_type, detail
                    FROM sgi_audit_events
                    WHERE action_type = 'PRIVILEGED_ACCOUNT_PROVISIONED'
                      AND detail LIKE %s
                    """,
                    (f"%user_id={payload['user_id']};%",),
                )
                audit_rows = cursor.fetchall()

        self.assertEqual(
            audit_rows,
            [
                (
                    "USER",
                    admin.user_id,
                    "PRIVILEGED_ACCOUNT_PROVISIONED",
                    (
                        f"entity=user_account;user_id={payload['user_id']};"
                        "profile=VALIDADOR;operation=PROVISIONED"
                    ),
                )
            ],
        )

    def test_admin_route_creates_administrator_with_non_institutional_email(
        self,
    ) -> None:
        app = create_app(database_dsn=self.cluster.dsn)
        service = self.identity_service
        admin = service.create_local_identity(
            CreateLocalIdentityCommand(
                name="Admin Responsavel",
                email="admin.responsavel.adm@example.org",
                plain_password="SenhaAdminValida123",
                profile=UserProfile.ADMINISTRADOR,
            ),
            audit_actor=AuditActor.system(),
            initial_capabilities=(Capability.MANAGE_USERS_AND_DELEGATIONS,),
        )

        with TestClient(app) as client:
            login_response = client.post(
                "/auth/login",
                json={
                    "email": admin.email,
                    "plain_password": "SenhaAdminValida123",
                },
            )
            response = client.post(
                "/accounts/admin/local-identity",
                json={
                    "name": "Novo Administrador",
                    "email": "novo.admin@parceiro.org",
                    "plain_password": "SenhaNovoAdmin123",
                    "profile": "ADMINISTRADOR",
                },
            )

        self.assertEqual(login_response.status_code, 200)
        self.assertEqual(response.status_code, 201)
        payload = response.json()
        self.assertEqual(payload["profile"], "ADMINISTRADOR")
        self.assertEqual(payload["email"], "novo.admin@parceiro.org")

    def test_admin_route_rejects_non_admin_session(self) -> None:
        app = create_app(database_dsn=self.cluster.dsn)
        service = self.identity_service
        student = service.create_local_identity(
            CreateLocalIdentityCommand(
                name="Aluno Comum",
                email="aluno.comum@id.uff.br",
                plain_password="SenhaAlunoComum123",
                profile=UserProfile.ALUNO,
            )
        )
        # This fixture bypasses the public registration flow; make its identity
        # proof explicit so the test remains focused on admin authorization.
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
                (student.user_id, student.email),
            )
            connection.commit()

        with TestClient(app) as client:
            login_response = client.post(
                "/auth/login",
                json={
                    "email": student.email,
                    "plain_password": "SenhaAlunoComum123",
                },
            )
            response = client.post(
                "/accounts/admin/local-identity",
                json={
                    "name": "Validador Bloqueado",
                    "email": "validador.bloqueado@parceiro.org",
                    "plain_password": "SenhaValidadorForte123",
                    "profile": "VALIDADOR",
                },
            )

        self.assertEqual(login_response.status_code, 200)
        self.assertEqual(response.status_code, 403)
        self.assertIn("administrador", response.json()["detail"].lower())

    def test_admin_route_rejects_validator_session(self) -> None:
        app = create_app(database_dsn=self.cluster.dsn)
        service = self.identity_service
        validator = service.create_local_identity(
            CreateLocalIdentityCommand(
                name="Validador Sem Permissao",
                email="validador.sem.permissao@example.org",
                plain_password="SenhaValidador123",
                profile=UserProfile.VALIDADOR,
            ),
            audit_actor=AuditActor.system(),
        )

        with TestClient(app) as client:
            login_response = client.post(
                "/auth/login",
                json={
                    "email": validator.email,
                    "plain_password": "SenhaValidador123",
                },
            )
            response = client.post(
                "/accounts/admin/local-identity",
                json={
                    "name": "Admin Bloqueado",
                    "email": "admin.bloqueado@parceiro.org",
                    "plain_password": "SenhaAdminBloqueado123",
                    "profile": "ADMINISTRADOR",
                },
            )

        self.assertEqual(login_response.status_code, 200)
        self.assertEqual(response.status_code, 403)
        self.assertIn("administrador", response.json()["detail"].lower())

    def test_admin_route_rejects_invalid_email_for_privileged_profile(self) -> None:
        app = create_app(database_dsn=self.cluster.dsn)
        service = self.identity_service
        admin = service.create_local_identity(
            CreateLocalIdentityCommand(
                name="Admin Responsavel",
                email="admin.responsavel.email@example.org",
                plain_password="SenhaAdminValida123",
                profile=UserProfile.ADMINISTRADOR,
            ),
            audit_actor=AuditActor.system(),
            initial_capabilities=(Capability.MANAGE_USERS_AND_DELEGATIONS,),
        )

        with TestClient(app) as client:
            login_response = client.post(
                "/auth/login",
                json={
                    "email": admin.email,
                    "plain_password": "SenhaAdminValida123",
                },
            )
            response = client.post(
                "/accounts/admin/local-identity",
                json={
                    "name": "Validador Email Invalido",
                    "email": "email-invalido",
                    "plain_password": "SenhaValidadorForte123",
                    "profile": "VALIDADOR",
                },
            )

        self.assertEqual(login_response.status_code, 200)
        self.assertEqual(response.status_code, 400)
        self.assertIn("endereço válido", response.json()["detail"])

    def test_admin_route_rejects_student_profile_creation(self) -> None:
        app = create_app(database_dsn=self.cluster.dsn)
        service = self.identity_service
        admin = service.create_local_identity(
            CreateLocalIdentityCommand(
                name="Admin Responsavel",
                email="admin.responsavel2@example.org",
                plain_password="SenhaAdminValida123",
                profile=UserProfile.ADMINISTRADOR,
            ),
            audit_actor=AuditActor.system(),
            initial_capabilities=(Capability.MANAGE_USERS_AND_DELEGATIONS,),
        )

        with TestClient(app) as client:
            client.post(
                "/auth/login",
                json={
                    "email": admin.email,
                    "plain_password": "SenhaAdminValida123",
                },
            )
            response = client.post(
                "/accounts/admin/local-identity",
                json={
                    "name": "Aluno Via Admin",
                    "email": "aluno.via.admin@id.uff.br",
                    "plain_password": "SenhaAlunoAdmin123",
                    "profile": "ALUNO",
                },
            )

        self.assertEqual(response.status_code, 400)
        self.assertIn("validador ou administrador", response.json()["detail"])

    def test_admin_lists_only_minimal_privileged_accounts_with_optional_filter(
        self,
    ) -> None:
        app = create_app(database_dsn=self.cluster.dsn)
        service = self.identity_service
        suffix = uuid4().hex
        admin_email = f"admin.listagem.{suffix}@example.org"
        validator_email = f"validadora.listada.{suffix}@example.org"
        student_email = f"fora.da.lista.{suffix}@id.uff.br"
        admin = service.create_local_identity(
            CreateLocalIdentityCommand(
                name="Admin da Listagem",
                email=admin_email,
                plain_password="SenhaAdminLista123",
                profile=UserProfile.ADMINISTRADOR,
            ),
            audit_actor=AuditActor.system(),
            initial_capabilities=(Capability.MANAGE_USERS_AND_DELEGATIONS,),
        )
        service.create_local_identity(
            CreateLocalIdentityCommand(
                name="Validadora Listada",
                email=validator_email,
                plain_password="SenhaValidadoraLista123",
                profile=UserProfile.VALIDADOR,
            ),
            audit_actor=AuditActor.system(),
        )
        service.create_local_identity(
            CreateLocalIdentityCommand(
                name="Aluno Fora da Lista",
                email=student_email,
                plain_password="SenhaAlunoLista123",
                profile=UserProfile.ALUNO,
            )
        )

        with TestClient(app) as client:
            login_response = client.post(
                "/auth/login",
                json={
                    "email": admin.email,
                    "plain_password": "SenhaAdminLista123",
                },
            )
            all_response = client.get("/accounts/admin/privileged-identities")
            validators_response = client.get(
                "/accounts/admin/privileged-identities?profile=VALIDADOR"
            )

        self.assertEqual(login_response.status_code, 200)
        self.assertEqual(all_response.status_code, 200)
        self.assertEqual(validators_response.status_code, 200)
        all_payload = all_response.json()
        listed_emails = {account["email"] for account in all_payload}
        self.assertIn(admin_email, listed_emails)
        self.assertIn(validator_email, listed_emails)
        self.assertNotIn(student_email, listed_emails)
        for account in all_payload:
            self.assertEqual(
                set(account),
                {"user_id", "name", "email", "profile", "status", "active"},
            )
        self.assertEqual(
            {account["profile"] for account in validators_response.json()},
            {"VALIDADOR"},
        )
        self.assertNotIn("password", str(all_payload).lower())
        self.assertNotIn("hash", str(all_payload).lower())

    def test_privileged_account_list_rejects_unauthenticated_and_non_admin(
        self,
    ) -> None:
        app = create_app(database_dsn=self.cluster.dsn)
        suffix = uuid4().hex
        validator = self.identity_service.create_local_identity(
            CreateLocalIdentityCommand(
                name="Validador sem Listagem",
                email=f"validador.sem.listagem.{suffix}@example.org",
                plain_password="SenhaSemListagem123",
                profile=UserProfile.VALIDADOR,
            ),
            audit_actor=AuditActor.system(),
        )

        with TestClient(app) as client:
            unauthenticated_response = client.get(
                "/accounts/admin/privileged-identities"
            )
            client.post(
                "/auth/login",
                json={
                    "email": validator.email,
                    "plain_password": "SenhaSemListagem123",
                },
            )
            validator_response = client.get(
                "/accounts/admin/privileged-identities"
            )

        self.assertEqual(unauthenticated_response.status_code, 401)
        self.assertEqual(validator_response.status_code, 403)

    def test_privileged_account_list_rejects_student_profile_filter(self) -> None:
        app = create_app(database_dsn=self.cluster.dsn)
        suffix = uuid4().hex
        admin = self.identity_service.create_local_identity(
            CreateLocalIdentityCommand(
                name="Admin Filtro",
                email=f"admin.filtro.{suffix}@example.org",
                plain_password="SenhaAdminFiltro123",
                profile=UserProfile.ADMINISTRADOR,
            ),
            audit_actor=AuditActor.system(),
            initial_capabilities=(Capability.MANAGE_USERS_AND_DELEGATIONS,),
        )

        with TestClient(app) as client:
            client.post(
                "/auth/login",
                json={
                    "email": admin.email,
                    "plain_password": "SenhaAdminFiltro123",
                },
            )
            response = client.get(
                "/accounts/admin/privileged-identities?profile=ALUNO"
            )

        self.assertEqual(response.status_code, 400)
        self.assertIn("VALIDADOR ou ADMINISTRADOR", response.json()["detail"])


if __name__ == "__main__":
    unittest.main()
