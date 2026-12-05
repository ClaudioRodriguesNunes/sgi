from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from backend.app.domain.accounts import AccountStatus, UserAccount, UserProfile
from backend.app.domain.academic import CurricularRequirementNature
from backend.app.domain.authorization import Capability
from backend.app.domain.certificates import (
    CertificateFileReference,
    CertificateDraftLifecycle,
    CertificateMetadataDraft,
    CertificateMetadataStatus,
    InvalidValidatorQueueAccessError,
)
from backend.app.infrastructure.evidence_storage import LocalEvidenceStorage
from backend.app.services.certificate_metadata import CertificateMetadataService
from backend.app.services.evidence_storage import (
    EvidenceContent,
    EvidenceIntegrity,
    SHA256_V1,
)


def _account(profile: UserProfile) -> UserAccount:
    now = datetime.now(UTC)
    return UserAccount(
        user_id=f"user-{profile.value.lower()}",
        name="Usuário de teste",
        email=f"{profile.value.lower()}@example.test",
        profile=profile,
        password_hash="hash-present",
        status=AccountStatus.ATIVA,
        active=True,
        created_at=now,
        updated_at=now,
    )


def _draft(account: UserAccount) -> CertificateMetadataDraft:
    now = datetime.now(UTC)
    return CertificateMetadataDraft(
        metadata_id="metadata-1",
        user_id=account.user_id,
        profile_id="profile-1",
        course_id="course-1",
        grade_id="grade-1",
        category_id="category-1",
        category_nature=CurricularRequirementNature.AC,
        subtype=None,
        activity_title="Atividade",
        declared_hours=4,
        realization_month=8,
        realization_year=2026,
        reference_semester="2026.2",
        responsible_institution="UFF",
        proof_type="Certificado",
        status=CertificateMetadataStatus.METADADOS_PREENCHIDOS,
        created_at=now,
        updated_at=now,
        version=1,
        lifecycle_status=CertificateDraftLifecycle.DRAFT,
    )


def _capabilities(*values: Capability) -> Mock:
    repository = Mock()
    repository.list_active_capabilities.return_value = frozenset(values)
    return repository


class CertificateEvidenceServiceTests(unittest.TestCase):
    def test_database_failure_removes_uncommitted_storage_object(self) -> None:
        account = _account(UserProfile.ALUNO)
        repository = Mock()
        repository.get_certificate_metadata_draft_for_student.return_value = _draft(
            account
        )
        repository.get_certificate_file_reference_by_metadata_id_for_student.return_value = None
        repository.save_certificate_file_reference.side_effect = RuntimeError(
            "database failure"
        )
        audit_service = Mock()
        audit_service.prepare_event.return_value = Mock()

        with tempfile.TemporaryDirectory(prefix="sgi_compensation_") as temporary:
            storage = LocalEvidenceStorage(Path(temporary))
            service = CertificateMetadataService(
                repository=repository,
                evidence_storage=storage,
                max_upload_bytes=1024,
                audit_service=audit_service,
                current_capability_repository=_capabilities(
                    Capability.SUBMIT_OWN_CERTIFICATES
                ),
            )

            with self.assertRaisesRegex(RuntimeError, "database failure"):
                service.attach_file_for_student(
                    account,
                    metadata_id="metadata-1",
                    original_filename="evidencia.pdf",
                    content=b"%PDF-1.4\nconteudo",
                    content_type="application/pdf",
                )

            self.assertEqual(list(Path(temporary).rglob("*.bin")), [])
            failure_event = audit_service.record_event.call_args.args[0]
            self.assertEqual(
                failure_event.action_type,
                "CERTIFICATE_EVIDENCE_ACCESS_FAILED",
            )
            self.assertIn("DATABASE_FAILURE_COMPENSATED", failure_event.detail)
            self.assertNotIn("path", failure_event.detail.lower())
            self.assertNotIn("hash", failure_event.detail.lower())

    def test_validator_without_explicit_capability_is_denied_before_repository_and_storage(
        self,
    ) -> None:
        repository = Mock()
        storage = Mock()
        audit_service = Mock()
        service = CertificateMetadataService(
            repository=repository,
            evidence_storage=storage,
            max_upload_bytes=1024,
            audit_service=audit_service,
            current_capability_repository=_capabilities(),
        )

        with self.assertRaises(InvalidValidatorQueueAccessError):
            service.get_validator_certificate_file(
                _account(UserProfile.VALIDADOR),
                certificate_id="certificate-1",
                course_ids=("course-1",),
            )

        repository.get_validator_certificate_file_by_course_ids.assert_not_called()
        storage.read.assert_not_called()
        failure_event = audit_service.record_event.call_args.args[0]
        self.assertIn("reason=CAPABILITY_DENIED", failure_event.detail)

    def test_validator_without_course_scope_is_denied_before_storage(self) -> None:
        repository = Mock()
        storage = Mock()
        service = CertificateMetadataService(
            repository=repository,
            evidence_storage=storage,
            max_upload_bytes=1024,
            audit_service=Mock(),
            current_capability_repository=_capabilities(
                Capability.VALIDATE_CERTIFICATES
            ),
        )

        with self.assertRaises(InvalidValidatorQueueAccessError):
            service.get_validator_certificate_file(
                _account(UserProfile.VALIDADOR),
                certificate_id="certificate-1",
                course_ids=(),
            )

        repository.get_validator_certificate_file_by_course_ids.assert_not_called()
        storage.read.assert_not_called()

    def test_legacy_integrity_is_backfilled_only_after_successful_read(self) -> None:
        account = _account(UserProfile.VALIDADOR)
        repository = Mock()
        storage = Mock()
        audit_service = Mock()
        integrity = EvidenceIntegrity(
            algorithm=SHA256_V1,
            digest="a" * 64,
        )
        repository.get_validator_certificate_file_by_course_ids.return_value = (
            CertificateFileReference(
                file_id="legacy-file-1",
                metadata_id="metadata-1",
                user_id="student-1",
                original_filename="legado.pdf",
                storage_reference="legacy_v0_bGVnYWN5LWZpbGUtMQ",
                content_hash_algorithm=None,
                content_hash=None,
                extension="pdf",
                size_bytes=3,
                mime_type="application/pdf",
                uploaded_at=datetime.now(UTC),
            )
        )
        storage.read.return_value = EvidenceContent(
            content=b"abc",
            integrity=integrity,
        )
        repository.backfill_certificate_file_integrity.return_value = True
        service = CertificateMetadataService(
            repository=repository,
            evidence_storage=storage,
            max_upload_bytes=1024,
            audit_service=audit_service,
            current_capability_repository=_capabilities(
                Capability.VALIDATE_CERTIFICATES
            ),
        )

        loaded = service.get_validator_certificate_file(
            account,
            certificate_id="certificate-1",
            course_ids=("course-1",),
        )

        self.assertIsNotNone(loaded)
        assert loaded is not None
        self.assertEqual(loaded.content, b"abc")
        repository.backfill_certificate_file_integrity.assert_called_once_with(
            "legacy-file-1",
            storage_reference="legacy_v0_bGVnYWN5LWZpbGUtMQ",
            content_hash_algorithm=SHA256_V1,
            content_hash="a" * 64,
        )
        success_event = audit_service.record_event.call_args.args[0]
        self.assertEqual(success_event.action_type, "CERTIFICATE_EVIDENCE_ACCESSED")
        self.assertNotIn("hash", success_event.detail.lower())
        self.assertNotIn("path", success_event.detail.lower())
