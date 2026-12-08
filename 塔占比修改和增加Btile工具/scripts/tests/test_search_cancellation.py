"""Stopping one generation interrupts search without leaking into other jobs."""
import importlib
import importlib.util
import threading
import unittest
from unittest.mock import patch

from scripts.tests.test_increase_engine import source as increase_source
from scripts.tests.test_ordinary_add_engine import source as ordinary_source
from scripts.tests.test_placement import sample
from scripts.tower_reducer.distribution import DistributionOptions
from scripts.tower_reducer.placement import Placement, PlacementOptions, SearchBudget, SearchLimit


class SearchCancellationTests(unittest.TestCase):
    def cancellation(self):
        self.assertIsNotNone(importlib.util.find_spec('scripts.tower_reducer.cancellation'),
                             'generation search needs an independent cancellation signal')
        return importlib.import_module('scripts.tower_reducer.cancellation')

    def test_stop_takes_priority_over_exhausted_search_budget(self):
        cancellation = self.cancellation()
        budget = SearchBudget(remaining=0, deadline=0)
        with cancellation.cancellation_scope(lambda: True):
            with self.assertRaises(cancellation.SearchCancelled):
                budget.use()
        self.assertEqual(budget.remaining, 0)
        self.assertFalse(issubclass(cancellation.SearchCancelled, SearchLimit))

    def test_stop_takes_priority_over_expired_advice_budget(self):
        from scripts.tower_reducer.parameter_advice import AdviceBudget
        cancellation = self.cancellation()
        budget = AdviceBudget(0, -1)
        with cancellation.cancellation_scope(lambda: True):
            with self.assertRaises(cancellation.SearchCancelled):
                budget.use()

    def test_existing_and_child_budgets_observe_live_scope_and_restore_after_exit(self):
        cancellation = self.cancellation()
        stopped = threading.Event()
        existing = SearchBudget(5)
        with cancellation.cancellation_scope(stopped.is_set):
            child = SearchBudget(existing.remaining, existing.deadline)
            existing.use()
            stopped.set()
            with self.assertRaises(cancellation.SearchCancelled):
                child.use()
            with cancellation.cancellation_scope(lambda: False):
                child.use()
            with self.assertRaises(cancellation.SearchCancelled):
                existing.use()
        existing.use()
        self.assertEqual(existing.remaining, 3)

    def test_stop_during_real_packing_callback_interrupts_before_success(self):
        from scripts.tower_reducer.placement import _choose_orbits
        cancellation = self.cancellation()
        stopped, entered, release = threading.Event(), threading.Event(), threading.Event()
        outcome = []

        def accept(chosen):
            entered.set()
            if not release.wait(2):
                raise AssertionError('test did not release the search callback')
            return True

        def run():
            try:
                with cancellation.cancellation_scope(stopped.is_set):
                    result = _choose_orbits([Placement(4,4,0,(),((4,4),))], 1,
                                            SearchBudget(), accept)
                outcome.append(result)
            except BaseException as exc:
                outcome.append(exc)

        thread = threading.Thread(target=run)
        thread.start()
        try:
            self.assertTrue(entered.wait(1), 'real packing did not reach its acceptance callback')
            stopped.set()
            # A different job on this thread remains usable while the first stops.
            SearchBudget(1).use()
        finally:
            release.set()
            thread.join(2)
        self.assertFalse(thread.is_alive(), 'search failed to stop at the callback boundary')
        self.assertEqual(len(outcome), 1)
        self.assertIsInstance(outcome[0], cancellation.SearchCancelled)

    def test_increase_cancellation_escapes_runtime_budget_error_handler(self):
        from scripts.tower_reducer.increase import build_increase, recommend_increase
        cancellation = self.cancellation()
        for operation in (build_increase, recommend_increase):
            with self.subTest(operation=operation.__name__):
                with cancellation.cancellation_scope(lambda: True):
                    with self.assertRaises(cancellation.SearchCancelled):
                        operation(increase_source(), {'target_mode':'count','added_tiles':3}, 'moreToriginal')

    def test_ordinary_search_and_recommendations_propagate_cancellation(self):
        from scripts.tower_reducer.ordinary_add import build_ordinary_add
        from scripts.tower_reducer.ordinary_add_advice import recommend_ordinary_add
        cancellation = self.cancellation()
        for operation in (build_ordinary_add, recommend_ordinary_add):
            with self.subTest(operation=operation.__name__):
                with cancellation.cancellation_scope(lambda: True):
                    with self.assertRaises(cancellation.SearchCancelled):
                        operation(ordinary_source(), {'added_tiles':3}, 'moreBoriginal')

    def test_reduction_and_verified_advice_propagate_cancellation(self):
        from scripts.tower_reducer.placement import plan_placements
        from scripts.tower_reducer.parameter_advice import verified_parameter_advice
        cancellation = self.cancellation()
        doc, inspection, distribution = sample([(4,4,0),(5,5,1)], 3)
        with cancellation.cancellation_scope(lambda: True):
            with self.assertRaises(cancellation.SearchCancelled):
                plan_placements(doc, inspection, distribution)
            with self.assertRaises(cancellation.SearchCancelled):
                verified_parameter_advice(increase_source(), DistributionOptions(),
                                          PlacementOptions(), 'lessToriginal')

    def test_stop_during_candidate_generation_escapes_each_engine_as_cancellation(self):
        from scripts.tower_reducer import increase, increase_geometry, ordinary_add, placement
        cancellation = self.cancellation()
        doc, inspection, distribution = sample([(4,4,0),(5,5,1)], 3)
        cases = (
            (increase_geometry, 'candidates', lambda: increase.build_increase(
                increase_source(), {'target_mode':'count','added_tiles':3}, 'moreToriginal')),
            (ordinary_add, '_candidates', lambda: ordinary_add.build_ordinary_add(
                ordinary_source(), {'added_tiles':3}, 'moreBoriginal')),
            (placement, 'enumerate_legal_positions', lambda: placement.plan_placements(
                doc, inspection, distribution)),
        )
        for module, name, operation in cases:
            with self.subTest(engine=module.__name__):
                stopped = threading.Event()
                original = getattr(module, name)

                def stop_after_candidates(*args, **kwargs):
                    candidates = original(*args, **kwargs)
                    stopped.set()
                    return candidates

                # Construct real legal candidates before requesting the stop.
                # This catches engines that swallow mid-search cancellation as
                # a budget failure or continue returning a valid new artifact.
                with patch.object(module, name, side_effect=stop_after_candidates):
                    with cancellation.cancellation_scope(stopped.is_set):
                        with self.assertRaises(cancellation.SearchCancelled):
                            operation()

    def test_initial_distribution_dp_observes_stop_after_work_has_started(self):
        from scripts.tests.test_distribution import source
        from scripts.tower_reducer.distribution import plan_tower_distribution
        from scripts.tower_reducer.inspection import inspect_template
        cancellation = self.cancellation()
        document = source(['AAAAAA'] * 4, extra_a=18)
        inspected = inspect_template(document)
        checks = 0

        def stop_after_start():
            nonlocal checks
            checks += 1
            return checks >= 3

        with cancellation.cancellation_scope(stop_after_start):
            with self.assertRaises(cancellation.SearchCancelled):
                plan_tower_distribution(document, inspected, DistributionOptions())

    def test_source_inspection_observes_stop_after_work_has_started(self):
        from scripts.tower_reducer.inspection import inspect_template
        from scripts.tower_reducer.template_reader import decode_template
        cancellation = self.cancellation()
        document = decode_template(increase_source())
        checks = 0

        def stop_after_start():
            nonlocal checks
            checks += 1
            return checks >= 3

        with cancellation.cancellation_scope(stop_after_start):
            with self.assertRaises(cancellation.SearchCancelled):
                inspect_template(document)

    def test_reused_worker_thread_has_no_cancelled_scope_after_exception(self):
        from concurrent.futures import ThreadPoolExecutor
        cancellation = self.cancellation()

        def cancelled_job():
            with cancellation.cancellation_scope(lambda: True):
                SearchBudget().use()

        with ThreadPoolExecutor(max_workers=1) as pool:
            with self.assertRaises(cancellation.SearchCancelled):
                pool.submit(cancelled_job).result(timeout=2)
            pool.submit(SearchBudget().use).result(timeout=2)
