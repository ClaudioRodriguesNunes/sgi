from __future__ import annotations

import unittest

from backend.app.domain.ac_regulations import (
    AC_ITEMS,
    NEW_AC_ITEMS,
    OLD_AC_ITEMS,
    NEW_GRADE_ID,
    OLD_GRADE_ID,
    calculate_potential_hours,
    grade_for_admission_year,
)


class ACRegulatoryMatrixTests(unittest.TestCase):
    def test_materializes_seventeen_distinct_items_per_grade_without_acex(self) -> None:
        self.assertEqual(len(OLD_AC_ITEMS), 17)
        self.assertEqual(len(NEW_AC_ITEMS), 17)
        self.assertEqual(len({item.category_id for item in AC_ITEMS}), 34)
        self.assertTrue(all("ACEX" not in item.category_id for item in AC_ITEMS))
        self.assertEqual({item.item for item in OLD_AC_ITEMS}, set(range(1, 18)))
        self.assertEqual({item.item for item in NEW_AC_ITEMS}, set(range(1, 18)))

    def test_selects_grade_from_admission_year_boundary(self) -> None:
        self.assertEqual(grade_for_admission_year(2022), OLD_GRADE_ID)
        self.assertEqual(grade_for_admission_year(2023), NEW_GRADE_ID)

    def test_preserves_material_regulatory_contrasts(self) -> None:
        old = {item.item: item for item in OLD_AC_ITEMS}
        new = {item.item: item for item in NEW_AC_ITEMS}
        self.assertEqual(dict(old[1].variants)["Palestrante/apresentador"], 16)
        self.assertEqual(new[1].semester_limit, 4)
        self.assertIn("extensão", old[7].description)
        self.assertNotIn("extensão", new[7].description)
        self.assertEqual(old[10].semester_limit, 4)
        self.assertEqual(new[10].semester_limit, 16)
        self.assertIn("Cultural/desportiva", dict(old[13].variants))
        self.assertNotIn("Cultural/desportiva", dict(new[13].variants))

    def test_calculates_unit_equivalence_and_semester_balance(self) -> None:
        defense = OLD_AC_ITEMS[4]
        self.assertEqual(
            calculate_potential_hours(
                defense,
                documented_hours=10,
                unit_count=4,
                subtype=None,
                consumed_in_semester=2,
            ),
            3,
        )
        publication = NEW_AC_ITEMS[10]
        self.assertEqual(
            calculate_potential_hours(
                publication,
                documented_hours=40,
                unit_count=2,
                subtype=None,
            ),
            32,
        )

    def test_does_not_make_optimistic_calculation_without_required_unit(self) -> None:
        self.assertIsNone(
            calculate_potential_hours(
                NEW_AC_ITEMS[10],
                documented_hours=16,
                unit_count=None,
                subtype=None,
            )
        )


if __name__ == "__main__":
    unittest.main()
