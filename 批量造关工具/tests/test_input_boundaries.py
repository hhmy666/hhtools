import base64
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import board_codec
from batch_store import MAX_INPUT_BYTES, MAX_WORKERS, Store


class InputBoundaryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = Store(temp.name)
        self.addCleanup(self.store.db.close)
        self.board = {'tiles':[dict(x=x, y=y, z=z, tile_id=-10) for x,y,z in
                               [(7,9,0),(9,9,0),(8,9,1)]], 'towers':[]}
        self.source = board_codec.encode(self.board, 'shared01')

    @staticmethod
    def upload(label, data):
        return {'name':label, 'data':base64.b64encode(data).decode('ascii')}

    def test_import_identity_mixed_failures_and_size_boundary(self):
        original = self.upload('original', self.source)
        alias = self.upload('renamed', self.source)
        self.board['tiles'][0]['tile_id'] = -11
        changed = self.upload('changed', board_codec.encode(self.board, 'shared01'))
        bad = [self.upload('empty', b''), dict(name='invalid', data='*'),
               self.upload('truncated', b'\x12\x08x'), self.upload('oversize', b'x'*(MAX_INPUT_BYTES+1))]
        response = self.store.import_sources({'files':[original, alias, changed, *bad]})
        self.assertEqual(len(response['sources']), 2)
        self.assertEqual({row['name'] for row in response['sources']}, {'shared01'})
        self.assertEqual(len({row['id'] for row in response['sources']}), 2)
        self.assertEqual([row['name'] for row in response['errors']], [item['name'] for item in bad])
        with self.assertRaises(ValueError):
            self.store.import_sources({'files':bad})
        # One wire field numbered 15 and a three-byte length prefix fit this sample.
        padding = MAX_INPUT_BYTES-len(self.source)-4
        exact = self.source + board_codec.message(15, b'x'*padding)
        self.assertEqual(len(exact), MAX_INPUT_BYTES)
        self.assertEqual(self.store.import_one(exact)['name'], 'shared01')
        with self.assertRaisesRegex(ValueError, '2 MiB'):
            self.store.import_one(exact + b'\x00')

    def test_import_batch_limit_and_source_requirements(self):
        item = self.upload('source', self.source)
        result = self.store.import_sources({'files':[item]*500})
        self.assertEqual((len(result['sources']), len(result['errors'])), (1,0))
        for data in ({'files':[item]*501}, {'files':[]}, {'files':[item]*500,'ids':['extra']}):
            with self.assertRaises(ValueError):
                self.store.import_sources(data)
        for mode in ('A','B'):
            with self.assertRaisesRegex(ValueError, '至少一个来源'):
                self.store.create_job({'mode':mode, 'sourceIds':[]})
        self.assertTrue(self.store.preflight({'mode':'C'})['valid'])
        self.assertEqual(self.store.state()['jobs'], [])

    def test_quantity_worker_and_total_boundaries(self):
        for count in (0, 501, True):
            with self.assertRaisesRegex(ValueError, '候选数'):
                self.store.create_job(dict(mode='C', count=count))
        for count in (1, 500):
            self.assertEqual(self.store.preflight(dict(mode='C', count=count))['target'], count)
        for workers in (0, MAX_WORKERS+1, True):
            with self.assertRaisesRegex(ValueError, '工作进程'):
                self.store.create_job(dict(mode='C', workers=workers))
        for workers in (1, MAX_WORKERS, 'auto'):
            self.assertTrue(self.store.preflight(dict(mode='C', workers=workers))['valid'])
        ids = [self.store.import_one(board_codec.encode(self.board,f'source{i}'))['id'] for i in range(11)]
        invalid = dict(mode='B', count=500, sourceIds=ids, overrides={ids[10]:{'count':1}})
        with self.assertRaisesRegex(ValueError, '5000'):
            self.store.create_job(invalid)
        self.assertEqual(self.store.state()['jobs'], [])
        self.store.create_job(dict(mode='B', count=500, sourceIds=ids[:10]))
        job, = self.store.state()['jobs']
        self.assertEqual(job['target'],5000)
        self.assertEqual(sum(r['target'] for r in job['progress']),5000)


if __name__ == '__main__':
    unittest.main()
