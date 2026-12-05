from __future__ import annotations

from datetime import UTC, datetime
import unittest
from unittest.mock import Mock, call

from backend.app.domain.accounts import AccountStatus, UserAccount, UserProfile
from backend.app.domain.academic import InvalidAcademicProfileError
from backend.app.domain.authorization import Capability
from backend.app.domain.certificates import InvalidCertificateMetadataError
from backend.app.services.certificate_metadata import (
    CertificateMetadataService,
    StudentCertificateAuthorizationError,
)
from backend.app.services.curricular_context import CurricularContextService


def _student_account(user_id: str = "student-a") -> UserAccount:
    now = datetime.now(UTC)
    return UserAccount(
        user_id=user_id,
        name="Student A",
        email=f"{user_id}@example.test",
        profile=UserProfile.ALUNO,
        password_hash="hash-present",
        status=AccountStatus.ATIVA,
        active=True,
        created_at=now,
        updated_at=now,
    )


class StudentOwnershipAuthorizationTests(unittest.TestCase):
    def test_missing_submit_capability_denies_before_repository_or_storage(self) -> None:
        """V1-H044/RNF-011/AU: profile alone is not a certificate grant."""
        repository = Mock()
        audit_service = Mock()
        evidence_storage = Mock()
        capability_repository = Mock()
        capability_repository.list_active_capabilities.return_value = frozenset()
        account = _student_account()

        service = CertificateMetadataService(
            repository=repository,
            evidence_storage=evidence_storage,
            max_upload_bytes=128,
            audit_service=audit_service,
            current_capability_repository=capability_repository,
        )

        with self.assertRaises(StudentCertificateAuthorizationError):
            service.attach_file_for_student(
                account,
                metadata_id="metadata-b",
                original_filename="foreign.pdf",
                content=b"%PDF-1.4\ncontent",
                content_type="application/pdf",
            )

        repository.assert_not_called()
        evidence_storage.store.assert_not_called()
        audit_service.record_event.assert_called_once()

    def test_foreign_and_unknown_metadata_use_owner_query_and_same_denial(self) -> None:
        """V1-H044/RNF-011/SE: foreign and absent IDs are not enumerable."""
        repository = Mock()
        repository.get_certificate_metadata_draft_for_student.return_value = None
        audit_service = Mock()
        evidence_storage = Mock()
        capability_repository = Mock()
        capability_repository.list_active_capabilities.return_value = frozenset(
            {Capability.SUBMIT_OWN_CERTIFICATES}
        )
        account = _student_account()
        errors: list[str] = []

        service = CertificateMetadataService(
            repository=repository,
            evidence_storage=evidence_storage,
            max_upload_bytes=128,
            audit_service=audit_service,
            current_capability_repository=capability_repository,
        )
        for metadata_id in ("metadata-owned-by-b", "metadata-unknown"):
            with self.assertRaises(InvalidCertificateMetadataError) as caught:
                service.attach_file_for_student(
                    account,
                    metadata_id=metadata_id,
                    original_filename="unprocessed.pdf",
                    content=b"not parsed after denial",
                    content_type="application/pdf",
                )
            errors.append(str(caught.exception))

        self.assertEqual(errors[0], errors[1])
        self.assertEqual(
            repository.get_certificate_metadata_draft_for_student.call_args_list,
            [
                call("metadata-owned-by-b", account.user_id),
                call("metadata-unknown", account.user_id),
            ],
        )
        (
            repository
            .get_certificate_file_reference_by_metadata_id_for_student
            .assert_not_called()
        )
        repository.save_certificate_file_reference.assert_not_called()
        evidence_storage.store.assert_not_called()
        self.assertEqual(audit_service.record_event.call_count, 2)

    def test_missing_dashboard_capability_denies_before_any_query(self) -> None:
        """V1-H044/RNF-012/AU: VIEW_DASHBOARDS is explicit and fail-closed."""
        repository = Mock()
        audit_service = Mock()
        capability_repository = Mock()
        capability_repository.list_active_capabilities.return_value = frozenset()
        service = CurricularContextService(
            repository,
            audit_service=audit_service,
            current_capability_repository=capability_repository,
        )

        with self.assertRaises(InvalidAcademicProfileError):
            service.get_dashboard_summary_for_student(_student_account())

        repository.assert_not_called()
        audit_service.record_event.assert_called_once()

    def test_missing_submit_capability_denies_history_before_query(self) -> None:
        """V1-H044/RNF-012/AU: certificate history does not rely on profile alone."""
        repository = Mock()
        capability_repository = Mock()
        capability_repository.list_active_capabilities.return_value = frozenset()
        service = CertificateMetadataService(
            repository=repository,
            evidence_storage=Mock(),
            max_upload_bytes=128,
            current_capability_repository=capability_repository,
        )

        with self.assertRaises(StudentCertificateAuthorizationError):
            service.list_submitted_certificates_for_student(_student_account())

        repository.assert_not_called()


if __name__ == "__main__":
    unittest.main()
