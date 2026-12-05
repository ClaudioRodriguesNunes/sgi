from __future__ import annotations

import unittest

from backend.app.domain.certificates import (
    CertificateDocenteStatus,
    CertificateInstitutionalStatus,
    calculate_certificate_base_hour_contribution,
)


class CertificateBaseHourContributionTests(unittest.TestCase):
    def test_validated_certificate_counts_homologated_hours_as_approved(self) -> None:
        contribution = calculate_certificate_base_hour_contribution(
            docente_status=CertificateDocenteStatus.VALIDADO,
            institutional_status=(
                CertificateInstitutionalStatus.SEM_ENCAMINHAMENTO_INSTITUCIONAL
            ),
            declared_hours=12,
            homologated_hours=10,
        )

        self.assertEqual(contribution.declared_hours, 12)
        self.assertEqual(contribution.approved_hours, 10)
        self.assertEqual(contribution.awaiting_confirmation_hours, 0)
        self.assertEqual(contribution.confirmed_hours, 0)
        self.assertEqual(contribution.refused_hours, 0)

    def test_partially_validated_certificate_counts_only_homologated_hours(
        self,
    ) -> None:
        contribution = calculate_certificate_base_hour_contribution(
            docente_status=CertificateDocenteStatus.VALIDADO_PARCIAL,
            institutional_status=(
                CertificateInstitutionalStatus.CONFIRMADO_ACADEMICAMENTE
            ),
            declared_hours=20,
            homologated_hours=7,
        )

        self.assertEqual(contribution.declared_hours, 20)
        self.assertEqual(contribution.approved_hours, 7)
        self.assertEqual(contribution.awaiting_confirmation_hours, 0)
        self.assertEqual(contribution.confirmed_hours, 7)
        self.assertEqual(contribution.refused_hours, 0)

    def test_validated_certificate_awaiting_institutional_confirmation_is_not_confirmed(
        self,
    ) -> None:
        for institutional_status in (
            CertificateInstitutionalStatus.ENCAMINHADO_PARA_TRAMITACAO,
            CertificateInstitutionalStatus.AGUARDANDO_CONFIRMACAO_IDUFF,
        ):
            with self.subTest(institutional_status=institutional_status):
                contribution = calculate_certificate_base_hour_contribution(
                    docente_status=CertificateDocenteStatus.VALIDADO,
                    institutional_status=institutional_status,
                    declared_hours=8,
                    homologated_hours=8,
                )

                self.assertEqual(contribution.approved_hours, 8)
                self.assertEqual(contribution.awaiting_confirmation_hours, 8)
                self.assertEqual(contribution.confirmed_hours, 0)

    def test_non_valid_docente_statuses_do_not_generate_valid_hours(self) -> None:
        non_valid_statuses = (
            CertificateDocenteStatus.SUBMETIDO,
            CertificateDocenteStatus.EM_ANALISE,
            CertificateDocenteStatus.DEVOLVIDO_PARA_CORRECAO,
            CertificateDocenteStatus.RECUSADO,
            CertificateDocenteStatus.DUPLICADO,
            CertificateDocenteStatus.REDUNDANTE,
            CertificateDocenteStatus.ARQUIVADO,
        )

        for docente_status in non_valid_statuses:
            with self.subTest(docente_status=docente_status):
                contribution = calculate_certificate_base_hour_contribution(
                    docente_status=docente_status,
                    institutional_status=(
                        CertificateInstitutionalStatus.CONFIRMADO_ACADEMICAMENTE
                    ),
                    declared_hours=9,
                    homologated_hours=9,
                )

                self.assertEqual(contribution.declared_hours, 9)
                self.assertEqual(contribution.approved_hours, 0)
                self.assertEqual(contribution.awaiting_confirmation_hours, 0)
                self.assertEqual(contribution.confirmed_hours, 0)

    def test_closed_negative_statuses_remain_visible_as_refused_hours(self) -> None:
        refused_statuses = (
            CertificateDocenteStatus.RECUSADO,
            CertificateDocenteStatus.DUPLICADO,
            CertificateDocenteStatus.REDUNDANTE,
            CertificateDocenteStatus.ARQUIVADO,
        )

        for docente_status in refused_statuses:
            with self.subTest(docente_status=docente_status):
                contribution = calculate_certificate_base_hour_contribution(
                    docente_status=docente_status,
                    institutional_status=(
                        CertificateInstitutionalStatus.SEM_ENCAMINHAMENTO_INSTITUCIONAL
                    ),
                    declared_hours=6,
                    homologated_hours=0,
                )

                self.assertEqual(contribution.refused_hours, 6)

    def test_validated_certificate_without_homologated_hours_counts_zero(self) -> None:
        contribution = calculate_certificate_base_hour_contribution(
            docente_status=CertificateDocenteStatus.VALIDADO,
            institutional_status=(
                CertificateInstitutionalStatus.CONFIRMADO_ACADEMICAMENTE
            ),
            declared_hours=14,
            homologated_hours=0,
        )

        self.assertEqual(contribution.declared_hours, 14)
        self.assertEqual(contribution.approved_hours, 0)
        self.assertEqual(contribution.confirmed_hours, 0)


if __name__ == "__main__":
    unittest.main()
