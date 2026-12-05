from __future__ import annotations

from datetime import UTC, datetime
import unittest
from uuid import uuid4

import psycopg
from fastapi.testclient import TestClient

from backend.app.domain.accounts import UserProfile
from backend.app.domain.audit import AuditActor
from backend.app.domain.academic import CurricularRequirementNature
from backend.app.domain.certificates import (
    CertificateDocenteStatus,
    CertificateInstitutionalStatus,
    SubmittedCertificate,
)
from backend.app.domain.notifications import (
    InvalidNotificationEventError,
    NotificationChannel,
    NotificationEvent,
    NotificationEventType,
)
from backend.app.infrastructure.notification_repositories import (
    PostgresNotificationRepository,
)
from backend.app.infrastructure.audit_repositories import PostgresAuditEventRepository
from backend.app.infrastructure.repositories import PostgresUserAccountRepository
from backend.app.main import create_app
from backend.app.services.local_identity import (
    CreateLocalIdentityCommand,
    LocalIdentityService,
)
from backend.app.services.audit import AuditService
from backend.app.services.notifications import (
    CreateNotificationEventCommand,
    NotificationService,
)
from backend.tests.postgres_support import PostgresTestCluster
from backend.tests.migration_support import apply_migrations
from backend.tests.identity_test_support import retain_active_capabilities


class FailingNotificationRepository:
    def save_notification_event(
        self,
        event: NotificationEvent,
    ) -> NotificationEvent:
        raise RuntimeError("notification persistence failed")

    def list_notification_events_by_recipient(
        self,
        recipient_user_id: str,
    ) -> list[NotificationEvent]:
        return []


class NotificationServiceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.cluster = PostgresTestCluster.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.cluster.stop()

    def setUp(self) -> None:
        self.audit_repository = PostgresAuditEventRepository(self.cluster.dsn)
        self.account_repository = PostgresUserAccountRepository(
            self.cluster.dsn,
            audit_event_writer=self.audit_repository,
        )
        self.notification_repository = PostgresNotificationRepository(self.cluster.dsn)
        apply_migrations(self.cluster.dsn)
        self.identity_service = LocalIdentityService(
            repository=self.account_repository,
            audit_service=AuditService(repository=self.audit_repository),
        )

    def test_creates_internal_notification_event_with_durable_persistence(self) -> None:
        account = self.identity_service.create_local_identity(
            CreateLocalIdentityCommand(
                name="Aluno Notificado",
                email="aluno.notificado@id.uff.br",
                plain_password="SenhaNotificada123",
                profile=UserProfile.ALUNO,
            )
        )
        service = NotificationService(repository=self.notification_repository)

        created_event = service.create_internal_event(
            CreateNotificationEventCommand(
                recipient_user_id=account.user_id,
                event_type=NotificationEventType.WORKLOAD_ALERT,
                title="Carga horária pendente",
                message="Ainda há carga horária a cumprir no SGI.",
                related_entity_type="student_dashboard",
                related_entity_id=account.user_id,
            )
        )

        fresh_repository = PostgresNotificationRepository(self.cluster.dsn)
        persisted_events = fresh_repository.list_notification_events_by_recipient(
            account.user_id
        )

        self.assertEqual(len(persisted_events), 1)
        persisted_event = persisted_events[0]
        self.assertEqual(persisted_event.notification_id, created_event.notification_id)
        self.assertEqual(persisted_event.recipient_user_id, account.user_id)
        self.assertEqual(persisted_event.event_type, NotificationEventType.WORKLOAD_ALERT)
        self.assertEqual(persisted_event.channel, NotificationChannel.INTERNAL)
        self.assertEqual(persisted_event.title, "Carga horária pendente")
        self.assertNotIn("email", persisted_event.message.lower())
        self.assertNotIn("sms", persisted_event.message.lower())
        self.assertNotIn("push", persisted_event.message.lower())

    def test_notifies_assigned_docente_about_submitted_certificate(self) -> None:
        validator = self.identity_service.create_local_identity(
            CreateLocalIdentityCommand(
                name="Docente Notificado",
                email=f"docente.notificado.{uuid4().hex}@id.uff.br",
                plain_password="SenhaDocente123",
                profile=UserProfile.VALIDADOR,
            ),
            audit_actor=AuditActor.system(),
        )
        certificate = SubmittedCertificate(
            certificate_id="certificado-notificacao-docente",
            metadata_id="metadata-notificacao-docente",
            file_id="arquivo-notificacao-docente",
            user_id="aluno-notificacao",
            profile_id="perfil-notificacao",
            course_id="curso-ciencia-computacao",
            grade_id="grade-ciencia-computacao-2023",
            category_id="AC_NOVA_01",
            category_nature=CurricularRequirementNature.AC,
            subtype=None,
            docente_status=CertificateDocenteStatus.SUBMETIDO,
            institutional_status=(
                CertificateInstitutionalStatus.SEM_ENCAMINHAMENTO_INSTITUCIONAL
            ),
            homologated_hours=0,
            submitted_at=datetime.now(UTC),
        )
        service = NotificationService(repository=self.notification_repository)

        event = service.notify_certificate_available_for_docente(
            validator.user_id,
            certificate,
        )

        self.assertEqual(event.recipient_user_id, validator.user_id)
        self.assertEqual(
            event.event_type,
            NotificationEventType.PENDENCIA_VALIDACAO_CRIADA,
        )
        self.assertEqual(event.event_reason, "NOVA_SUBMISSAO")
        self.assertEqual(event.related_entity_id, certificate.certificate_id)
        self.assertIn("fila docente", event.message)

    def test_rejects_notification_without_recipient_or_message(self) -> None:
        service = NotificationService(repository=self.notification_repository)

        with self.assertRaises(InvalidNotificationEventError):
            service.create_internal_event(
                CreateNotificationEventCommand(
                    recipient_user_id=" ",
                    event_type=NotificationEventType.ACCOUNT_CREATED,
                    title="Cadastro confirmado",
                    message="Cadastro criado no SGI.",
                )
            )

        with self.assertRaises(InvalidNotificationEventError):
            service.create_internal_event(
                CreateNotificationEventCommand(
                    recipient_user_id="usuario-1",
                    event_type=NotificationEventType.ACCOUNT_CREATED,
                    title="Cadastro confirmado",
                    message=" ",
                )
            )

    def test_keeps_account_persisted_when_notification_repository_fails(self) -> None:
        notification_service = NotificationService(
            repository=FailingNotificationRepository()
        )
        identity_service = LocalIdentityService(
            repository=self.account_repository,
            notification_service=notification_service,
        )
        email = f"falha.notificacao.{uuid4().hex}@id.uff.br"

        with self.assertRaisesRegex(RuntimeError, "notification persistence failed"):
            identity_service.create_local_identity(
                CreateLocalIdentityCommand(
                    name="Aluno Falha Notificacao",
                    email=email,
                    plain_password="SenhaFalhaTeste123",
                    profile=UserProfile.ALUNO,
                )
            )

        fresh_repository = PostgresUserAccountRepository(self.cluster.dsn)
        persisted_account = fresh_repository.get_by_email(email)

        self.assertIsNotNone(persisted_account)
        assert persisted_account is not None
        self.assertEqual(persisted_account.email, email)
        self.assertEqual(persisted_account.profile, UserProfile.ALUNO)
        self.assertTrue(persisted_account.active)

    def test_rejects_notification_text_and_reference_limits(self) -> None:
        service = NotificationService(repository=self.notification_repository)
        cases = (
            {
                "title": " ",
                "message": "Mensagem válida para a notificação.",
                "related_entity_type": "user_account",
                "related_entity_id": "usuario-1",
            },
            {
                "title": "T" * 121,
                "message": "Mensagem válida para a notificação.",
                "related_entity_type": "user_account",
                "related_entity_id": "usuario-1",
            },
            {
                "title": "Título válido",
                "message": "M" * 501,
                "related_entity_type": "user_account",
                "related_entity_id": "usuario-1",
            },
            {
                "title": "Título válido",
                "message": "Mensagem válida para a notificação.",
                "related_entity_type": " ",
                "related_entity_id": "usuario-1",
            },
            {
                "title": "Título válido",
                "message": "Mensagem válida para a notificação.",
                "related_entity_type": "user_account",
                "related_entity_id": "u" * 121,
            },
        )

        for case in cases:
            with self.subTest(case=case):
                with self.assertRaises(InvalidNotificationEventError):
                    service.create_internal_event(
                        CreateNotificationEventCommand(
                            recipient_user_id="usuario-1",
                            event_type=NotificationEventType.ACCOUNT_CREATED,
                            **case,
                        )
                    )

    def test_lists_only_recipient_events_in_expected_order(self) -> None:
        first_account = self.identity_service.create_local_identity(
            CreateLocalIdentityCommand(
                name="Aluno Ordenacao Um",
                email=f"ordenacao.um.{uuid4().hex}@id.uff.br",
                plain_password="SenhaOrdenacao123",
                profile=UserProfile.ALUNO,
            )
        )
        second_account = self.identity_service.create_local_identity(
            CreateLocalIdentityCommand(
                name="Aluno Ordenacao Dois",
                email=f"ordenacao.dois.{uuid4().hex}@id.uff.br",
                plain_password="SenhaOrdenacao123",
                profile=UserProfile.ALUNO,
            )
        )
        older_event = NotificationEvent(
            notification_id="evento-antigo",
            recipient_user_id=first_account.user_id,
            event_type=NotificationEventType.ACCOUNT_CREATED,
            channel=NotificationChannel.INTERNAL,
            title="Cadastro confirmado",
            message="Cadastro criado no SGI.",
            related_entity_type="user_account",
            related_entity_id=first_account.user_id,
            created_at=datetime(2026, 1, 1, 10, 0, tzinfo=UTC),
        )
        other_recipient_event = NotificationEvent(
            notification_id="evento-outro-destinatario",
            recipient_user_id=second_account.user_id,
            event_type=NotificationEventType.ACCOUNT_CREATED,
            channel=NotificationChannel.INTERNAL,
            title="Cadastro confirmado",
            message="Cadastro criado no SGI.",
            related_entity_type="user_account",
            related_entity_id=second_account.user_id,
            created_at=datetime(2026, 1, 1, 11, 0, tzinfo=UTC),
        )
        newer_event = NotificationEvent(
            notification_id="evento-recente",
            recipient_user_id=first_account.user_id,
            event_type=NotificationEventType.WORKLOAD_ALERT,
            channel=NotificationChannel.INTERNAL,
            title="Carga horária pendente",
            message="Ainda há carga horária a cumprir no SGI.",
            related_entity_type="student_dashboard",
            related_entity_id=first_account.user_id,
            created_at=datetime(2026, 1, 1, 12, 0, tzinfo=UTC),
        )

        for event in (older_event, other_recipient_event, newer_event):
            self.notification_repository.save_notification_event(event)

        service = NotificationService(repository=self.notification_repository)
        listed_events = service.list_for_recipient(first_account.user_id)

        self.assertEqual(
            [event.notification_id for event in listed_events],
            ["evento-recente", "evento-antigo"],
        )
        self.assertTrue(
            all(
                event.recipient_user_id == first_account.user_id
                for event in listed_events
            )
        )

    def test_rejects_notification_for_missing_recipient_user(self) -> None:
        event = NotificationEvent(
            notification_id="evento-sem-destinatario-real",
            recipient_user_id="usuario-inexistente",
            event_type=NotificationEventType.ACCOUNT_CREATED,
            channel=NotificationChannel.INTERNAL,
            title="Cadastro confirmado",
            message="Cadastro criado no SGI.",
            related_entity_type="user_account",
            related_entity_id="usuario-inexistente",
            created_at=datetime(2026, 1, 1, 10, 0, tzinfo=UTC),
        )

        with self.assertRaises(psycopg.errors.ForeignKeyViolation):
            self.notification_repository.save_notification_event(event)

    def test_authenticated_student_lists_only_own_notifications_via_api(self) -> None:
        first_account = self.identity_service.create_local_identity(
            CreateLocalIdentityCommand(
                name="Aluno API Notificacao Um",
                email=f"notificacao.api.um.{uuid4().hex}@id.uff.br",
                plain_password="SenhaNotificacao123",
                profile=UserProfile.ALUNO,
            )
        )
        second_account = self.identity_service.create_local_identity(
            CreateLocalIdentityCommand(
                name="Aluno API Notificacao Dois",
                email=f"notificacao.api.dois.{uuid4().hex}@id.uff.br",
                plain_password="SenhaNotificacao123",
                profile=UserProfile.ALUNO,
            )
        )
        first_event = NotificationEvent(
            notification_id="api-evento-mais-recente",
            recipient_user_id=first_account.user_id,
            event_type=NotificationEventType.CERTIFICATE_SUBMITTED,
            channel=NotificationChannel.INTERNAL,
            title="Certificado enviado",
            message=(
                "Envio recebido pelo SGI. O certificado ficará disponível para "
                "análise docente, sem confirmação automática no IdUFF."
            ),
            related_entity_type="submitted_certificate",
            related_entity_id="certificado-1",
            created_at=datetime(2026, 1, 1, 12, 0, tzinfo=UTC),
        )
        older_event = NotificationEvent(
            notification_id="api-evento-antigo",
            recipient_user_id=first_account.user_id,
            event_type=NotificationEventType.ACCOUNT_CREATED,
            channel=NotificationChannel.INTERNAL,
            title="Cadastro confirmado",
            message="Cadastro criado no SGI.",
            related_entity_type="user_account",
            related_entity_id=first_account.user_id,
            created_at=datetime(2026, 1, 1, 10, 0, tzinfo=UTC),
        )
        other_recipient_event = NotificationEvent(
            notification_id="api-evento-outro-aluno",
            recipient_user_id=second_account.user_id,
            event_type=NotificationEventType.WORKLOAD_ALERT,
            channel=NotificationChannel.INTERNAL,
            title="Carga horária pendente",
            message="Ainda há carga horária a cumprir no SGI.",
            related_entity_type="student_dashboard",
            related_entity_id=second_account.user_id,
            created_at=datetime(2026, 1, 1, 13, 0, tzinfo=UTC),
        )
        for event in (older_event, first_event, other_recipient_event):
            self.notification_repository.save_notification_event(event)

        app = create_app(
            database_dsn=self.cluster.dsn,
            session_secret="test-session-secret",
        )

        with TestClient(app) as client:
            login_response = client.post(
                "/auth/login",
                json={
                    "email": first_account.email,
                    "plain_password": "SenhaNotificacao123",
                },
            )
            response = client.get("/academic/notifications")

        self.assertEqual(login_response.status_code, 200)
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(
            [event["notification_id"] for event in payload],
            ["api-evento-mais-recente", "api-evento-antigo"],
        )
        self.assertEqual(payload[0]["recipient_user_id"], first_account.user_id)
        self.assertNotIn("api-evento-outro-aluno", str(payload))
        self.assertEqual(payload[0]["event_type"], "CERTIFICATE_SUBMITTED")
        self.assertEqual(payload[0]["related_entity_type"], "submitted_certificate")
        self.assertEqual(payload[0]["related_entity_id"], "certificado-1")

    def test_notifications_api_rejects_missing_session(self) -> None:
        app = create_app(
            database_dsn=self.cluster.dsn,
            session_secret="test-session-secret",
        )

        with TestClient(app) as client:
            response = client.get("/academic/notifications")

        self.assertEqual(response.status_code, 401)
        self.assertIn("Sessão", response.json()["detail"])

    def test_notifications_api_rejects_validator_without_capability(self) -> None:
        validator_account = self.identity_service.create_local_identity(
            CreateLocalIdentityCommand(
                name="Validador Notificacao",
                email=f"validador.notificacao.{uuid4().hex}@id.uff.br",
                plain_password="SenhaNotificacao123",
                profile=UserProfile.VALIDADOR,
            ),
            audit_actor=AuditActor.system(),
        )
        retain_active_capabilities(self.cluster.dsn, validator_account)
        app = create_app(
            database_dsn=self.cluster.dsn,
            session_secret="test-session-secret",
        )

        with TestClient(app) as client:
            login_response = client.post(
                "/auth/login",
                json={
                    "email": validator_account.email,
                    "plain_password": "SenhaNotificacao123",
                },
            )
            response = client.get("/academic/notifications")

        self.assertEqual(login_response.status_code, 200)
        self.assertEqual(response.status_code, 403)
        self.assertIn("sem capacidade funcional", response.json()["detail"])


if __name__ == "__main__":
    unittest.main()
