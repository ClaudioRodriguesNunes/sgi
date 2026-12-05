from __future__ import annotations

import unittest

from backend.app.domain.accounts import AccountStatus, DuplicateEmailError, UserProfile
from backend.app.domain.audit import AuditActor, AuditEvent
from backend.app.domain.authorization import Capability
from backend.app.domain.security import PasswordPolicyError
from backend.app.infrastructure.repositories import InMemoryUserAccountRepository
from backend.app.services.audit import AuditService
from backend.app.services.local_identity import (
    CreateLocalIdentityCommand,
    InvalidEmailError,
    InvalidInstitutionalEmailError,
    LocalIdentityService,
    UnsupportedIdentityCapabilityError,
)


class AuditCapableInMemoryUserAccountRepository(InMemoryUserAccountRepository):
    def __init__(self) -> None:
        super().__init__()
        self.audit_events: list[AuditEvent] = []

    def save(
        self,
        account,
        *,
        audit_event=None,
        additional_audit_events=(),
        initial_capabilities: tuple[Capability, ...] = (),
    ):
        persisted = super().save(
            account,
            initial_capabilities=initial_capabilities,
        )
        if audit_event is not None:
            self.audit_events.append(audit_event)
        self.audit_events.extend(additional_audit_events)
        return persisted

    def append_event(self, event: AuditEvent) -> AuditEvent:
        self.audit_events.append(event)
        return event


class LocalIdentityServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.repository = AuditCapableInMemoryUserAccountRepository()
        self.service = LocalIdentityService(
            repository=self.repository,
            audit_service=AuditService(repository=self.repository),
        )

    def test_creates_local_identity_with_secure_hash(self) -> None:
        account = self.service.create_local_identity(
            CreateLocalIdentityCommand(
                name="Maria da Silva",
                email="maria@id.uff.br",
                plain_password="SenhaSeguraValida123",
                profile=UserProfile.ALUNO,
            )
        )

        self.assertIsNotNone(account.password_hash)
        self.assertNotEqual(account.password_hash, "SenhaSeguraValida123")
        self.assertTrue(account.password_hash.startswith("scrypt$"))
        self.assertEqual(
            self.repository.list_active_capabilities(account.user_id),
            frozenset(
                {
                    Capability.SUBMIT_OWN_CERTIFICATES,
                    Capability.VIEW_DASHBOARDS,
                    Capability.VIEW_OPERATIONAL_REPORTS,
                }
            ),
        )

    def test_never_persists_plain_password(self) -> None:
        account = self.service.create_local_identity(
            CreateLocalIdentityCommand(
                name="Jose Ribeiro",
                email="jose@id.uff.br",
                plain_password="OutraSenhaValida456",
                profile=UserProfile.VALIDADOR,
            ),
            audit_actor=AuditActor.system(),
        )

        stored_account = self.repository.get(account.user_id)
        self.assertIsNotNone(stored_account)
        self.assertNotEqual(stored_account.password_hash, "OutraSenhaValida456")

    def test_activates_account_for_future_local_authentication(self) -> None:
        account = self.service.create_local_identity(
            CreateLocalIdentityCommand(
                name="Ana Costa",
                email="ana@id.uff.br",
                plain_password="SenhaForteValida789",
                profile=UserProfile.ADMINISTRADOR,
            ),
            audit_actor=AuditActor.system(),
        )

        self.assertEqual(account.status, AccountStatus.ATIVA)
        self.assertTrue(account.active)
        self.assertTrue(account.is_ready_for_local_authentication())

    def test_associates_account_to_profile(self) -> None:
        account = self.service.create_local_identity(
            CreateLocalIdentityCommand(
                name="Paulo Mendes",
                email="paulo@id.uff.br",
                plain_password="SenhaPerfilValida321",
                profile=UserProfile.VALIDADOR,
            ),
            audit_actor=AuditActor.system(),
        )

        self.assertEqual(account.profile, UserProfile.VALIDADOR)
        self.assertEqual(
            self.repository.list_active_capabilities(account.user_id),
            frozenset(
                {
                    Capability.VALIDATE_CERTIFICATES,
                    Capability.MANAGE_INSTITUTIONAL_FOLLOWUP,
                    Capability.PARAMETERIZE_COURSE_RULES,
                    Capability.PUBLISH_COURSE_RULES,
                    Capability.MANAGE_COURSES_AND_GRADES,
                    Capability.VIEW_OPERATIONAL_REPORTS,
                    Capability.VIEW_DASHBOARDS,
                }
            ),
        )

    def test_rejects_magic_link_mfa_and_external_directory_requests(self) -> None:
        with self.assertRaises(UnsupportedIdentityCapabilityError):
            self.service.create_local_identity(
                CreateLocalIdentityCommand(
                    name="Clara Nunes",
                    email="clara@id.uff.br",
                    plain_password="SenhaLocalValida654",
                    profile=UserProfile.ALUNO,
                    request_magic_link=True,
                )
            )

        with self.assertRaises(UnsupportedIdentityCapabilityError):
            self.service.create_local_identity(
                CreateLocalIdentityCommand(
                    name="Clara Nunes",
                    email="clara@id.uff.br",
                    plain_password="SenhaLocalValida654",
                    profile=UserProfile.ALUNO,
                    request_mfa=True,
                )
            )

        with self.assertRaises(UnsupportedIdentityCapabilityError):
            self.service.create_local_identity(
                CreateLocalIdentityCommand(
                    name="Clara Nunes",
                    email="clara@id.uff.br",
                    plain_password="SenhaLocalValida654",
                    profile=UserProfile.ALUNO,
                    external_directory_name="idUFF",
                )
            )

    def test_hash_is_compatible_with_future_local_authentication(self) -> None:
        account = self.service.create_local_identity(
            CreateLocalIdentityCommand(
                name="Renata Alves",
                email="renata@id.uff.br",
                plain_password="SenhaCompativel987",
                profile=UserProfile.ALUNO,
            )
        )

        self.assertTrue(
            self.service.verify_local_password(
                "SenhaCompativel987",
                account.password_hash,
            )
        )

    def test_rejects_email_outside_institutional_domain(self) -> None:
        with self.assertRaises(InvalidInstitutionalEmailError):
            self.service.create_local_identity(
                CreateLocalIdentityCommand(
                    name="Aluno Sem Dominio",
                    email="aluno@example.com",
                    plain_password="SenhaDominioValida123",
                    profile=UserProfile.ALUNO,
                )
            )

    def test_allows_non_institutional_email_for_privileged_profiles(self) -> None:
        admin = self.service.create_local_identity(
            CreateLocalIdentityCommand(
                name="Admin Local",
                email="admin.local@example.org",
                plain_password="SenhaAdminValida123",
                profile=UserProfile.ADMINISTRADOR,
            ),
            audit_actor=AuditActor.system(),
        )
        validator = self.service.create_local_identity(
            CreateLocalIdentityCommand(
                name="Validador Local",
                email="validador.local@externo.edu",
                plain_password="SenhaValidador123",
                profile=UserProfile.VALIDADOR,
            ),
            audit_actor=AuditActor.system(),
        )

        self.assertEqual(admin.email, "admin.local@example.org")
        self.assertEqual(validator.email, "validador.local@externo.edu")

    def test_rejects_invalid_generic_email_for_privileged_profiles(self) -> None:
        with self.assertRaises(InvalidEmailError):
            self.service.create_local_identity(
                CreateLocalIdentityCommand(
                    name="Admin Sem Email Valido",
                    email="invalido",
                    plain_password="SenhaAdminValida123",
                    profile=UserProfile.ADMINISTRADOR,
                )
            )

    def test_rejects_duplicate_email(self) -> None:
        self.service.create_local_identity(
            CreateLocalIdentityCommand(
                name="Primeiro Aluno",
                email="duplicado@id.uff.br",
                plain_password="SenhaDuplicada123",
                profile=UserProfile.ALUNO,
            )
        )

        with self.assertRaises(DuplicateEmailError):
            self.service.create_local_identity(
                CreateLocalIdentityCommand(
                    name="Segundo Aluno",
                    email="DUPLICADO@id.uff.br",
                    plain_password="OutraSenhaDuplicada123",
                    profile=UserProfile.ALUNO,
                )
            )

    def test_rejects_password_below_policy_minimum(self) -> None:
        with self.assertRaises(PasswordPolicyError):
            self.service.create_local_identity(
                CreateLocalIdentityCommand(
                    name="Senha Curta",
                    email="senha.curta@id.uff.br",
                    plain_password="curta",
                    profile=UserProfile.ALUNO,
                )
            )


if __name__ == "__main__":
    unittest.main()
