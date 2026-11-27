import unittest
from report_metrics import aggregate_report_rows


class ReportMetricsTests(unittest.TestCase):
    def test_reused_level_id_keeps_player_positions_separate(self):
        value = aggregate_report_rows([
            dict(uid='a', day=1, level_index=439, entries=1, wins=1, seconds=60, pressure=2),
            dict(uid='a', day=1, level_index=545, entries=1, wins=1, seconds=120, pressure=4)])
        self.assertEqual(value['report_player_levels'], 2)
        self.assertEqual(value['mean_duration_seconds'], 90)
        self.assertEqual(value['high_pressure_count'], 3)
        self.assertEqual(value['win_fuuu'], .5)

    def test_duration_uses_player_level_not_attempt_denominator(self):
        rows=[dict(uid='a',day=1,entries=2,wins=0,seconds=180,pressure=0,dead_end=50,cost=400),
              dict(uid='a',day=2,entries=1,wins=1,seconds=60,pressure=4,dead_end=None,cost=900),
              dict(uid='b',day=1,entries=1,wins=1,seconds=120,pressure=0,dead_end=None,cost=0)]
        value=aggregate_report_rows(rows)
        self.assertEqual(value['mean_duration_seconds'],180)
        self.assertEqual(value['report_mean_cost'],650)
        self.assertEqual(value['high_pressure_count'],4)
        self.assertEqual(value['win_fuuu'],1)
        self.assertEqual(value['failure_fuuu'],0) # SQL is strictly > 50.
        self.assertEqual(value['failure_dead_end_progress_percent'],50)

    def test_naked_denominator_is_first_enter_without_unlimited_not_zero_cost_enter(self):
        value=aggregate_report_rows([
            dict(uid='a',day=1,entries=1,wins=1,seconds=60,pressure=0,first_entries=1,
                 first_entries_no_unlimited=1,naked_wins=1),
            dict(uid='b',day=1,entries=1,wins=1,seconds=60,pressure=0,first_entries=1,
                 first_entries_no_unlimited=1,naked_wins=0)])
        self.assertEqual(value['naked_win_rate'],.5)

    def test_daily_success_pressure_is_grouped_before_threshold_and_empty_is_null(self):
        value=aggregate_report_rows([dict(uid='a',day=1,entries=1,wins=1,seconds=1,pressure=2),
                                     dict(uid='a',day=1,entries=1,wins=0,seconds=1,pressure=2)])
        # Redash basic_data conditions are applied to source daily rows, not
        # to the summed daily success count; only the winning row contributes.
        self.assertEqual(value['win_fuuu'],0)
        self.assertEqual(value['high_pressure_count'],2)
        self.assertIsNone(value['failure_fuuu'])
