import os
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE.parent / 'scripts'))
import board_codec
import engine
import remodel
from batch_store import verified_bytes


FIXTURES = Path(os.environ.get('BATCH_TEST_FIXTURES') or HERE / 'fixtures')


def fixture(name):
    path = FIXTURES / name
    if not path.is_file():
        raise unittest.SkipTest('Optional local template sample missing')
    return path.read_bytes()


class RemodelTests(unittest.TestCase):
    def setUp(self):
        self.raw = fixture('hr0029_m.bytes')
        self.source = board_codec.decode(self.raw)

    def test_ratio_bounds(self):
        bounds = dict(low=20, high=25)
        self.assertTrue(remodel.within(bounds, 20, 100))
        self.assertFalse(remodel.within(bounds, 25, 100))
        self.assertFalse(remodel.within(bounds, 19, 100))
        self.assertTrue(remodel.within(dict(low=0, high=0), 0, 100))
        self.assertFalse(remodel.within(dict(low=0, high=0), 1, 100))
        with self.assertRaises(ValueError):
            remodel.interval(dict(low=25, high=25))

    def build(self, kind, **settings):
        mode = 'B' if kind == 'global' else 'A'
        params = dict(remodel=dict(kind=kind, **settings))
        if mode == 'B':
            params['towerRegions'] = []
        self.assertEqual(engine.preflight(mode, self.source, params), [])
        board = engine.generate(mode, self.source, params, 37)
        m = engine.metrics(board, self.source)
        verified_bytes(mode, board, 'sample', self.source, self.raw, m, params)
        self.assertEqual((m['a'] % 3, m['b'] % 3), (0, 0))
        return board, m

    def test_structure_exchange_keeps_geometry_and_total(self):
        for mode,method in [('B',dict(kind='global',towers='remove')),
                            ('A',dict(kind='append',addA=6,addB=0))]:
            params = dict(remodel=method)
            original = engine.generate(mode,self.source,params,37)
            params.update(structureMode='custom',structureGroups='1,0,0,0,0,0,0,0,0,0,0,2')
            estimate = {}
            self.assertEqual(engine.preflight(mode,self.source,params,estimate),[])
            board = engine.generate(mode,self.source,params,37)
            self.assertEqual(engine.fingerprint(original),engine.fingerprint(board))
            raw,_ = verified_bytes(mode,board,'changed',self.source,self.raw,params=params)
            measured = engine.metrics(board_codec.decode(raw))
            self.assertEqual(measured['structures'],{'C':3,'N':6})
            self.assertEqual(measured['count'],len(original['tiles']))
            self.assertEqual(measured['a'],estimate['a'])

    def test_fill(self):
        for fill, value in [('all', 0), ('none', 0), ('count', 6), ('percent', 50), ('total', 93)]:
            with self.subTest(fill=fill):
                b, m = self.build('reduce', fill=fill, value=value, high=30)
                self.assertLess(m['towerRatio'], 30)
                moved = 36 - m['towerTiles']
                self.assertEqual(m['count'], dict(all=99, none=99-moved, count=105-moved,
                                                   percent=99-moved+round(moved/2), total=93)[fill])
                self.assertTrue(engine._parts(self.source)[0] <= engine._parts(b)[0])

    def test_remove_all_and_mix(self):
        _, m = self.build('reduce', high=0, mix='exact', fillA=12)
        self.assertEqual((m['towerTiles'], m['a'], m['b']),
                         (0, engine.metrics(self.source)['ordinaryA']+12, engine.metrics(self.source)['ordinaryB']+24))

    def test_append(self):
        self.assertIn('边缘', engine.preflight('A',self.source,dict(remodel=dict(kind='append',addA=6,side='bottom')))[0])
        self.raw = fixture('ntxkd021_m.bytes')
        self.source = board_codec.decode(self.raw)
        for side in ['top', 'bottom', 'both']:
            b, m = self.build('append', addA=6, addB=12, side=side)
            old = engine.metrics(self.source)
            self.assertEqual((m['a'],m['b']), (old['a']+6,old['b']+12))
            self.assertEqual(engine._parts(b)[1], engine._parts(self.source)[1])

    def test_no_new_layers(self):
        original = engine._parts(self.source)[0]
        board, m = self.build('reduce',high=30,perLayer=20,minLayers=0,maxLayers=0)
        normal = engine._parts(board)[0]
        self.assertTrue(original < normal)
        self.assertEqual({z for _,_,z in normal},{z for _,_,z in original})
        self.assertEqual((m['count'],m['towerTiles']),(99,28))
        for z in {z for _,_,z in normal-original}:
            self.assertLessEqual(sum(level==z for _,_,level in normal),20)
        settings = dict(kind='reduce',high=30,minLayers=0,maxLayers=0,perLayer=1)
        self.assertTrue(engine.preflight('A',self.source,dict(remodel=settings)))
        self.assertTrue(engine.validate_candidate('A',board,self.source,params=dict(remodel=settings)))
        settings.update(perLayer=20,minLayers=1)
        self.assertTrue(engine.preflight('A',self.source,dict(remodel=settings)))

    def test_append_existing_and_exact_layer(self):
        settings = dict(kind='append',addB=6,side='top',maxLayers=0)
        with self.assertRaisesRegex(ValueError,'空位不足'):
            engine.generate('A',self.source,dict(remodel=settings),37)
        board, m = self.build('append',addB=6,side='top',minLayers=1,maxLayers=1)
        self.assertEqual(m['layers'],engine.metrics(self.source)['layers']+1)
        self.assertTrue(engine.validate_candidate('A',board,self.source,params=dict(remodel=settings)))
        self.raw = fixture('ntxkd021_m.bytes')
        self.source = board_codec.decode(self.raw)
        original = engine._parts(self.source)[0]
        for side in ['top','bottom']:
            b,m = self.build('append',addB=6,side=side,minLayers=0,maxLayers=0)
            normal = engine._parts(b)[0]
            self.assertTrue(original < normal)
            z = max(t[2] for t in original) if side=='top' else 0
            self.assertEqual({t[2] for t in normal-original},{z})
        split = dict(kind='append',side='both',addB=18,top=6,bottom=9)
        self.assertTrue(engine.preflight('A',self.source,dict(remodel=split)))

    def test_tower(self):
        for kind in ['increase', 'transfer']:
            _, m = self.build(kind, amount=12, placement='existing')
            self.assertEqual((m['count'], m['towerTiles']), (99 if kind=='transfer' else 111,48))

    def test_rebuild(self):
        _, m = self.build('global', totalMode='range', lowTotal=104, highTotal=106, towers='remove')
        self.assertEqual((m['count'],m['towerTiles']), (105,0))

    def test_skip_is_not_failed_or_scheduled(self):
        import tempfile
        from batch_store import Store
        with tempfile.TemporaryDirectory() as folder:
            store = Store(folder)
            try:
                first = store.import_one(self.raw)['id']
                other = store.import_one(fixture('ntxkd021_m.bytes'))['id']
                body = dict(mode='A',sourceIds=[first,other],count=2,params=dict(remodel=dict(kind='reduce')))
                summary = store.preflight(body)
                self.assertEqual(summary['target'],2)
                self.assertTrue(summary['valid'])
                self.assertIn('skip',summary['rows'][1])
                job = store.create_job(body)['id']
                self.assertEqual(store.db.execute('SELECT count(*) FROM slots WHERE job=?',(job,)).fetchone()[0],2)
                self.assertFalse(store.preflight(dict(body,sourceIds=[other]))['canStart'])
                with self.assertRaisesRegex(ValueError,'已满足'):
                    store.create_job(dict(body,sourceIds=[other]))
            finally:
                store.db.close()

    def test_new_stacks_and_tamper(self):
        self.raw = fixture('ntxkd021_m.bytes')
        self.source = board_codec.decode(self.raw)
        b,m = self.build('increase',amount=12,newCount=2,placement='new',mix='B')
        self.assertEqual((m['towerCount'],m['towerTiles'],m['b']),(2,12,12))
        params = dict(remodel=dict(kind='increase',amount=12,newCount=4,placement='new',mix='B'))
        self.assertTrue(engine.validate_candidate('A',b,self.source,params=params))

    def test_global_ab_and_lock(self):
        params = dict(remodel=dict(kind='global',towers='locked',totalMode='ab'),towerRegions=[],
                      rules={'b':dict(mode='increase',min=6,max=6)})
        b = engine.generate('B',self.source,params,17)
        self.assertEqual(engine._parts(b)[1],engine._parts(self.source)[1])
        self.assertEqual(engine.metrics(b)['b'],6)
        verified_bytes('B',b,'locked',self.source,self.raw,params=params)

    def test_range_and_replay(self):
        totals=set()
        for seed in range(10):
            params = dict(remodel=dict(kind='append',quantity='total',totalMode='range',lowTotal=105,highTotal=159))
            board = engine.generate('A',self.source,params,seed)
            self.assertEqual(board,engine.generate('A',self.source,params,seed))
            totals.add(len(board['tiles']))
        self.assertGreater(max(totals),138)
        self.assertTrue(all(105<=v<=159 for v in totals))

    def test_conflicts(self):
        for settings in [dict(kind='reduce',low=25,high=25), dict(kind='reduce',fill='total',value=102),
                         dict(kind='append',addA=1,addB=5), dict(kind='increase',amount=-3),
                         dict(kind='reduce',heights=[9,9,10,9]),dict(kind='transfer',amount=300)]:
            self.assertTrue(engine.preflight('A',self.source,dict(remodel=settings)),settings)
