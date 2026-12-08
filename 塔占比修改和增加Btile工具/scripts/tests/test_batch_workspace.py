"""Persisted split jobs and capability-checked delivery across every batch."""
import importlib
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import zipfile

from scripts.tests.test_api import FakeSyncService
from scripts.tests.test_rewrite import synthetic
from scripts.tests.test_storage import HookOps
from scripts.tower_reducer.api import Application, ApiError, ApiLimits
from scripts.tower_reducer.rewrite import rewrite_template
from scripts.tower_reducer.settings import LocalSettings, save_settings
from scripts.tower_reducer.storage import JobRepository, read_regular
from scripts.tower_reducer.template_reader import decode_template


class BatchWorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.repo = JobRepository(self.root / 'runtime' / 'jobs')
        self.settings = self.root / 'runtime' / 'settings.json'
        self.output = self.root / 'output'
        self.output.mkdir()
        save_settings(LocalSettings(export_root=str(self.output)), self.settings)
        self.app = Application(tool_root=self.root, repository=self.repo,
            settings_path=self.settings, discovery_root=self.root,
            sync_service=FakeSyncService(), limits=ApiLimits(active_jobs=100))
        # Preparation and actual repository creation stay real; CPU workers are
        # outside this service's responsibility and are deliberately held queued.
        self.worker_patch = patch.object(self.app, '_start_worker', return_value=None)
        self.worker_patch.start()
        self.addCleanup(self.worker_patch.stop)

    def service(self, app=None):
        module = 'scripts.tower_reducer.batch_workspace'
        self.assertIsNotNone(importlib.util.find_spec(module), 'batch workspace service must exist')
        return importlib.import_module(module).BatchWorkspaces(app or self.app)

    def imported(self, count=3, duplicate=False):
        raw, self.plan = synthetic()
        files = [(f'{index}_m.bytes', raw if duplicate else raw + b'\x78' + bytes([index]))
                 for index in range(count)]
        return self.app.import_files(files)

    def payload(self, imported, count=2):
        return {'import_id': imported['import_id'], 'defaults': {'ratio': 0.1},
                'overrides': {}, 'batch_count': count, 'request_id': 'workspace-request-001'}

    def prepared(self, service, payload):
        created = service.create(payload)
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            result = service.get(created['workspace_id'])
            if result['preparation_status'] != 'preparing':
                return result
            time.sleep(.005)
        self.fail('workspace preparation did not finish')

    def produce(self, workspace, name='shared'):
        for child in workspace['jobs']:
            job = self.repo.get(child['job_id'])
            for index, key in enumerate(job.snapshot()['templates']):
                raw = job.read_source(key)
                output_name = name if index == 0 else name + str(index + 1)
                self.assertIsNotNone(job.register_output(key,
                    rewrite_template(raw, self.plan, output_name), self.plan, output_name))
            job.set_status('succeeded')

    def commit(self, service, workspace_id, preview):
        return service.export(workspace_id, {'action': 'commit', 'plan_id': preview['plan_id'],
            'confirmation_token': preview['confirmation_token'], 'conflict_decisions': {}})

    def test_split_is_balanced_and_overrides_stay_with_their_file(self):
        service = self.service()
        imported = self.imported(5)
        payload = self.payload(imported, 3)
        payload['overrides'][imported['files'][3]['file_id']] = {'ratio': 0.2, 'seed': 41}
        workspace = self.prepared(service, payload)
        self.assertEqual(workspace['preparation_status'], 'ready', workspace)
        self.assertEqual([row['input_count'] for row in workspace['jobs']], [2, 2, 1])
        jobs = [self.repo.get(row['job_id']) for row in workspace['jobs']]
        ratios = [row['parameters']['ratio'] for job in jobs for row in job.snapshot()['templates'].values()]
        self.assertEqual(ratios, [0.1, 0.1, 0.1, 0.2, 0.1])
        self.assertEqual(workspace['progress'], {'completed': 0, 'total': 5, 'percent': 0})
        self.assertEqual(workspace['queued_count'], 3)
        jobs[0].update_template(next(iter(jobs[0].snapshot()['templates'])), parameters={'ratio': 0.3})
        self.assertEqual(next(iter(jobs[1].snapshot()['templates'].values()))['parameters']['ratio'], 0.1)

    def test_auto_batches_follow_current_capacity_and_retry_keeps_the_original_split(self):
        self.assertEqual(LocalSettings().generation_concurrency, 'auto')
        self.app.generation_concurrency = 4
        service = self.service()
        payload = self.payload(self.imported(5), 'auto')
        group = self.prepared(service, payload)
        self.assertEqual([row['input_count'] for row in group['jobs']], [2, 1, 1, 1])
        self.app.generation_concurrency = 2
        self.assertEqual(service.create(payload)['batch_count'], 4)
        one = self.payload(self.imported(1))
        one.pop('batch_count')
        one['request_id'] = 'auto-single-template'
        self.assertEqual(self.prepared(service, one)['batch_count'], 1)

    def test_stop_all_requests_every_unfinished_child_without_touching_other_workspaces(self):
        service = self.service()
        group = self.prepared(service, self.payload(self.imported(3), 3))
        other = self.prepared(service, dict(self.payload(self.imported(1), 1), request_id='other-workspace-001'))
        finished = self.repo.get(group['jobs'][0]['job_id'])
        finished.set_status('succeeded')
        calls = []
        def stop(job_id, payload):
            calls.append(job_id)
            self.app._interrupt_job(self.repo.get(job_id))
            return {'job_id': job_id, 'stop_requested': True}
        with patch.object(self.app, 'stop_job', side_effect=stop):
            result = service.stop(group['workspace_id'], {})
            service.stop(group['workspace_id'], {})
        self.assertEqual(calls, [row['job_id'] for row in group['jobs'][1:]])
        self.assertTrue(result['stop_requested'])
        self.assertEqual(self.repo.get(other['jobs'][0]['job_id']).snapshot()['status'], 'queued')
        with self.assertRaises(ApiError):
            service.stop(group['workspace_id'], {'job_id': other['jobs'][0]['job_id']})

    def test_stop_during_child_creation_stops_that_child_and_never_queues_the_rest(self):
        service = self.service()
        entered, release = threading.Event(), threading.Event()
        create = self.app.create_job
        def slow_create(payload):
            entered.set()
            self.assertTrue(release.wait(5))
            return create(payload)
        calls = []
        def stop(job_id, payload):
            calls.append(job_id)
            self.app._interrupt_job(self.repo.get(job_id))
            return {'job_id': job_id, 'stop_requested': True}
        with patch.object(self.app, 'create_job', side_effect=slow_create), patch.object(self.app, 'stop_job', side_effect=stop):
            group = service.create(self.payload(self.imported(3), 3))
            self.assertTrue(entered.wait(5))
            service.stop(group['workspace_id'], {})
            release.set()
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                result = service.get(group['workspace_id'])
                if result['preparation_status'] != 'preparing':
                    break
                time.sleep(.005)
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(list(self.repo.root.glob('job-*'))), 1)
        self.assertTrue(result['stop_requested'])
        self.assertEqual([row['status'] for row in result['jobs']], ['interrupted'] * 3)
        self.assertEqual(result['progress']['percent'], 100)

    def test_stop_all_reports_one_failure_but_still_stops_the_other_children(self):
        service = self.service()
        group = self.prepared(service, self.payload(self.imported(2), 2))
        def stop(job_id, payload):
            if job_id == group['jobs'][0]['job_id']:
                raise ApiError(409, 'cannot_stop', '请重试')
            self.app._interrupt_job(self.repo.get(job_id))
            return {'job_id': job_id, 'stop_requested': True}
        with patch.object(self.app, 'stop_job', side_effect=stop):
            result = service.stop(group['workspace_id'], {})
        self.assertEqual(result['stop_errors'][0]['job_id'], group['jobs'][0]['job_id'])
        self.assertEqual(self.repo.get(group['jobs'][1]['job_id']).snapshot()['status'], 'interrupted')

    def test_stop_during_preflight_skips_the_remaining_files(self):
        service=self.service()
        imported=self.imported(3)
        entered,release=threading.Event(),threading.Event()
        read=self.app._import_snapshot
        checked=[]
        def held_read(folder,row):
            checked.append(row['file_id'])
            entered.set()
            self.assertTrue(release.wait(5))
            return read(folder,row)
        with patch.object(self.app,'_import_snapshot',side_effect=held_read):
            group=service.create(self.payload(imported,3))
            self.assertTrue(entered.wait(5))
            service.stop(group['workspace_id'],{})
            release.set()
            deadline=time.monotonic()+5
            while time.monotonic()<deadline:
                result=service.get(group['workspace_id'])
                if result['preparation_status']!='preparing':break
                time.sleep(.005)
        self.assertEqual(len(checked),1)
        self.assertFalse(list(self.repo.root.glob('job-*')))
        self.assertEqual(result['status'],'interrupted')

    def test_progress_counts_duplicates_and_failed_inputs_and_cannot_reach_100_while_running(self):
        service = self.service()
        imported = self.imported(3, duplicate=True)
        workspace = self.prepared(service, self.payload(imported, 1))
        child = workspace['jobs'][0]
        self.assertEqual((child['input_count'], child['template_count']), (3, 1))
        self.produce(workspace)
        job = self.repo.get(child['job_id'])
        job.set_status('running')
        pending = service.get(workspace['workspace_id'])
        self.assertEqual(pending['progress']['completed'], 3)
        self.assertLess(pending['progress']['percent'], 100)
        job.set_status('succeeded')
        self.assertEqual(service.get(workspace['workspace_id'])['progress'],
                         {'completed': 3, 'total': 3, 'percent': 100})
        bad = self.app.import_files([('bad_m.bytes', b'invalid')])
        failed = self.prepared(service, dict(self.payload(bad, 1), request_id='failed-import-request'))
        bad_job = self.repo.get(failed['jobs'][0]['job_id'])
        bad_job.set_status('failed')
        result = service.get(failed['workspace_id'])
        self.assertEqual((result['progress']['completed'], result['progress']['percent']), (1, 100))
        self.assertEqual(result['status'], 'failed')

    def test_idempotent_creation_survives_reload_and_rejects_changed_payload(self):
        service = self.service()
        payload = self.payload(self.imported(4), 2)
        first = self.prepared(service, payload)
        again = self.service().create(payload)
        self.assertEqual([r['job_id'] for r in again['jobs']], [r['job_id'] for r in first['jobs']])
        self.assertEqual(len(list(self.repo.root.glob('job-*'))), 2)
        self.assertEqual(self.service().list_recent()[0]['workspace_id'], first['workspace_id'])
        with self.assertRaises(ApiError) as caught:
            service.create(dict(payload, batch_count=1))
        self.assertEqual(caught.exception.code, 'request_changed')

    def test_invalid_payloads_make_no_workspace_and_preflight_failure_creates_no_jobs(self):
        service = self.service()
        imported = self.imported(3)
        payload = self.payload(imported)
        for invalid in [dict(payload, batch_count=0), dict(payload, batch_count=True),
                        dict(payload, batch_count=4), dict(payload, unknown=1),
                        dict(payload, overrides={'unknown': {'ratio': .1}}),
                        dict(payload, defaults={'ratio': 5})]:
            with self.subTest(payload=invalid), self.assertRaises(ApiError):
                service.create(invalid)
        self.assertEqual(service.list_recent(), [])
        path = self.app.import_root / imported['import_id'] / 'files' / (imported['files'][2]['file_id'] + '.bytes')
        path.chmod(0o600)
        path.write_bytes(b'tampered')
        failed = self.prepared(service, payload)
        self.assertEqual(failed['preparation_status'], 'failed')
        self.assertEqual(failed['preparation_error']['code'], 'import_state_invalid')
        self.assertFalse(any(row['job_id'] for row in failed['jobs']))
        self.assertFalse(list(self.repo.root.glob('job-*')))
        self.assertLess(failed['progress']['percent'], 100)

    def test_partial_child_submission_is_explicit_and_retry_never_duplicates_completed_children(self):
        service = self.service()
        payload = self.payload(self.imported(3), 3)
        original = self.app.create_job
        call = [0]
        def fail_second(request):
            call[0] += 1
            if call[0] == 2:
                raise ApiError(409, 'job_create_failed', 'cannot create child')
            return original(request)
        with patch.object(self.app, 'create_job', side_effect=fail_second):
            result = self.prepared(service, payload)
        self.assertEqual(result['preparation_status'], 'failed')
        self.assertEqual(sum(bool(row['job_id']) for row in result['jobs']), 1)
        self.assertTrue(all(row['error'] for row in result['jobs'][1:]))
        repeated = service.create(payload)
        self.assertEqual([r['job_id'] for r in repeated['jobs']], [r['job_id'] for r in result['jobs']])
        self.assertEqual(len(list(self.repo.root.glob('job-*'))), 1)

    def test_combined_export_versions_names_globally_and_reads_true_owners(self):
        service = self.service()
        workspace = self.prepared(service, self.payload(self.imported(3), 3))
        self.produce(workspace)
        (self.output / 'shared_m.bytes').write_bytes(b'existing owner')
        preview = service.export(workspace['workspace_id'], {'action': 'preview'})
        self.assertEqual([r['filename'] for r in preview['items']],
                         ['sharedv2_m.bytes', 'sharedv3_m.bytes', 'sharedv4_m.bytes'])
        self.assertTrue(all(row['job_id'] for row in preview['items']))
        result = self.commit(service, workspace['workspace_id'], preview)
        self.assertTrue(result['ok'], result)
        self.assertEqual((self.output / 'shared_m.bytes').read_bytes(), b'existing owner')
        for child, suffix in zip(workspace['jobs'], (2, 3, 4)):
            record = self.repo.get(child['job_id']).artifact_records()[0]
            self.assertEqual(record['filename'], f'sharedv{suffix}_m.bytes')
            self.assertEqual(decode_template((self.output / record['filename']).read_bytes()).template_id,
                             f'sharedv{suffix}')

    def test_combined_zip_contains_every_child_with_safe_unique_names_and_blocks_bad_artifact(self):
        service = self.service()
        workspace = self.prepared(service, self.payload(self.imported(3), 3))
        self.produce(workspace)
        raw, name, mime = service.download(workspace['workspace_id'])
        self.assertEqual((name, mime), ('tower-batches.zip', 'application/zip'))
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            self.assertEqual(archive.namelist(), ['shared_m.bytes', 'sharedv2_m.bytes', 'sharedv3_m.bytes'])
            for filename in archive.namelist():
                self.assertEqual(decode_template(archive.read(filename)).template_id, filename[:-8])
        job = self.repo.get(workspace['jobs'][1]['job_id'])
        artifact = job.artifact_records()[0]
        path = job.directory / artifact['relative_path']
        path.chmod(0o600)
        path.write_bytes(b'changed')
        with self.assertRaises(ApiError) as caught:
            service.download(workspace['workspace_id'])
        self.assertEqual(caught.exception.code, 'artifact_invalid')

    def test_no_op_unedited_is_explicit_unavailable_and_unfinished_jobs_are_warned(self):
        service = self.service()
        workspace = self.prepared(service, self.payload(self.imported(3), 3))
        first = self.repo.get(workspace['jobs'][0]['job_id'])
        key = next(iter(first.snapshot()['templates']))
        first.update_template(key, status='no_op')
        first.set_status('no_op')
        second = self.repo.get(workspace['jobs'][1]['job_id'])
        key = next(iter(second.snapshot()['templates']))
        second.register_output(key, rewrite_template(second.read_source(key), self.plan, 'good'), self.plan, 'good')
        second.set_status('succeeded')
        preview = service.export(workspace['workspace_id'], {'action': 'preview'})
        self.assertEqual([r['classification'] for r in preview['items']], ['no_op', 'create', 'blocked'])
        self.assertEqual(preview['eligible_count'], 1)
        self.assertEqual(preview['unavailable_count'], 2)
        self.assertTrue(preview['warnings'])
        self.assertTrue(preview['items'][0]['reason'])
        self.assertTrue(preview['items'][2]['reason'])
        self.assertTrue(all(item['source_template_id'] for item in preview['items']))

    def test_revision_and_target_changes_invalidate_plan_without_any_output(self):
        service = self.service()
        workspace = self.prepared(service, self.payload(self.imported(2), 2))
        self.produce(workspace)
        preview = service.export(workspace['workspace_id'], {'action': 'preview'})
        job = self.repo.get(workspace['jobs'][1]['job_id'])
        job.add_log('revision changed')
        with self.assertRaises(ApiError) as caught:
            self.commit(service, workspace['workspace_id'], preview)
        self.assertEqual(caught.exception.code, 'plan_stale')
        self.assertFalse(list(self.output.iterdir()))
        preview = service.export(workspace['workspace_id'], {'action': 'preview'})
        (self.output / 'shared_m.bytes').write_bytes(b'concurrent owner')
        with self.assertRaises(ApiError) as caught:
            self.commit(service, workspace['workspace_id'], preview)
        self.assertEqual(caught.exception.code, 'target_changed')
        self.assertEqual(list(self.output.iterdir()), [self.output / 'shared_m.bytes'])

    def test_async_export_status_does_not_wait_for_child_io_and_preserves_partial_failure(self):
        service = self.service()
        workspace = self.prepared(service, self.payload(self.imported(2), 2))
        self.produce(workspace)
        preview = service.export(workspace['workspace_id'], {'action': 'preview'})
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        def block(stage, path):
            if stage == 'export_before_commit' and path.name == 'sharedv2_m.bytes':
                entered.set()
                release.wait(5)
                raise OSError('private disk detail')
        self.repo.file_ops = HookOps(block)
        payload = {'action': 'start', 'plan_id': preview['plan_id'],
            'confirmation_token': preview['confirmation_token'], 'conflict_decisions': {}}
        started = service.export(workspace['workspace_id'], payload)
        self.assertTrue(entered.wait(4))
        status = service.export(workspace['workspace_id'], {'action': 'status', 'task_id': started['task_id']})
        self.assertEqual((status['status'], status['completed'], status['total']), ('running', 1, 2))
        self.assertEqual(service.export(workspace['workspace_id'], payload)['task_id'], started['task_id'])
        release.set()
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            status = service.export(workspace['workspace_id'], {'action': 'status', 'task_id': started['task_id']})
            if status['status'] != 'running':
                break
            time.sleep(.005)
        self.assertEqual(status['status'], 'failed', status)
        self.assertEqual([r['status'] for r in status['result']['items']], ['exported', 'failed'])
        self.assertNotIn('private disk detail', str(status))

    def test_attach_keeps_existing_children_and_adds_independent_job_once_after_reload(self):
        service = self.service()
        workspace = self.prepared(service, self.payload(self.imported(3), 2))
        imported = self.imported(2, duplicate=True)
        added = self.app.create_job({'import_id': imported['import_id'], 'defaults': {'ratio': .2},
                                    'overrides': {}, 'request_id': 'standalone-attach-request'})
        payload = {'job_id': added['job_id'], 'request_id': 'attach-request-001'}
        attached = service.attach(workspace['workspace_id'], payload)
        self.assertEqual([r['job_id'] for r in attached['jobs'][:2]], [r['job_id'] for r in workspace['jobs']])
        self.assertEqual(attached['jobs'][2]['label'], '批次 3')
        self.assertEqual((attached['batch_count'], attached['progress']['total']), (3, 5))
        self.assertEqual(attached['jobs'][2]['input_count'], 2)
        retried = self.service().attach(workspace['workspace_id'], payload)
        self.assertEqual(len(retried['jobs']), 3)
        with self.assertRaises(ApiError) as caught:
            service.attach(workspace['workspace_id'], {'job_id': workspace['jobs'][0]['job_id'],
                'request_id': payload['request_id']})
        self.assertEqual(caught.exception.code, 'request_changed')
        self.produce(attached)
        preview = service.export(workspace['workspace_id'], {'action': 'preview'})
        self.assertEqual([item['job_label'] for item in preview['items']], ['批次 1', '批次 1', '批次 2', '批次 3'])

    def test_attach_rejects_unknown_job_and_wrong_request_without_mutating_workspace(self):
        service = self.service()
        workspace = self.prepared(service, self.payload(self.imported(2), 1))
        for payload in [{'job_id': 'job-' + '0' * 32}, {'job_id': '../secret'},
                        {'job_id': workspace['jobs'][0]['job_id'], 'request_id': 'short'},
                        {'job_id': workspace['jobs'][0]['job_id'], 'unknown': True}]:
            with self.subTest(payload=payload), self.assertRaises(ApiError):
                service.attach(workspace['workspace_id'], payload)
        self.assertEqual(len(service.get(workspace['workspace_id'])['jobs']), 1)

    def test_partial_preparation_reports_uncreated_rows_and_exports_healthy_child(self):
        service = self.service()
        original = self.app.create_job
        call = [0]
        def fail_second(request):
            call[0] += 1
            if call[0] == 2:
                raise ApiError(409, 'job_create_failed', 'cannot create child')
            return original(request)
        with patch.object(self.app, 'create_job', side_effect=fail_second):
            workspace = self.prepared(service, self.payload(self.imported(3), 3))
        healthy = {'jobs': [workspace['jobs'][0]]}
        self.produce(healthy)
        preview = service.export(workspace['workspace_id'], {'action': 'preview'})
        self.assertEqual(len(preview['items']), 3)
        self.assertEqual([row['job_label'] for row in preview['items']], ['批次 1', '批次 2', '批次 3'])
        self.assertEqual((preview['eligible_count'], preview['unavailable_count']), (1, 2))
        self.assertTrue(all(row['reason'] for row in preview['items'][1:]))
        result = self.commit(service, workspace['workspace_id'], preview)
        self.assertEqual([row['status'] for row in result['items']], ['exported', 'blocked', 'blocked'])
        self.assertTrue((self.output / 'shared_m.bytes').exists())
        self.assertFalse(result['ok'])

    def test_one_partial_failed_child_makes_parent_partial_failed(self):
        service = self.service()
        workspace = self.prepared(service, self.payload(self.imported(2), 1))
        job = self.repo.get(workspace['jobs'][0]['job_id'])
        keys = list(job.snapshot()['templates'])
        job.register_output(keys[0], rewrite_template(job.read_source(keys[0]), self.plan, 'good'), self.plan, 'good')
        job.update_template(keys[1], status='failed')
        job.set_status('partial_failed')
        group = service.get(workspace['workspace_id'])
        self.assertEqual(group['status'], 'partial_failed')
        self.assertEqual(group['progress'], {'completed': 2, 'total': 2, 'percent': 100})

    def test_missing_child_record_does_not_hide_healthy_siblings_from_delivery(self):
        import shutil
        service = self.service()
        workspace = self.prepared(service, self.payload(self.imported(2), 2))
        self.produce(workspace)
        missing = self.repo.get(workspace['jobs'][1]['job_id'])
        shutil.rmtree(missing.directory)
        preview = service.export(workspace['workspace_id'], {'action': 'preview'})
        self.assertEqual([row['classification'] for row in preview['items']], ['create', 'blocked'])
        self.assertEqual(preview['items'][1]['job_id'], missing.job_id)
        result = self.commit(service, workspace['workspace_id'], preview)
        self.assertTrue((self.output / 'shared_m.bytes').exists())
        self.assertFalse(result['ok'])

    def test_child_persisted_before_submission_error_is_recovered_in_its_original_group(self):
        service = self.service()
        original = self.app.create_job
        def fail_after_creation(request):
            original(request)
            raise OSError('submission response lost')
        with patch.object(self.app, 'create_job', side_effect=fail_after_creation):
            workspace = self.prepared(service, self.payload(self.imported(3), 3))
        self.assertEqual(workspace['preparation_status'], 'failed')
        self.assertIsNotNone(workspace['jobs'][0]['job_id'])
        self.assertEqual(len(list(self.repo.root.glob('job-*'))), 1)
        reopened = self.service().get(workspace['workspace_id'])
        self.assertEqual(reopened['jobs'][0]['job_id'], workspace['jobs'][0]['job_id'])
        self.assertEqual(reopened['progress']['total'], 3)

    def test_last_child_invalid_effective_options_prevent_every_child_from_starting(self):
        service = self.service()
        imported = self.imported(3)
        payload = self.payload(imported, 3)
        payload['overrides'][imported['files'][2]['file_id']] = {'ratio': .8}
        workspace = self.prepared(service, payload)
        self.assertEqual(workspace['preparation_status'], 'failed')
        self.assertEqual(workspace['preparation_error']['code'], 'reduce_ratio_above_source')
        self.assertFalse(any(row['job_id'] for row in workspace['jobs']))
        self.assertFalse(list(self.repo.root.glob('job-*')))

    def test_corrupt_manifest_cannot_invent_total_or_unhandled_validation_error(self):
        service = self.service()
        imported = self.imported(3)
        folder = self.app.import_root / imported['import_id']
        manifest_path = folder / 'manifest.json'
        manifest = json.loads(manifest_path.read_text())
        manifest['files'][0]['file_id'] = ['not-an-id']
        manifest_path.write_text(json.dumps(manifest))
        with self.assertRaises(ApiError) as caught:
            service.create(self.payload(imported, 2))
        self.assertEqual(caught.exception.code, 'import_state_invalid')
        imported = self.imported(3)
        workspace = self.prepared(service, self.payload(imported, 2))
        path = service.root / (workspace['workspace_id'] + '.json')
        state = json.loads(path.read_text())
        state['input_count'] = 1
        path.write_text(json.dumps(state))
        with self.assertRaises(ApiError) as caught:
            service.get(workspace['workspace_id'])
        self.assertEqual(caught.exception.code, 'workspace_state_invalid')

    def test_attachment_waits_until_an_inflight_combined_confirmation_finishes(self):
        service = self.service()
        workspace = self.prepared(service, self.payload(self.imported(2), 2))
        self.produce(workspace)
        preview = service.export(workspace['workspace_id'], {'action': 'preview'})
        imported = self.imported(1)
        extra = self.app.create_job({'import_id': imported['import_id'], 'defaults': {'ratio': .1},
                                    'overrides': {}, 'request_id': 'extra-while-exporting'})
        entered, release, attached = threading.Event(), threading.Event(), threading.Event()
        self.addCleanup(release.set)
        def block(stage, path):
            if stage == 'export_before_commit':
                entered.set()
                release.wait(5)
        self.repo.file_ops = HookOps(block)
        service.export(workspace['workspace_id'], {'action': 'start', 'plan_id': preview['plan_id'],
            'confirmation_token': preview['confirmation_token'], 'conflict_decisions': {}})
        self.assertTrue(entered.wait(3))
        def attach():
            service.attach(workspace['workspace_id'], {'job_id': extra['job_id']})
            attached.set()
        worker = threading.Thread(target=attach)
        worker.start()
        self.assertFalse(attached.wait(.05), 'membership must remain the confirmed scope during writes')
        persisted = json.loads((service.root / (workspace['workspace_id'] + '.json')).read_text())
        self.assertEqual(len(persisted['jobs']), 2)
        release.set()
        worker.join(5)
        self.assertTrue(attached.is_set())
        self.assertEqual(len(service.get(workspace['workspace_id'])['jobs']), 3)

    def test_close_cancels_preparing_workspace_and_returns_without_waiting_for_blocked_io(self):
        service = self.service()
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        original = service._preflight
        def block(*args):
            entered.set()
            release.wait(5)
            return original(*args)
        payload = self.payload(self.imported(3), 3)
        with patch.object(service, '_preflight', side_effect=block):
            created = service.create(payload)
            self.assertTrue(entered.wait(2))
            started = time.monotonic()
            service.close(timeout=.02)
            self.assertLess(time.monotonic() - started, .3)
            with self.assertRaises(ApiError) as caught:
                service.create(payload)
            self.assertEqual(caught.exception.code, 'workspace_closed')
            release.set()
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                workspace = service.get(created['workspace_id'])
                if workspace['preparation_status'] != 'preparing':
                    break
                time.sleep(.005)
        self.assertEqual(workspace['preparation_status'], 'failed')
        self.assertEqual(workspace['preparation_error']['code'], 'workspace_closed')
        self.assertFalse(any(row['job_id'] for row in workspace['jobs']))
        self.assertFalse(list(self.repo.root.glob('job-*')))
        service.close(timeout=.02)

    def test_async_preview_reuses_request_and_status_is_workspace_scoped(self):
        service = self.service()
        workspace = self.prepared(service, self.payload(self.imported(2), 2))
        self.produce(workspace)
        payload = {'action': 'preview_start', 'request_id': 'preview-workspace-request'}
        started = service.export(workspace['workspace_id'], payload)
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            status = service.export(workspace['workspace_id'], {'action': 'status', 'task_id': started['task_id']})
            if status['status'] != 'running':
                break
            time.sleep(.005)
        self.assertEqual(status['status'], 'succeeded', status)
        self.assertEqual((status['verified'], status['verification_total']), (2, 2))
        self.assertEqual(len(status['result']['items']), 2)
        self.assertEqual(service.export(workspace['workspace_id'], payload)['task_id'], started['task_id'])
        with self.assertRaises(ApiError) as caught:
            service.export(workspace['workspace_id'], dict(payload, naming_rule='other{原模板ID}'))
        self.assertEqual(caught.exception.code, 'preview_request_changed')
        with self.assertRaises(ApiError) as caught:
            service.export('workspace-' + '0' * 32, {'action': 'status', 'task_id': started['task_id']})
        self.assertEqual(caught.exception.code, 'export_task_not_found')
