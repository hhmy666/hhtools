"""Automatic concurrency is a conservative hardware recommendation."""
import unittest
from unittest.mock import patch


class ExecutionResourceTests(unittest.TestCase):
    def test_ten_cores_sixteen_gib_recommends_three(self):
        from scripts.tower_reducer.execution import recommend_concurrency
        result = recommend_concurrency(10, 16 * 1024 ** 3)
        self.assertEqual(result['concurrency'], 3)
        self.assertEqual(result['rule']['total_memory_gib'], 16)
        self.assertEqual(result['rule']['available_cpus'], 10)

    def test_cpu_and_memory_headroom_are_both_respected_and_unknown_memory_is_conservative(self):
        from scripts.tower_reducer.execution import recommend_concurrency
        for cpus, gib, expected in ((2, 64, 1), (10, 8, 1), (10, 32, 7),
                                    (32, 128, 8), (10, None, 3), (1, 4, 1)):
            with self.subTest(cpus=cpus, gib=gib):
                result = recommend_concurrency(cpus, None if gib is None else gib * 1024 ** 3)
                self.assertEqual(result['concurrency'], expected)

    def test_settings_expose_recommendation_without_limiting_manual_eight(self):
        from scripts.tower_reducer.api import Application
        from scripts.tower_reducer.process_compute import InlineComputeBackend
        import threading
        application = Application.__new__(Application)
        application._worker_lock = threading.RLock()
        application.compute_backend = InlineComputeBackend()
        application.generation_concurrency = 'auto'
        with patch('scripts.tower_reducer.execution.available_cpu_count', return_value=10), \
             patch('scripts.tower_reducer.execution.total_memory_bytes', return_value=16 * 1024 ** 3):
            execution = application.execution_settings()
            self.assertEqual(execution['effective_concurrency'], 3)
            self.assertEqual(execution['auto_recommendation'], 3)
            self.assertEqual(execution['auto_rule']['memory_gib_per_worker'], 4)
            application.generation_concurrency = 8
            self.assertEqual(application.execution_settings()['effective_concurrency'], 8)
