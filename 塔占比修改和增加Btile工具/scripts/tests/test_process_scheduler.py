"""Spawned computation, parent-only publication and global FIFO admission."""
from functools import partial
import multiprocessing
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from scripts.tests.test_api import FakeSyncService
from scripts.tests.project_fixtures import read_project_fixture
from scripts.tower_reducer.api import Application, ApiError
from scripts.tower_reducer.settings import LocalSettings, load_settings, save_settings
from scripts.tower_reducer.storage import JobRepository


def held_worker(release, connection, cancelled, key, raw):
    """Use the production IPC, then hold a real child until the test releases it."""
    from scripts.tower_reducer.process_compute import run_template_worker
    connection.send(('call', 'add_log', ('worker-pid:' + str(os.getpid()), key), {}))
    connection.recv()
    while not release.wait(.01):
        if cancelled.is_set():
            try:
                connection.send(('cancelled',))
            except (BrokenPipeError, OSError):
                pass
            connection.close()
            return
    run_template_worker(connection, cancelled, key, raw)


def crashed_worker(connection, cancelled, key, raw):
    os._exit(23)


def uncooperative_worker(connection, cancelled, key, raw):
    while True:
        time.sleep(.05)


class ProcessSchedulerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.settings_path = self.root / 'settings.json'
        self.repository = JobRepository(self.root / 'jobs')
        self.applications = []
        self.addCleanup(self.close_apps)

    def close_apps(self):
        for application in self.applications:
            application.close()

    def application(self, *, concurrency=3, backend=None):
        save_settings(LocalSettings(generation_concurrency=concurrency), self.settings_path)
        application = Application(tool_root=self.root, repository=self.repository,
            settings_path=self.settings_path, discovery_root=self.root,
            sync_service=FakeSyncService(), compute_backend=backend)
        self.applications.append(application)
        return application

    def submit(self, application, names=('hr0029_m.bytes',)):
        imported = application.import_files([(name, read_project_fixture(name)) for name in names])
        return application.create_job({'import_id': imported['import_id'], 'defaults': {}, 'overrides': {}})['job_id']

    def eventually(self, condition, seconds=8):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            value = condition()
            if value:
                return value
            time.sleep(.02)
        self.fail('condition did not become true before deadline')

    def terminal(self, application, job_id):
        return self.eventually(lambda: (payload if (payload := application.job_payload(job_id))['status'] in
            {'succeeded', 'failed', 'partial_failed', 'interrupted'} else None), 15)

    def held_backend(self):
        from scripts.tower_reducer.process_compute import ProcessComputeBackend
        release = multiprocessing.get_context('spawn').Event()
        self.addCleanup(release.set)
        return ProcessComputeBackend(worker_target=partial(held_worker, release)), release

    def test_three_distinct_child_pids_overlap_and_excess_waits_in_fifo(self):
        backend, release = self.held_backend()
        application = self.application(backend=backend)
        jobs = [self.submit(application) for _ in range(5)]
        self.eventually(lambda: len(backend.active_pids()) == 3)
        resources = application.bootstrap()['resources']
        self.assertEqual((resources['active_jobs'], resources['queued_jobs']), (3, 2))
        pids = backend.active_pids()
        self.assertEqual(len(set(pids.values())), 3)
        self.assertNotIn(os.getpid(), pids.values())
        self.assertEqual(application.job_payload(jobs[3])['status'], 'queued')
        self.assertEqual(application.job_payload(jobs[3])['execution']['queue_position'], 1)
        self.assertEqual(application.job_payload(jobs[4])['execution']['queue_position'], 2)
        release.set()
        for job_id in jobs:
            result = self.terminal(application, job_id)
            self.assertEqual(result['status'], 'succeeded', result)
        self.eventually(lambda: application.bootstrap()['resources']['active_jobs'] == 0)
        self.assertEqual(backend.active_pids(), {})

    def test_stop_removes_queued_job_and_releases_running_slot_without_artifacts(self):
        backend, release = self.held_backend()
        application = self.application(concurrency=1, backend=backend)
        jobs = [self.submit(application) for _ in range(3)]
        self.eventually(lambda: len(backend.active_pids()) == 1)
        application.stop_job(jobs[1], {})
        self.assertEqual(self.terminal(application, jobs[1])['status'], 'interrupted')
        self.assertEqual(application.job_payload(jobs[2])['execution']['queue_position'], 1)
        application.stop_job(jobs[0], {})
        stopped = self.terminal(application, jobs[0])
        self.assertEqual(stopped['artifacts'], [])
        self.eventually(lambda: set(backend.active_pids()) == {jobs[2]})
        release.set()
        self.assertEqual(self.terminal(application, jobs[2])['status'], 'succeeded')

    def test_reruns_share_one_job_slot_and_duplicate_guard_while_globally_queued(self):
        backend, release = self.held_backend()
        application = self.application(concurrency=1, backend=backend)
        blocking = self.submit(application)
        waiting = self.submit(application, ('hr0029_m.bytes', 'hr0044_m.bytes'))
        keys = tuple(self.repository.get(waiting).snapshot()['templates'])
        with self.assertRaises(ApiError) as raised:
            application.rerun(waiting, keys[0], {'defaults': {}})
        self.assertEqual(raised.exception.code, 'template_busy')
        application.stop_job(waiting, {})
        self.terminal(application, waiting)
        first = application.rerun(waiting, keys[0], {'defaults': {'seed': 5}})
        second = application.rerun(waiting, keys[1], {'defaults': {'seed': 9}})
        self.assertEqual((first['attempt_id'], second['attempt_id']), (1, 1))
        self.assertEqual(application.bootstrap()['resources']['queued_jobs'], 1)
        with self.assertRaises(ApiError):
            application.rerun(waiting, keys[1], {'defaults': {}})
        release.set()
        self.terminal(application, blocking)
        final = self.terminal(application, waiting)
        self.assertEqual(final['status'], 'succeeded')
        self.assertEqual([final['templates'][key]['parameters']['seed'] for key in keys], [5, 9])

    def test_output_registration_and_signing_remain_in_parent_process(self):
        application = self.application()
        registration_pids = []
        from scripts.tower_reducer.storage import AnalysisJob
        original = AnalysisJob.register_output
        def register(job, *args, **kwargs):
            registration_pids.append(os.getpid())
            return original(job, *args, **kwargs)
        with patch.object(AnalysisJob, 'register_output', register):
            job_id = self.submit(application)
            final = self.terminal(application, job_id)
        self.assertEqual(final['status'], 'succeeded')
        self.assertEqual(registration_pids, [os.getpid()])
        artifact = self.repository.get(job_id).artifact_records()[0]
        self.assertTrue(self.repository.get(job_id).read_artifact(artifact['id']))

    def test_child_crash_releases_slot_and_does_not_grant_an_artifact(self):
        from scripts.tower_reducer.process_compute import ProcessComputeBackend
        application = self.application(concurrency=1, backend=ProcessComputeBackend(worker_target=crashed_worker))
        jobs = [self.submit(application) for _ in range(2)]
        for job_id in jobs:
            result = self.terminal(application, job_id)
            self.assertEqual(result['status'], 'failed')
            self.assertEqual(result['artifacts'], [])
        self.eventually(lambda: application.bootstrap()['resources']['active_jobs'] == 0)

    def test_noncooperative_child_is_terminated_on_stop_and_queue_continues(self):
        from scripts.tower_reducer.process_compute import ProcessComputeBackend
        backend = ProcessComputeBackend(worker_target=uncooperative_worker)
        application = self.application(concurrency=1, backend=backend)
        first, second = [self.submit(application) for _ in range(2)]
        self.eventually(lambda: len(backend.active_pids()) == 1)
        started = time.monotonic()
        application.stop_job(first, {})
        self.assertEqual(self.terminal(application, first)['status'], 'interrupted')
        self.assertLess(time.monotonic() - started, 4)
        self.eventually(lambda: set(backend.active_pids()) == {second})
        application.stop_job(second, {})
        self.assertEqual(self.terminal(application, second)['status'], 'interrupted')

    def test_close_reaps_children_and_interrupts_queued_work_without_new_admission(self):
        backend, release = self.held_backend()
        application = self.application(concurrency=1, backend=backend)
        jobs = [self.submit(application) for _ in range(3)]
        self.eventually(lambda: len(backend.active_pids()) == 1)
        application.close()
        self.assertEqual(backend.active_pids(), {})
        self.assertEqual(application.bootstrap()['resources']['active_jobs'], 0)
        self.assertEqual(application.bootstrap()['resources']['queued_jobs'], 0)
        for job_id in jobs:
            self.assertEqual(application.job_payload(job_id)['status'], 'interrupted')
        with self.assertRaises(ApiError) as raised:
            self.submit(application)
        self.assertEqual(raised.exception.code, 'server_stopping')

    def test_process_results_match_inline_algorithms_for_all_generation_modes(self):
        from scripts.tower_reducer.process_compute import InlineComputeBackend
        from scripts.tests.test_modifier_api import untowered
        from scripts.tests.test_increase_engine import source
        application = self.application()
        cases = [(read_project_fixture('hr0029_m.bytes'), {}),
            (untowered(), {'mode': 'increase', 'increase': {'target_mode': 'count',
                'added_tiles': 6, 'regions': ['bottom'], 'stack_count': 2, 'auto_translate': False}}),
            (source(total=12, b=6), {'mode': 'ordinary_add', 'ordinary_add': {'added_tiles': 3}})]
        for raw, defaults in cases:
            outputs = []
            process_backend = application.compute_backend
            for backend in (process_backend, InlineComputeBackend()):
                application.compute_backend = backend
                imported = application.import_files([('source_m.bytes', raw)])
                job_id = application.create_job({'import_id': imported['import_id'],
                    'defaults': defaults, 'overrides': {}})['job_id']
                result = self.terminal(application, job_id)
                self.assertEqual(result['status'], 'succeeded', result)
                job = self.repository.get(job_id)
                outputs.append(job.read_artifact(job.artifact_records()[0]['id']))
                self.eventually(lambda: application.bootstrap()['resources']['active_jobs'] == 0)
            self.assertEqual(outputs[0], outputs[1])
            application.compute_backend = process_backend

    def test_stop_state_write_failure_still_releases_global_slot(self):
        backend, release = self.held_backend()
        application = self.application(concurrency=1, backend=backend)
        first, second = [self.submit(application) for _ in range(2)]
        self.eventually(lambda: set(backend.active_pids()) == {first})
        with patch.object(application, '_interrupt_job', side_effect=OSError('disk unavailable')):
            with self.assertLogs(level='ERROR'):
                application.stop_job(first, {})
                self.eventually(lambda: set(backend.active_pids()) == {second}, 4)
        release.set()
        self.assertEqual(self.terminal(application, second)['status'], 'succeeded')

    def test_execution_setting_persists_validates_and_live_capacity_dispatches_queue(self):
        backend, release = self.held_backend()
        application = self.application(concurrency=1, backend=backend)
        jobs = [self.submit(application) for _ in range(3)]
        before = self.settings_path.read_bytes()
        for invalid in (0, 9, True, 1.5, '3', None):
            with self.assertRaises(ApiError):
                application.update_execution({'generation_concurrency': invalid})
            self.assertEqual(self.settings_path.read_bytes(), before)
        result = application.update_execution({'generation_concurrency': 3})
        self.assertEqual(result['generation_concurrency'], 3)
        self.assertEqual(load_settings(self.settings_path).generation_concurrency, 3)
        self.eventually(lambda: len(backend.active_pids()) == 3)
        automatic = application.update_execution({'generation_concurrency': 'auto'})
        self.assertGreaterEqual(automatic['effective_concurrency'], 1)
        self.assertLessEqual(automatic['effective_concurrency'], 8)
        self.assertEqual(load_settings(self.settings_path).generation_concurrency, 'auto')
        release.set()
        for job_id in jobs:
            self.terminal(application, job_id)
