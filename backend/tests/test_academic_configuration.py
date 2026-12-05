from __future__ import annotations

from datetime import UTC, date, datetime
import unittest

from backend.app.domain.academic import (
    AcademicRuleVersionStatus,
    SubmissionDeadlinePolicy,
)
from backend.app.services.academic_configuration import (
    CurriculumMigrationUnavailableError,
    InvalidConfigurationTransitionError,
    InvalidDocumentDateError,
    LateSubmissionJustificationRequiredError,
    add_calendar_months,
    assess_submission_deadline,
    require_allowed_configuration_transition,
    require_definitive_curriculum_migration_available,
)


class AcademicConfigurationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.policy = SubmissionDeadlinePolicy(
            policy_id="policy-1",
            course_id="course-1",
            months=6,
            version_number=3,
            effective_from=datetime(2026, 1, 1, tzinfo=UTC),
            configured_by="admin-1",
            configured_at=datetime(2026, 1, 1, tzinfo=UTC),
        )

    def test_six_calendar_months_preserves_last_valid_day(self) -> None:
        self.assertEqual(add_calendar_months(date(2026, 8, 31), 6), date(2027, 2, 28))
        self.assertEqual(add_calendar_months(date(2024, 8, 31), 6), date(2025, 2, 28))

    def test_deadline_boundary_is_inclusive_and_snapshot_identifies_policy(self) -> None:
        result = assess_submission_deadline(
            document_date=date(2026, 1, 28),
            submitted_at=datetime(2026, 7, 28, 23, 59, tzinfo=UTC),
            policy=self.policy,
            late_justification=None,
        )
        self.assertFalse(result.outside_deadline)
        self.assertEqual(result.deadline_date, date(2026, 7, 28))
        self.assertEqual(result.policy_version, 3)

    def test_late_submission_requires_justification_but_is_not_rejected_when_present(self) -> None:
        with self.assertRaises(LateSubmissionJustificationRequiredError):
            assess_submission_deadline(
                document_date=date(2026, 1, 1),
                submitted_at=datetime(2026, 7, 2, tzinfo=UTC),
                policy=self.policy,
                late_justification=" ",
            )
        result = assess_submission_deadline(
            document_date=date(2026, 1, 1),
            submitted_at=datetime(2026, 7, 2, tzinfo=UTC),
            policy=self.policy,
            late_justification="Documento emitido tardiamente.",
        )
        self.assertTrue(result.outside_deadline)

    def test_document_date_is_never_invented(self) -> None:
        with self.assertRaises(InvalidDocumentDateError):
            assess_submission_deadline(
                document_date=None,
                submitted_at=datetime(2026, 3, 1, tzinfo=UTC),
                policy=self.policy,
                late_justification=None,
            )
        with self.assertRaises(InvalidDocumentDateError):
            assess_submission_deadline(
                document_date=date(2026, 3, 2),
                submitted_at=datetime(2026, 3, 1, tzinfo=UTC),
                policy=self.policy,
                late_justification=None,
            )

    def test_configuration_lifecycle_separates_review_activation_and_inactivation(self) -> None:
        require_allowed_configuration_transition(
            AcademicRuleVersionStatus.PENDING_REVIEW,
            AcademicRuleVersionStatus.PENDING_ACTIVATION,
        )
        require_allowed_configuration_transition(
            AcademicRuleVersionStatus.PENDING_ACTIVATION,
            AcademicRuleVersionStatus.ACTIVE,
        )
        require_allowed_configuration_transition(
            AcademicRuleVersionStatus.ACTIVE,
            AcademicRuleVersionStatus.INACTIVE,
        )
        with self.assertRaises(InvalidConfigurationTransitionError):
            require_allowed_configuration_transition(
                AcademicRuleVersionStatus.PENDING_REVIEW,
                AcademicRuleVersionStatus.ACTIVE,
            )

    def test_curriculum_migration_effect_is_fail_closed(self) -> None:
        with self.assertRaisesRegex(
            CurriculumMigrationUnavailableError, "2023.1"
        ):
            require_definitive_curriculum_migration_available()


if __name__ == "__main__":
    unittest.main()
