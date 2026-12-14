import json
import sys
import tempfile
import unittest
import zipfile
from concurrent.futures import CancelledError
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import batch_store
import board_codec
import server
import tower_packing
from crop_plan_fixtures import n6244, xkd061


def source_bytes(name, tiles, towers=()):
    return board_codec.encode({'tiles':[dict(x=x,y=y,z=z,tile_id=kind) for x,y,z,kind in tiles],
                               'towers':list(towers)},name)


class CropStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)
        self.store = batch_store.Store(self.folder)
        self.addCleanup(lambda:self.store.db.close())

    def run_crop(self, *raws, params=None):
        source_ids = [self.store.import_one(raw)['id'] for raw in raws]
        body = dict(mode='D',sourceIds=source_ids,count=1,params=params or {})
        self.assertTrue(self.store.preflight(body)['canStart'])
        jid = self.store.create_job(body)['id']
        while reserved := self.store.reserve():
            slot,args = reserved
            result = batch_store.produce(*args)
            self.store.finish(slot,args,result,None)
        return next(job for job in self.store.state()['jobs'] if job['id']==jid)

    def test_reopen_v5_rechecks_down_tower_without_changing_board(self):
        raw = source_bytes('exactEnd', [(3,14,z,-10) for z in range(6)],
                           [dict(x=3,y=14,direction=2)])
        candidate, = self.run_crop(raw,params={'cropStrategy':'pure'})['candidates']
        cid = candidate['id']
        board = self.store.board(cid)
        self.assertEqual(len(board['tiles']),6)
        metric = candidate['metrics']
        metric['deliveryErrors'] = ['向下塔末端 16.2 行，超过 16 行']
        metric['crop']['manualReview'] = dict(reason='旧版越界',pending=True)
        with self.store.db:
            self.store.db.execute('UPDATE candidates SET metrics=? WHERE id=?',(json.dumps(metric),cid))
            self.store.db.execute('PRAGMA user_version=5')
        self.store.db.close()
        self.store = batch_store.Store(self.folder)
        current, = self.store.state()['jobs'][0]['candidates']
        self.assertEqual(current['metrics']['deliveryErrors'],[])
        self.assertFalse(batch_store.pending_manual_review(current['metrics']))
        self.assertEqual(self.store.board(cid),board)
        self.assertEqual(len(self.store.preview_export(dict(ids=[cid]))['files']),1)

    def test_pure_twin_towers_gap_touch_and_overlap(self):
        heads = [dict(x=x,y=15,direction=0) for x in (7,9)]
        raw = source_bytes('twins',[(6,11,0,-10),(8,11,0,-10)] +
                           [(x,15,z,-10) for x in (7,9) for z in range(5)],heads)
        c, = self.run_crop(raw,params={'cropStrategy':'pure'})['candidates']
        board = board_codec.decode(raw)
        for t in board['tiles']:
            if t['y']==11:
                t['y']=12
        req = dict(id=c['id'],board=board)
        self.assertEqual(self.store.validate_draft(req)['errors'],[])
        saved = self.store.edit(req)
        self.assertEqual(len(self.store.preview_export(dict(ids=[saved['id']]))['files']),1)
        with self.store.db:
            metric = saved['metrics']
            metric['deliveryErrors'] = ['塔 (7,15) 展开与普通牌相交']
            self.store.db.execute('UPDATE candidates SET metrics=? WHERE id=?',(json.dumps(metric),saved['id']))
            self.store.db.execute('PRAGMA user_version=6')
        self.store.db.close()
        self.store = batch_store.Store(self.folder)
        self.assertEqual(json.loads(self.store.candidate_details(saved['id'])['metrics'])['deliveryErrors'],[])
        for depth in (5,6):
            board['tiles'].append(dict(x=7,y=15,z=depth,tile_id=-10))
            errors = self.store.validate_draft(req)['errors']
            self.assertEqual([e for e in errors if '相交' in e],
                             [] if depth==5 else ['塔 (7,15) 展开与普通牌相交'])

    def test_pure_crop_warnings_allow_delivery_and_reopen_legacy_results(self):
        raw = source_bytes('warning',[(2,5,0,-10),(3,5,1,-11),(7,5,0,-10),(7,5,1,-10)])
        c, = self.run_crop(raw,params={'cropStrategy':'pure'})['candidates']
        metric = c['metrics']
        self.assertEqual(metric['deliveryErrors'],[])
        self.assertFalse(batch_store.pending_manual_review(metric))
        for prefix in ('悬空','全遮盖','A 有','B 有'):
            self.assertTrue(any(w.startswith(prefix) for w in metric['structureWarnings']))
        board = self.store.board(c['id'])
        self.assertEqual(self.store.validate_draft(dict(id=c['id'],board=board))['errors'],[])
        metric['crop']['manualReview'] = batch_store.tile_crop.manual_review(board,reason='纯削后有需要修补的结构，请检查阵型。')
        metric['deliveryErrors'] = [w for w in metric['structureWarnings'] if w.startswith('悬空')]
        with self.store.db:
            self.store.db.execute('UPDATE candidates SET metrics=? WHERE id=?',(json.dumps(metric),c['id']))
            self.store.db.execute('PRAGMA user_version=4')
        self.store.db.close()
        self.store = batch_store.Store(self.folder)
        current, = self.store.state()['jobs'][0]['candidates']
        self.assertFalse(batch_store.pending_manual_review(current['metrics']))
        self.assertEqual(current['metrics']['deliveryErrors'],[])
        request = dict(ids=[c['id']])
        self.assertEqual(len(self.store.preview_export(request)['files']),1)
        for zipped in (False,True):
            with self.store.download(request,as_zip=zipped)[0] as stream:
                self.assertTrue(stream.read())
        path, = self.store.export(request)['files']
        self.assertEqual(len(board_codec.decode(Path(path).read_bytes())['tiles']),3)

    def test_pure_crop_has_separate_plan_keeps_protected_sources_and_checks_absolute_frame(self):
        raw = source_bytes('pureFixture',[(2,5,0,-10),(4,5,0,-10),(6,5,0,-10),
                                         (8,5,0,-10),(14,5,0,-10),(8,17,0,-10)])
        protected = source_bytes('fixedOutside',[(2,5,0,10000),(4,5,0,-10),(6,5,0,-10),(8,5,0,-10)])
        job = self.run_crop(raw,protected,params={'cropStrategy':'pure'})
        self.assertEqual(job['params'],{'cropStrategy':'pure'})
        pure,manual = job['candidates']
        report = pure['metrics']['crop']
        self.assertEqual((report['strategy'],report['clipRemoved'],report['repairRemoved']),('pure',3,0))
        self.assertEqual(pure['metrics']['count'],3)
        self.assertNotIn('cropPlan',pure['metrics'])
        self.assertIn('受保护',manual['metrics']['crop']['manualReview']['reason'])
        self.assertEqual(self.store.board(manual['sourceId']),board_codec.decode(protected))
        with self.assertRaisesRegex(ValueError,'待人工处理'):
            self.store.preview_export(dict(ids=[manual['id']]))
        self.assertEqual(len(self.store.preview_export(dict(ids=[pure['id']]))['files']),1)
        b = self.store.board(pure['id'])
        for tile in b['tiles']:
            tile['x'] -= 2
        preview = self.store.validate_draft(dict(id=pure['id'],board=b))
        self.assertTrue(any('虚线框' in error for error in preview['errors']))
        with self.assertRaisesRegex(ValueError,'虚线框'):
            self.store.edit(dict(id=pure['id'],board=b))
        with self.assertRaisesRegex(ValueError,'未知的 Tile 放大裁剪方式'):
            self.store.preflight(dict(mode='D',sourceIds=[pure['sourceId']],params={'cropStrategy':'typo'}))
        standard = self.run_crop(raw)['candidates'][0]
        self.assertNotIn('strategy',standard['metrics']['crop'])
        self.assertGreater(standard['metrics']['count'],pure['metrics']['count'])

    def test_tower_alignment_keeps_stagger_and_lists_two_independent_plans(self):
        self.assertEqual([batch_store.tile_crop.tower_cut_budget(n) for n in (1,19,20,21,96,102)],
                         [1,1,1,2,5,6])
        job = self.run_crop(n6244(),xkd061())
        self.assertEqual(job['done'],2)
        conserve,aligned,staggered = job['candidates']
        self.assertEqual([c['metrics']['count'] for c in job['candidates']],[96,93,96])
        self.assertEqual([c['metrics']['crop']['removed'] for c in job['candidates']],[6,9,0])
        self.assertEqual(conserve['sourceId'],aligned['sourceId'])
        self.assertEqual(aligned['metrics']['cropPlan'],dict(number=2,budget=6,extra=3,recommended=True))
        self.assertFalse(conserve['metrics']['cropPlan']['recommended'])
        self.assertNotIn('cropPlan',staggered['metrics'])
        self.assertNotIn('_alternate',conserve['metrics'])
        for candidate in (conserve,aligned):
            self.assertEqual(candidate['metrics']['towerTiles'],48)
            self.assertEqual(candidate['metrics']['deliveryErrors'],[])
        original = self.store.board(staggered['sourceId'])
        resized = self.store.board(staggered['id'])
        self.assertEqual([(h['x'],h['y'],h['direction']) for h in resized['towers']],
                         [(3,12,2),(5,13,2),(11,13,2),(13,12,2)])
        tiles = lambda b:[t for t in b['tiles'] if not any((t['x'],t['y'])==(h['x'],h['y']) for h in b['towers'])]
        self.assertEqual(tiles(original),tiles(resized))
        for ids in ([aligned['id']],[conserve['id'],aligned['id']]):
            self.assertEqual(len(self.store.preview_export(dict(ids=ids))['files']),len(ids))
        centered = self.store.center_crop(dict(id=aligned['id'],jobId=job['id']))
        self.assertEqual(centered['metrics']['cropPlan'],aligned['metrics']['cropPlan'])
        self.store.db.close()
        self.store = batch_store.Store(self.folder)
        self.assertEqual([row['id'] for row in self.store.state()['jobs'][0]['candidates']],
                         [conserve['id'],centered['id'],staggered['id']])

    def test_edit_rechecks_both_tower_plans(self):
        for source_save in ('','replace'):
            with self.subTest(source_save=source_save):
                job = self.run_crop(n6244())
                first,second = job['candidates']
                board = self.store.board(second['id'])
                head = board['towers'][0]
                board['tiles'] = [t for t in board['tiles'] if t['x']!=head['x'] or t['y']!=head['y'] or t['z']<9]
                request = dict(id=second['id'],board=board)
                if source_save:
                    request['sourceSave'] = source_save
                cursor = self.store.state()['cursor']
                saved = self.store.edit(request)
                self.assertEqual(saved['metrics']['count'],90)
                self.assertTrue(saved['metrics']['cropPlan']['manual'])
                for state in (self.store.state(cursor),self.store.state()):
                    rows = next(j for j in state['jobs'] if j['id']==job['id'])['candidates']
                    self.assertEqual([x['id'] for x in rows],[first['id'],saved['id']])
                    for row in rows:
                        plan = row['metrics']['cropPlan']
                        self.assertEqual(plan['extra'],6)
                        self.assertTrue(plan['manual'])
                        self.assertFalse(plan['recommended'])

    def test_edit_from_original_saves_independent_copy_or_replaces_current_candidate(self):
        raw = source_bytes('editFromSource', [(2,4,0,-10),(6,4,0,-10),(10,4,0,-10)])
        job = self.run_crop(raw)
        original, = job['candidates']
        def board_at(y):
            board = self.store.board(original['sourceId'])
            for tile in board['tiles']:
                tile['y'] = y
            return board

        request = dict(id=original['id'],board=board_at(6),sourceSave='copy')
        copied = self.store.edit(request)
        self.assertEqual(self.store.edit(request)['id'],copied['id'])
        replaced = self.store.edit(dict(id=original['id'],board=board_at(8),sourceSave='replace'))
        rows = self.store.state()['jobs'][0]['candidates']
        self.assertEqual([row['id'] for row in rows],[replaced['id'],copied['id']])
        self.assertEqual(copied['parentId'],original['id'])
        self.assertEqual(self.store.board(original['sourceId']),board_codec.decode(raw))
        ids = [row['id'] for row in rows]
        files = self.store.preview_export(dict(ids=ids,namingRule='version{序号}'))['files']
        self.assertEqual([Path(path).name for path in files],['version1_m.bytes','version2_m.bytes'])
        with self.assertRaisesRegex(ValueError,'更新版本'):
            self.store.preview_export(dict(ids=[original['id']]))
        centered = self.store.center_crop(dict(id=copied['id'],jobId=job['id']))
        rows = self.store.state()['jobs'][0]['candidates']
        self.assertEqual([row['id'] for row in rows],[replaced['id'],centered['id']])
        self.assertEqual(rows[1]['cropSlot'],copied['cropSlot'])
        incomplete = board_at(9)
        incomplete['tiles'].pop()
        report = self.store.validate_draft(dict(id=rows[0]['id'],board=incomplete,fromSource=True))
        self.assertTrue(report['canSaveDraft'])
        draft = self.store.edit(dict(id=rows[0]['id'],board=incomplete,sourceSave='copy'))
        self.assertTrue(draft['metrics']['crop']['manualReview']['pending'])
        with self.assertRaisesRegex(ValueError,'待人工处理'):
            self.store.preview_export(dict(ids=[draft['id']]))

    def test_repair_crop_preserves_source_record_indices(self):
        points = [(2,2,0),(2,2,1),(5,5,0),(11,5,0),(5,11,0),(11,11,0),(8,7,0),
                  (6,6,1),(10,6,1),(6,10,1),(10,10,1),(7,7,2),(9,7,2),(7,9,2),(9,9,2)]
        raw = source_bytes('repairCover',[(x,y,z,-10) for x,y,z in points]) + board_codec.integer(13,123)
        blocked = source_bytes('protectedCover',[(2,2,0,10000),(2,2,1,10000),(5,3,0,-10)])
        job = self.run_crop(raw,blocked)
        candidate, protected = job['candidates']
        repaired = self.store.repair_crop(dict(id=candidate['id'],jobId=job['id']))
        self.assertEqual(repaired['status'],'repaired',repaired)
        self.assertEqual(self.store.board(candidate['sourceId']),board_codec.decode(raw))
        self.assertFalse(any('全遮盖' in item for item in repaired['metrics']['structureWarnings']))
        self.assertFalse(repaired['metrics']['deliveryErrors'])
        current = self.store.board(repaired['id'])
        self.assertTrue(any(t['index']==1 and (t['x'],t['y'])!=(2,2) for t in current['tiles']))
        self.assertNotEqual(repaired['id'],candidate['id'])
        retry = self.store.repair_crop(dict(id=repaired['id'],jobId=job['id']))
        self.assertEqual(retry['status'],'unchanged')
        failed = self.store.repair_crop(dict(id=protected['id'],jobId=job['id']))
        self.assertEqual(failed['status'],'unrepairable')
        self.assertEqual(self.store.state()['jobs'][0]['candidates'][1]['id'],protected['id'])
        with patch.object(batch_store.crop_cover_repair,'repair',return_value=dict(status='unchanged',reason='未发现全遮盖')):
            mismatch = self.store.repair_crop(dict(id=protected['id'],jobId=job['id']))
        self.assertEqual(mismatch['status'],'unrepairable')
        self.assertIn('手工处理',mismatch['reason'])

    def test_control_interrupts_active_packing_and_replays_paused_seed(self):
        anchors = [(1, 1), (15, 17)]
        raw = source_bytes('packcontrol', [(x, y, z, -10) for x, y in anchors for z in range(3)],
                           [dict(x=x, y=y, direction=1) for x, y in anchors])
        source = self.store.import_one(raw)['id']
        body = dict(mode='D', sourceIds=[source], count=1)
        expected = batch_store.produce('D', raw, {}, 0, 'original')
        compatible = tower_packing._compatible
        for action in ('pause', 'stop'):
            with self.subTest(action=action):
                job = self.store.create_job(body)['id']
                slot, args = self.store.reserve()
                flags = [0]
                self.store.attach_unit(slot, flags, 0)
                comparisons = 0

                def request_control(*shapes):
                    nonlocal comparisons
                    comparisons += 1
                    if comparisons == 1:
                        self.store.control(dict(id=job, action=action))
                    return compatible(*shapes)

                with patch.object(server, '_cancel_flags', flags), \
                        patch.object(tower_packing, '_compatible', request_control):
                    with self.assertRaises(CancelledError):
                        server.compute_unit(0, args)
                self.assertGreater(comparisons, 0)
                self.assertLessEqual(comparisons, 256)
                self.store.interrupted(slot)
                self.store.detach_unit(slot)
                state = next(j for j in self.store.state()['jobs'] if j['id'] == job)
                self.assertEqual((state['done'], state['progress'][0]['attempts']), (0, 0))
                self.assertIsNone(self.store.reserve())
                if action == 'pause':
                    self.assertEqual(state['status'], 'paused')
                    self.store.control(dict(id=job, action='resume'))
                    self.assertEqual(self.store.reserve(), (slot, args))
                    replay = batch_store.produce(*args, checkpoint=lambda: None)
                    self.assertEqual(replay, expected)
                    self.store.finish(slot, args, replay, None)
                else:
                    self.assertEqual(state['status'], 'stopped')
                    self.assertEqual(state['progress'][0]['stopped'], 1)

    def test_unchanged_source_can_be_delivered_and_repeated_crop_remains_visible(self):
        raw = source_bytes('fit',[(4,5,0,-10),(6,5,0,-10),(5,5,1,-10)]) + board_codec.integer(13,123)
        (self.folder/'original_m.bytes').write_bytes(raw)
        self.store.import_history({'path':str(self.folder)})
        first = self.run_crop(raw)
        second = self.run_crop(raw)
        for job in (first,second):
            self.assertEqual((job['status'],job['done'],job['progress'][0]['attempts']),('completed',1,1))
            c, = job['candidates']
            self.assertEqual((c['metrics']['deliveryErrors'],c['metrics']['crop']['removed']),([],0))
        request = {'ids':[first['candidates'][0]['id']]}
        preview = self.store.preview_export(request)
        stream,_,_ = self.store.download(dict(request,previewToken=preview['previewToken']))
        with stream:
            data = stream.read()
        self.assertEqual(board_codec.content_digest(data),board_codec.content_digest(raw))
        with self.store.download(request,as_zip=True)[0] as stream, zipfile.ZipFile(stream) as archive:
            manifest = json.loads(archive.read(next(n for n in archive.namelist() if n.endswith('.json'))))
        self.assertEqual(manifest['mode'],'D')
        self.assertEqual(manifest['sourceSha256'],batch_store.digest(raw))
        self.assertEqual(Path(self.store.export(request)['files'][0]).read_bytes(),data)
        current = {j['id']:j['candidates'][0] for j in self.store.state()['jobs']}
        self.assertNotIn('deliveredDuplicate',current[first['id']]['metrics'])
        delivered = board_codec.decode(data)['template_id']
        duplicate = current[second['id']]
        self.assertEqual(duplicate['metrics']['deliveredDuplicate'],delivered)
        with self.assertRaisesRegex(ValueError,'已有成品 '+delivered):
            self.store.preview_export({'ids':[duplicate['id']]})
        cursor = self.store.state()['cursor']
        board = self.store.board(duplicate['id'])
        for tile in board['tiles']:
            tile['x'] += 1
        edited = self.store.edit({'id':duplicate['id'],'board':board})
        self.assertNotIn('deliveredDuplicate',edited['metrics'])
        self.assertEqual(self.store.state(cursor)['jobs'][0]['candidates'][0]['id'],edited['id'])
        self.store.preview_export({'ids':[edited['id']]})

    def test_matching_another_imported_source_only_blocks_that_crop(self):
        points = [(x,y,0,-10) for x in range(2,13,2) for y in range(2,13,2)]
        wide = source_bytes('wide',points+[(0,18,0,-10)])
        fit = source_bytes('fit',points)
        other = source_bytes('other',[(2,4,0,-10),(4,4,0,-10),(6,4,0,-10)])
        job = self.run_crop(wide,fit,other)
        cropped, unchanged, unique = job['candidates']
        self.assertEqual(self.store.crop_content_key(cropped['id']),self.store.crop_content_key(unchanged['id']))
        self.assertIn('已导入来源模板 fit',cropped['metrics']['deliveryEligibilityError'])
        self.assertNotIn('deliveryEligibilityError',unchanged['metrics'])
        self.assertEqual(cropped['batchDeliveryGroup'],unchanged['id'])
        self.assertEqual(unchanged['batchDeliveryGroup'],unchanged['id'])
        with self.assertRaisesRegex(ValueError,'已导入来源模板 fit'):
            self.store.preview_export({'ids':[cropped['id']]})
        eligible = {'ids':[unchanged['id'],unique['id']]}
        self.assertEqual(len(self.store.export(eligible)['files']),2)

    def test_manual_new_tower_survives_save_download_and_reopen(self):
        raw = source_bytes('addbase',[(3,6,z,-10) for z in range(3)])
        candidate, = self.run_crop(raw)['candidates']
        board = self.store.board(candidate['id'])
        board['towers'].append(dict(x=9,y=8,direction=1))
        board['tiles'].extend(dict(x=9,y=8,z=z,tile_id=-11) for z in (0,1))
        request = dict(id=candidate['id'],board=board)
        self.assertTrue(self.store.validate_draft(request)['errors'])
        board['tiles'].append(dict(x=9,y=8,z=2,tile_id=-11))
        self.assertEqual(self.store.validate_draft(request)['errors'],[])
        child = self.store.edit(request)['id']
        self.store.db.close()
        self.store = batch_store.Store(self.folder)
        exported = Path(self.store.export({'ids':[child]})['files'][0]).read_bytes()
        reread = board_codec.decode(exported)
        self.assertEqual([(h['x'],h['y'],h['direction']) for h in reread['towers']],[(9,8,1)])
        self.assertEqual([(t['z'],t['tile_id']) for t in reread['tiles'] if t['x']==9],[(0,-11),(1,-11),(2,-11)])

    def test_draft_is_visible_and_blocked_from_every_delivery_until_edited(self):
        raw = source_bytes('draft',[(4,5,0,-10),(6,5,0,-10),(5,5,1,-10),(5,5,2,-10)])
        other = source_bytes('other',[(6,8,0,-10),(8,8,0,-10),(7,8,1,-10)])
        job = self.run_crop(raw,other)
        self.assertEqual(job['done'],2)
        c,grouped,other_candidate = job['candidates']
        self.assertEqual(grouped['metrics']['count'],3)
        self.assertFalse(any(w.startswith(('全遮盖','悬空')) for w in grouped['metrics']['structureWarnings']))
        self.assertTrue(grouped['metrics']['cropPlan']['recommended'])
        self.assertEqual(grouped['metrics']['cropPlan']['kind'],'grouping')
        self.store.preview_export(dict(ids=[grouped['id']]))
        self.assertTrue(c['metrics']['deliveryErrors'])
        self.assertTrue(any('全遮盖' in s for s in c['metrics']['structureWarnings']))
        before = self.store.state()['cursor']
        board = self.store.board(c['id'])
        draft = dict(id=c['id'],board=board)
        self.assertTrue(self.store.validate_draft(draft)['errors'])
        with self.assertRaisesRegex(ValueError,'成组'):
            self.store.edit(draft)
        request = dict(ids=[other_candidate['id'],c['id']],output=str(self.folder/'export'))
        for op in (self.store.preview_export,self.store.export,self.store.download,
                   lambda r:self.store.download(r,as_zip=True)):
            with self.assertRaisesRegex(ValueError,'成组'):
                op(request)
        self.assertFalse((self.folder/'export').exists())
        board['tiles'].pop(0)
        child = self.store.edit(draft)
        self.assertNotEqual(c['id'],child['id'])
        self.assertEqual(child['metrics']['deliveryErrors'],[])
        for state in (self.store.state(before),self.store.state()):
            ids = {x['id'] for x in state['jobs'][0]['candidates']}
            self.assertEqual(ids,{child['id'],grouped['id'],other_candidate['id']})
        self.assertEqual(self.store.edit(draft)['id'],child['id'])
        changed = dict(draft,board=dict(board,tiles=[dict(t,tile_id=-11) for t in board['tiles']]))
        with self.assertRaisesRegex(ValueError,'更新版本'):
            self.store.edit(changed)
        with self.assertRaisesRegex(ValueError,'更新版本'):
            self.store.export(dict(ids=[c['id']]))
        self.store.db.close()
        self.store = batch_store.Store(self.folder)
        path = self.store.export(dict(ids=[child['id']]))['files'][0]
        self.assertEqual(len(board_codec.decode(Path(path).read_bytes())['tiles']),3)

    def test_manual_counts_include_specials_and_tower_minimum_and_projected_dimensions(self):
        raw = source_bytes('special',[(2,5,0,-10),(4,5,0,-10),(3,5,1,-10),(6,6,0,1000)])
        c, = self.run_crop(raw)['candidates']
        self.assertTrue(any('总量' in s for s in c['metrics']['deliveryErrors']))
        board = self.store.board(c['id'])
        board['tiles'].extend(dict(x=x,y=6,z=0,tile_id=1000) for x in (8,10))
        board['towers'] = [dict(x=2,y=5,direction=0)]
        draft = dict(id=c['id'],board=board)
        self.assertIn('至少 2 张',' '.join(self.store.validate_draft(draft)['errors']))
        with self.assertRaisesRegex(ValueError,'至少 2 张'):
            self.store.edit(draft)
        board['towers'].clear()
        board['tiles'][0]['x']=16
        board['tiles'][1]['x']=0
        with self.assertRaises(ValueError):
            self.store.edit(draft)
        board = self.store.board(c['id'])
        board['tiles'].extend(dict(x=x,y=6,z=0,tile_id=1000) for x in (8,10))
        self.assertEqual(self.store.validate_draft(dict(id=c['id'],board=board))['errors'],[])

    def test_target_columns_applies_to_worker_edit_and_export_after_reload(self):
        raw = source_bytes('targets',[(2,5,0,-10),(3,5,1,-10),(6,5,0,-10)])
        sid = self.store.import_one(raw)['id']
        request = dict(mode='D',sourceIds=[sid],params={'targetColumns':7})
        for invalid in (0,1,2,-1,True,'7',7.5):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.store.preflight(dict(request,params={'targetColumns':invalid}))
        self.store.create_job(request)
        slot,args = self.store.reserve()
        self.store.finish(slot,args,batch_store.produce(*args),None)
        job, = self.store.state()['jobs']
        candidate, = job['candidates']
        self.assertEqual(candidate['metrics']['crop']['after'],[6,2])
        self.assertEqual(candidate['metrics']['crop']['targetColumns'],7)
        self.assertGreater(candidate['metrics']['crop']['scale']['factor'],1)
        self.assertEqual(candidate['metrics']['deliveryErrors'],[])
        board = self.store.board(candidate['id'])
        max(board['tiles'],key=lambda t:t['x'])['x'] = 7
        draft = dict(id=candidate['id'],board=board)
        self.assertTrue(self.store.validate_draft(draft)['errors'])
        with self.assertRaises(ValueError):
            self.store.edit(draft)
        delivery = {'ids':[candidate['id']]}
        with self.store.download(delivery,as_zip=True)[0] as stream, zipfile.ZipFile(stream) as archive:
            manifest = json.loads(archive.read(next(n for n in archive.namelist() if n.endswith('.json'))))
            self.assertEqual(manifest['params']['targetColumns'],7)
        # A legacy seven-column board cannot enlarge with a target of seven.
        # Reopen its saved state without replacing its tiles.
        with self.store.db:
            self.store.db.execute('UPDATE candidates SET board=? WHERE id=?',(json.dumps(board),candidate['id']))
            self.store.db.execute('PRAGMA user_version=3')
        self.store.db.close()
        self.store = batch_store.Store(self.folder)
        upgraded, = self.store.state()['jobs'][0]['candidates']
        self.assertEqual(upgraded['id'],candidate['id'])
        self.assertEqual(upgraded['metrics']['crop']['after'],[7,2])
        self.assertTrue(upgraded['metrics']['deliveryErrors'])
        self.assertEqual(self.store.board(candidate['id'])['tiles'],board['tiles'])
        for action in (self.store.preview_export,self.store.download,self.store.export,
                       lambda r:self.store.download(r,as_zip=True)):
            with self.assertRaises(ValueError):
                action(delivery)

    def test_legacy_fourteen_column_result_cannot_be_centered_or_delivered(self):
        raw = source_bytes('old14',[(2,5,0,-10),(8,5,0,-10),(12,5,0,-10)])
        job = self.run_crop(raw)
        candidate, = job['candidates']
        board = self.store.board(candidate['id'])
        self.assertEqual(candidate['metrics']['crop']['after'],[12,2])
        self.assertGreater(candidate['metrics']['crop']['scale']['factor'],1)
        max(board['tiles'],key=lambda t:t['x'])['x'] += 2
        draft = dict(id=candidate['id'],board=board)
        self.assertTrue(self.store.validate_draft(draft)['errors'])
        with self.assertRaises(ValueError):
            self.store.edit(draft)
        old_metrics = candidate['metrics']
        old_metrics['crop'].update(after=[14,2],targetColumns=None)
        old_metrics['crop'].pop('scale',None)
        old_metrics['deliveryErrors'] = []
        with self.store.db:
            self.store.db.execute('UPDATE candidates SET board=?,metrics=? WHERE id=?',
                                  (json.dumps(board),json.dumps(old_metrics),candidate['id']))
            self.store.db.execute('PRAGMA user_version=3')
        self.store.db.close()
        self.store = batch_store.Store(self.folder)
        upgraded, = self.store.state()['jobs'][0]['candidates']
        self.assertEqual(upgraded['id'],candidate['id'])
        self.assertEqual(upgraded['metrics']['crop']['after'],[14,2])
        self.assertEqual(upgraded['metrics']['crop']['scale']['factor'],1)
        self.assertTrue(upgraded['metrics']['deliveryErrors'])
        self.assertEqual(self.store.board(candidate['id'])['tiles'],board['tiles'])
        with self.assertRaises(ValueError):
            self.store.center_crop(dict(id=candidate['id'],jobId=job['id']))
        request = dict(ids=[candidate['id']],output=str(self.folder/'legacy-export'))
        for action in (self.store.preview_export,self.store.export,self.store.download,
                       lambda r:self.store.download(r,as_zip=True)):
            with self.assertRaises(ValueError):
                action(request)
        self.assertFalse((self.folder/'legacy-export').exists())

    def test_legacy_horizontal_tower_beyond_twelve_intervals_requires_repair(self):
        tower = dict(x=12,y=5,direction=3)
        raw = source_bytes('outward',[(2,5,0,-10),(12,5,0,-10),(12,5,1,-10)],[tower])
        candidate, = self.run_crop(raw)['candidates']
        cid = candidate['id']
        # The anchors cover exactly 12 intervals. The second tile extends the right edge to 12.2.
        original_board = board_codec.decode(raw)
        old_metrics = candidate['metrics']
        old_metrics['crop'].update(before=[12,2],after=[12,2])
        old_metrics['crop'].pop('scale',None)
        old_metrics['deliveryErrors'] = []
        with self.store.db:
            self.store.db.execute('UPDATE candidates SET board=?,metrics=? WHERE id=?',
                                  (json.dumps(original_board),json.dumps(old_metrics),cid))
            self.store.db.execute('PRAGMA user_version=3')
        self.store.db.close()
        self.store = batch_store.Store(self.folder)
        upgraded, = self.store.state()['jobs'][0]['candidates']
        self.assertEqual(upgraded['id'],cid)
        self.assertEqual(upgraded['metrics']['crop']['after'],[12.2,2])
        self.assertGreater(upgraded['metrics']['crop']['scale']['factor'],1)
        self.assertTrue(upgraded['metrics']['deliveryErrors'])
        board = self.store.board(cid)
        self.assertEqual(board['towers'][0]['direction'],3)
        for action in (self.store.preview_export,self.store.export,self.store.download,
                       lambda r:self.store.download(r,as_zip=True)):
            with self.assertRaises(ValueError):
                action({'ids':[cid]})
        board['towers'][0]['direction'] = 1
        edited = self.store.edit(dict(id=cid,board=board))
        self.assertEqual(edited['metrics']['deliveryErrors'],[])
        out = Path(self.store.export({'ids':[edited['id']]})['files'][0])
        self.assertEqual(board_codec.decode(out.read_bytes())['towers'][0]['direction'],1)

    def test_preview_names_cover_unchecked_and_manual_without_authorizing_delivery(self):
        manual = source_bytes('protected',[(2,5,0,10000),(4,5,0,-10),(6,5,0,-10),(8,5,0,-10)])
        fit = source_bytes('good',[(4,6,0,-10),(6,6,0,-10),(5,6,1,-10)])
        job = self.run_crop(manual,fit,params={'cropStrategy':'pure'})
        blocked,valid = [c['id'] for c in job['candidates']]
        request = dict(scope={'mode':'D','jobId':job['id']},ids=[],namingRule='custom')
        names = {blocked:'custom',valid:'customv2'}
        empty = self.store.preview_export(request)
        self.assertEqual(empty['cropNames'],names)
        self.assertEqual(empty['files'],[])
        self.assertNotIn('previewToken',empty)
        with self.assertRaisesRegex(ValueError,'勾选'):
            self.store.export(request)
        with self.assertRaisesRegex(ValueError,'待人工处理'):
            self.store.preview_export(dict(request,ids=[blocked]))
        preview = self.store.preview_export(dict(request,ids=[valid]))
        self.assertEqual(preview['cropNames'],names)
        self.assertEqual([Path(p).name for p in preview['files']],['customv2_m.bytes'])
        with self.assertRaisesRegex(ValueError,'批次'):
            self.store.preview_export(dict(request,scope={'mode':'D','jobId':'missing'}))

    def test_interrupted_crop_export_reports_only_completed_files(self):
        job = self.run_crop(*(source_bytes(name,[(4,y,0,-10),(6,y,0,-10),(5,y,1,-10)])
                              for name,y in [('first',4),('second',6),('third',8)]))
        request = dict(scope={'mode':'D','jobId':job['id']},ids=[c['id'] for c in job['candidates']])
        preview = self.store.preview_export(request)
        publish = self.store.export_one
        def fail_second(row,*args):
            if row['id']==request['ids'][1]:
                raise OSError('模拟写入失败')
            return publish(row,*args)
        with patch.object(self.store,'export_one',fail_second), self.assertLogs(level='ERROR'), \
                self.assertRaises(batch_store.PartialCropExport) as error:
            self.store.export(dict(request,previewToken=preview['previewToken']))
        self.assertEqual(error.exception.receipt['files'],preview['files'][:1])
        self.assertEqual([Path(p).exists() for p in preview['files']],[True,False,False])

    def test_existing_crop_names_follow_settings_and_collisions_for_every_delivery(self):
        draft = source_bytes('BiG',[(3,4,0,-10)])
        fit = source_bytes('fit',[(4,5,0,-10),(6,5,0,-10),(5,5,1,-10)])
        other = source_bytes('other',[(4,6,0,-10),(6,6,0,-10),(5,6,1,-10)])
        job = self.run_crop(draft,fit,other)
        old_ids = [c['id'] for c in job['candidates']]
        cursor = self.store.state()['cursor']
        output = self.folder/'delivery'
        output.mkdir()
        occupied = output/'bigv3_m.bytes'
        occupied.write_bytes(b'occupied')
        self.store.update_settings(dict(output=str(output),namingRules={'D':'big'}))
        update, = self.store.state(cursor)['jobs']
        self.assertEqual([c['id'] for c in update['candidates']],old_ids)
        self.assertEqual([c['name'] for c in update['candidates']],['bigv2','bigv4','bigv5'])
        invalid,first,second = update['candidates']
        self.assertTrue(invalid['metrics']['deliveryErrors'])
        with self.assertRaises(ValueError):
            self.store.preview_export({'ids':[invalid['id']]})
        self.assertEqual(self.store.board(invalid['id'])['template_id'],'bigv2')
        self.assertEqual(self.store.board(first['id'])['template_id'],'bigv4')
        self.assertEqual(self.store.board(first['sourceId'])['template_id'],'fit')
        request = dict(ids=[second['id'],first['id']])
        preview = self.store.preview_export(request)
        self.assertEqual([Path(p).name for p in preview['files']],['bigv5_m.bytes','bigv4_m.bytes'])
        self.assertEqual(preview['cropNames'],dict(zip(old_ids,['bigv2','bigv4','bigv5'])))
        request['previewToken'] = preview['previewToken']
        with self.store.download(request,as_zip=True)[0] as stream, zipfile.ZipFile(stream) as archive:
            for name in ('bigv5','bigv4'):
                self.assertEqual(board_codec.decode_id(archive.read(name+'_m.bytes')),name)
                self.assertEqual(json.loads(archive.read(f'manifest/{name}.manifest.json'))['templateId'],name)
        single = {'ids':[second['id']]}
        stream,filename,_ = self.store.download(single)
        with stream:
            self.assertEqual((filename,board_codec.decode_id(stream.read())),('bigv5_m.bytes','bigv5'))
        self.assertEqual(self.store.export(request)['files'],preview['files'])
        self.assertEqual(occupied.read_bytes(),b'occupied')
        self.store.db.close()
        self.store = batch_store.Store(self.folder)
        self.assertEqual(self.store.board(second['id'])['template_id'],'bigv5')
        self.assertEqual(self.store.preview_export(single)['files'],[str(output.resolve()/filename)])

    def test_input_sequence_and_crop_revision_keep_configured_id_for_editor_and_subset(self):
        self.store.update_settings({'namingRules':{'D':'big{序号}{模式}{原模板ID}'}})
        a = source_bytes('alpha',[(3,4,0,-10),(5,4,0,-10),(4,4,1,-10)])
        b = source_bytes('beta',[(4,6,0,-10),(6,6,0,-10),(5,6,1,-10)])
        sources = [self.store.import_one(raw)['id'] for raw in (a,b)]
        jid = self.store.create_job(dict(mode='D',sourceIds=sources))['id']
        for slot,args in reversed([self.store.reserve(),self.store.reserve()]):
            self.store.finish(slot,args,batch_store.produce(*args),None)
        job, = self.store.state()['jobs']
        self.assertEqual([c['sourceId'] for c in job['candidates']],sources)
        first,second = job['candidates']
        self.assertEqual((first['name'],second['name']),('big1Dalpha','big2Dbeta'))
        def check_revision_order(cursor,current):
            for state in (self.store.state(cursor),self.store.state()):
                latest, = state['jobs']
                self.assertEqual(latest['id'],jid)
                self.assertEqual([(c['sourceId'],c['id'],c['name']) for c in latest['candidates']],
                                 [(sources[0],current['id'],first['name']),(sources[1],second['id'],second['name'])])
        cursor = self.store.state()['cursor']
        centered = self.store.center_crop(dict(jobId=job['id'],id=first['id']))
        self.assertNotEqual(first['id'],centered['id'])
        self.assertEqual(centered['name'],first['name'])
        check_revision_order(cursor,centered)
        board = self.store.board(centered['id'])
        self.assertEqual(board['template_id'],first['name'])
        for tile in board['tiles']:
            tile['x'] -= 2
        cursor = self.store.state()['cursor']
        edited = self.store.edit(dict(id=centered['id'],board=board))
        check_revision_order(cursor,edited)
        self.assertEqual((edited['name'],edited['board']['template_id']),(first['name'],first['name']))
        request = {'ids':[second['id']]}
        self.assertEqual(Path(self.store.preview_export(request)['files'][0]).name,'big2Dbeta_m.bytes')
        self.assertEqual(Path(self.store.preview_export(dict(request,namingRule='once{序号}'))['files'][0]).name,
                         'once2_m.bytes')

    def test_failed_crop_is_not_automatically_retried(self):
        raw = source_bytes('ambiguous',[(4,4,0,-10),(4,4,1,-10)],[dict(x=4,y=4,direction=d) for d in (0,1)])
        sid = self.store.import_one(raw)['id']
        body = dict(mode='D',sourceIds=[sid])
        with self.assertRaisesRegex(ValueError,'按模板设置处理任务'):
            self.store.create_job(dict(body,count=2))
        self.store.create_job(body)
        slot,args = self.store.reserve()
        with self.assertRaises(ValueError) as error:
            batch_store.produce(*args)
        self.store.finish(slot,args,None,str(error.exception))
        self.assertIsNone(self.store.reserve())
        job, = self.store.state()['jobs']
        self.assertEqual((job['status'],job['progress'][0]['attempts']),('failed',1))

    def test_incomplete_towers_remain_editable_and_require_repair_for_export(self):
        for orphan in (False,True):
            with self.subTest(orphan=orphan):
                points = [(4,4,0,-10)] if not orphan else [(8,4,0,-10)]
                raw = source_bytes('orphan' if orphan else 'singleton',points,[dict(x=4,y=4,direction=0)])
                job = self.run_crop(raw)
                candidate, = job['candidates']
                self.assertTrue(candidate['metrics']['crop']['manualReview']['pending'])
                self.assertIn('(4, 4)',' '.join(candidate['metrics']['deliveryErrors']))
                with self.assertRaisesRegex(ValueError,'待人工处理'):
                    self.store.preview_export(dict(ids=[candidate['id']]))
                board = self.store.board(candidate['id'])
                self.assertEqual(board['towers'],board_codec.decode(raw)['towers'])
                for z in ((0,1) if orphan else (1,2)):
                    board['tiles'].append(dict(x=4,y=4,z=z,tile_id=-10))
                child = self.store.edit(dict(id=candidate['id'],board=board))
                self.assertFalse(child['metrics']['crop']['manualReview']['pending'])
                self.assertEqual(child['metrics']['deliveryErrors'],[])

    def test_incompatible_protected_tiles_keep_source_and_partial_edits_without_delivery(self):
        raw = source_bytes('pinned',[(0,0,0,10000),(7,5,0,-10),(16,18,1,10001)]) + board_codec.message(17,b'opaque')
        job = self.run_crop(raw)
        candidate, = job['candidates']
        self.assertEqual((job['status'],job['done'],job['progress'][0]['attempts']),('completed',1,1))
        review = candidate['metrics']['crop']['manualReview']
        self.assertTrue(review['pending'])
        self.assertEqual((review['dimensions'],review['excess']),([18,20],[6,6]))
        self.assertEqual([(r['index'],r['tile_id'],r['x'],r['y'],r['z']) for r in review['protectedRecords']],
                         [(0,10000,0,0,0),(2,10001,16,18,1)])
        self.assertEqual(self.store.candidate_details(candidate['id'])['raw'],raw)
        self.assertEqual(self.store.board(candidate['sourceId']),board_codec.decode(raw))
        board = self.store.board(candidate['id'])
        self.assertEqual(board['tiles'],board_codec.decode(raw)['tiles'])
        board['tiles'][1]['x'] += 1
        draft = dict(id=candidate['id'],board=board)
        check = self.store.validate_draft(draft)
        self.assertTrue(check['errors'] and check['canSaveDraft'])
        child = self.store.edit(draft)
        self.assertEqual(child['parentId'],candidate['id'])
        self.assertTrue(child['metrics']['crop']['manualReview']['pending'])
        self.store.db.close()
        self.store = batch_store.Store(self.folder)
        current, = self.store.state()['jobs'][0]['candidates']
        self.assertEqual(current['id'],child['id'])
        self.assertEqual(self.store.board(child['id'])['tiles'][1]['x'],8)
        self.assertEqual(self.store.candidate_details(child['id'])['raw'],raw)
        selection = dict(ids=[child['id']],output=str(self.folder/'out'))
        for action in (self.store.preview_export,self.store.export,self.store.download,
                       lambda r:self.store.download(r,as_zip=True)):
            with self.assertRaisesRegex(ValueError,'待人工处理'):
                action(selection)
        with self.assertRaisesRegex(ValueError,'待人工处理'):
            self.store.payload(self.store.candidate_details(child['id']),'forged',None)
        self.assertFalse((self.folder/'out').exists())
        board['tiles'][0].update(protected=False,cropRemovable=True)
        board['tiles'][0]['x'] += 1
        with self.assertRaisesRegex(ValueError,'特殊'):
            self.store.edit(dict(id=child['id'],board=board))
        board['tiles'].pop(0)
        with self.assertRaisesRegex(ValueError,'特殊'):
            self.store.edit(dict(id=child['id'],board=board))

    def test_protected_tower_draft_becomes_deliverable_after_permitted_repair(self):
        opaque = board_codec.message(16,b'original-tower')
        head = b''.join(board_codec.integer(n,v) for n,v in [(1,6),(2,6),(3,1)]) + opaque
        raw = source_bytes('singleton',[(6,6,0,-10)]) + board_codec.message(7,head)
        candidate, = self.run_crop(raw)['candidates']
        review = candidate['metrics']['crop']['manualReview']
        self.assertEqual(review['protectedRecords'],[dict(index=0,x=6,y=6,direction=1,kind='tower')])
        board = self.store.board(candidate['id'])
        board['tiles'].extend(dict(x=6,y=6,z=z,tile_id=-10) for z in (1,2))
        saved = self.store.edit(dict(id=candidate['id'],board=board))
        self.assertFalse(saved['metrics']['crop']['manualReview']['pending'])
        self.assertEqual(saved['metrics']['deliveryErrors'],[])
        data = Path(self.store.export({'ids':[saved['id']]})['files'][0]).read_bytes()
        self.assertIn(opaque,data)
        self.assertEqual(len(board_codec.decode(data)['tiles']),3)

    def test_center_replaces_current_revision_and_old_preview_then_marks_manual_changes(self):
        raw = source_bytes('offset',[(3,4,0,-10),(5,4,0,-10),(4,4,1,-10)])
        job = self.run_crop(raw)
        c, = job['candidates']
        self.assertFalse(c['metrics']['crop']['centered'])
        request = dict(jobId=job['id'],id=c['id'])
        old_preview = self.store.preview_export({'ids':[c['id']]})
        saved = self.store.center_crop(request)
        self.assertTrue(saved['centered'])
        self.assertFalse(saved['skipped'] or saved['metrics']['crop']['edited'])
        self.assertTrue(saved['metrics']['crop']['centered'])
        self.assertNotEqual(saved['id'],c['id'])
        self.assertEqual(self.store.board(c['sourceId']),board_codec.decode(raw))
        current, = self.store.state()['jobs'][0]['candidates']
        self.assertEqual(current['id'],saved['id'])
        with self.assertRaisesRegex(ValueError,'更新版本'):
            self.store.center_crop(request)
        with self.assertRaisesRegex(ValueError,'更新版本'):
            self.store.export(dict(ids=[c['id']],previewToken=old_preview['previewToken']))
        request['id'] = saved['id']
        skipped = self.store.center_crop(request)
        self.assertEqual((skipped['id'],skipped['skipped'],skipped['dx'],skipped['dy']),
                         (saved['id'],True,0,0))
        with self.store.download({'ids':[saved['id']]},as_zip=True)[0] as stream, zipfile.ZipFile(stream) as archive:
            manifest = json.loads(archive.read(next(n for n in archive.namelist() if n.endswith('.json'))))
        self.assertTrue(manifest['metrics']['crop']['centered'])
        self.assertFalse(manifest['metrics']['crop']['edited'])
        board = self.store.board(saved['id'])
        for tile in board['tiles']:
            tile['x'] -= 2
        edited = self.store.edit(dict(id=saved['id'],board=board))
        self.assertTrue(edited['metrics']['crop']['edited'])
        self.assertFalse(edited['metrics']['crop']['centered'])
        again = self.store.center_crop(dict(jobId=job['id'],id=edited['id']))
        self.assertTrue(again['metrics']['crop']['edited'])
        self.assertTrue(again['metrics']['crop']['centered'])

    def test_center_moves_only_eligible_draft_and_preserves_delivery_errors(self):
        draft = source_bytes('draft',[(4,6,0,-10),(6,6,0,-11),(5,6,1,1000),(7,6,1,-10)])
        pinned = source_bytes('pinned',[(4,5,0,10000),(6,5,0,10000),(5,5,1,10000)])
        job = self.run_crop(draft,pinned)
        first,second = job['candidates']
        self.assertTrue(first['canCenter'])
        self.assertFalse(second['canCenter'])
        with self.assertRaisesRegex(ValueError,'当前'):
            self.store.center_crop(dict(jobId='another',id=first['id']))
        with self.assertRaisesRegex(ValueError,'特殊属性'):
            self.store.center_crop(dict(jobId=job['id'],id=second['id']))
        request = dict(jobId=job['id'],id=first['id'])
        moved = self.store.center_crop(request)
        self.assertFalse(moved['skipped'])
        self.assertTrue(moved['metrics']['crop']['centered'])
        self.assertFalse(moved['metrics']['crop']['edited'])
        self.assertEqual(moved['metrics']['deliveryErrors'],first['metrics']['deliveryErrors'])
        self.assertEqual(len(moved['metrics']['deliveryErrors']),1)
        self.assertIn('总量',moved['metrics']['deliveryErrors'][0])
        self.assertEqual(sum('成组' in w for w in moved['metrics']['structureWarnings']),3)
        original = self.store.board(first['id'])
        current = self.store.board(moved['id'])
        self.assertEqual(current['tiles'],[dict(t,x=t['x']+moved['dx'],y=t['y']+moved['dy']) for t in original['tiles']])
        self.assertEqual([x['id'] for x in self.store.state()['jobs'][0]['candidates']],
                         [moved['id'],second['id']])
        request['id'] = moved['id']
        skipped = self.store.center_crop(request)
        self.assertTrue(skipped['skipped'])
        self.assertEqual(skipped['id'],moved['id'])
        self.assertEqual(skipped['metrics']['deliveryErrors'],first['metrics']['deliveryErrors'])
        for action in (self.store.preview_export,self.store.export,self.store.download,
                       lambda r:self.store.download(r,as_zip=True)):
            with self.assertRaisesRegex(ValueError,'成组'):
                action(dict(ids=[moved['id']]))

    def test_explicit_zero_shift_survives_reload_and_preserves_issued_manifest(self):
        raw = source_bytes('middle',[(7,9,0,-10),(9,9,0,-10),(8,9,1,-10)])
        job = self.run_crop(raw)
        c, = job['candidates']
        self.assertFalse(c['metrics']['crop']['centered'])
        request = {'ids':[c['id']]}
        template = Path(self.store.export(request)['files'][0])
        manifest_path = template.parent/'manifest'/(c['name']+'.manifest.json')
        original = template.read_bytes(),manifest_path.read_bytes()
        cursor = self.store.state()['cursor']
        saved = self.store.center_crop(dict(id=c['id'],jobId=job['id']))
        self.assertEqual((saved['id'],saved['skipped'],saved['dx'],saved['dy']),(c['id'],True,0,0))
        self.assertTrue(saved['metrics']['crop']['centered'])
        self.assertTrue(self.store.state(cursor)['jobs'][0]['candidates'][0]['metrics']['crop']['centered'])
        self.store.db.close()
        self.store = batch_store.Store(self.folder)
        self.assertTrue(self.store.state()['jobs'][0]['candidates'][0]['metrics']['crop']['centered'])
        self.store.export(request)
        self.assertEqual((template.read_bytes(),manifest_path.read_bytes()),original)
        with self.store.download(request,as_zip=True)[0] as stream, zipfile.ZipFile(stream) as archive:
            self.assertEqual(archive.read('manifest/'+manifest_path.name),original[1])

    def test_manual_edit_arriving_at_center_only_gets_tag_after_batch_action(self):
        raw = source_bytes('left',[(3,9,0,-10),(5,9,0,-10),(4,9,1,-10)])
        job = self.run_crop(raw)
        c, = job['candidates']
        board = self.store.board(c['id'])
        for tile in board['tiles']:
            tile['x'] += 4
        edited = self.store.edit(dict(id=c['id'],board=board))
        self.assertFalse(edited['metrics']['crop']['centered'])
        saved = self.store.center_crop(dict(id=edited['id'],jobId=job['id']))
        self.assertTrue(saved['skipped'] and saved['metrics']['crop']['centered'])
        with self.store.download({'ids':[saved['id']]},as_zip=True)[0] as stream, zipfile.ZipFile(stream) as archive:
            manifest = json.loads(archive.read('manifest/'+saved['name']+'.manifest.json'))
        self.assertTrue(manifest['metrics']['crop']['centered'])
        board['tiles'][2]['z'] += 1
        edited = self.store.edit(dict(id=saved['id'],board=board))
        self.assertTrue(edited['metrics']['crop']['centered'])

    def test_legacy_center_tag_requires_recorded_action_and_keeps_old_export(self):
        def middle(name,kind):
            return source_bytes(name,[(7,9,0,kind),(9,9,0,kind),(8,9,1,kind)])
        raw = source_bytes('left',[(3,9,0,-10),(5,9,0,-10),(4,9,1,-10)])
        job = self.run_crop(middle('untouched',-10),middle('checked',-11),raw)
        untouched,checked,offset = job['candidates']
        self.store.center_crop(dict(id=checked['id'],jobId=job['id']))
        moved = self.store.center_crop(dict(id=offset['id'],jobId=job['id']))
        with self.store.db:
            metric = untouched['metrics']
            metric['crop']['centered'] = True  # prior release used the geometric center
            self.store.db.execute('UPDATE candidates SET metrics=? WHERE id=?',(batch_store.dump(metric),untouched['id']))
            self.store.db.execute('PRAGMA user_version=1')
        p = Path(self.store.export({'ids':[untouched['id']]})['files'][0])
        manifest = p.parent/'manifest'/(untouched['name']+'.manifest.json')
        previous = manifest.read_bytes()
        self.assertTrue(json.loads(previous)['metrics']['crop']['centered'])
        self.store.db.close()
        self.store = batch_store.Store(self.folder)
        candidates = self.store.state()['jobs'][0]['candidates']
        self.assertEqual({c['id']:c['metrics']['crop']['centered'] for c in candidates},
                         {untouched['id']:False,checked['id']:True,moved['id']:True})
        self.store.export({'ids':[untouched['id']]})
        self.assertEqual(manifest.read_bytes(),previous)


if __name__=='__main__':
    unittest.main()
