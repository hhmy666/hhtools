import unittest
from unittest.mock import patch

from backtest_slot_calibration import cross_fit, family, join, predict, splits
from mature_cost_fit import comparable_changes, fit_joint, predict_a_change, predict_joint
from mature_life_fit import fit_life_rates, reprice_life
from mature_time_fit import fit_time, predict_time


class SlotCalibrationTest(unittest.TestCase):
    def test_residual_keeps_action_anchor_and_expansion(self):
        row = {"models": {"slot_budget": {"simulated_mean_cost": 220, "mean_unlimited_space_cost": 120,
            "mean_tool_cost": 120, "mean_revive_cost": 0, "first_full": .1, "repeat_full": 0}}, "tower_fraction": 0}
        model = ([0] * 6, [1] * 6, [10_000] * 7, False)
        self.assertEqual(predict(row, None), 220)
        self.assertEqual(predict(row, model), 245)

    def test_family_folds_keep_variant_templates_together(self):
        rows = [{"template_id": template, "level_index": 200} for template in
                ("nthr0059", "fixednthr0059", "mx0003", "xkd0059", "nn0004", "hr0012", "zm0989")]
        self.assertEqual(family(rows[0]), family(rows[1]))
        held = []
        for train, validation in splits(rows):
            self.assertFalse(set(map(family, train)) & set(map(family, validation)))
            held.extend(row["template_id"] for row in validation)
        self.assertCountEqual(held, [row["template_id"] for row in rows])

    def test_incomplete_simulation_does_not_silently_subsample_validation(self):
        row = dict(cohort="oct", version="2.13.0", level_id="sample", level_index=400,
                   template_id="xkd0059", duplicate=1, parameters="12|1|100|4")
        with self.assertRaisesRegex(ValueError, "exactly the same unique groups"):
            join([], [row])

    @staticmethod
    def sample(template, a=12, *, costs=400, target=450, level=400):
        return dict(cohort="oct", version="2.13.0", level_id=template, level_index=level,
                    template_id=template, duplicate=1, parameters=f"{a}|1|100|4", n=100,
                    target_cost=target, tiles=120, tower=False, tower_fraction=0,
                    models={"slot_budget": dict(simulated_mean_cost=costs, mean_life_cost=20,
                        mean_tool_cost=costs - 20, mean_revive_cost=0, mean_unlimited_space_cost=0,
                        naked_win_rate=.2, assisted_win_rate=.8, first_full=.25, mean_first_full_progress=.5,
                        mean_full_bags=.25, mean_remaining_fraction=.05, high_pressure_count=3,
                        simulated_mean_duration_seconds=97)})

    def test_joint_calibration_is_anchored_to_the_direct_cost(self):
        rows = [self.sample(f"xkd{i:04}", costs=400 + i, target=450 + i) for i in range(5)]
        model = fit_joint(rows, .2, .4)
        self.assertEqual(predict_joint(rows[0], None), 400)
        self.assertLess(abs(predict_joint(rows[0], model) - 450), 50)
        outside = self.sample("nn0024", costs=20_000)
        self.assertLess(abs(predict_joint(outside, model) - 20_000), 100)

    def test_pair_predictions_use_one_fold_excluding_both_versions(self):
        rows = [self.sample(f"xkd{i:04}") for i in range(6)]
        alternatives = [self.sample(rows[0]["template_id"], a=9), self.sample(rows[0]["template_id"], a=10)]
        self.assertEqual(comparable_changes(alternatives), [(0, 1)])
        changed_seed = dict(alternatives[1], parameters="10|2|100|4")
        self.assertEqual(comparable_changes([alternatives[0], changed_seed], same_seed=True), [])
        self.assertEqual(comparable_changes([alternatives[0], dict(alternatives[1], level_index=401)]), [])

        def forecast(row, trained):
            self.assertNotIn(family(row), trained)
            return len(trained)

        with patch("backtest_slot_calibration.select_joint",
                   side_effect=lambda train, _: (set(map(family, train)), None, None)):
            with patch("backtest_slot_calibration.predict_joint", side_effect=forecast):
                _, additional = cross_fit(rows, joint=True, additional=alternatives)
        self.assertEqual(len(additional), 2)
        self.assertEqual(len(set(additional.values())), 1)

    def test_phase_timing_fit_excludes_tutorial_and_reduces_foreground_error(self):
        rows = [self.sample(f"xkd{i:04}", level=200 + i) for i in range(8)]
        for index, row in enumerate(rows):
            row["mean_seconds"] = 94 + index * 3
            row["models"]["baseline"] = {"mean_duration_seconds": 145}
            row["models"]["slot_budget"].update(
                mean_clicks=35 + index, mean_triple_clicks=9, mean_search_seconds=65 + 3 * index,
                mean_match_seconds=22, mean_tool_seconds=2, mean_revive_seconds=0,
                simulated_mean_duration_seconds=115 + 3 * index)
        ignored = dict(rows[0], level_index=199, mean_seconds=12_000)
        model = fit_time(iter(rows), .1, 0)
        self.assertEqual(model, fit_time([ignored, *rows], .1, 0))
        self.assertLess(abs(predict_time(rows[-1], model) - rows[-1]["mean_seconds"]), 10)

    def test_life_repricing_changes_only_trial_debits_and_excludes_validation(self):
        observed = [dict(self.sample(f"xkd{i:04}", level=level), normal_life=n, unlimited_life=u)
                    for i, (level, n, u) in enumerate([(400, .15, .05), (199, 0, 2), (500, 0, 2)])]
        rates = fit_life_rates(observed, {family(observed[-1])}, family)
        self.assertEqual(rates, {"250–499": .25, "pooled": .25})
        old = observed[0]["models"]["slot_budget"]
        new = reprice_life(observed[0], rates)["models"]["slot_budget"]
        self.assertEqual(new["mean_life_cost"], 17.5)
        self.assertEqual(new["simulated_mean_cost"], 397.5)
        self.assertEqual(new["naked_win_rate"], old["naked_win_rate"])

    def test_pair_correction_preserves_physical_direction_without_forcing_higher_a_to_cost_more(self):
        low = self.sample("hr0012", a=10, costs=450)
        high = self.sample("hr0012", a=12, costs=385)
        self.assertEqual(predict_a_change(low, high, 500, 460), (500, 460))
        self.assertEqual(predict_a_change(low, high, 400, 460), (462.5, 397.5))
