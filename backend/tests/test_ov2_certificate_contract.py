import unittest

from backend.app.domain.certificates import (
    InvalidCertificateMetadataError,
    ProjectCondition,
    ScholarshipCondition,
    validate_project_and_scholarship,
)
from backend.app.domain.notifications import NotificationChannel, NotificationEventType
from backend.app.domain.operations import build_notification_idempotency_key


class Ov2CertificateContractTests(unittest.TestCase):
    def test_project_is_independent_and_required_only_when_declared(self) -> None:
        project, name, scholarship = validate_project_and_scholarship(
            project_condition="COM_PROJETO",
            project_name="  Projeto de Pesquisa SGI  ",
            scholarship_condition="COM_BOLSA",
        )
        self.assertEqual(project, ProjectCondition.COM_PROJETO)
        self.assertEqual(name, "Projeto de Pesquisa SGI")
        self.assertEqual(scholarship, ScholarshipCondition.COM_BOLSA)

        without_project = validate_project_and_scholarship(
            project_condition="SEM_PROJETO",
            project_name=None,
            scholarship_condition="SEM_BOLSA",
        )
        self.assertEqual(without_project[0], ProjectCondition.SEM_PROJETO)
        self.assertIsNone(without_project[1])

        with self.assertRaises(InvalidCertificateMetadataError):
            validate_project_and_scholarship(
                project_condition="COM_PROJETO",
                project_name=" ",
                scholarship_condition="SEM_BOLSA",
            )

        with self.assertRaises(InvalidCertificateMetadataError):
            validate_project_and_scholarship(
                project_condition="SEM_PROJETO",
                project_name="Projeto indevido",
                scholarship_condition="SEM_BOLSA",
            )

    def test_unknown_is_only_accepted_for_historical_preservation(self) -> None:
        with self.assertRaises(InvalidCertificateMetadataError):
            validate_project_and_scholarship(
                project_condition="DESCONHECIDO",
                project_name=None,
                scholarship_condition="DESCONHECIDO",
            )

        historical = validate_project_and_scholarship(
            project_condition="DESCONHECIDO",
            project_name=None,
            scholarship_condition="DESCONHECIDO",
            allow_historical_unknown=True,
        )
        self.assertEqual(historical[0], ProjectCondition.DESCONHECIDO)
        self.assertEqual(historical[2], ScholarshipCondition.DESCONHECIDO)

    def test_each_revision_has_distinct_notification_occurrence(self) -> None:
        first = build_notification_idempotency_key(
            event_type=NotificationEventType.PENDENCIA_VALIDACAO_CRIADA,
            related_entity_id="certificate-1",
            recipient_user_id="validator-1",
            channel=NotificationChannel.INTERNAL,
            discriminator="NOVA_SUBMISSAO:revision-1",
        )
        retry = build_notification_idempotency_key(
            event_type=NotificationEventType.PENDENCIA_VALIDACAO_CRIADA,
            related_entity_id="certificate-1",
            recipient_user_id="validator-1",
            channel=NotificationChannel.INTERNAL,
            discriminator="NOVA_SUBMISSAO:revision-1",
        )
        resubmission = build_notification_idempotency_key(
            event_type=NotificationEventType.PENDENCIA_VALIDACAO_CRIADA,
            related_entity_id="certificate-1",
            recipient_user_id="validator-1",
            channel=NotificationChannel.INTERNAL,
            discriminator="REENVIO:revision-2",
        )
        self.assertEqual(first, retry)
        self.assertNotEqual(first, resubmission)


if __name__ == "__main__":
    unittest.main()
