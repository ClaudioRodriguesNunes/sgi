from __future__ import annotations

import unittest

from backend.app.domain.academic import (
    AcademicActivityLegacyCompatibilityStatus,
    AcademicActivityVersionStatus,
    validate_academic_activity_name,
    validate_academic_activity_required_hours,
)


class AcademicActivityFoundationTests(unittest.TestCase):
    def test_new_version_and_legacy_statuses_are_explicit_and_independent(self) -> None:
        self.assertEqual(AcademicActivityVersionStatus.DRAFT, "DRAFT")
        self.assertEqual(AcademicActivityVersionStatus.ACTIVE, "ACTIVE")
        self.assertEqual(
            AcademicActivityLegacyCompatibilityStatus.PRESERVED_UNMAPPED,
            "PRESERVED_UNMAPPED",
        )

    def test_activity_name_and_required_hours_keep_structural_invariants(self) -> None:
        self.assertEqual(validate_academic_activity_name("  Monitoria  "), "Monitoria")
        self.assertEqual(validate_academic_activity_required_hours(0), 0)
        with self.assertRaises(ValueError):
            validate_academic_activity_name(" ")
        with self.assertRaises(ValueError):
            validate_academic_activity_required_hours(-1)


if __name__ == "__main__":
    unittest.main()
