"""Stop and restored configuration work through the actual local HTTP API."""
import threading
import time
from unittest.mock import patch

from scripts.tests.test_api import ApiContractCase
from scripts.tests.project_fixtures import read_project_fixture


class JobControlsTests(ApiContractCase):
    def test_stop_reaches_current_search_and_releases_capacity_for_new_batch(self):
        from scripts.tower_reducer import api
        from scripts.tower_reducer.placement import SearchBudget
        application = self.start_server(limits=api.ApiLimits(active_jobs=1))
        imported = self.import_files([('hr0029_m.bytes', read_project_fixture('hr0029_m.bytes'))])
        entered = threading.Event()
        def computing(*args, search_budget=None, **kwargs):
            entered.set()
            budget = search_budget or SearchBudget()
            while True:
                budget.use()
                time.sleep(.001)
        with patch.object(api, 'plan_joint_layout', side_effect=computing):
            job_id = self.start_job(imported['import_id'])
            self.assertTrue(entered.wait(3))
            self.assertEqual(self.request('POST', '/api/jobs/'+job_id+'/stop', json_body={})[0], 202)
            stopped = self.wait_job(job_id)
            self.assertEqual(stopped['status'], 'interrupted')
            self.assertEqual(self.rows(stopped)[0]['status'], 'interrupted')
            self.assertEqual(stopped['artifacts'], [])
        new_job = self.start_job(imported['import_id'])
        self.assertNotEqual(new_job, job_id)
        self.assertEqual(self.wait_job(new_job)['status'], 'succeeded')

    def test_stop_interrupts_current_and_queue_preserves_completed_output_and_can_rerun(self):
        application = self.start_server()
        imported = self.import_files([(name, read_project_fixture(name)) for name in
            ('mxd0057v1_m.bytes', 'hr0029_m.bytes', 'hr0044_m.bytes')])
        job_id = self.start_job(imported['import_id'])
        completed = self.wait_job(job_id)
        keys = tuple(completed['templates'])
        kept = completed['templates'][keys[2]]['artifacts'][0]['id']
        entered = threading.Event()
        release = threading.Event()
        self.addCleanup(release.set)
        original = application._run_template

        def computing(job, key):
            if key == keys[0]:
                entered.set()
                release.wait(5)
            return original(job, key)

        application._run_template = computing
        endpoint = '/api/jobs/' + job_id
        self.assertEqual(self.request('POST', endpoint+'/rerun/'+keys[0],
            json_body={'defaults': {'ratio': .25}})[0], 202)
        self.assertTrue(entered.wait(3))
        self.assertEqual(self.request('POST', endpoint+'/rerun/'+keys[1],
            json_body={'defaults': {'ratio': .25}})[0], 202)
        self.assert_error(self.request('POST', endpoint+'/stop', json_body={}, csrf=False), 403, 'csrf_failed')
        stopped = self.request('POST', endpoint+'/stop', json_body={})
        self.assertEqual(stopped[0], 202, stopped[3])
        self.assertTrue(stopped[2]['stop_requested'])
        release.set()
        final = self.wait_job(job_id)
        self.assertEqual(final['status'], 'interrupted')
        self.assertEqual([final['templates'][key]['status'] for key in keys],
            ['interrupted', 'interrupted', 'verified'])
        self.assertEqual(final['templates'][keys[2]]['artifacts'][0]['id'], kept)
        self.assertEqual(self.request('GET', endpoint+'/download/'+kept)[0], 200)
        self.assertEqual(self.request('POST', endpoint+'/rerun/'+keys[0],
            json_body={'defaults': {'ratio': .25}})[0], 202)
        self.assertEqual(self.wait_job(job_id)['templates'][keys[0]]['status'], 'verified')

    def test_rerun_returns_before_another_templates_readback_verification_finishes(self):
        from scripts.tower_reducer import storage
        application = self.start_server()
        imported = self.import_files([(name, read_project_fixture(name)) for name in
            ('mxd0057v1_m.bytes', 'hr0029_m.bytes')])
        job_id = self.start_job(imported['import_id'])
        completed = self.wait_job(job_id)
        keys = tuple(completed['templates'])
        entered = threading.Event()
        release = threading.Event()
        returned = threading.Event()
        self.addCleanup(release.set)
        real_verify = storage.verify_output
        results = []

        def blocked_verify(*args, **kwargs):
            if threading.current_thread().name.startswith('tower-job-') and not release.is_set():
                entered.set()
                release.wait(5)
            return real_verify(*args, **kwargs)

        with patch.object(storage, 'verify_output', side_effect=blocked_verify):
            self.assertEqual(self.request('POST', '/api/jobs/'+job_id+'/rerun/'+keys[0],
                json_body={'defaults': {'ratio': .25}})[0], 202)
            self.assertTrue(entered.wait(3))
            def submit():
                results.append(self.request('POST', '/api/jobs/'+job_id+'/rerun/'+keys[1],
                    json_body={'defaults': {'ratio': .25}}))
                returned.set()
            request_thread = threading.Thread(target=submit)
            request_thread.start()
            try:
                self.assertTrue(returned.wait(1), 'rerun waited for unrelated template verification')
                self.assertEqual(results[0][0], 202, results[0][3])
            finally:
                release.set()
                request_thread.join(5)
                self.wait_job(job_id)

    def test_history_sources_restore_a_new_independent_import(self):
        self.start_server()
        imported = self.import_files([('hr0029_m.bytes', read_project_fixture('hr0029_m.bytes'))])
        job_id = self.start_job(imported['import_id'])
        self.wait_job(job_id)
        source_before = self.repository.get(job_id).snapshot()
        restored = self.request('POST', '/api/jobs/'+job_id+'/import', json_body={})
        self.assertEqual(restored[0], 200, restored[3])
        self.assertNotEqual(restored[2]['import_id'], imported['import_id'])
        self.assertEqual(restored[2]['files'][0]['sha256'], imported['files'][0]['sha256'])
        self.assertEqual(self.repository.get(job_id).snapshot(), source_before)
        second = self.start_job(restored[2]['import_id'])
        self.assertNotEqual(second, job_id)
        self.assertEqual(self.wait_job(second)['status'], 'succeeded')

    def test_history_restore_chunks_use_one_upload_slot_and_release_it_before_merge(self):
        from scripts.tower_reducer.api import ApiLimits
        from scripts.tower_reducer.storage import InputSnapshot
        application = self.start_server(limits=ApiLimits(active_uploads=1, file_count=1))
        job=self.repository.create([InputSnapshot(read_project_fixture(name), name)
            for name in ('hr0029_m.bytes','hr0044_m.bytes')])
        before=job.snapshot()
        endpoint='/api/jobs/'+job.job_id+'/import'
        restored=self.request('POST',endpoint,json_body={})
        self.assertEqual(restored[0],200,restored[3])
        self.assertEqual(len(restored[2]['files']),2)
        self.assertEqual({row['source_template_key'] for row in restored[2]['files']},set(before['templates']))
        self.assertEqual(application.bootstrap()['resources']['active_uploads'],0)
        self.assertEqual(job.snapshot(),before)
        self.assertEqual(self.request('POST',endpoint,json_body={})[0],200)

    def test_preview_verification_does_not_block_another_rows_rerun(self):
        from scripts.tower_reducer import storage
        self.start_server()
        imported = self.import_files([(name, read_project_fixture(name)) for name in
            ('mxd0057v1_m.bytes', 'hr0029_m.bytes')])
        job_id = self.start_job(imported['import_id'])
        completed = self.wait_job(job_id)
        keys = tuple(completed['templates'])
        entered, release, returned = threading.Event(), threading.Event(), threading.Event()
        self.addCleanup(release.set)
        real_verify = storage.verify_output
        def verify(*args, **kwargs):
            if not threading.current_thread().name.startswith('tower-job-') and not release.is_set():
                entered.set()
                release.wait(5)
            return real_verify(*args, **kwargs)
        results, previews = [], []
        with patch.object(storage, 'verify_output', side_effect=verify):
            preview_thread = threading.Thread(target=lambda: previews.append(self.request(
                'GET', '/api/jobs/'+job_id+'/preview/'+keys[0])))
            preview_thread.start()
            self.assertTrue(entered.wait(3))
            def submit():
                results.append(self.request('POST', '/api/jobs/'+job_id+'/rerun/'+keys[1],
                    json_body={'defaults': {'ratio': .25}}))
                returned.set()
            request_thread = threading.Thread(target=submit)
            request_thread.start()
            try:
                self.assertTrue(returned.wait(1), 'read-only preview monopolized the job manifest lock')
                self.assertEqual(results[0][0], 202, results[0][3])
            finally:
                release.set()
                request_thread.join(5)
                preview_thread.join(5)
                self.wait_job(job_id)
        self.assertEqual(previews[0][0], 200, previews[0][3])
