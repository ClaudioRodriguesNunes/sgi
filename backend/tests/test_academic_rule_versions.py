from __future__ import annotations

from datetime import UTC, datetime, timedelta
import unittest

from backend.app.domain.academic import (
    AcademicProfile,
    AcademicRuleVersion,
    AcademicRuleVersionStatus,
    AcademicStatus,
    CurricularRequirementNature,
)
from backend.app.domain.certificates import (
    CertificateDraftLifecycle,
    CertificateMetadataDraft,
    CertificateMetadataStatus,
    CertificateSubmissionError,
)
from backend.app.services.academic_rule_versions import (
    academic_rule_version_checksum,
    canonical_rule_version_bytes,
)
from backend.app.services.certificate_metadata import (
    build_academic_calculation_snapshot,
    select_applicable_academic_rule_version,
)


def _content() -> dict[str, object]:
    return {
        "schema_version": 1,
        "course": {"course_id": "course-1", "code": "SYN", "name": "Sintético"},
        "grade": {"grade_id": "grade-1", "name": "Grade sintética"},
        "validity": {"effective_from": "2026-01-01T00:00:00+00:00", "effective_to": None},
        "requirements": [{"nature": "AC", "required_hours": 40, "mandatory": True}],
        "categories": [{"category_id": "CAT", "name": "Pesquisa", "description": None, "requires_manual_review": False, "subcategories": [{"subcategory_id": "SUB", "name": "IC", "description": None}]}],
        "rules": [{"rule_id": "rule-1", "category_id": "CAT", "subcategory_id": "SUB", "nature": "AC", "admission_year_start": 2020, "admission_year_end": None, "limit_type": "OCCURRENCE", "limit_value": 20, "limit_unit": "HOURS", "effective_from": None, "effective_to": None, "requires_formal_proof": True, "requires_manual_review": False, "allows_unlisted": False}],
    }


def _version(*, identifier: str = "version-1", status: AcademicRuleVersionStatus = AcademicRuleVersionStatus.ACTIVE, start: datetime | None = None, end: datetime | None = None) -> AcademicRuleVersion:
    content = _content()
    return AcademicRuleVersion(
        rule_version_id=identifier,
        course_id="course-1",
        grade_id="grade-1",
        version_number=1,
        checksum=academic_rule_version_checksum(content),
        canonical_content=content,
        effective_from=start or datetime(2026, 1, 1, tzinfo=UTC),
        effective_to=end,
        status=status,
        approved_by="validator-1",
        approved_at=datetime(2025, 12, 1, tzinfo=UTC),
        activated_by="admin-1" if status is AcademicRuleVersionStatus.ACTIVE else None,
        activated_at=datetime(2026, 1, 1, tzinfo=UTC) if status is AcademicRuleVersionStatus.ACTIVE else None,
    )


class AcademicRuleVersionUnitTests(unittest.TestCase):
    def test_checksum_uses_stable_canonical_serialization(self) -> None:
        original = _content()
        reordered = dict(reversed(list(original.items())))
        self.assertEqual(canonical_rule_version_bytes(original), canonical_rule_version_bytes(reordered))
        self.assertEqual(academic_rule_version_checksum(original), academic_rule_version_checksum(reordered))
        changed = _content()
        changed["requirements"] = [{"nature": "AC", "required_hours": 41, "mandatory": True}]
        self.assertNotEqual(academic_rule_version_checksum(original), academic_rule_version_checksum(changed))

    def test_version_selection_uses_closed_open_temporal_boundaries(self) -> None:
        start = datetime(2026, 1, 1, tzinfo=UTC)
        end = start + timedelta(days=1)
        version = _version(start=start, end=end)
        self.assertEqual(select_applicable_academic_rule_version([version], applied_at=start), version)
        with self.assertRaises(CertificateSubmissionError):
            select_applicable_academic_rule_version([version], applied_at=end)
        with self.assertRaises(CertificateSubmissionError):
            select_applicable_academic_rule_version(
                [version, _version(identifier="version-2", start=start, end=end)],
                applied_at=start,
            )

    def test_submission_snapshot_is_complete_and_uses_published_content(self) -> None:
        applied_at = datetime(2026, 4, 1, tzinfo=UTC)
        draft = CertificateMetadataDraft(
            metadata_id="metadata-1",
            user_id="student-1",
            profile_id="profile-1",
            course_id="course-1",
            grade_id="grade-1",
            category_id="CAT",
            category_nature=CurricularRequirementNature.AC,
            subtype="SUB",
            activity_title="Iniciação científica",
            declared_hours=18,
            realization_month=3,
            realization_year=2026,
            reference_semester="2026.1",
            responsible_institution="Instituto",
            proof_type="Certificado",
            status=CertificateMetadataStatus.METADADOS_PREENCHIDOS,
            created_at=applied_at,
            updated_at=applied_at,
            unit_count=1,
            potential_hours=18,
            potential_rule="Limite por ocorrência",
            version=1,
            lifecycle_status=CertificateDraftLifecycle.DRAFT,
        )
        profile = AcademicProfile(
            profile_id="profile-1",
            user_id="student-1",
            course_id="course-1",
            grade_id="grade-1",
            enrollment="2026001",
            current_period=2,
            academic_status=AcademicStatus.ATIVO,
            admission_year=2026,
            created_at=applied_at,
            updated_at=applied_at,
        )
        snapshot = build_academic_calculation_snapshot(
            rule_version=_version(),
            draft=draft,
            profile=profile,
            applied_by_user_id="student-1",
            applied_at=applied_at,
        )
        self.assertEqual(snapshot["minimum_required_hours"], 40)
        self.assertEqual(snapshot["declared_hours"], 18)
        self.assertEqual(snapshot["calculated_hours"], 18)
        self.assertEqual(snapshot["approved_hours"], 0)
        self.assertEqual(snapshot["manual_adjustment_hours"], 0)
        self.assertIsNone(snapshot["manual_adjustment_justification"])
        self.assertEqual(snapshot["category"], {"category_id": "CAT", "name": "Pesquisa"})
        self.assertEqual(snapshot["subcategory"], {"subcategory_id": "SUB", "name": "IC"})
        self.assertEqual(len(snapshot["limits"]), 1)


if __name__ == "__main__":
    unittest.main()
