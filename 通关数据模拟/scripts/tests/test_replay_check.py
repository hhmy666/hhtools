import unittest
from random import Random

from replay_check import verify_prefix, continue_from
from simulation import Behavior, OldLuck, _priority_tables
from test_simulation import FixedDraw, state_for


class ReplayCheckTest(unittest.TestCase):
    def test_click_pattern_suffix_preserves_reconstructed_actions(self):
        from replay_check import reconstruct_replay

        old = "9979#1:1|348#1:2|249#1:3"
        mixed = "9979#1:1_300|348#1:2|249#1:3_300"

        def replay_results(replay):
            board = state_for((300, 300, 300), (0,) * 3, ((),) * 3)
            following_actions = []
            prefix = verify_prefix(board.fork(), None, replay, "120", "2-1-0", capture=False,
                                   observe=lambda _, __, following: following_actions.append(following))
            steps = []
            result = reconstruct_replay(board, None, replay, "120", "2-1-0",
                                        observe=lambda step, _: steps.append(step))
            self.assertEqual((prefix.status, prefix.verified), ("complete", 3))
            self.assertEqual((result.status, result.verified), ("complete", 3))
            return following_actions, steps

        old_next, legacy = replay_results(old)
        new_next, dual = replay_results(mixed)
        self.assertEqual(old_next, new_next)
        self.assertEqual([x.tile_numbers for x in legacy], [x.tile_numbers for x in dual])
        self.assertEqual([x.tile_ids for x in dual], [(300,), (None,), (300,)])

    def test_recorded_faces_restore_complete_board_without_mutating_simulation(self):
        from replay_check import reconstruct_replay, tray_prefix
        state = state_for((1, 2, 1, 2, 1, 2), (0,) * 6, ((),) * 6)
        raw = "|".join(f"2#1:{n}_{300 if n <= 3 else 400}" for n in range(1, 7))
        result = reconstruct_replay(state, None, raw, "120120", "5-4-3-2-1-0")
        self.assertEqual((result.status, result.verified), ("complete", 6))
        self.assertEqual(state.board.labels[1], 2)
        self.assertEqual(list(tray_prefix(raw, "120120"))[-1].after, ())
        self.assertEqual(len(list(tray_prefix(raw, "121120"))), 2)
        conflict = "2#1:1_300|2#502:1_301"
        self.assertEqual(reconstruct_replay(state, None, conflict, "1", "5").status,
                         "identity_pattern_conflict")
        self.assertEqual(reconstruct_replay(state, None, "1#1:1_x", "1", "5").status,
                         "invalid_action")

    def test_mixed_targets_and_post_shuffle_evidence_are_bounded(self):
        from replay_check import tray_prefix, replay_board
        state = state_for((1, 1, 1), (0,) * 3, ((),) * 3)
        raw = "2#1:1_10|2#1:2_10|3#509:1-2_10|1#1:1|9#515|3#1:1_40"
        board, error = replay_board(state, raw)
        self.assertIsNone(error)
        self.assertEqual(board.board.labels[0], 10)
        self.assertEqual([r.after for r in tray_prefix(raw, "1212")], [(10,), (10, 10), (10,)])

    def test_click_pattern_suffix_preserves_aid_observations(self):
        from audit_tray_pressure import aligned_actions
        from fit_revive_choices import _reported_decisions

        old = "9979#1:12|0#509:1-2|348#1:13"
        mixed = "9979#1:12_300|0#509:1-2|348#1:13_300"
        self.assertEqual(aligned_actions(mixed, "77"), aligned_actions(old, "77"))
        self.assertEqual(list(_reported_decisions(mixed, "77", "fail")),
                         [(False, True), (True, False)])
        self.assertEqual(aligned_actions("9979#1:12_300|0#509:1-2_300|348#1:13", "77"),
                         aligned_actions(old, "77"))

    def test_csv_readers_treat_both_replay_formats_as_the_same_sample(self):
        import csv
        from pathlib import Path
        from tempfile import TemporaryDirectory

        from cost_model import cell, read_matches
        from fit_replay_behavior import fit, normalize_replay

        old = "9979#1:12|348#1:13|100#502:12|249#1:14"
        mixed = "9979#1:12_300|348#1:13|100#502:12|249#1:14_769"
        self.assertEqual(normalize_replay(mixed), old)
        row = {
            "product": "tile01g", "user_id": "sample", "event_time": "1",
            "level_index": "400", "level_id": "test-stage", "level_status": "pass",
            "prop_use_count": "0", "bag_tile_change_curve": "122", "replay_info": old,
        }
        with TemporaryDirectory() as directory:
            path = Path(directory) / "replay.csv"
            with path.open("w", encoding="utf-8", newline="") as stream:
                writer = csv.DictWriter(stream, fieldnames=list(row))
                writer.writeheader()
                writer.writerow(dict(row, replay_info=mixed))
                writer.writerow(row)
            audit = fit([path])["audit"]
            self.assertEqual((audit["used_rows"], audit["duplicates"], audit.get("malformed_replay", 0)), (1, 1, 0))
            samples = read_matches([path], {cell(row): (900, 1)}, minimum_replays=1)
            self.assertEqual(samples, [(cell(row), (1.0, 0, 1, 1, 0), 900, 1 / 3, 1)])

    def test_recovery_only_counts_resolved_first_danger_episode(self):
        from audit_tray_sequences import Recovery

        audit = Recovery()
        state = state_for(range(1000, 1010), (0,) * 10, ((),) * 10)
        for pos in range(5):
            state.play(pos, None)
        audit.observe(state, 0)
        self.assertEqual(audit.counts()["unresolved"], 1)
        state.play(5, None)
        audit.observe(state, 1)
        state.play(6, None)
        audit.observe(state, 2)
        self.assertEqual(audit.counts(), {"entered": 1, "at_anchor": 1, "full": 1})

    def test_first_full_click_uses_current_capacity(self):
        from audit_tray_pressure import aligned_actions, first_full_click

        clicks = [f'0#1:{i}' for i in range(1, 9)]
        expanded = '|'.join(clicks[:6] + ['0#708'] + clicks[6:])
        self.assertEqual(first_full_click(aligned_actions(expanded, '12345678'), '12345678'), 8)
        self.assertIsNone(first_full_click(aligned_actions(expanded, '12345675'), '12345675'))
        self.assertEqual(first_full_click(aligned_actions('|'.join(clicks[:7]), '1234567'), '1234567'), 7)
        self.assertIsNone(aligned_actions(expanded, '1234567'))

    def test_reported_full_bag_rescue_respects_capacity_and_missing_observations(self):
        from fit_revive_choices import _reported_decisions

        self.assertEqual(list(_reported_decisions("0#1:1|0#509:1-2|0#1:3", "77", "fail")),
                         [(False, True), (True, False)])
        self.assertEqual(list(_reported_decisions("0#1:1|0#708|0#1:2|0#515", "78", "fail")), [])
        self.assertEqual(list(_reported_decisions("0#1:1", "77", "fail")), [])

    def test_infers_tower_exchange_from_later_recorded_identity(self):
        from replay_check import reconstruct_replay

        state = state_for(
            (1000, 1001, 1000, 1002, 1001, 1000),
            (1 << 1, 0, 0, 1 << 4, 0, 0),
            ((), (0,), (), (), (3,), ()), ((1, 0), (4, 3)), (0, 0, None, 1, 1, None),
        )
        luck = OldLuck(FixedDraw(0), (100,), (100,) * 8, 100, 0, True, 1)
        snapshots = []
        result = reconstruct_replay(state, luck, "10#1:2|30#1:4", "12", "4-3",
                                    observe=lambda step, board: snapshots.append((step, board.bag.copy())))
        self.assertEqual((result.status, result.verified), ("complete", 2))
        self.assertEqual(snapshots[-1][1], {1001: 1, 1002: 1})
        self.assertEqual(snapshots[-1][0].elapsed_ms, 40)

    def test_tower_search_reports_ambiguous_board(self):
        from replay_check import reconstruct_replay

        state = state_for(
            (1000, 1001, 1000, 1002, 1001, 1000),
            (1 << 1, 0, 0, 1 << 4, 0, 0),
            ((), (0,), (), (), (3,), ()), ((1, 0), (4, 3)), (0, 0, None, 1, 1, None),
        )
        luck = OldLuck(FixedDraw(0), (100,), (100,) * 8, 100, 0, True, 1)
        result = reconstruct_replay(state, luck, "10#1:2", "1", "4")
        self.assertEqual((result.status, result.verified), ("ambiguous_tower", 0))

    def test_next_recorded_click_resolves_swap_before_branch_limit(self):
        from replay_check import reconstruct_replay

        state = state_for(
            (1000, 1001, 1000, 1002, 1001, 1000),
            (1 << 1, 0, 0, 1 << 4, 0, 0),
            ((), (0,), (), (), (3,), ()), ((1, 0), (4, 3)), (0, 0, None, 1, 1, None),
        )
        luck = OldLuck(FixedDraw(0), (100,), (100,) * 8, 100, 0, True, 1)
        result = reconstruct_replay(state, luck, "10#1:2|30#1:4", "12", "4-3", max_branches=1)
        self.assertEqual((result.status, result.verified), ("complete", 2))

    def test_multi_click_constraint_and_stop_reason(self):
        from replay_check import reconstruct_replay

        state = state_for(
            (1000, 1001, 1000, 1002, 1001, 1000),
            (1 << 1, 0, 0, 1 << 4, 0, 0),
            ((), (0,), (), (), (3,), ()), ((1, 0), (4, 3)), (0, 0, None, 1, 1, None),
        )
        luck = OldLuck(FixedDraw(0), (100,), (100,) * 8, 100, 0, True, 1)
        result = reconstruct_replay(state, luck, "10#1:2|5#1:3|30#1:4|1#515",
                                    "123", "4-3-2", max_branches=1)
        self.assertEqual((result.status, result.verified), ("unsupported_aid", 3))
        self.assertEqual((result.stopped_at, result.stopped_asset), (4, 515))

    def test_replay_tracks_recorded_undo_and_click_from_staging(self):
        from replay_check import reconstruct_replay

        state = state_for((1000,) * 3, (0,) * 3, ((), (), ()))
        actions = "10#1:1|12#502:1|20#1:1|10#1:2|10#1:3"
        result = reconstruct_replay(state, None, actions, "1120", "2-2-1-0")
        self.assertEqual((result.status, result.verified, result.verified_aids), ("complete", 4, 1))

        result = reconstruct_replay(state, None, actions.replace("502:1", "502:2"), "1120", "2-2-1-0")
        self.assertEqual((result.status, result.verified, result.verified_aids), ("aid_mismatch", 1, 0))

    def test_magnet_replays_recorded_hidden_move_and_matches_exactly_three(self):
        from replay_check import reconstruct_replay

        state = state_for((1000, 1000, 1000, 1001), (0, 0, 1 << 3, 0),
                          ((), (), (), (2,)))
        actions = "10#1:1|10#503:2-3|10#1:4"
        result = reconstruct_replay(state, None, actions, "11", "2-0")
        self.assertEqual((result.status, result.verified, result.verified_aids), ("complete", 2, 1))

        result = reconstruct_replay(state, None, actions.replace("503:2-3", "503:2-4"), "11", "2-0")
        self.assertEqual((result.status, result.verified_aids), ("aid_mismatch", 0))

    def test_first_inconsistent_click_is_reported_and_its_state_is_not_scored(self):
        state = state_for([1000, 1000, 1000], [0] * 3, [()] * 3)
        result = verify_prefix(state, None, "10#1:1|10#1:2|10#1:3", "100", "2-1-0")
        self.assertEqual((result.status, result.verified), ("bag_mismatch", 1))
        self.assertEqual([point.clicks for point in result.checkpoints], [0])

    def test_checkpoint_can_be_reused_without_stale_mutations(self):
        state = state_for([1000, 1000, 1000, 1001, 1001, 1001], [0] * 6, [()] * 6)
        result = verify_prefix(state, None, "10#1:1|10#1:2|10#1:3|90#502", "120", "5-4-3")
        self.assertEqual((result.status, result.verified), ("first_aid", 3))
        self.assertEqual([point.name for point in result.checkpoints], ["start", "midgame"])
        point = result.checkpoints[-1]
        strategy = (_priority_tables((0,) * 13),) * 2
        for _ in range(2):
            self.assertTrue(continue_from(point, strategy, Random(3), Behavior({})).won)
        self.assertEqual(point.state.removed.bit_count(), 3)

    def test_replay_applies_recorded_unlimited_space_before_eighth_tile(self):
        state = state_for(range(1000, 1009), [0] * 9, [()] * 9)
        replay = "10#1:1|0#708|" + "|".join(f"10#1:{i}" for i in range(2, 9))
        result = verify_prefix(
            state, None, replay, "12345678", "8-7-6-5-4-3-2-1",
            include_unlimited_space=True,
        )
        self.assertEqual((result.status, result.verified), ("complete", 8))
        self.assertEqual((state.capacity, state.size), (8, 8))

    def test_expansion_cannot_apply_twice_or_when_disabled(self):
        for allowed, actions in ((True, "0#708|0#708"), (False, "0#708")):
            with self.subTest(allowed=allowed):
                state = state_for((1000,) * 3, (0,) * 3, ((),) * 3)
                state.can_expand = allowed
                result = verify_prefix(
                    state, None, actions + "|10#1:1", "1", "2",
                    include_unlimited_space=True,
                )
                self.assertEqual((result.status, result.verified), ("expansion_mismatch", 0))

    def test_replay_does_not_accept_ninth_slot(self):
        state = state_for(range(1000, 1010), [0] * 10, [()] * 10)
        result = verify_prefix(
            state, None, "0#708|10#1:1", "9", "9",
            include_unlimited_space=True,
        )
        self.assertEqual((result.status, result.verified), ("expanded_bag", 0))
