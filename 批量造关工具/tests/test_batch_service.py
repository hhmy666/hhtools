import os
import base64
import copy
import hashlib
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import threading
import time
import sys
import unittest
import zipfile

sys.path.insert(0,str(Path(__file__).resolve().parents[1] / 'scripts'))
import batch_store
import board_codec
import engine
import near_geometry
from server import Scheduler, acquire_profile


def board(points):
    return {'width':17,'height':19,'tiles':[{'x':x,'y':y,'z':0,'tile_id':-10} for x,y in points], 'towers':[]}


def accept(store, candidate):
    slot,args = store.reserve()
    store.finish(slot,args,(candidate,engine.fingerprint(candidate),engine.metrics(candidate)),None)


class BatchServiceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name).resolve()
        self.store = batch_store.Store(self.root)
        self.base = board([(7,9),(9,9)])
        self.base['tiles'].append({'x':8,'y':9,'z':1,'tile_id':-10})
        self.variant = board([(7,8),(9,8),(7,10),(9,10)])
        self.variant['tiles'].extend({'x':8,'y':y,'z':1,'tile_id':-10} for y in (8,10))

    def tearDown(self):
        self.store.db.close()
        self.temp.cleanup()

    def test_single_submission_receipt_concurrent_replay_and_restart(self):
        body={'mode':'C','params':{},'count':2,'submissionId':'a'*32}
        second=batch_store.Store(self.root)
        try:
            barrier=threading.Barrier(2)
            def submit(store):
                barrier.wait(timeout=5)
                return store.create_job(body)
            with ThreadPoolExecutor(2) as pool:
                first,replay=pool.map(submit,(self.store,second))
            self.assertEqual(first,replay)
        finally:
            second.db.close()
        seed=self.store.db.execute('SELECT seed FROM jobs').fetchone()[0]
        self.store.db.close()
        self.store=batch_store.Store(self.root)
        self.assertEqual(self.store.create_job(dict(reversed(body.items()))),first)
        self.assertEqual([r[0] for r in self.store.db.execute('SELECT seed FROM jobs')],[seed])
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM slots').fetchone()[0],2)
        with self.assertRaisesRegex(ValueError,'提交标识'):
            self.store.create_job({**body,'seed':'different'})
        self.assertNotEqual(self.store.create_job({**body,'submissionId':'b'*32})['id'],first['id'])

    def test_single_submission_rolls_back_before_retry(self):
        body={'mode':'C','count':1,'submissionId':'c'*32}
        self.store.db.execute("""CREATE TRIGGER fail_receipt BEFORE INSERT ON job_submissions
            BEGIN SELECT RAISE(ABORT,'receipt failure'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.create_job(body)
        for table in ('jobs','slots','events','job_submissions'):
            self.assertEqual(self.store.db.execute('SELECT count(*) FROM '+table).fetchone()[0],0)
        self.store.db.execute('DROP TRIGGER fail_receipt')
        result=self.store.create_job(body)
        self.assertEqual(self.store.create_job(body),result)

    def test_recreate_receipt_is_atomic_and_bound_to_original_intent(self):
        source=self.store.create_job({'mode':'C','count':2})['id']
        ident='d'*32
        body={'action':'recreate','id':source,'retainedFrom':source,'submissionId':ident}
        self.assertIsNone(self.store.lookup_job_receipt(ident)['receipt'])
        self.store.db.execute("""CREATE TRIGGER fail_recreation BEFORE INSERT ON job_submissions
            BEGIN SELECT RAISE(ABORT,'receipt failure'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.control(body)
        self.assertIsNone(self.store.lookup_job_receipt(ident)['receipt'])
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM jobs').fetchone()[0],1)
        self.store.db.execute('DROP TRIGGER fail_recreation')
        other=batch_store.Store(self.root)
        try:
            barrier=threading.Barrier(2)
            def submit(store):
                barrier.wait(timeout=5)
                return store.control(body)
            with ThreadPoolExecutor(2) as pool:
                first,second=pool.map(submit,(self.store,other))
            self.assertEqual(first,second)
        finally:
            other.db.close()
        self.store.db.close()
        self.store=batch_store.Store(self.root)
        self.assertEqual(self.store.lookup_job_receipt(ident)['receipt'],first)
        self.assertEqual(self.store.control(body),first)
        with self.assertRaisesRegex(ValueError,'提交标识'):
            self.store.control({**body,'retainedFrom':None})
        with self.assertRaisesRegex(ValueError,'提交标识'):
            self.store.create_job({'mode':'C','submissionId':ident})
        self.assertNotEqual(self.store.control({**body,'submissionId':'e'*32})['id'],first['id'])
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM slots').fetchone()[0],6)

    def test_session_snapshot_and_queue_use_distinct_cursors(self):
        old = self.store.create_job({'mode':'C','count':1})['id']
        accept(self.store,self.base)
        self.assertTrue(self.store.pending_outputs())
        self.store.db.close()
        self.store = batch_store.Store(self.root)
        home = self.store.state(session=True)
        self.assertEqual(home['jobs'],[])
        self.assertFalse(self.store.pending_outputs())
        fresh = self.store.create_job({'mode':'C','count':1})['id']
        accept(self.store,self.variant)
        delta = self.store.state(home['cursor'],session=True)
        self.assertEqual([j['id'] for j in delta['jobs']],[fresh])
        self.assertEqual(len(delta['jobs'][0]['candidates']),1)
        full = self.store.state(delta['cursor'])
        self.assertEqual([j['id'] for j in full['jobs']],[fresh,old])
        self.assertEqual([j['id'] for j in self.store.state(full['cursor'],session=True)['jobs']],[fresh])

    def test_retained_batches_survive_restart_and_export_original_candidates(self):
        first = self.store.create_job({'mode':'C','count':1})['id']
        accept(self.store,self.base)
        old = self.store.state()['jobs'][0]['candidates'][0]['id']
        cursor = self.store.state()['cursor']
        second = self.store.create_job({'mode':'C','count':1,'retainedFrom':first})['id']
        accept(self.store,self.variant)
        result = self.store.state(cursor)['jobs'][0]
        self.assertEqual((result['id'],result['retainedFrom']),(second,first))
        new = result['candidates'][0]['id']
        third = self.store.control({'id':second,'action':'recreate','retainedFrom':second})['id']
        standalone = self.store.control({'id':third,'action':'recreate'})['id']
        with self.assertRaises(ValueError):
            self.store.create_job({'mode':'C','retainedFrom':'missing'})
        self.store.db.close()
        self.store = batch_store.Store(self.root)
        jobs = {j['id']:j for j in self.store.state()['jobs']}
        self.assertEqual({key:j['retainedFrom'] for key,j in jobs.items()},
                         {first:None,second:first,third:second,standalone:None})
        self.assertEqual([c['id'] for c in jobs[first]['candidates']],[old])
        request = {'ids':[old,new]}
        request['previewToken'] = self.store.preview_export(request)['previewToken']
        exported = self.store.export(request)
        self.assertEqual(len(exported['files']),2)
        manifests = [json.loads(p.read_bytes()) for p in Path(exported['output']).glob('manifest/*.manifest.json')]
        self.assertEqual({m['candidateId']:m['batchId'] for m in manifests},{old:first,new:second})

    def test_round_robin_parallel_slots_and_checkpoint(self):
        a,b = [self.store.create_job({'mode':'C','count':3})['id'] for _ in range(2)]
        slots = [self.store.reserve()[0] for _ in range(4)]
        self.assertEqual([self.store.db.execute('SELECT job FROM slots WHERE id=?',(s,)).fetchone()[0]
                          for s in slots],[a,b,a,b])
        self.store.control({'id':a,'action':'pause'})
        self.store.db.close()
        self.store = batch_store.Store(self.root)
        self.assertIn(b[2:12],self.store.reserve()[1][-1])
        self.store.control({'id':b,'action':'stop'})
        self.assertIsNone(self.store.reserve())
        self.store.control({'id':a,'action':'resume'})
        slot,_ = self.store.reserve()
        self.assertEqual(self.store.db.execute('SELECT job FROM slots WHERE id=?',(slot,)).fetchone()[0],a)

    def test_historical_duplicates_budget_partial_and_resume(self):
        self.store.create_job({'mode':'C','count':2})
        accept(self.store,self.base)
        for _ in range(batch_store.ATTEMPTS):
            accept(self.store,self.base)
        job = self.store.state()['jobs'][0]
        self.assertEqual((job['status'],job['done'],job['target']), ('partial',1,2))
        self.assertIn('登记',job['error'])
        self.store.control({'id':job['id'],'action':'resume'})
        accept(self.store,self.variant)
        self.assertEqual(self.store.state()['jobs'][0]['status'],'completed')

    def test_restart_replays_final_dispatched_attempt_even_when_paused(self):
        for paused in (False,True):
            with self.subTest(paused=paused):
                job = self.store.create_job({'mode':'C','count':1})['id']
                for _ in range(batch_store.ATTEMPTS-1):
                    self.store.finish(*self.store.reserve(),None,'未通过')
                work = self.store.reserve()
                if paused:
                    self.store.control({'id':job,'action':'pause'})
                self.store.db.close()
                self.store = batch_store.Store(self.root)
                state = next(j for j in self.store.state()['jobs'] if j['id']==job)
                self.assertEqual(state['progress'][0]['attempts'],batch_store.ATTEMPTS-1)
                if paused:
                    self.assertIsNone(self.store.reserve())
                    self.store.control({'id':job,'action':'resume'})
                self.assertEqual(self.store.reserve(),work)
                self.store.finish(*work,None,'未通过')
                state = next(j for j in self.store.state()['jobs'] if j['id']==job)
                self.assertEqual((state['status'],state['progress'][0]['attempts']),('failed',batch_store.ATTEMPTS))
                self.assertIsNone(self.store.reserve())

    def test_concurrent_geometry_registration(self):
        from concurrent.futures import ThreadPoolExecutor
        for _ in range(2):
            self.store.create_job({'mode':'C','count':1})
        work = [self.store.reserve() for _ in range(2)]
        result = self.base,engine.fingerprint(self.base),engine.metrics(self.base)
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(lambda unit:self.store.finish(*unit,result,None),work))
        self.assertEqual(sum(j['done'] for j in self.store.state()['jobs']),1)

    def test_export_retry_edit_lineage_and_history(self):
        self.store.create_job({'mode':'C','count':1})
        accept(self.store,self.base)
        cand = self.store.state()['jobs'][0]['candidates'][0]
        edited = self.store.edit({'id':cand['id'],'board':self.variant})
        self.assertEqual(edited['parentId'],cand['id'])
        self.assertEqual(self.store.edit({'id':cand['id'],'board':self.variant})['id'],edited['id'])
        self.assertEqual(self.store.edit({'id':edited['id'],'board':self.variant})['id'],edited['id'])
        request = {'ids':[edited['id']]}
        folder = self.root / 'out'
        folder.mkdir()
        self.store.update_settings({'output':str(folder)})
        collision = folder / Path(self.store.preview_export(request)['files'][0]).name
        collision.write_bytes(b'preserve this existing file')
        preview = self.store.preview_export(request)
        self.assertIn('v2_m.bytes',preview['files'][0])
        self.assertFalse(preview.pop('exported'))
        request.update(previewToken=preview.pop('previewToken'))
        outcome = self.store.export(request)
        path = Path(outcome['files'][0])
        self.assertEqual(outcome,preview)
        self.assertTrue(self.store.preview_export(request)['exported'])
        self.assertEqual(outcome,self.store.export(request))
        self.assertEqual(collision.read_bytes(),b'preserve this existing file')
        raw = path.read_bytes()
        manifest = next(folder.glob('manifest/*.manifest.json'))
        data = json.loads(manifest.read_text())
        self.assertEqual(data['sha256'],hashlib.sha256(raw).hexdigest())
        self.assertEqual(data['templateId'],board_codec.decode(raw)['template_id'])
        manifest.unlink()
        self.assertEqual(outcome,self.store.export(request))
        self.assertTrue(manifest.is_file())
        imported = self.store.import_sources({'files':[{'name':'renamed.bytes','data':base64.b64encode(raw).decode()}]})
        self.assertEqual(imported['sources'][0]['rootId'],edited['id'])
        summary = self.store.import_history({'path':str(folder)})
        self.assertEqual((summary['scanned'],summary['added'],len(summary['errors'])),(2,1,1))
        path.write_bytes(b'external changes')
        self.assertFalse(self.store.preview_export(request)['exported'])
        with self.assertRaisesRegex(ValueError,'内容不同'):
            self.store.export(request)
        self.assertEqual(path.read_bytes(),b'external changes')

    def test_stale_preview_cannot_redirect_or_rename_delivery(self):
        self.store.create_job({'mode':'C','count':1})
        accept(self.store,self.base)
        candidate = self.store.state()['jobs'][0]['candidates'][0]
        request = {'ids':[candidate['id']]}
        old = self.store.preview_export(request)
        new_folder = self.root/'new-output'
        self.store.update_settings({'output':str(new_folder)})
        with self.assertRaisesRegex(ValueError,'重新预览'):
            self.store.export(dict(request,previewToken=old['previewToken']))
        self.assertFalse(new_folder.exists())
        current = self.store.preview_export(request)
        new_folder.mkdir()
        Path(current['files'][0]).write_bytes(b'external-file')
        with self.assertRaisesRegex(ValueError,'重新预览'):
            self.store.export(dict(request,previewToken=current['previewToken']))
        self.assertEqual([p.resolve() for p in new_folder.glob('*')],[Path(current['files'][0])])
        fresh = self.store.preview_export(request)
        saved = self.store.export(dict(request,previewToken=fresh['previewToken']))
        self.assertEqual(saved['files'],fresh['files'])

    def test_naming_defaults_for_new_and_existing_installations(self):
        defaults = self.store.get_settings()['namingRules']
        self.assertEqual(defaults,{'A':'new{原模板ID}','B':'new{原模板ID}','C':'new'})
        self.store.update_settings({'namingRules':{'A':'','B':'team{原模板ID}'}})
        with self.store.db:
            self.store.db.execute('PRAGMA user_version=0')
        self.store.db.close()
        self.store = batch_store.Store(self.root)
        self.assertEqual(self.store.get_settings()['namingRules']['A'],defaults['A'])
        self.assertEqual(self.store.get_settings()['namingRules']['B'],'team{原模板ID}')
        self.store.update_settings({'namingRules':{'A':''}})
        self.store.db.close()
        self.store = batch_store.Store(self.root)
        self.assertEqual(self.store.get_settings()['namingRules']['A'],'')

    def test_session_output_and_maximum_id_round_trip(self):
        self.store.create_job({'mode':'C','count':1})
        accept(self.store,self.base)
        candidate = self.store.state()['jobs'][0]['candidates'][0]
        default = self.store.get_settings()['output']
        folder = self.root/'one-delivery'
        name = 'abc123' + 'x'*174
        body = {'ids':[candidate['id']],'output':str(folder),'namingRule':name}
        preview = self.store.preview_export(body)
        self.assertFalse(folder.exists())
        wrong = dict(body,output=str(self.root/'other'),previewToken=preview['previewToken'])
        with self.assertRaisesRegex(ValueError,'重新预览'):
            self.store.export(wrong)
        self.store.update_settings({'output':str(self.root/'changed-default')})
        out = self.store.export(dict(body,previewToken=preview['previewToken']))
        path = Path(out['files'][0])
        self.assertEqual((path.parent,board_codec.decode(path.read_bytes())['template_id']),(folder.resolve(),name))
        self.assertNotEqual(self.store.get_settings()['output'],str(folder))
        self.assertFalse(Path(default).exists())
        self.store.update_settings({'repo':str(folder)})
        for lookup in (name, name+'_m.bytes'):
            self.assertEqual(self.store.import_sources({'ids':[lookup]})['sources'][0]['name'],name)
        for invalid in ('a_b','a-b','a.b','abc/def','a 空'):
            with self.assertRaisesRegex(ValueError,'命名'):
                self.store.preview_export(dict(body,namingRule=invalid,output=default))
        with self.assertRaisesRegex(ValueError,'180'):
            self.store.preview_export(dict(body,namingRule=name+'a',output=default))

    def test_import_batch_deduplicates_names_and_record_order(self):
        raw = board_codec.encode(self.base,'sourceFirst')
        alias = board_codec.encode({**self.base,'tiles':list(reversed(self.base['tiles']))},'sourceAlias')
        revision = board_codec.encode(self.variant,'sourceFirst')
        files = [{'name':name,'data':base64.b64encode(data).decode()} for name,data in
                 [('first.bytes',raw),('alias.bytes',alias),('copy.bytes',raw),('revision.bytes',revision)]]
        result = self.store.import_sources({'files':files})
        self.assertEqual(len(result['sources']),2)
        first = result['sources'][0]['id']
        self.assertEqual(result['duplicates'],[
            dict(name=name,templateId=tid,kept='sourceFirst',keptId=first,keptInput='first.bytes',reason=reason)
            for name,tid,reason in [('alias.bytes','sourceAlias','sameContent'),('copy.bytes','sourceFirst','sameIdAndContent')]])
        self.assertNotEqual(result['sources'][0]['id'],result['sources'][1]['id'])
        self.assertEqual(len(self.store.state()['sources']),2)
        self.assertEqual(self.store.import_sources({'files':[files[0]]})['sources'],result['sources'][:1])

    def test_repeat_repo_alias_points_to_original_board(self):
        repo = self.root / 'templates'
        repo.mkdir()
        self.store.update_settings({'repo':str(repo)})
        for name in ('first','alias'):
            (repo / (name+'_m.bytes')).write_bytes(board_codec.encode(self.base,name))
        result = self.store.import_sources({'ids':['first','alias','alias_m.bytes','first','missing']})
        kept, = result['sources']
        self.assertEqual([(d['templateId'],d['keptId'],d['reason']) for d in result['duplicates']],
                         [('alias',kept['id'],'sameContent')]*2+[('first',kept['id'],'sameIdAndContent')])
        self.assertEqual(result['errors'][0]['name'],'missing')

    def test_import_ids_upload_and_protect_repository(self):
        repo = self.root / 'templates'
        repo.mkdir()
        raw = board_codec.encode(self.base,'source_01')
        (repo / 'source_01_m.bytes').write_bytes(raw)
        self.store.update_settings({'repo':str(repo)})
        result = self.store.import_sources({'ids':['source_01','missing','../outside']})
        self.assertEqual((len(result['sources']),len(result['errors'])),(1,2))
        sid = result['sources'][0]['id']
        job = self.store.create_job({'mode':'A','count':2,'sourceIds':[sid]})
        self.assertEqual(self.store.state()['jobs'][0]['target'],2)
        accept(self.store,self.variant)
        cid = self.store.state()['jobs'][0]['candidates'][0]['id']
        preview = self.store.preview_export({'ids':[cid],'namingRule':'moreB{原模板ID}'})
        self.assertEqual(Path(preview['files'][0]).name,'moreBsource01_m.bytes')
        self.store.control({'id':job['id'],'action':'stop'})
        with self.assertRaisesRegex(ValueError,'独立'):
            self.store.update_settings({'output':str(repo / 'write')})
        self.assertEqual((repo/'source_01_m.bytes').read_bytes(),raw)

    def test_incremental_cursor_and_per_source_override(self):
        empty = self.store.state()
        self.assertEqual(self.store.state(empty['cursor']),{'cursor':empty['cursor'],'unchanged':True})
        sid = self.store.import_one(board_codec.encode(self.base,'source01'))['id']
        source_patch = self.store.state(empty['cursor'])
        self.assertEqual([s['id'] for s in source_patch['sources']],[sid])
        self.assertEqual(source_patch['jobs'],[])
        self.store.create_job({'mode':'B','count':3,'sourceIds':[sid], 'params':{'a':12},
                               'overrides':{sid:{'count':1,'params':{'a':18}}}})
        slot,args = self.store.reserve()
        self.assertEqual(args[2],{'a':18})
        self.assertEqual(self.store.state(source_patch['cursor'])['jobs'][0]['target'],1)
        self.store.finish(slot,args,(self.variant,engine.fingerprint(self.variant),engine.metrics(self.variant)),None)
        first = self.store.state(source_patch['cursor'])
        self.assertEqual(len(first['jobs'][0]['candidates']),1)
        new = self.store.create_job({'mode':'C','count':1})
        latest = self.store.state(first['cursor'])
        self.assertTrue(latest['delta'])
        self.assertEqual([(j['id'],j['candidates']) for j in latest['jobs']],[(new['id'],[])])
        self.store.db.close()
        self.store = batch_store.Store(self.root)
        self.assertFalse(self.store.state(latest['cursor'])['delta'])

    def test_near_match_isolated_by_family_and_invariant_to_rotation(self):
        points = [(x,y,z,0) for z in range(2) for x in range(10) for y in range(5)]
        near_geometry.register(self.store.db,'one','first',points)
        alternate = points[:-1] + [(12,5,1,0)]
        rotated = [(y,-x,z,k) for x,y,z,k in alternate]
        self.assertTrue(near_geometry.duplicate(self.store.db,'one',rotated))
        self.assertFalse(near_geometry.duplicate(self.store.db,'other',rotated))

    def test_automatic_group_capacity_rejects_submission_and_legacy_pending_slots(self):
        params={'a':90,'b':0,'towerCount':0,'towerTiles':0,'layers':2,'normalStyle':'groups',
                'groupLayout':'row','groupCount':5,'symmetry':'x'}
        body={'mode':'C','params':params,'count':3}
        self.assertFalse(self.store.preflight(body)['canStart'])
        with self.assertRaisesRegex(ValueError,'90 张.*最多 80 张'):
            self.store.create_job(body)
        self.assertEqual(self.store.state()['jobs'],[])
        job=self.store.create_job({'mode':'C','count':3})['id']
        with self.store.db:
            self.store.db.execute('UPDATE jobs SET params=?,preflight_version=3 WHERE id=?',(json.dumps(params),job))
        self.store.db.close()
        self.store=batch_store.Store(self.root)
        progress=self.store.state()['jobs'][0]['progress'][0]
        self.assertEqual((progress['invalid'],progress['attempts']),(3,0))
        self.assertIsNone(self.store.reserve())

    def test_invalid_layout_bases_never_dispatch_for_single_or_saved_configs(self):
        layouts=[
            (dict(a=36,layers=6,symmetry='x',normalStyle='groups',groupLayout='row',
                  groupCount=3,groupTiles=[8,20,8],baseArea=8), '12 格'),
            (dict(a=24,layers=4,symmetry='center',normalStyle='ring',baseArea=20), '8 的倍数'),
        ]
        for layout,reason in layouts:
            with self.subTest(layout=layout):
                params=dict(layout,b=0,towerCount=0,towerTiles=0)
                bad=dict(mode='C',params=params,count=12)
                good=dict(bad,params=dict(params,baseArea=24))
                report=self.store.preflight(bad)
                self.assertFalse(report['canStart'])
                self.assertIn(reason,report['rows'][0]['errors'][0])
                self.assertTrue(self.store.preflight(good)['valid'])
                with self.assertRaisesRegex(ValueError,reason):
                    self.store.create_job(bad)
                ids=[self.store.save_preset({'config':config,'name':params['normalStyle']+str(n)})['id']
                     for n,config in enumerate((good,bad))]
                selection=dict(mode='C',sourceIds=[],presetIds=ids)
                checks=self.store.preflight_presets(selection)
                self.assertEqual([r['valid'] for r in checks['jobs']],[True,False])
                self.assertNotIn('token',checks)
                with self.assertRaises(ValueError):
                    self.store.create_preset_jobs(selection)
                self.assertIsNone(self.store.reserve())
                self.assertEqual(self.store.state()['jobs'],[])

    def test_previous_queue_rechecks_odd_center_ring_without_search(self):
        job=self.store.create_job({'mode':'C','count':3})['id']
        params=dict(a=24,b=0,towerCount=0,towerTiles=0,layers=4,normalStyle='ring',
                    symmetry='center',baseArea=20)
        with self.store.db:
            self.store.db.execute('UPDATE jobs SET params=?,preflight_version=5 WHERE id=?',(json.dumps(params),job))
        self.store.db.close()
        self.store=batch_store.Store(self.root)
        progress=self.store.state()['jobs'][0]['progress'][0]
        self.assertEqual((progress['invalid'],progress['attempts']),(3,0))
        self.assertIsNone(self.store.reserve())

    def test_impossible_layer_trends_are_rejected_before_jobs_or_slots_are_created(self):
        groups = dict(a=36,b=0,towerCount=0,towerTiles=0,layers=6,baseArea=64,
                      normalStyle='groups',groupLayout='row',groupCount=3,groupTiles=[8,20,8],symmetry='x')
        ring = dict(a=30,b=0,towerCount=1,layers=4,baseArea=40,normalStyle='ring',
                    rules={'towerTiles':{'mode':'range','min':0,'max':128}})
        for setup in (groups,ring):
            body = {'mode':'C','params':dict(setup,layerTrend='increase'),'count':12}
            with self.subTest(style=setup['normalStyle']):
                self.assertFalse(self.store.preflight(body)['canStart'])
                with self.assertRaises(ValueError):
                    self.store.create_job(body)
        self.assertEqual(self.store.state()['jobs'],[])
        self.assertIsNone(self.store.reserve())
        self.assertTrue(self.store.preflight({'mode':'C','params':groups})['canStart'])

    def test_preserved_ab_ranges_through_queue_and_export(self):
        source = engine.generate('C',None,dict(a=36,b=0,towerCount=0,layers=4),5)
        sid = self.store.import_one(board_codec.encode(source,'source36'))['id']
        params = dict(quantityMode='preserveTotal',towerCount=0,layers=4,
                      rules={'a':dict(mode='random',min=30,max=75),'b':dict(mode='random',min=15,max=45)})
        request = dict(mode='B',params=params,sourceIds=[sid],count=1,seed='conserved36')
        self.assertFalse(self.store.preflight(request)['canStart'])
        with self.assertRaisesRegex(ValueError,'总量守恒'):
            self.store.create_job(request)
        self.assertIsNone(self.store.reserve())
        params['rules'] = {'a':dict(mode='random',min=36,max=600),'b':dict(mode='random',min=0,max=600)}
        self.assertTrue(self.store.preflight(request)['canStart'])
        self.store.create_job(request)
        slot,args = self.store.reserve()
        self.store.finish(slot,args,batch_store.produce(*args),None)
        job = self.store.state()['jobs'][0]
        self.assertEqual((job['status'],job['done'],job['progress'][0]['attempts']),('completed',1,1))
        ids = [job['candidates'][0]['id']]
        raw = Path(self.store.export({'ids':ids})['files'][0]).read_bytes()
        result = engine.metrics(board_codec.decode(raw))
        self.assertEqual((result['a'],result['b'],result['count']),(36,0,36))

    def test_preflight_invalid_sources_do_not_use_a_worker_or_retry(self):
        sid1 = self.store.import_one(board_codec.encode(self.base,'source01'))['id']
        sid2 = self.store.import_one(board_codec.encode(self.variant,'source02'))['id']
        body = {'mode':'B','count':1,'sourceIds':[sid1,sid2], 'overrides':{sid2:{'params':{'a':2}}}}
        summary = self.store.preflight(body)
        self.assertTrue(summary['canStart'])
        self.assertFalse(summary['valid'])
        self.assertEqual([r['sourceId'] for r in summary['rows'] if r['errors']],[sid2])
        with self.assertRaises(ValueError):
            self.store.create_job({'mode':'B','sourceIds':[sid2],'params':{'a':2}})
        self.assertEqual(self.store.state()['jobs'],[])
        job = self.store.create_job(body)['id']
        slot,args = self.store.reserve()
        self.assertEqual(self.store.db.execute('SELECT source FROM slots WHERE id=?',(slot,)).fetchone()[0],sid1)
        candidate = board([(6,7),(8,11),(10,7)])
        self.store.finish(slot,args,(candidate,engine.fingerprint(candidate),engine.metrics(candidate)),None)
        state = self.store.state()['jobs'][0]
        self.assertEqual(state['status'],'partial')
        invalid = next(r for r in state['progress'] if r['source']==sid2)
        self.assertEqual((invalid['invalid'],invalid['attempts']),(1,0))
        self.assertTrue(state['elapsedSeconds']>=0 and state['startedAt']<=state['endedAt'])
        with self.assertRaisesRegex(ValueError,'确定性'):
            self.store.control({'id':job,'action':'resume'})
        fresh = self.store.control({'id':job,'action':'recreate'})
        self.assertNotEqual(job,fresh['id'])
        self.assertEqual(self.store.state()['jobs'][0]['overrides'],body['overrides'])

    def test_export_rule_collision_and_download_internal_ids(self):
        self.store.create_job({'mode':'C','count':2})
        accept(self.store,self.base);accept(self.store,self.variant)
        candidates = self.store.state()['jobs'][0]['candidates']
        ids = [row['id'] for row in candidates]
        self.store.update_settings({'namingRules':{'C':'batch{原模板ID}'}})
        preview = self.store.preview_export({'ids':ids})
        names = [Path(p).name for p in preview['files']]
        self.assertEqual(names,['batchnew_m.bytes','batchnewv2_m.bytes'])
        stream,name,size = self.store.download({'ids':ids,'previewToken':preview['previewToken']},as_zip=True)
        with stream,zipfile.ZipFile(stream) as archive:
            for filename in names:
                raw = archive.read(filename)
                self.assertEqual(board_codec.decode(raw)['template_id'],filename[:-8])
                self.assertEqual(json.loads(archive.read('manifest/'+filename[:-8]+'.manifest.json'))['sha256'],hashlib.sha256(raw).hexdigest())
        stream,filename,_ = self.store.download({'ids':ids,'itemId':ids[1],'previewToken':preview['previewToken']})
        with stream:
            self.assertEqual((filename,board_codec.decode(stream.read())['template_id']),
                             ('batchnewv2_m.bytes','batchnewv2'))
        ordered = {'ids':ids,'namingRule':'X{序号}'}
        full = self.store.preview_export(ordered)
        stream,filename,_ = self.store.download(dict(ordered,itemId=ids[1],previewToken=full['previewToken']))
        with stream:
            self.assertEqual((filename,board_codec.decode(stream.read())['template_id']),('X2_m.bytes','X2'))
        self.assertFalse(Path(preview['output']).exists())
        self.store.export({'ids':ids,'previewToken':preview['previewToken']})
        override = {'ids':[ids[1]],'namingRule':'fixed'}
        stream,name,size = self.store.download(override)
        with stream:
            raw = stream.read()
        self.assertEqual((name,len(raw),board_codec.decode(raw)['template_id']),('fixed_m.bytes',size,'fixed'))
        expected = self.store.preview_export(override)['files']
        self.assertEqual(self.store.export(override)['files'],expected)
        self.assertEqual(self.store.export(override)['files'],expected)

    def test_separate_downloads_share_names_with_zip_and_disk_after_restart(self):
        self.store.create_job({'mode':'C','count':2})
        for candidate in (self.base,self.variant):
            accept(self.store,candidate)
        first,second = [c['id'] for c in self.store.state()['jobs'][0]['candidates']]
        def one(cid):
            request = {'ids':[cid],'namingRule':'auditFixedName'}
            stream,name,_ = self.store.download(request)
            with stream:
                raw = stream.read()
            self.assertEqual(board_codec.decode(raw)['template_id']+'_m.bytes',name)
            return name

        self.assertEqual(one(first),'auditFixedName_m.bytes')
        self.store.db.close()
        self.store = batch_store.Store(self.root)
        self.assertEqual(one(second),'auditFixedNamev2_m.bytes')
        self.assertEqual(one(first),'auditFixedName_m.bytes')
        request = {'ids':[second],'namingRule':'auditFixedName'}
        stream,_,_ = self.store.download(request,as_zip=True)
        with stream,zipfile.ZipFile(stream) as archive:
            self.assertEqual(board_codec.decode(archive.read('auditFixedNamev2_m.bytes'))['template_id'],'auditFixedNamev2')
        folder = self.root/'other-folder'
        path = Path(self.store.export(dict(request,output=str(folder)))['files'][0])
        self.assertEqual((path.name,board_codec.decode(path.read_bytes())['template_id']),
                         ('auditFixedNamev2_m.bytes','auditFixedNamev2'))

    def test_sources_reserve_internal_names_across_delivery_paths(self):
        # The source file can have been renamed before uploading.
        self.store.import_one(board_codec.encode(self.base,'hr0029'))
        self.store.create_job({'mode':'C','count':1})
        accept(self.store,self.variant)
        cid = self.store.state()['jobs'][0]['candidates'][0]['id']
        request = {'ids':[cid],'namingRule':'hr0029','output':str(self.root/'export')}
        initial = self.store.preview_export(request)
        self.assertEqual(Path(initial['files'][0]).name,'hr0029v2_m.bytes')
        self.store.import_one(board_codec.encode(self.base,'HR0029V2'))
        with self.assertRaisesRegex(ValueError,'重新预览'):
            self.store.download(dict(request,previewToken=initial['previewToken']))
        request['previewToken'] = self.store.preview_export(request)['previewToken']
        stream,file_name,_ = self.store.download(request)
        with stream:
            raw = stream.read()
        self.assertEqual((file_name,board_codec.decode(raw)['template_id']),('hr0029v3_m.bytes','hr0029v3'))
        path = Path(self.store.export(request)['files'][0])
        self.assertEqual(path.read_bytes(),raw)
        self.store.import_one(raw)
        self.assertEqual(self.store.export(request)['files'],[str(path)])
        # Another imported source can make a previously issued name ambiguous.
        self.store.import_one(board_codec.encode(self.base,'hr0029v3'))
        with self.assertRaisesRegex(ValueError,'重新预览'):
            self.store.export(request)
        del request['previewToken']
        stream,_,_ = self.store.download(request,True)
        with stream,zipfile.ZipFile(stream) as archive:
            new_raw = archive.read('hr0029v4_m.bytes')
        self.assertEqual(board_codec.decode(new_raw)['template_id'],'hr0029v4')
        self.assertEqual(Path(self.store.export(request)['files'][0]).read_bytes(),new_raw)
        self.assertEqual(path.read_bytes(),raw)

    def test_concurrent_downloads_and_legacy_digest_claims(self):
        from concurrent.futures import ThreadPoolExecutor
        self.store.create_job({'mode':'C','count':2})
        for candidate in (self.base,self.variant):
            accept(self.store,candidate)
        ids = [c['id'] for c in self.store.state()['jobs'][0]['candidates']]
        raw = board_codec.encode(self.base,'oldName')
        with self.store.db:
            self.store.db.execute('INSERT INTO downloads VALUES(?,?)',(batch_store.digest(raw),ids[0]))
        self.store.db.close()
        self.store = batch_store.Store(self.root)
        name = self.store.preview_export({'ids':ids[1:],'namingRule':'oldName'})['files'][0]
        self.assertEqual(Path(name).name,'oldNamev2_m.bytes')
        def one(cid):
            stream,name,_ = self.store.download({'ids':[cid],'namingRule':'race'})
            with stream:
                self.assertEqual(board_codec.decode(stream.read())['template_id']+'_m.bytes',name)
            return name
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(set(pool.map(one,ids)),{'race_m.bytes','racev2_m.bytes'})

    def test_portable_output_migrates_packaged_default_and_preserves_custom_paths(self):
        old = '/example/previous-install/批量造关工具/输出模板'
        with self.store.db:
            self.store.db.execute("UPDATE settings SET value=? WHERE key='output'",(json.dumps(old),))
        self.store.db.close()
        moved = self.root/'新位置'/'批量造关工具'/'输出模板'
        self.store = batch_store.Store(self.root,default_output=moved)
        self.assertEqual(self.store.get_settings()['output'],str(moved))
        self.assertEqual(self.store.get_settings()['historyPaths'],[str(moved)])
        self.assertFalse(moved.exists())

        # An explicitly chosen workspace, even if its leaf is also named 输出模板.
        custom = str(self.root/'长期交付'/'输出模板')
        with self.store.db:
            self.store.db.execute("UPDATE settings SET value=? WHERE key='output'",(json.dumps(custom),))
        self.store.db.close()
        newer = self.root/'再次迁移'/'输出模板'
        self.store = batch_store.Store(self.root,default_output=newer)
        self.assertEqual(self.store.get_settings()['output'],custom)
        self.store.update_settings({'output':str(moved)})
        self.store.db.close()
        self.store = batch_store.Store(self.root,default_output=newer)
        self.assertEqual(self.store.get_settings()['output'],str(moved))
        self.store.update_settings({'output':str(newer)})
        self.store.db.close()
        self.store = batch_store.Store(self.root,default_output=moved)
        self.assertEqual(self.store.get_settings()['output'],str(moved))

    def test_multiple_history_roots_register_any_bytes_and_match_locations(self):
        self.assertEqual(self.store.get_settings()['historyPaths'],[str(self.root/'输出模板')])
        self.assertEqual(self.store.import_history({})['scanned'],0)
        first,second,nested = self.root/'archive',self.root/'repository',self.root/'archive'/'subdir'
        nested.mkdir(parents=True)
        second.mkdir()
        (nested/'renamed.bytes').write_bytes(board_codec.encode(self.base,'legacy_01'))
        (second/'imported_m.bytes').write_bytes(board_codec.encode(self.base,'repo02'))
        (second/'extra_m.bytes').write_bytes(board_codec.encode(self.variant,'repo03'))
        (second/'notes.txt').write_text('notes')
        paths = list(map(str,(first,second,nested)))
        stats = self.store.import_history({'paths':paths})
        self.assertEqual((stats['scanned'],stats['added'],stats['matchCount']),(3,2,1))
        self.assertEqual({stats['matches'][0]['path'],stats['matches'][0]['matchedPath']},
                         {str(second/'imported_m.bytes'),str(nested/'renamed.bytes')})
        from unittest.mock import patch
        with patch.object(engine,'fingerprint',side_effect=AssertionError('未改动文件应复用已扫描指纹')):
            again = self.store.import_history({})
        self.assertEqual((again['scanned'],again['added'],again['duplicate']),(3,0,3))
        self.assertEqual(self.store.get_settings()['historyPaths'],paths)
        self.store.create_job({'mode':'C','count':1})
        accept(self.store,self.variant)
        self.assertEqual(self.store.state()['jobs'][0]['done'],0)

    def test_old_disk_manifest_retries_without_replacing_prior_evidence(self):
        self.store.create_job({'mode':'C','count':1})
        accept(self.store,self.base)
        candidate = self.store.state()['jobs'][0]['candidates'][0]
        request = {'ids':[candidate['id']]}
        result = self.store.export(request)
        path = next(Path(result['output']).glob('manifest/*.manifest.json'))
        previous = json.loads(path.read_text())
        previous['metrics']['metricVersion'] = 2
        previous['metrics'].pop('towerA')
        with self.store.db:
            self.store.db.execute('UPDATE candidates SET metrics=? WHERE id=?',(json.dumps(previous['metrics']),candidate['id']))
        old_bytes = (json.dumps(previous,ensure_ascii=False,indent=2)+'\n').encode()
        flat_path = path.parent.parent/path.name
        path.rename(flat_path)
        flat_path.write_bytes(old_bytes)
        self.assertEqual(self.store.export(request),result)
        self.assertFalse(flat_path.exists())
        self.assertEqual(path.read_bytes(),old_bytes)
        extracted = self.root/'extracted-zip'
        extracted.mkdir()
        (extracted/path.name).write_bytes(old_bytes)
        model = Path(result['files'][0])
        (extracted/model.name).write_bytes(model.read_bytes())
        retry = self.store.export(dict(request,output=str(extracted)))
        self.assertEqual(Path(retry['files'][0]),extracted/model.name)
        self.assertFalse((extracted/path.name).exists())
        self.assertEqual((extracted/'manifest'/path.name).read_bytes(),old_bytes)
        stream,_,_ = self.store.download(request,as_zip=True)
        with stream,zipfile.ZipFile(stream) as archive:
            current = json.loads(archive.read('manifest/'+path.name))
        self.assertEqual(current['metrics']['metricVersion'],engine.METRIC_VERSION)
        self.assertEqual(current['sha256'],previous['sha256'])
        previous['candidateId'] = 'edited-manifest'
        path.write_text(json.dumps(previous,ensure_ascii=False,indent=2)+'\n')
        with self.assertRaisesRegex(ValueError,'内容不同'):
            self.store.export(request)

    def test_old_manual_delivery_retries_and_new_zip_identifies_manual_version(self):
        self.store.create_job({'mode':'C','count':1})
        accept(self.store,self.base)
        parent = self.store.state()['jobs'][0]['candidates'][0]
        child = self.store.edit({'id':parent['id'],'board':self.variant})
        request = {'ids':[child['id']]}
        result = self.store.export(request)
        path = next(Path(result['output']).glob('manifest/*.manifest.json'))
        previous = json.loads(path.read_text())
        previous['structure'] = '通过'
        del previous['structureWarnings']
        del previous['metrics']['structureWarnings']
        with self.store.db:
            self.store.db.execute('UPDATE candidates SET metrics=? WHERE id=?',(json.dumps(previous['metrics']),child['id']))
        original = (json.dumps(previous,ensure_ascii=False,indent=2)+'\n').encode()
        path.write_bytes(original)
        self.assertEqual(self.store.export(request),result)
        self.assertEqual(path.read_bytes(),original)
        with self.store.download(request,as_zip=True)[0] as stream,zipfile.ZipFile(stream) as archive:
            manifest = json.loads(archive.read('manifest/'+path.name))
            self.assertIn('手工精修',manifest['structure'])
            self.assertEqual(manifest['structureWarnings'],[])

    def test_scanned_internal_names_survive_aliases_rescans_and_old_database_upgrade(self):
        from unittest.mock import patch
        self.store.create_job({'mode':'C','count':1})
        accept(self.store,self.variant)
        cid = self.store.state()['jobs'][0]['candidates'][0]['id']
        first,second,output = [self.root / p for p in ('archive','backup','result')]
        first.mkdir()
        second.mkdir()
        paths = list(map(str,(first,second)))
        request = {'ids':[cid],'namingRule':'hr0029','output':str(output)}
        old_preview = self.store.preview_export(request)
        a = first/'renamed.bytes'
        b = second/'anything.BYTES'
        a.write_bytes(board_codec.encode(self.base,'HR0029'))
        b.write_bytes(board_codec.encode(self.base,'Hr0029V2'))
        scan = self.store.import_history({'paths':paths})
        self.assertEqual((scan['scanned'],scan['added']),(2,1))
        for action in (self.store.export,self.store.download,lambda body:self.store.download(body,True)):
            with self.assertRaisesRegex(ValueError,'重新预览'):
                action(dict(request,previewToken=old_preview['previewToken']))
        self.assertFalse(output.exists())
        # Older versions recorded per-path geometry and SHA, without an ID registry.
        with self.store.db:
            self.store.db.execute('DROP TABLE history_names')
        self.store.db.close()
        self.store = batch_store.Store(self.root)
        expected = 'hr0029v3_m.bytes'
        self.assertEqual(Path(self.store.preview_export(request)['files'][0]).name,expected)
        with patch.object(board_codec,'decode',side_effect=AssertionError('unchanged history was decoded')):
            again = self.store.import_history({'paths':paths})
        self.assertEqual((again['scanned'],again['duplicate']),(2,2))
        preview = self.store.preview_export(request)
        self.assertEqual(Path(preview['files'][0]).name,expected)
        request['previewToken'] = preview['previewToken']
        stream,name,_ = self.store.download(request)
        with stream:
            raw = stream.read()
        self.assertEqual((name,board_codec.decode(raw)['template_id']),('hr0029v3_m.bytes','hr0029v3'))
        # The same bytes rediscovered under another filename are a retry.
        a.write_bytes(raw)
        self.store.import_history({'paths':[str(first)]})
        output.mkdir()
        (output/name).write_bytes(raw)
        self.store.import_history({'paths':[str(output)]})
        path = Path(self.store.export(request)['files'][0])
        self.assertEqual((path.name,path.read_bytes()),(name,raw))
        self.store.import_history({'paths':[str(output)]})
        self.assertEqual(self.store.export(request)['files'],[str(path)])
        uppercase = dict(request,namingRule='HR0029')
        uppercase['previewToken'] = self.store.preview_export(uppercase)['previewToken']
        self.assertEqual(self.store.export(uppercase)['files'],[str(path)])
        # Keep previous IDs on path replacement and distinguish foreign contents using the same ID.
        b.write_bytes(board_codec.encode(self.base,'HR0029V3'))
        self.store.import_history({'paths':[str(second)]})
        with self.assertRaisesRegex(ValueError,'重新预览'):
            self.store.download(request)
        request['previewToken'] = self.store.preview_export(request)['previewToken']
        stream,_,_ = self.store.download(request,True)
        with stream,zipfile.ZipFile(stream) as archive:
            new_raw = archive.read('hr0029v4_m.bytes')
        self.assertEqual(board_codec.decode(new_raw)['template_id'],'hr0029v4')
        self.assertEqual(Path(self.store.export(request)['files'][0]).read_bytes(),new_raw)
        self.assertEqual(path.read_bytes(),raw)

    def test_download_waits_for_in_progress_history_scan_to_recheck_preview(self):
        from concurrent.futures import ThreadPoolExecutor
        from unittest.mock import patch
        self.store.create_job({'mode':'C','count':1})
        accept(self.store,self.variant)
        cid = self.store.state()['jobs'][0]['candidates'][0]['id']
        request = {'ids':[cid],'namingRule':'race'}
        request['previewToken'] = self.store.preview_export(request)['previewToken']
        archived = self.root/'archive'
        archived.mkdir()
        (archived/'unrelated.bytes').write_bytes(board_codec.encode(self.base,'Race'))
        scanning,downloading,release = threading.Event(),threading.Event(),threading.Event()
        decode = board_codec.decode
        def delayed(raw):
            scanning.set()
            self.assertTrue(release.wait(5))
            return decode(raw)
        def download():
            downloading.set()
            return self.store.download(request)
        with patch.object(board_codec,'decode',side_effect=delayed), ThreadPoolExecutor(max_workers=2) as pool:
            scan = pool.submit(self.store.import_history,{'paths':[str(archived)]})
            try:
                self.assertTrue(scanning.wait(5))
                send = pool.submit(download)
                self.assertTrue(downloading.wait(5))
            finally:
                release.set()
            self.assertEqual(scan.result()['errorCount'],0)
            with self.assertRaisesRegex(ValueError,'重新预览'):
                send.result()
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM downloads').fetchone()[0],0)

    def test_external_history_blocks_existing_candidate_after_scan(self):
        self.store.create_job({'mode':'C','count':1})
        accept(self.store,self.base)
        cid = self.store.state()['jobs'][0]['candidates'][0]['id']
        history = self.root/'history'
        history.mkdir()
        (history/'elsewhere.bytes').write_bytes(board_codec.encode(self.base,'differentId'))
        report = self.store.import_history({'paths':[str(history)]})
        self.assertEqual(report['matchCount'],1)
        for action in (self.store.export,self.store.download):
            with self.assertRaisesRegex(ValueError,'elsewhere.bytes'):
                action({'ids':[cid]})

    def test_late_source_with_different_tile_types_keeps_generated_candidate_deliverable(self):
        self.store.create_job({'mode':'C','count':1})
        accept(self.store,self.variant)
        candidate = self.store.state()['jobs'][0]['candidates'][0]['id']
        request = {'ids':[candidate],'output':str(self.root/'out')}
        request['previewToken'] = self.store.preview_export(request)['previewToken']
        changed = copy.deepcopy(self.variant)
        for tile in changed['tiles'][:3]:
            tile['tile_id'] = engine.B
        self.assertEqual(engine.fingerprint(changed),engine.fingerprint(self.variant))
        self.store.import_one(board_codec.encode(changed,'laterAB'))
        self.assertEqual(self.store.preview_export(request)['previewToken'],request['previewToken'])
        delivered = Path(self.store.export(request)['files'][0]).read_bytes()
        self.assertEqual([t['tile_id'] for t in board_codec.decode(delivered)['tiles']],[engine.A]*6)
        stream,filename,_ = self.store.download(request)
        with stream:
            self.assertEqual(stream.read(),delivered)
        stream,_,_ = self.store.download(request,as_zip=True)
        with stream,zipfile.ZipFile(stream) as archive:
            self.assertEqual(archive.read(filename),delivered)

    def test_late_import_blocks_same_content_at_every_delivery_entry(self):
        self.store.create_job({'mode':'C','count':1})
        accept(self.store,self.variant)
        cid = self.store.state()['jobs'][0]['candidates'][0]['id']
        changed = copy.deepcopy(self.variant)
        for tile in changed['tiles'][:3]:
            tile['tile_id'] = engine.B
        edited = self.store.edit({'id':cid,'board':changed})['id']
        folder = self.root/'out'
        request = {'ids':[cid],'output':str(folder)}
        token = self.store.preview_export(request)['previewToken']
        reversed_board = copy.deepcopy(self.variant)
        reversed_board['tiles'].reverse()
        self.store.import_one(board_codec.encode(reversed_board,'lateSource'))
        for action in (self.store.preview_export,self.store.download,self.store.export,
                       lambda body:self.store.download(body,as_zip=True)):
            with self.assertRaisesRegex(ValueError,'lateSource'):
                action(dict(request,previewToken=token))
        self.assertFalse(folder.exists())
        manual = dict(request,ids=[edited])
        stream,filename,_ = self.store.download(manual)
        with stream:
            original = stream.read()
        self.store.import_one(board_codec.encode(changed,'lateManualSource'))
        self.store.db.close()
        self.store = batch_store.Store(self.root)
        path = Path(self.store.preview_export(manual)['files'][0])
        self.assertEqual(path.name,filename)
        stream,_,_ = self.store.download(manual,as_zip=True)
        with stream,zipfile.ZipFile(stream) as archive:
            self.assertEqual(archive.read(filename),original)
        self.assertEqual(Path(self.store.export(manual)['files'][0]).read_bytes(),original)
        with self.assertRaisesRegex(ValueError,'lateManualSource'):
            self.store.preview_export(dict(manual,namingRule='another'))

        other = copy.deepcopy(self.variant)
        for tile in other['tiles'][3:]:
            tile['tile_id'] = engine.B
        fresh = self.store.edit({'id':cid,'board':other})['id']
        request = dict(request,ids=[fresh])
        request['previewToken'] = self.store.preview_export(request)['previewToken']
        self.store.import_one(board_codec.encode(other,'newManualSource'))
        for action in (self.store.preview_export,self.store.download,self.store.export,
                       lambda body:self.store.download(body,as_zip=True)):
            with self.assertRaisesRegex(ValueError,'newManualSource'):
                action(request)

    def test_existing_sources_are_checked_after_upgrade(self):
        self.store.create_job({'mode':'C','count':1})
        accept(self.store,self.base)
        cid = self.store.state()['jobs'][0]['candidates'][0]['id']
        self.store.import_one(board_codec.encode(self.base,'existingSource'))
        self.store.db.executescript('DROP INDEX source_content; ALTER TABLE sources DROP COLUMN content;')
        self.store.db.close()
        self.store = batch_store.Store(self.root)
        with self.assertRaisesRegex(ValueError,'existingSource'):
            self.store.preview_export({'ids':[cid]})

    def test_manual_history_checks_full_contents_for_preview_download_zip_and_disk(self):
        self.store.create_job({'mode':'C','count':1})
        accept(self.store,self.variant)
        parent = self.store.state()['jobs'][0]['candidates'][0]
        changed = copy.deepcopy(self.variant)
        for tile in changed['tiles'][:3]:
            tile['tile_id'] = engine.B
        child = self.store.edit({'id':parent['id'],'board':changed})
        request = {'ids':[child['id']], 'namingRule':'differentName','output':str(self.root/'delivery')}
        token = self.store.preview_export(request)['previewToken']

        folder = self.root/'archive'
        folder.mkdir()
        (folder/'first.bytes').write_bytes(board_codec.encode(self.variant,'sameShape'))
        self.store.import_history({'path':str(folder)})
        self.assertEqual(self.store.preview_export(request)['previewToken'],token)
        path = folder/'reordered.bytes'
        archived = copy.deepcopy(changed)
        archived['tiles'].reverse()
        path.write_bytes(board_codec.encode(archived,'legacyName'))
        stats = self.store.import_history({'path':str(folder)})
        self.assertEqual((stats['added'],stats['errorCount']),(0,0))

        # Simulate the previous release, which had internal IDs but no content keys.
        self.store.db.executescript("""DROP INDEX history_content;
            ALTER TABLE history_names DROP COLUMN content;
            ALTER TABLE history_names DROP COLUMN path;""")
        self.store.db.close()
        self.store = batch_store.Store(self.root)
        request['previewToken'] = token
        for action in (self.store.preview_export,self.store.export,self.store.download,
                       lambda req:self.store.download(req,as_zip=True)):
            with self.assertRaises(ValueError) as failure:
                action(request)
            self.assertIn(str(path),str(failure.exception))
            self.assertIn(child['name'],str(failure.exception))
        self.assertFalse(Path(request['output']).exists())
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM issued_names').fetchone()[0],0)
        # Replacing the file does not erase the registered historical contents.
        path.write_bytes(board_codec.encode(self.base,'differentShape'))
        self.store.import_history({'path':str(folder)})
        with self.assertRaisesRegex(ValueError,'reordered.bytes'):
            self.store.preview_export(request)

    def aliased_source_edits(self):
        twins = []
        for seed,name in enumerate(('sample','sampleCopy'),41):
            source = self.store.import_one(board_codec.encode(self.base,name))
            job = self.store.create_job({'mode':'B','count':1,'sourceIds':[source['id']]})['id']
            accept(self.store,engine.generate('C',None,{},seed))
            parent = self.store.db.execute('SELECT id FROM candidates WHERE job=?',(job,)).fetchone()[0]
            twins.append(self.store.edit({'id':parent,'board':self.variant}))
        self.assertNotEqual(twins[0]['id'],twins[1]['id'])
        return twins

    def assert_cross_delivery(self, first_channel):
        first,second = self.aliased_source_edits()
        old = {'ids':[first['id']],'namingRule':'alreadyIssued'}
        new = {'ids':[second['id']],'namingRule':'anotherId','output':str(self.root/'new-out')}
        new['previewToken'] = self.store.preview_export(new)['previewToken']
        if first_channel=='disk':
            self.store.export(old)
        else:
            self.store.download(old,as_zip=first_channel=='zip')[0].close()
        # Simulate an existing profile from before content registration.
        self.store.db.execute('DROP TABLE delivered_content')
        self.store.db.close()
        self.store = batch_store.Store(self.root)
        for action in (self.store.preview_export,self.store.export,self.store.download,
                       lambda body:self.store.download(body,as_zip=True)):
            with self.assertRaisesRegex(ValueError,'已有成品 alreadyIssued'):
                action(new)
        self.assertFalse(Path(new['output']).exists())
        self.store.download(old)[0].close()
        self.store.download(old,as_zip=True)[0].close()
        path = Path(self.store.export(old)['files'][0])
        self.assertEqual(board_codec.decode_id(path.read_bytes()),'alreadyIssued')
        other_board = copy.deepcopy(self.variant)
        for t in other_board['tiles'][:3]:
            t['tile_id'] = engine.B
        different = self.store.edit({'id':second['id'],'board':other_board})
        self.store.download({'ids':[different['id']]})[0].close()
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM history').fetchone()[0],0)

    def test_single_download_registers_content_across_sources(self):
        self.assert_cross_delivery('single')

    def test_zip_registers_content_across_sources(self):
        self.assert_cross_delivery('zip')

    def test_disk_registers_content_across_sources(self):
        self.assert_cross_delivery('disk')

    def test_failed_or_racing_deliveries_do_not_claim_two_owners(self):
        from concurrent.futures import ThreadPoolExecutor
        from unittest.mock import patch
        first,second = self.aliased_source_edits()
        request = {'ids':[first['id']]}
        def abort(*_):
            raise BrokenPipeError()
        with self.assertRaises(BrokenPipeError):
            self.store.download(request,send=abort)
        publish = batch_store.publish
        def fail_manifest(path,*args):
            if path.name.endswith('.manifest.json'):
                raise OSError('disk full')
            return publish(path,*args)
        with patch.object(batch_store,'publish',fail_manifest),self.assertRaises(OSError):
            self.store.export(request)
        self.store.db.close()
        self.store = batch_store.Store(self.root)
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM delivered_content').fetchone()[0],0)
        start = threading.Barrier(2)
        def download(cid):
            start.wait(timeout=5)
            try:
                self.store.download({'ids':[cid]})[0].close()
                return 'ok'
            except ValueError as exc:
                self.assertIn('已有成品',str(exc))
                return 'duplicate'
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertCountEqual(pool.map(download,[first['id'],second['id']]),['ok','duplicate'])
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM delivered_content').fetchone()[0],1)

    def test_scanned_manual_delivery_can_retry_its_issued_name_only(self):
        self.store.create_job({'mode':'C','count':1})
        accept(self.store,self.base)
        parent = self.store.state()['jobs'][0]['candidates'][0]
        child = self.store.edit({'id':parent['id'],'board':self.variant})
        request = {'ids':[child['id']],'namingRule':'original'}
        result = self.store.export(request)
        self.store.import_history({'path':result['output']})
        self.assertEqual(self.store.export(request),result)
        with self.assertRaisesRegex(ValueError,'original_m.bytes'):
            self.store.preview_export(dict(request,namingRule='another'))

    def test_manual_variants_survive_old_geometry_constraint_and_history(self):
        self.store.create_job({'mode':'C','count':1,'params':{'a':6,'b':0}})
        accept(self.store,self.variant)
        parent = self.store.state()['jobs'][0]['candidates'][0]
        # Rebuild the table as it was before manual variants could share geometry.
        with self.store.db:
            self.store.db.execute('ALTER TABLE candidates RENAME TO fresh')
            self.store.db.execute(batch_store.CANDIDATE_SCHEMA.replace('geometry TEXT NOT NULL','geometry TEXT UNIQUE NOT NULL'))
            columns = 'rowid,id,job,source,parent,name,board,geometry,metrics,seed'
            self.store.db.execute(f'INSERT INTO candidates({columns}) SELECT {columns} FROM fresh')
            self.store.db.execute('DROP TABLE fresh')
        self.store.db.close()
        self.store = batch_store.Store(self.root)
        folder = self.root/'history'
        folder.mkdir()
        (folder/'old.bytes').write_bytes(board_codec.encode(self.variant,'oldVariant'))
        self.store.import_history({'paths':[str(folder)]})
        ids = []
        for start in [0,3]:
            variant = copy.deepcopy(self.variant)
            for tile in variant['tiles'][start:start+3]:
                tile['tile_id'] = engine.B
            body = {'id':parent['id'],'board':variant}
            report = self.store.validate_draft(body)
            self.assertEqual(report['errors'],[])
            self.assertTrue(report['warnings'])
            child = self.store.edit(body)
            self.assertEqual(child['metrics']['structureWarnings'],report['warnings'])
            ids.append(child['id'])
            request = {'ids':[child['id']]}
            with self.store.download(request)[0] as stream:
                single = stream.read()
            with self.store.download(request,as_zip=True)[0] as stream,zipfile.ZipFile(stream) as archive:
                zipped = {n:archive.read(n) for n in archive.namelist()}
            path = Path(self.store.export(request)['files'][0])
            self.assertEqual(single,path.read_bytes())
            self.assertEqual(single,zipped[path.name])
            delivered = board_codec.decode(single)
            self.assertTrue(batch_store.same_pieces(delivered,variant))
            self.assertEqual(engine.fingerprint(delivered),engine.fingerprint(self.variant))
            manifest = json.loads(zipped['manifest/'+delivered['template_id']+'.manifest.json'])
            self.assertEqual(manifest['structureWarnings'],report['warnings'])
            self.assertIn('手工精修',manifest['structure'])
        self.assertNotEqual(*ids)
        variant = copy.deepcopy(self.variant)
        for tile in variant['tiles'][:3]:
            tile['tile_id'] = engine.B
        self.assertEqual(self.store.edit({'id':parent['id'],'board':variant})['id'],ids[0])
        variant['tiles'][0]['tile_id'] = engine.A
        with self.assertRaisesRegex(ValueError,'张成组'):
            self.store.edit({'id':parent['id'],'board':variant})
        with self.assertRaisesRegex(ValueError,'阵型重复'):
            self.store.preview_export({'ids':[parent['id']]})
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM candidates').fetchone()[0],3)

    def test_edit_restores_existing_versions_across_branches_and_jobs(self):
        first = self.store.create_job({'mode':'C','count':1})['id']
        accept(self.store,self.base)
        root = self.store.state()['jobs'][0]['candidates'][0]
        blue = copy.deepcopy(self.base)
        for tile in blue['tiles']:
            tile['tile_id'] = engine.B
        recolored = self.store.edit({'id':root['id'],'board':blue})
        shifted = copy.deepcopy(self.base)
        for tile in shifted['tiles']:
            tile['x'] += 2
        moved = self.store.edit({'id':root['id'],'board':shifted})
        self.assertFalse(recolored['reused'] or moved['reused'])
        blue['tiles'].reverse()
        blue['template_id'] = 'anotherName'
        for start,board,expected in [(moved,blue,recolored),(recolored,self.base,root)]:
            found = self.store.edit({'id':start['id'],'board':board})
            self.assertTrue(found['reused'])
            self.assertEqual(found['id'],expected['id'])
            self.assertEqual(found['board'],self.store.board(expected['id']))
        self.store.create_job({'mode':'C','count':1})
        accept(self.store,self.variant)
        other = self.store.state()['jobs'][0]['candidates'][0]
        found = self.store.edit({'id':other['id'],'board':self.base})
        self.assertEqual((found['id'],found['jobId'],found['parentId']),(root['id'],first,None))
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM candidates').fetchone()[0],4)
        selected = {'ids':[root['id'],moved['id'],recolored['id']]}
        self.assertEqual(len(self.store.preview_export(selected)['files']),3)

    def test_legacy_exact_duplicate_blocks_every_batch_delivery_before_writes(self):
        self.store.create_job({'mode':'C','count':1})
        accept(self.store,self.base)
        original = self.store.state()['jobs'][0]['candidates'][0]
        db = self.store.db
        old_board = copy.deepcopy(self.base)
        old_board['tiles'].reverse()
        for tile in old_board['tiles']:
            tile['protected'] = False
        with db:
            db.execute('''INSERT INTO candidates(id,job,source,parent,name,board,geometry,metrics,seed)
                SELECT 'old-id',job,source,id,'duplicateName',
                ?,geometry,metrics,seed FROM candidates WHERE id=?''',(json.dumps(old_board),original['id']))
        folder = self.root/'new-out'
        request = {'ids':[original['id'],'old-id'],'output':str(folder),'namingRule':'different{序号}'}
        for operation in (self.store.preview_export,self.store.export,self.store.download,
                          lambda body:self.store.download(body,as_zip=True)):
            with self.assertRaisesRegex(ValueError,'内容完全相同'):
                operation(dict(request,itemId=original['id']))
        self.assertFalse(folder.exists())
        self.assertEqual(db.execute('SELECT count(*) FROM issued_names').fetchone()[0],0)
        self.assertEqual(len(self.store.preview_export(dict(request,ids=['old-id']))['files']),1)

    def test_concurrent_edits_from_separate_candidates_reuse_one_result(self):
        from concurrent.futures import ThreadPoolExecutor
        self.store.create_job({'mode':'C','count':2})
        accept(self.store,self.base)
        accept(self.store,self.variant)
        originals = self.store.state()['jobs'][0]['candidates']
        target = copy.deepcopy(self.base)
        for tile in target['tiles']:
            tile['tile_id'] = engine.B
        other_store = batch_store.Store(self.root)
        start = threading.Barrier(2)
        def edit(pair):
            store,candidate = pair
            start.wait(timeout=5)
            return store.edit({'id':candidate['id'],'board':target})
        try:
            with ThreadPoolExecutor(max_workers=2) as pool:
                first,second = pool.map(edit,zip((self.store,other_store),originals))
            self.assertEqual(first['id'],second['id'])
            self.assertNotEqual(first['reused'],second['reused'])
            self.assertEqual(len(self.store.state()['jobs'][0]['candidates']),3)
        finally:
            other_store.db.close()

    def test_manual_count_ignores_special_tiles_but_preserves_encoding(self):
        self.store.create_job({'mode':'C','count':1})
        accept(self.store,self.base)
        parent = self.store.state()['jobs'][0]['candidates'][0]
        edited = copy.deepcopy(self.base)
        edited['tiles'].append(dict(x=5,y=5,z=2,tile_id=1000))
        child = self.store.edit({'id':parent['id'],'board':edited})
        self.assertTrue(any('悬空' in s for s in child['metrics']['structureWarnings']))
        request = {'ids':[child['id']]}
        with self.store.download(request)[0] as stream:
            self.assertTrue(batch_store.same_pieces(board_codec.decode(stream.read()),edited))
        edited['tiles'][0]['index'] = 9999
        with self.assertRaisesRegex(ValueError,'索引'):
            self.store.edit({'id':parent['id'],'board':edited})

    def test_older_isolated_candidate_cannot_be_delivered(self):
        self.store.create_job({'mode':'C','count':1})
        orphan = board([(6,9),(8,9),(10,9)])
        accept(self.store,orphan)
        cid = self.store.state()['jobs'][0]['candidates'][0]['id']
        with self.store.db:
            self.store.db.execute('UPDATE candidates SET metrics=? WHERE id=?',(json.dumps({'metricVersion':2}),cid))
        with self.assertRaisesRegex(ValueError,'孤立'):
            self.store.download({'ids':[cid]},as_zip=True)
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM issued_names').fetchone()[0],0)

    def test_workers_are_per_batch_and_preserved_on_recreation(self):
        first = self.store.create_job({'mode':'C','count':3,'workers':1})['id']
        second = self.store.create_job({'mode':'C','count':3})['id']
        owners = []
        for _ in range(4):
            slot,_ = self.store.reserve()
            owners.append(self.store.db.execute('SELECT job FROM slots WHERE id=?',(slot,)).fetchone()[0])
        self.assertEqual(owners,[first,second,second,second])
        self.assertIsNone(self.store.reserve())
        state = {j['id']:j['workers'] for j in self.store.state()['jobs']}
        self.assertEqual(state,{first:1,second:'auto'})
        new = self.store.recreate(first)['id']
        self.assertEqual(next(j['workers'] for j in self.store.state()['jobs'] if j['id']==new),1)
        with self.assertRaisesRegex(ValueError,'进程'):
            self.store.preflight({'mode':'C','workers':0})

    def test_stop_keeps_finished_candidates_and_late_results_are_discarded(self):
        job = self.store.create_job({'mode':'C','count':3})['id']
        accept(self.store,self.base)
        slot,args = self.store.reserve()
        self.store.control({'id':job,'action':'pause'})
        self.assertIsNone(self.store.reserve())
        self.store.control({'id':job,'action':'resume'})
        self.store.control({'id':job,'action':'stop'})
        self.store.finish(slot,args,(self.variant,engine.fingerprint(self.variant),engine.metrics(self.variant)),None)
        state = self.store.state()['jobs'][0]
        self.assertEqual((state['done'],state['status'],state['progress'][0]['stopped']),(1,'stopped',2))
        self.assertEqual(state['progress'][0]['attempts'],1)
        messages = [row['message'] for row in self.store.logs(job)]
        self.assertTrue(any('终止' in text for text in messages))
        self.assertTrue(any('验收通过' in text for text in messages))
        first = self.store.logs(job,limit=1)
        self.assertLess(self.store.logs(job,before=first[0]['id'],limit=1)[0]['id'],first[0]['id'])

    def test_upgrade_rechecks_pending_legacy_work_only(self):
        job = self.store.create_job({'mode':'C','count':2})['id']
        accept(self.store,self.base)
        with self.store.db:
            self.store.db.execute('UPDATE jobs SET params=?,preflight_version=9 WHERE id=?',(json.dumps({'a':2}),job))
        self.store.db.close()
        self.store = batch_store.Store(self.root)
        state = self.store.state()['jobs'][0]
        self.assertEqual((state['status'],state['done'],state['progress'][0]['invalid']),('partial',1,1))
        self.assertEqual(state['progress'][0]['attempts'],1)
        self.assertIsNone(self.store.reserve())

    def test_validate_save_and_export_use_original_indices_and_refresh_old_metrics(self):
        fixture = Path(os.environ.get('BATCH_TEST_FIXTURES') or Path(__file__).with_name('fixtures')) / 'ntxkd021_m.bytes'
        if not fixture.is_file():
            self.skipTest('真实关卡样本不可用')
        raw = fixture.read_bytes()
        source = board_codec.decode(raw)
        sid = self.store.import_one(raw)['id']
        params = {'lockedIndices':[4,12,16]}
        self.store.create_job({'mode':'B','count':1,'sourceIds':[sid],'params':params})
        slot,args = self.store.reserve()
        result = engine.generate('B',source,params,0)
        metric = result.pop('_metrics')
        self.store.finish(slot,args,(result,engine.fingerprint(result),metric),None)
        cid = self.store.state()['jobs'][0]['candidates'][0]['id']
        changed = copy.deepcopy(result)
        next(t for t in changed['tiles'] if t.get('index')==4).pop('index')
        report = self.store.validate_draft({'id':cid,'board':changed})
        self.assertEqual(report['errors'],[])
        self.assertIn('锁定',' '.join(report['warnings']))
        # Dropping an ordinary tile's source index leaves the encoded board intact.
        same = self.store.edit({'id':cid,'board':changed})
        self.assertEqual(same['id'],cid)
        self.assertEqual(same['board'],result)
        # Exercise manual revision validation and its source-index warnings on an
        # actual content change, then keep checking legacy exported metrics below.
        ordinary = [t for t in changed['tiles'] if not t.get('protected') and t['tile_id']==engine.A]
        for tile in ordinary[:3]:
            tile['tile_id'] = engine.B
        child = self.store.edit({'id':cid,'board':changed})
        self.assertNotEqual(child['id'],cid)
        with self.store.download({'ids':[child['id']]})[0] as stream:
            self.assertTrue(batch_store.same_pieces(board_codec.decode(stream.read()),changed))
        with self.store.db:
            job = self.store.candidate_details(cid)['job']
            self.store.db.execute('UPDATE jobs SET params=? WHERE id=?',(json.dumps({'lockedIndices':[99999]}),job))
        with self.store.download({'ids':[child['id']]},as_zip=True)[0] as stream,zipfile.ZipFile(stream) as archive:
            manifest = json.loads(archive.read(next(n for n in archive.namelist() if n.endswith('.json'))))
            self.assertTrue(any('原生成参数无法复验' in s for s in manifest['structureWarnings']))
        with self.store.db:
            self.store.db.execute('UPDATE jobs SET params=? WHERE id=?',(json.dumps(params),job))
            for k in ('towerA','towerB','revealDelta'):
                metric.pop(k,None)
            self.store.db.execute('UPDATE candidates SET metrics=? WHERE id=?',(json.dumps(metric),cid))
        file = Path(self.store.export({'ids':[cid]})['files'][0])
        self.assertEqual(len(board_codec.decode(file.read_bytes())['tiles']),len(result['tiles']))
        manifest = json.loads(next(file.parent.glob('manifest/*.manifest.json')).read_text())
        self.assertEqual(manifest['metrics']['metricVersion'],engine.METRIC_VERSION)
        self.assertIn('towerA',manifest['metrics'])

    def test_process_pool_releases_cancelled_slot_for_another_batch(self):
        from unittest.mock import patch
        first = self.store.create_job({'mode':'C','count':3,'workers':1})
        attached,release = threading.Event(),threading.Event()
        attach = self.store.attach_unit
        def observe(slot,flags,index):
            attach(slot,flags,index)
            if not attached.is_set():
                attached.set()
                if not release.wait(5):
                    raise AssertionError('等待测试发出终止信号超时')

        with patch.object(self.store,'attach_unit',side_effect=observe):
            scheduler = Scheduler(self.store)
            try:
                self.assertTrue(attached.wait(5))
                self.store.control({'id':first['id'],'action':'stop'})
                second = self.store.create_job({'mode':'C','count':1})
                release.set();scheduler.wake.set()
                deadline = time.monotonic()+10
                while time.monotonic()<deadline:
                    by_id = {j['id']:j for j in self.store.state()['jobs']}
                    if by_id[second['id']]['status']=='completed':
                        break
                    time.sleep(.01)
                self.assertEqual(by_id[second['id']]['done'],1)
                self.assertEqual(by_id[first['id']]['status'],'stopped')
                self.assertTrue(any('中断' in event['message'] for event in by_id[first['id']]['logs']))
            finally:
                release.set()
                scheduler.close()

    def test_paused_checkpoint_restores_attempt_budget_and_seed(self):
        job = self.store.create_job({'mode':'C','count':1})['id']
        slot,args = self.store.reserve()
        flags = [0]
        self.store.attach_unit(slot,flags,0)
        self.store.control({'id':job,'action':'pause'})
        self.assertEqual(flags[0],1)
        self.store.interrupted(slot)
        self.store.detach_unit(slot)
        self.assertEqual(self.store.state()['jobs'][0]['progress'][0]['attempts'],0)
        self.assertIsNone(self.store.reserve())
        self.store.control({'id':job,'action':'resume'})
        self.assertEqual(self.store.reserve(),(slot,args))

    def test_search_and_tuning_observe_interrupt_callback(self):
        from concurrent.futures import CancelledError
        import random
        def stop():
            raise CancelledError()
        with self.assertRaises(CancelledError):
            engine.generate('C',None,{},42,checkpoint=stop)
        normal,towers = engine._parts(self.base)
        with self.assertRaises(CancelledError):
            engine._tune_goals(normal,towers,{(0,'width'):1},set(),set(),(16,18),'x',set(),random.Random(1),stop)

    def test_profile_lock(self):
        with acquire_profile(self.root):
            with self.assertRaisesRegex(ValueError,'已有'):
                acquire_profile(self.root)


if __name__ == '__main__':
    unittest.main()
