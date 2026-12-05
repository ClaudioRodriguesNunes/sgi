import unittest

from backend.app.domain.certificates import (
    CertificateDocenteStatus,
    CertificateDraftLifecycle,
    draft_mutation_permissions,
)


class CertificateDraftPolicyTests(unittest.TestCase):
    def test_draft_is_editable_but_not_withdrawable_before_submission(self) -> None:
        self.assertEqual(draft_mutation_permissions(lifecycle=CertificateDraftLifecycle.DRAFT, submitted_status=None), (True, False))

    def test_correction_is_editable_and_withdrawable(self) -> None:
        self.assertEqual(draft_mutation_permissions(lifecycle=CertificateDraftLifecycle.CORRECTION, submitted_status=CertificateDocenteStatus.DEVOLVIDO_PARA_CORRECAO), (True, True))

    def test_final_and_ambiguous_states_are_default_deny(self) -> None:
        for status in (CertificateDocenteStatus.VALIDADO, CertificateDocenteStatus.VALIDADO_PARCIAL, CertificateDocenteStatus.RECUSADO, CertificateDocenteStatus.DUPLICADO, CertificateDocenteStatus.REDUNDANTE, CertificateDocenteStatus.ARQUIVADO):
            self.assertEqual(draft_mutation_permissions(lifecycle=CertificateDraftLifecycle.SUBMITTED, submitted_status=status), (False, False))


if __name__ == "__main__":
    unittest.main()
