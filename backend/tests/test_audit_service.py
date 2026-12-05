from __future__ import annotations

from dataclasses import fields
from datetime import UTC, datetime, timedelta, timezone
import unittest
from uuid import uuid4

import psycopg

from backend.app.domain.accounts import UserProfile
from backend.app.domain.audit import (
    AuditActor,
    AuditActorKind,
    AuditEvent,
    InvalidAuditEventError,
)
from backend.app.infrastructure.academic_repositories import PostgresAcademicRepository
from backend.app.infrastructure.audit_repositories import PostgresAuditEventRepository
from backend.app.infrastructure.repositories import PostgresUserAccountRepository
from backend.app.services.audit import (
    AuditEventWriter,
    AuditService,
    RecordAuditEventCommand,
)
from backend.app.services.local_identity import (
    CreateLocalIdentityCommand,
    LocalIdentityService,
)
from backend.app.services.validator_scope import (
    AssignValidatorCourseCommand,
    ValidatorCourseScopeService,
)
from backend.tests.postgres_support import PostgresTestCluster
from backend.tests.migration_support import apply_migrations, reset_reference_seed


class RecordingAuditRepository:
    def __init__(self) -> None:
        self.events: list[AuditEvent] = []

    def append_event(self, event: AuditEvent) -> AuditEvent:
        self.events.append(event)
        return event


class FailingAuditRepository:
    def append_event(self, event: AuditEvent) -> AuditEvent:
        raise RuntimeError("audit persistence failed")


class FailingTransactionalAuditWriter:
    def append_event_in_transaction(self, event, connection):
        raise RuntimeError("transactional audit persistence failed")


class AuditServiceUnitTests(unittest.TestCase):
    def setUp(self) -> None:
        self.repository = RecordingAuditRepository()
        self.fixed_time = datetime(
            2026,
            8,
            6,
            9,
            30,
            tzinfo=timezone(timedelta(hours=-3)),
        )
        self.service = AuditService(
            repository=self.repository,
            clock=lambda: self.fixed_time,
            event_id_factory=lambda: "audit-event-unit",
        )

    def test_represents_user_and_system_actors_without_ambiguity(self) -> None:
        user_actor = AuditActor.user(" user-123 ")
        system_actor = AuditActor.system()

        self.assertEqual(user_actor.kind, AuditActorKind.USER)
        self.assertEqual(user_actor.user_id, "user-123")
        self.assertEqual(system_actor.kind, AuditActorKind.SYSTEM)
        self.assertIsNone(system_actor.user_id)

        with self.assertRaises(InvalidAuditEventError):
            AuditActor(kind=AuditActorKind.USER, user_id=None)
        with self.assertRaises(InvalidAuditEventError):
            AuditActor(kind=AuditActorKind.SYSTEM, user_id="user-123")

    def test_rejects_empty_malformed_or_oversized_action_type(self) -> None:
        for action_type in ("", "   ", "lower_case", "A" * 81, "INVALID-TYPE"):
            with self.subTest(action_type=action_type):
                with self.assertRaises(InvalidAuditEventError):
                    self.service.record_event(
                        RecordAuditEventCommand(
                            actor=AuditActor.system(),
                            action_type=action_type,
                            detail="Acao minima para teste.",
                        )
                    )

    def test_rejects_empty_oversized_or_non_textual_detail(self) -> None:
        invalid_details: tuple[object, ...] = (
            "",
            "   ",
            "D" * 501,
            {"password": "segredo", "request": "payload integral"},
        )

        for detail in invalid_details:
            with self.subTest(detail_type=type(detail).__name__):
                with self.assertRaises(InvalidAuditEventError):
                    self.service.record_event(
                        RecordAuditEventCommand(
                            actor=AuditActor.system(),
                            action_type="SYSTEM_TEST_EVENT",
                            detail=detail,  # type: ignore[arg-type]
                        )
                    )

        self.assertEqual(self.repository.events, [])

    def test_generates_timezone_aware_utc_timestamp_in_backend(self) -> None:
        created = self.service.record_event(
            RecordAuditEventCommand(
                actor=AuditActor.system(),
                action_type="SYSTEM_TEST_EVENT",
                detail="  Evento   criado pelo backend.  ",
            )
        )

        self.assertEqual(created.event_id, "audit-event-unit")
        self.assertEqual(created.occurred_at, self.fixed_time.astimezone(UTC))
        self.assertIsNotNone(created.occurred_at.utcoffset())
        self.assertEqual(created.detail, "Evento criado pelo backend.")
        self.assertNotIn(
            "occurred_at",
            {field.name for field in fields(RecordAuditEventCommand)},
        )

    def test_rejects_naive_timestamp_returned_by_backend_clock(self) -> None:
        service = AuditService(
            repository=self.repository,
            clock=lambda: datetime(2026, 8, 6, 12, 30),
        )

        with self.assertRaises(InvalidAuditEventError):
            service.record_event(
                RecordAuditEventCommand(
                    actor=AuditActor.system(),
                    action_type="SYSTEM_TEST_EVENT",
                    detail="Evento com relogio invalido.",
                )
            )

    def test_propagates_persistence_failure_without_returning_success(self) -> None:
        service = AuditService(
            repository=FailingAuditRepository(),
            event_id_factory=lambda: "audit-event-failure",
        )

        with self.assertRaisesRegex(RuntimeError, "audit persistence failed"):
            service.record_event(
                RecordAuditEventCommand(
                    actor=AuditActor.system(),
                    action_type="SYSTEM_TEST_EVENT",
                    detail="Evento cuja persistencia falhara.",
                )
            )

    def test_public_application_contract_has_no_update_or_delete_operation(self) -> None:
        for contract in (AuditEventWriter, AuditService):
            with self.subTest(contract=contract.__name__):
                self.assertFalse(hasattr(contract, "update_event"))
                self.assertFalse(hasattr(contract, "delete_event"))


class PostgresAuditEventRepositoryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.cluster = PostgresTestCluster.start()
        cls.account_repository = PostgresUserAccountRepository(cls.cluster.dsn)
        cls.audit_repository = PostgresAuditEventRepository(cls.cluster.dsn)
        apply_migrations(cls.cluster.dsn)
        cls.identity_service = LocalIdentityService(repository=cls.account_repository)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.cluster.stop()

    def _create_user(self) -> str:
        account = self.identity_service.create_local_identity(
            CreateLocalIdentityCommand(
                name="Usuario Auditoria",
                email=f"auditoria.{uuid4().hex}@id.uff.br",
                plain_password="SenhaAuditoria123",
                profile=UserProfile.ALUNO,
            )
        )
        return account.user_id

    def test_persists_user_event_and_reads_it_through_new_repository(self) -> None:
        user_id = self._create_user()
        fixed_time = datetime(2026, 8, 6, 14, 0, tzinfo=UTC)
        service = AuditService(
            repository=self.audit_repository,
            clock=lambda: fixed_time,
            event_id_factory=lambda: f"audit-user-persisted-{uuid4().hex}",
        )

        created = service.record_event(
            RecordAuditEventCommand(
                actor=AuditActor.user(user_id),
                action_type="USER_TEST_EVENT",
                detail="Usuario realizou acao auditavel minima.",
            )
        )
        fresh_repository = PostgresAuditEventRepository(self.cluster.dsn)
        persisted = fresh_repository.get_event(created.event_id)

        self.assertIsNotNone(persisted)
        assert persisted is not None
        self.assertEqual(persisted, created)
        self.assertEqual(persisted.actor.kind, AuditActorKind.USER)
        self.assertEqual(persisted.actor.user_id, user_id)
        self.assertEqual(persisted.occurred_at, fixed_time)

    def test_preserves_multiple_system_events_without_overwriting(self) -> None:
        service = AuditService(
            repository=self.audit_repository,
            clock=lambda: datetime(2026, 8, 6, 15, 0, tzinfo=UTC),
            event_id_factory=lambda: f"audit-system-{uuid4().hex}",
        )

        first = service.record_event(
            RecordAuditEventCommand(
                actor=AuditActor.system(),
                action_type="SYSTEM_TEST_EVENT",
                detail="Primeira ocorrencia do sistema.",
            )
        )
        second = service.record_event(
            RecordAuditEventCommand(
                actor=AuditActor.system(),
                action_type="SYSTEM_TEST_EVENT",
                detail="Segunda ocorrencia do sistema.",
            )
        )
        fresh_repository = PostgresAuditEventRepository(self.cluster.dsn)

        self.assertEqual(fresh_repository.get_event(first.event_id), first)
        self.assertEqual(fresh_repository.get_event(second.event_id), second)
        self.assertNotEqual(first.event_id, second.event_id)
        self.assertIsNone(first.actor.user_id)
        self.assertIsNone(second.actor.user_id)

    def test_schema_creation_is_reproducible_and_keeps_timezone_column(self) -> None:
        apply_migrations(self.cluster.dsn)

        with psycopg.connect(self.cluster.dsn) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT data_type
                    FROM information_schema.columns
                    WHERE table_schema = 'public'
                      AND table_name = 'sgi_audit_events'
                      AND column_name = 'occurred_at'
                    """
                )
                column = cursor.fetchone()
                cursor.execute(
                    """
                    SELECT delete_rule
                    FROM information_schema.referential_constraints
                    WHERE constraint_schema = 'public'
                      AND constraint_name = 'sgi_audit_events_actor_user_fk'
                    """
                )
                foreign_key = cursor.fetchone()

        self.assertEqual(column, ("timestamp with time zone",))
        self.assertEqual(foreign_key, ("RESTRICT",))

    def test_rejects_missing_user_reference_without_persisting_event(self) -> None:
        service = AuditService(
            repository=self.audit_repository,
            event_id_factory=lambda: "audit-invalid-user-reference",
        )

        with self.assertRaises(psycopg.errors.ForeignKeyViolation):
            service.record_event(
                RecordAuditEventCommand(
                    actor=AuditActor.user("missing-user"),
                    action_type="USER_TEST_EVENT",
                    detail="Evento com referencia de usuario inexistente.",
                )
            )

        fresh_repository = PostgresAuditEventRepository(self.cluster.dsn)
        self.assertIsNone(fresh_repository.get_event("audit-invalid-user-reference"))

    def test_user_deletion_does_not_cascade_to_audit_history(self) -> None:
        user_id = self._create_user()
        event_id = f"audit-restrict-{uuid4().hex}"
        service = AuditService(
            repository=self.audit_repository,
            event_id_factory=lambda: event_id,
        )
        service.record_event(
            RecordAuditEventCommand(
                actor=AuditActor.user(user_id),
                action_type="USER_TEST_EVENT",
                detail="Evento preservado por referencia restritiva.",
            )
        )

        with self.assertRaises(psycopg.errors.ForeignKeyViolation):
            with psycopg.connect(self.cluster.dsn) as connection:
                with connection.cursor() as cursor:
                    cursor.execute(
                        "DELETE FROM sgi_user_accounts WHERE user_id = %s",
                        (user_id,),
                    )

        fresh_repository = PostgresAuditEventRepository(self.cluster.dsn)
        self.assertIsNotNone(fresh_repository.get_event(event_id))

    def test_repository_exposes_only_append_and_minimum_read_operations(self) -> None:
        self.assertTrue(hasattr(self.audit_repository, "append_event"))
        self.assertTrue(hasattr(self.audit_repository, "get_event"))
        self.assertFalse(hasattr(self.audit_repository, "update_event"))
        self.assertFalse(hasattr(self.audit_repository, "delete_event"))

    def test_account_mutation_rolls_back_when_transactional_audit_fails(self) -> None:
        email = f"audit.rollback.account.{uuid4().hex}@example.org"
        repository = PostgresUserAccountRepository(
            self.cluster.dsn,
            audit_event_writer=FailingTransactionalAuditWriter(),
        )
        service = LocalIdentityService(
            repository=repository,
            audit_service=AuditService(repository=self.audit_repository),
        )

        with self.assertRaisesRegex(
            RuntimeError,
            "transactional audit persistence failed",
        ):
            service.create_local_identity(
                CreateLocalIdentityCommand(
                    name="Admin Rollback Auditoria",
                    email=email,
                    plain_password="SenhaRollbackAuditoria123",
                    profile=UserProfile.ADMINISTRADOR,
                ),
                audit_actor=AuditActor.system(),
            )

        self.assertIsNone(repository.get_by_email(email))

    def test_academic_mutation_rolls_back_when_transactional_audit_fails(
        self,
    ) -> None:
        academic_repository = PostgresAcademicRepository(
            self.cluster.dsn,
            audit_event_writer=FailingTransactionalAuditWriter(),
        )
        apply_migrations(self.cluster.dsn)
        reset_reference_seed(self.cluster.dsn)
        account_repository = PostgresUserAccountRepository(
            self.cluster.dsn,
            audit_event_writer=self.audit_repository,
        )
        identity_service = LocalIdentityService(
            repository=account_repository,
            audit_service=AuditService(repository=self.audit_repository),
        )
        admin = identity_service.create_local_identity(
            CreateLocalIdentityCommand(
                name="Admin Atomicidade",
                email=f"audit.atomic.admin.{uuid4().hex}@example.org",
                plain_password="SenhaAtomicidadeAdmin123",
                profile=UserProfile.ADMINISTRADOR,
            ),
            audit_actor=AuditActor.system(),
        )
        validator = identity_service.create_local_identity(
            CreateLocalIdentityCommand(
                name="Validador Atomicidade",
                email=f"audit.atomic.validator.{uuid4().hex}@example.org",
                plain_password="SenhaAtomicidadeValidator123",
                profile=UserProfile.VALIDADOR,
            ),
            audit_actor=AuditActor.system(),
        )
        service = ValidatorCourseScopeService(
            repository=academic_repository,
            account_repository=account_repository,
            audit_service=AuditService(repository=self.audit_repository),
        )

        with self.assertRaisesRegex(
            RuntimeError,
            "transactional audit persistence failed",
        ):
            service.assign_course_to_validator(
                admin,
                AssignValidatorCourseCommand(
                    validator_user_id=validator.user_id,
                    course_id="curso-ciencia-computacao",
                    can_parameterize_rules=False,
                ),
            )

        self.assertIsNone(
            academic_repository.get_validator_course_assignment(
                user_id=validator.user_id,
                course_id="curso-ciencia-computacao",
            )
        )


if __name__ == "__main__":
    unittest.main()
