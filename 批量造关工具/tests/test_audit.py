import sqlite3
import unittest
from unittest.mock import patch

from test_crop_store import source_bytes
import batch_store


class AuditTests(unittest.TestCase):
    def test_group_repair_explores_both_tile_kinds(self):
        points = [(x,y,z) for z in range(3) for y in range(3,16,2) for x in range(3,14,2)]
        raw = source_bytes('dual',[(x,y,z,-10 if (x,y,z)==(3,3,0) or (y==3 and z==2 and x<=7)
                                   else -11) for x,y,z in points])
        draft,_,metrics = batch_store.produce('D',raw,{},17,'dual')
        self.assertEqual(len(draft['tiles']),126)
        fixed,_,detail = metrics['_alternate']
        self.assertEqual(len(fixed['tiles']),123)
        self.assertFalse(detail['deliveryErrors'])

    def setUp(self):
        from test_repository_sync import RepositorySyncTests
        self.fixture = RepositorySyncTests()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.store = self.fixture.store

    def test_sync_lineage_and_import_accounting(self):
        f = self.fixture
        preview = self.store.preview_sync(f.query)
        self.store.confirm_sync({**f.query,'token':preview['token']})
        name = f.names[0].removesuffix('_m.bytes')
        result = self.store.import_sources({'ids':[name,name,f.names[0],'missing']})
        self.assertEqual([s['rootId'] for s in result['sources']],[f.ids[0]])
        self.assertEqual(len(result['duplicates']),2)
        self.assertEqual(result['errors'][0]['name'],'missing')
        with self.assertRaisesRegex(ValueError,'missing7'):
            self.store.import_sources({'ids':[f'missing{i}' for i in range(8)]})

    def test_scoped_edit_stays_exportable_in_its_batch(self):
        cid = self.fixture.ids[0]
        board = self.store.board(cid)
        job = self.store.create_job({'mode':'C','count':1})['id']
        from test_batch_service import accept
        other = self.store.board(self.fixture.ids[1])
        other['tiles'].extend(dict(x=x,y=14,z=0,tile_id=-10) for x in (4,6,8))
        accept(self.store,other)
        current = self.store.state()['jobs'][0]['candidates'][0]
        scope = {'mode':'C','jobId':job}
        request = {'id':current['id'],'board':board,'scope':scope}
        saved = self.store.edit(request)
        self.assertEqual(saved['jobId'],job)
        self.assertEqual(self.store.edit(request)['id'],saved['id'])
        self.assertEqual(len(self.store.preview_export({'ids':[saved['id']],'scope':scope})['files']),1)

    def test_scheduler_health_invalidates_poll_without_db_write(self):
        snapshot = self.store.state()
        writes = self.store.db.total_changes
        with self.assertLogs(level='WARNING') as logs:
            for status in ('disk full',''):
                self.store.scheduler_error = status
                snapshot = self.store.state(snapshot['cursor'])
                self.assertEqual(snapshot['schedulerError'],status)
                self.store.scheduler_error = status
                self.assertTrue(self.store.state(snapshot['cursor'])['unchanged'])
        self.assertEqual(len(logs.output),2)
        self.assertEqual(self.store.db.total_changes,writes)

    def test_receipt_retry_does_not_repeat_download(self):
        f = self.fixture
        sent = []
        record = self.store.record_downloads
        attempts = []
        def flaky(items):
            attempts.append(items)
            if len(attempts)==1:
                raise sqlite3.OperationalError('busy')
            record(items)
        with patch.object(self.store,'record_downloads',flaky),self.assertLogs(level='ERROR'):
            self.store.download({**f.query,'previewToken':f.export_preview_token},True,
                                lambda stream,name,size:sent.append(len(stream.read())))
        self.assertEqual(len(sent),1)
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM downloads').fetchone()[0],2)

    def test_partial_disk_export_reports_completed_count_and_retries(self):
        f = self.fixture
        request = {**f.query,'previewToken':f.export_preview_token}
        publish = batch_store.publish
        def fail_second(path,*args):
            if path.name==f.names[1]:
                raise OSError('disk full')
            publish(path,*args)
        with patch.object(batch_store,'publish',fail_second),self.assertLogs(level='ERROR'),self.assertRaisesRegex(OSError,'1/2'):
            self.store.export(request)
        self.assertEqual(len(self.store.export(request)['files']),2)

    def test_unrelated_log_reuses_names_but_new_rule_refreshes(self):
        raw = source_bytes('foo',[(x,5,0,-10) for x in (4,6,8)])
        sid = self.store.import_one(raw)['id']
        job = self.store.create_job({'mode':'D','sourceIds':[sid],'count':1})['id']
        slot,args = self.store.reserve()
        self.store.finish(slot,args,batch_store.produce(*args),None)
        with patch.object(self.store,'crop_result_names',wraps=self.store.crop_result_names) as allocate:
            first = self.store.default_crop_names(job)
            with self.store.db:
                self.store.log(job,sid,'test')
            self.assertEqual(self.store.default_crop_names(job),first)
            self.assertEqual(allocate.call_count,1)
            self.store.update_settings({'namingRules':{'D':'test{原模板ID}'}})
            self.assertNotEqual(self.store.default_crop_names(job),first)

    def test_outstanding_download_receipt_precedes_next_delivery(self):
        f = self.fixture
        with patch.object(self.store,'record_downloads',side_effect=sqlite3.OperationalError('busy')),self.assertLogs(level='ERROR'):
            with self.assertRaises(sqlite3.OperationalError):
                self.store.download(f.query,True,lambda stream,name,size:stream.read())
            with self.assertRaises(sqlite3.OperationalError):
                self.store.preview_sync(f.query)
        self.store.preview_sync(f.query)
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM downloads').fetchone()[0],2)

    def test_submit_error_and_failed_checkpoint_keep_slot_for_retry(self):
        import server
        import threading
        job = self.store.create_job({'mode':'C','count':1})['id']
        finish = self.store.finish
        done = threading.Event()
        attempts = []
        def checkpoint(slot,args,result,error):
            attempts.append((slot,error))
            if len(attempts)==1:
                self.store.control({'id':job,'action':'pause'})
                raise sqlite3.OperationalError('busy')
            finish(slot,args,result,error)
            done.set()
        with patch.object(server.concurrent.futures,'ProcessPoolExecutor') as pool, \
                patch.object(self.store,'finish',side_effect=checkpoint),self.assertLogs(level='WARNING'):
            pool.return_value.submit.side_effect = OSError('no worker')
            scheduler = server.Scheduler(self.store)
            try:
                self.assertTrue(done.wait(5))
            finally:
                scheduler.close()
        self.assertEqual(len(attempts),2)
        self.assertEqual(attempts[0],attempts[1])
        self.assertEqual(attempts[0][1],'no worker')
        self.assertFalse(self.store.live_units)
        self.assertFalse(self.store.scheduler_error)
