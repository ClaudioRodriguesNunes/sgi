from pathlib import Path
from datetime import UTC, datetime
from unittest.mock import Mock

import pytest

from backend.app.services.certificate_ocr import (
    DisabledCertificateOcr,
    OcrDisabledError,
    build_certificate_ocr,
    parse_ocr_pages,
    OcrResult,
    OcrSuggestion,
)
from backend.app.services.certificate_metadata import CertificateMetadataService
from backend.app.services.evidence_storage import EvidenceContent, EvidenceIntegrity, SHA256_V1
from backend.app.domain.accounts import AccountStatus, UserAccount, UserProfile
from backend.app.domain.academic import CurricularRequirementNature
from backend.app.domain.authorization import Capability
from backend.app.domain.certificates import CertificateDraftLifecycle, CertificateFileReference, CertificateMetadataDraft, CertificateMetadataStatus, CertificateVersionConflictError


def test_parser_returns_supported_fields_with_page_provenance() -> None:
    suggestions = parse_ocr_pages((
        "Título: Curso de Pesquisa\nInstituição: IFSP\nCarga horária: 20 h",
        "Realização: agosto de 2026",
    ))

    by_field = {item.field: item for item in suggestions}
    assert by_field["activity_title"].value == "Curso de Pesquisa"
    assert by_field["responsible_institution"].value == "IFSP"
    assert by_field["declared_hours"].value == 20
    assert by_field["realization_month"].pages == (2,)
    assert by_field["realization_year"].value == 2026
    assert all(item.state == "FOUND" for item in suggestions)


def test_parser_does_not_invent_missing_field_and_preserves_conflict() -> None:
    suggestions = parse_ocr_pages(("Carga: 20", "Carga: 40"))

    assert len(suggestions) == 1
    assert suggestions[0].field == "declared_hours"
    assert suggestions[0].state == "CONFLICT"
    assert suggestions[0].value is None
    assert suggestions[0].pages == (1, 2)
    assert not any(item.field == "activity_title" for item in suggestions)


def test_ocr_is_fail_closed_without_verified_provisioning(tmp_path: Path) -> None:
    engine = build_certificate_ocr(
        enabled=True,
        executable=tmp_path / "missing-tesseract.exe",
        model=tmp_path / "missing-por.traineddata",
        temp_root=tmp_path / "ascii-temp",
    )

    assert isinstance(engine, DisabledCertificateOcr)
    with pytest.raises(OcrDisabledError):
        engine.extract(b"content", extension="png")


def _student_and_draft() -> tuple[UserAccount, CertificateMetadataDraft]:
    now = datetime.now(UTC)
    account = UserAccount("student-1", "Aluno", "aluno@example.test", UserProfile.ALUNO, "hash", AccountStatus.ATIVA, True, now, now)
    draft = CertificateMetadataDraft(
        metadata_id="metadata-1", user_id=account.user_id, profile_id="profile-1",
        course_id="course-1", grade_id="grade-1", category_id="category-1",
        category_nature=CurricularRequirementNature.AC, subtype=None,
        activity_title="Atividade", declared_hours=4, realization_month=8,
        realization_year=2026, reference_semester="2026.2",
        responsible_institution="UFF", proof_type="Certificado",
        status=CertificateMetadataStatus.METADADOS_PREENCHIDOS,
        created_at=now, updated_at=now, version=3,
        lifecycle_status=CertificateDraftLifecycle.DRAFT,
    )
    return account, draft


def test_service_reads_owned_file_without_persisting_ocr_result() -> None:
    account, draft = _student_and_draft()
    integrity = EvidenceIntegrity(SHA256_V1, "a" * 64)
    reference = CertificateFileReference(
        "file-1", draft.metadata_id, account.user_id, "certificado.png", "opaque-ref",
        SHA256_V1, "a" * 64, "png", 3, "image/png", datetime.now(UTC), draft_position=1,
    )
    repository = Mock()
    repository.get_certificate_metadata_draft_for_student.return_value = draft
    repository.list_certificate_file_references_for_student.return_value = [reference]
    storage = Mock()
    storage.read.return_value = EvidenceContent(b"abc", integrity)
    ocr = Mock()
    ocr.extract.return_value = OcrResult("engine", "model", "PARTIAL", 10, (OcrSuggestion("activity_title", "Curso", (1,), "FOUND"),))
    audit = Mock()
    capabilities = Mock()
    capabilities.list_active_capabilities.return_value = frozenset(
        {Capability.SUBMIT_OWN_CERTIFICATES}
    )
    service = CertificateMetadataService(repository, evidence_storage=storage, max_upload_bytes=2_000_000, certificate_ocr=ocr, audit_service=audit, current_capability_repository=capabilities)

    returned_draft, returned_file, result = service.extract_file_ocr_for_student(account, metadata_id=draft.metadata_id, file_id=reference.file_id, expected_version=3)

    assert returned_draft is draft
    assert returned_file is reference
    assert result.suggestions[0].value == "Curso"
    storage.read.assert_called_once_with("opaque-ref", expected_integrity=integrity)
    ocr.extract.assert_called_once_with(b"abc", extension="png")
    repository.update_certificate_metadata_draft_for_student.assert_not_called()
    assert audit.record_event.call_args.args[0].action_type == "CERTIFICATE_OCR_REQUESTED"


def test_service_rejects_stale_version_before_reading_file() -> None:
    account, draft = _student_and_draft()
    repository = Mock()
    repository.get_certificate_metadata_draft_for_student.return_value = draft
    storage = Mock()
    capabilities = Mock()
    capabilities.list_active_capabilities.return_value = frozenset(
        {Capability.SUBMIT_OWN_CERTIFICATES}
    )
    service = CertificateMetadataService(repository, evidence_storage=storage, max_upload_bytes=2_000_000, certificate_ocr=Mock(), audit_service=Mock(), current_capability_repository=capabilities)

    with pytest.raises(CertificateVersionConflictError):
        service.extract_file_ocr_for_student(account, metadata_id=draft.metadata_id, file_id="file-1", expected_version=2)

    repository.list_certificate_file_references_for_student.assert_not_called()
    storage.read.assert_not_called()
