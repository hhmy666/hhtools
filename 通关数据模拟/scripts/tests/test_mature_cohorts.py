import unittest
from collections import Counter

from mature_cohorts import mature_rows, mature_level_range, maturity_band


class MatureCohortTests(unittest.TestCase):
    def test_archives_199_and_keeps_200(self):
        audit = Counter()
        rows = list(mature_rows([{"level_index": "199"}, {"level_index": 200}, {"level_index": 201}], audit))
        self.assertEqual(rows, [{"level_index": 200}, {"level_index": 201}])
        self.assertEqual(audit["tutorial"], 1)
        self.assertEqual(mature_level_range(120, 249), (200, 249))

    def test_maturity_bands_do_not_double_count_boundaries(self):
        self.assertEqual([maturity_band(level) for level in (200, 249, 250, 499, 500, 999, 1000, 2000, 2001, 3000, 3001)],
                         ["200–249", "200–249", "250–499", "250–499", "500–999", "500–999", "1,000–2,000",
                          "1,000–2,000", "2,001–3,000", "2,001–3,000", "3,001+"])

    def test_unknown_level_cannot_enter_a_core_cohort(self):
        with self.assertRaisesRegex(ValueError, "level_index"):
            list(mature_rows([{"level_id": "unknown"}]))
