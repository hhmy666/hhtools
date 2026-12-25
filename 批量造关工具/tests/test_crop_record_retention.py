import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import batch_store
from board_codec import decode, encode, integer, message
from codec.wire import parse_fields


def tile(x, y, z, kind, extra=b''):
    return message(6, integer(1, x) + integer(2, y) + integer(3, z) + integer(4, kind) + extra)


class CropRecordTests(unittest.TestCase):
    def test_structure_edit_and_frame_checks(self):
        raw = message(2,b'letters') + b''.join(tile(x,6,0,-12) for x in (2,6,8))
        source = decode(raw)
        for params in ({},{'cropStrategy':'pure'}):
            board,_,metrics = batch_store.produce('D',raw,params,1,'candidate')
            self.assertTrue(any('C 第 1 层' in e for e in metrics['deliveryErrors']))
            self.assertEqual(len(board['tiles']),3)
        board = copy.deepcopy(source)
        board['tiles'][0]['x']=4
        board['tiles'][0]['tile_id']=-23
        with self.assertRaisesRegex(ValueError,'C 有 2 张.*N 有 1 张'):
            batch_store.verified_bytes('D',board,'edited',source,raw,manual=True)
        for t in board['tiles']:
            t['tile_id']=-23
        result,_ = batch_store.verified_bytes('D',board,'edited',source,raw,manual=True)
        self.assertTrue(batch_store.same_pieces(board,decode(result)))

    def test_fixed_faces_are_classified_from_the_source_record(self):
        examples = [(1000, b'', True), (9999, integer(5, -1), True),
                    (1001, integer(5, 0), False), (1001, message(18, b'opaque'), False),
                    (10000, b'', False), (999, b'', False), (-24, b'', False), (-12, message(18, b'opaque'), False)]
        for kind, extra, removable in examples:
            with self.subTest(kind=kind, extra=extra):
                raw = message(2, b'source') + tile(2, 4, 0, kind, extra)
                source = decode(raw)
                original, = source['tiles']
                self.assertTrue(original['protected'])
                self.assertEqual(bool(original.get('cropRemovable')), removable)
                changed = dict(source, tiles=[dict(original, x=4, protected=False, cropRemovable=True)])
                omitted = dict(source, tiles=[dict(x=6,y=4,z=0,tile_id=-10)])
                for board in (changed, omitted):
                    with self.assertRaises(ValueError):
                        encode(board, 'strict', raw)
                    if removable:
                        result = encode(board, 'crop', raw, crop=True)
                        self.assertTrue(batch_store.same_pieces(board, decode(result)))
                    else:
                        with self.assertRaises(ValueError):
                            encode(board, 'crop', raw, crop=True)
                if removable:
                    changed['tiles'][0]['tile_id'] = -10
                    with self.assertRaisesRegex(ValueError, '牌面编号'):
                        encode(changed, 'crop', raw, crop=True)

    def test_crop_checked_after_edit_reload_and_export_preserves_original_indices(self):
        # Two clusters cannot share a crop window, even after turning. Four
        # records at one end include an opaque record that must stay in place.
        extension = message(21, b'per-record metadata')
        raw = (message(2, b'fixed') + tile(15, 17, 0, 1005) + tile(2, 4, 0, 1001, extension)
               + tile(3, 5, 1, 1001, integer(5, -1)) + tile(4, 4, 0, 1001)
               + tile(5, 5, 1, 1004) + message(14, b'top-level metadata'))
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            store = batch_store.Store(folder)
            self.addCleanup(lambda: store.db.close())
            sid = store.import_one(raw)['id']
            job = store.create_job(dict(mode='D', sourceIds=[sid]))['id']
            slot, args = store.reserve()
            board, geometry, metrics = batch_store.produce(*args)
            self.assertEqual(metrics['crop']['removed'], 1)
            self.assertEqual([t['index'] for t in board['tiles']], [1, 2, 3, 4])
            store.finish(slot, args, (board, geometry, metrics), None)
            cid, = store.db.execute('SELECT id FROM candidates WHERE job=?', (job,)).fetchone()
            # Simulate a candidate stored before permissions were exposed to the UI.
            for record in board['tiles']:
                record.pop('cropRemovable', None)
            with store.db:
                store.db.execute('UPDATE candidates SET board=?,metrics=? WHERE id=?',
                                 (json.dumps(board), json.dumps(metrics), cid))
            summary, = store.state()['jobs'][0]['candidates']
            self.assertTrue(any('固定图案' in issue for issue in summary['metrics']['structureWarnings']))
            self.assertTrue(any('总量' in issue for issue in summary['metrics']['deliveryErrors']))
            draft = store.board(cid)
            self.assertFalse(draft['tiles'][0].get('cropRemovable'))
            self.assertTrue(all(t['cropRemovable'] for t in draft['tiles'][1:]))
            draft['tiles'].pop()
            draft['tiles'][1]['x'] += 2
            request = dict(id=cid, board=draft)
            self.assertEqual(store.validate_draft(request)['errors'], [])
            forged = copy.deepcopy(request)
            forged['board']['tiles'][1]['tile_id'] = 9999
            for action in (store.edit, store.validate_draft):
                with self.assertRaisesRegex(ValueError, '牌面编号'):
                    action(forged)
            child = store.edit(request)['id']
            self.assertEqual(store.edit(request)['id'], child)
            store.db.close()
            store = batch_store.Store(folder)
            saved = store.board(child)
            self.assertEqual([t['index'] for t in saved['tiles']], [1, 2, 3])
            delivery = dict(ids=[child])
            token = store.preview_export(delivery)['previewToken']
            with store.download(dict(delivery, previewToken=token))[0] as stream:
                downloaded = stream.read()
            exported = Path(store.export(delivery)['files'][0]).read_bytes()
            self.assertEqual(exported, downloaded)
            self.assertTrue(batch_store.same_pieces(saved, decode(exported)))
            self.assertIn(tile(2, 4, 0, 1001, extension), exported)
            self.assertIn(tile(5, 5, 1, 1001, integer(5, -1)), exported)
            self.assertIn(b'top-level metadata', [f.value for f in parse_fields(exported) if f.number == 14])

    def test_patching_a_fixed_position_preserves_optional_fields_and_wire_order(self):
        body = integer(2, 8) + integer(5, -1) + integer(4, 1002) + integer(1, 3)
        raw = message(2, b'source') + message(6, body)
        board = decode(raw)
        self.assertIn(message(6, body), encode(board, 'same', raw, crop=True))
        board['tiles'][0]['x'] += 2
        self.assertIn(message(6, body[:-2] + integer(1, 5)), encode(board, 'moved', raw, crop=True))
        board['tiles'][0]['z'] = 1
        self.assertIn(message(6, body[:-2] + integer(1, 5) + integer(3, 1)),
                      encode(board, 'raised', raw, crop=True))

    def test_three_retained_tiles_can_still_have_unmatched_fixed_faces(self):
        raw = (message(2, b'unmatched')
               + tile(2, 3, 0, 1001) + tile(3, 4, 1, 1001) + tile(4, 3, 0, 1002)
               + tile(14, 16, 0, 1002) + tile(15, 17, 1, 1002) + tile(16, 16, 0, 1001))
        board, _, metric = batch_store.produce('D', raw, {}, 2, 'crop')
        self.assertEqual(len(board['tiles']), 3)
        self.assertEqual(metric['deliveryErrors'], [])
        encoded,warnings = batch_store.verified_bytes('D', board, 'crop', decode(raw), raw)
        self.assertEqual(sum('固定图案' in w for w in warnings), 2)
        self.assertEqual(len(decode(encoded)['tiles']),3)
        for t in board['tiles']:
            t['tile_id'] = 10000 + t['index']
        self.assertEqual(batch_store.crop_errors(board), [])

    def test_translate_full_board_when_turning_would_require_cutting(self):
        # The 11-layer towers now turn in place. Fill the space at left
        # in the taller fixture so a whole-board shift is still required.
        self.check_full_board(11, [])
        self.check_full_board(14, [(3,7),(3,9),(5,9)])

    def check_full_board(self, height, extra):
        anchors = [(7,13), (11,15), (5,11), (13,15), (5,7), (9,15), (7,11)] + extra
        towers = [(5,15,height,2), (11,13,3,0), (7,9,height,0)]
        raw = (message(2, b'shift') + b''.join(tile(x,y,0,1001) for x,y in anchors)
               + tile(7,13,1,1001)
               + b''.join(tile(x,y,z,1001) for x,y,height,_ in towers for z in range(height))
               + b''.join(message(7, integer(1,x) + integer(2,y) + integer(3,d)) for x,y,_,d in towers))
        board, _, metric = batch_store.produce('D', raw, {}, 2, 'translated')
        self.assertEqual(metric['crop']['removed'], 0)
        self.assertEqual(metric['deliveryErrors'], [])
        self.assertEqual(metric['crop']['rotation'], 0)
        if not extra:
            self.assertEqual(metric['crop']['rotationScope'], 'towerDirections')
            self.assertEqual(metric['crop']['towerRotation'], 90)
            self.assertEqual(len(board['tiles']), len(decode(raw)['tiles']))
            return
        self.assertEqual(metric['crop']['boardShift'], [0, -3])
        self.assertEqual([(t['x'], t['y'] + 3, t['z'], t['index']) for t in board['tiles']],
                         [(t['x'], t['y'], t['z'], t['index']) for t in decode(raw)['tiles']])

    def test_real_tempn2034_keeps_all_24_faces(self):
        path = Path.home() / 'tileleveltemplate/Template/tempn2034_m.bytes'
        if not path.is_file():
            self.skipTest('本机未安装 tempn2034')
        raw = path.read_bytes()
        source = decode(raw)
        board, _, metric = batch_store.produce('D', raw, {}, 1, 'tempn2034crop')
        self.assertEqual(len(board['tiles']), 24)
        self.assertEqual(metric['crop']['removed'], 0)
        self.assertEqual(metric['deliveryErrors'], [])
        self.assertEqual([(t['index'], t['tile_id']) for t in board['tiles']],
                         [(t['index'], t['tile_id']) for t in source['tiles']])
        output, _ = batch_store.verified_bytes('D', board, 'tempn2034crop', source, raw)
        self.assertTrue(batch_store.same_pieces(board, decode(output)))

    def test_real_protected_templates_are_retained_with_measured_limits(self):
        examples = [
            ('model34tl102', [14,14], [2,0], [13,7], 9, 0),
            ('aipuzzlehr0029s5v2', [16,13.6], [4,0], [14,6], 15, 4),
            ('aipuzzlehhmy059moretilecleans5', [12,18], [0,4], [9,16], 12, 0),
        ]
        for name, dimensions, excess, protected, count, down in examples:
            with self.subTest(template=name):
                path = Path.home() / 'tileleveltemplate/Template' / (name+'_m.bytes')
                if not path.is_file():
                    self.skipTest('本机未安装 '+name)
                raw = path.read_bytes()
                board, _, metric = batch_store.produce('D',raw,{},1,'candidate')
                self.assertEqual(board,decode(raw))
                review = metric['crop']['manualReview']
                self.assertTrue(review['pending'])
                self.assertEqual((review['dimensions'],review['excess'],review['protectedDimensions']),
                                 (dimensions,excess,protected))
                self.assertEqual(len(review['protectedRecords']),count)
                self.assertEqual(len(review['downTowers']),down)
                for tower in review['downTowers']:
                    self.assertEqual((tower['end'],tower['excess']),(16.6,0.6))
