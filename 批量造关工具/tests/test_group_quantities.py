from itertools import product
from pathlib import Path
import random
import tempfile
import unittest

from benchmark_workflow import batch_store, board_codec, engine, queued


class GroupQuantityTests(unittest.TestCase):
    def setUp(self):
        self.params = dict(normalStyle='groups', groupLayout='row', groupCount=3,
                           groupTiles=[8,20,8], symmetry='x', layers=6, baseArea=24,
                           b=0, towerCount=0, towerTiles=0)

    @staticmethod
    def interval(low, high):
        return dict(mode='random', min=low, max=high)

    def test_queue_rejects_empty_domain_and_delivers_singleton_without_retries(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            store = batch_store.Store(root/'invalid')
            try:
                for high in (60,450):
                    bad = dict(self.params, rules={'a':self.interval(39, high)})
                    request = dict(mode='C', count=12, params=bad)
                    self.assertFalse(store.preflight(request)['canStart'])
                    with self.assertRaisesRegex(ValueError, '各组张数合计 36'):
                        store.create_job(request)
                self.assertEqual(store.state()['jobs'], [])
                self.assertIsNone(store.reserve())
            finally:
                store.db.close()
            hashes = []
            for name, options in [('fixed',dict(a=36)),('random',dict(rules={'a':self.interval(3,450)}))]:
                params = dict(self.params, **options)
                self.assertEqual(engine.preflight('C',None,params), [])
                report, boards = queued(root/name, 1, 12, params)
                self.assertEqual((report['status'],report['done'],report['attempts']),('completed',12,12))
                self.assertEqual(len(set(boards)),12)
                hashes.append(boards)
            self.assertEqual(*hashes)

    def test_two_random_domains_match_exact_pairs_with_ratio_and_tower_height(self):
        p = dict(self.params,towerCount=2,towerRatioRange=[15,26],towerRegions=['bottom'])
        del p['b'],p['towerTiles']
        p['rules'] = {'a':self.interval(21,51),'b':self.interval(0,42)}
        expected = set()
        for a,b in product(range(21,52,3),range(0,43,3)):
            total = a+b
            tiles = total-36
            if tiles>=6 and 15<=100*tiles/total<26:
                expected.add((a,b,tiles))
        actual = set()
        self.assertEqual(engine.preflight('C',None,p), [])
        for seed in range(500):
            a,b,_,_,tiles,*_ = engine._plan('C',None,p,random.Random(seed))
            actual.add((a,b,tiles))
        self.assertEqual(actual, expected)
        for seed in range(4):
            board = engine.generate('C',None,p,seed)
            self.assertEqual(engine.validate_candidate('C',board,params=p),[])

    def test_source_complement_special_tiles_and_locked_ab(self):
        source = engine.generate('C',None,dict(self.params,a=36),5)
        for tile in source['tiles'][:3]:
            tile['tile_id'] = 1001
        locks = list(range(3,7))
        p = dict(self.params,quantityMode='preserveTotal',lockedIndices=locks,
                 rules={'b':self.interval(0,450)})
        del p['b']
        observed = set()
        for seed in range(100):
            a,b,*_ = engine._plan('B',source,p,random.Random(seed))
            observed.add(b)
            self.assertEqual(a+b,33)
            self.assertGreaterEqual(a,len(locks))
        self.assertEqual(observed,set(range(0,28,3)))

    def test_preserve_total_intersects_two_requested_ranges(self):
        source = engine.generate('C',None,dict(self.params,a=36),5)
        params = dict(quantityMode='preserveTotal',towerCount=0,layers=4)
        def ranged(low_a,high_a,low_b,high_b):
            return dict(params,rules={'a':self.interval(low_a,high_a),'b':self.interval(low_b,high_b)})
        invalid = ranged(30,75,15,45)
        self.assertIn('总量守恒',''.join(engine.preflight('B',source,invalid)))
        with self.assertRaisesRegex(ValueError,'总量守恒'):
            engine.generate('B',source,invalid,0)
        unique = ranged(36,600,0,600)
        self.assertEqual(engine.preflight('B',source,unique),[])
        for seed in range(12):
            fixed = engine.generate('B',source,dict(params,a=36,b=0),seed)
            actual = engine.generate('B',source,unique,seed)
            self.assertEqual(engine.fingerprint(actual),engine.fingerprint(fixed))
            self.assertEqual((actual['_metrics']['a'],actual['_metrics']['b']),(36,0))
        many = ranged(21,45,6,36)
        observed = {engine._plan('B',source,many,random.Random(seed))[:2] for seed in range(100)}
        self.assertEqual(observed,{(21,15),(24,12),(27,9),(30,6)})

    def test_source_relative_tower_budget_and_ordinary_only(self):
        source = engine.generate('C',None,dict(self.params,a=48,towerCount=2,towerTiles=12,
                                               towerRegions=['bottom']),7)
        p = dict(self.params,towerCount=2,quantityMode='ordinaryOnly',
                 rules={'a':self.interval(0,450),'b':self.interval(0,450),'towerTiles':{'mode':'keep'}})
        del p['b'],p['towerTiles']
        for seed in range(15):
            a,b,_,_,tiles,*_ = engine._plan('B',source,p,random.Random(seed))
            self.assertEqual((a+b,tiles),(48,12))
            self.assertGreaterEqual(a,12)
        p.update(a=0)
        self.assertTrue(engine.preflight('B',source,p))

    def test_ordinary_only_counts_tower_and_locked_non_tower_tiles_together(self):
        source = engine.generate('C',None,dict(a=36,b=0,towerCount=2,towerTiles=8,layers=4),1)
        anchors = {engine._xy(t) for t in source['towers']}
        locks = [i for i,t in enumerate(source['tiles']) if engine._xy(t) not in anchors][:2]
        options = dict(quantityMode='ordinaryOnly',lockedIndices=locks)
        for key,other in [('a','b'),('b','a')]:
            if key=='b':
                for t in source['tiles']:
                    t['tile_id'] = engine.B
            for high in (12,390):
                p = dict(options,**{key:9},rules={other:self.interval(0,high)})
                self.assertIn('至少需要 10 张',''.join(engine.preflight('B',source,p)))
                with self.assertRaisesRegex(ValueError,'至少需要 10 张'):
                    engine.generate('B',source,p,1)
            p = dict(options,**{other:24},rules={key:self.interval(0,12)})
            self.assertEqual(engine.preflight('B',source,p),[])
            for seed in range(12):
                a,b,*_ = engine._plan('B',source,p,random.Random(seed))
                self.assertEqual((a,b),(12,24) if key=='a' else (24,12))

    def test_ordinary_only_rejects_before_enqueue_and_delivers_feasible_split(self):
        raw = board_codec.encode(engine.generate('C',None,dict(a=36,b=0,towerCount=2,towerTiles=8,layers=4),1),'source36')
        source = board_codec.decode(raw)
        anchors = {engine._xy(t) for t in source['towers']}
        locks = [t['index'] for t in source['tiles'] if engine._xy(t) not in anchors][:2]
        options = dict(quantityMode='ordinaryOnly',lockedIndices=locks)
        with tempfile.TemporaryDirectory() as folder:
            store = batch_store.Store(Path(folder))
            try:
                sid = store.import_one(raw)['id']
                bad = dict(options,a=9,rules={'b':self.interval(0,390)})
                request = dict(mode='B',params=bad,sourceIds=[sid],count=1)
                self.assertFalse(store.preflight(request)['canStart'])
                with self.assertRaisesRegex(ValueError,'至少需要 10 张'):
                    store.create_job(request)
                self.assertIsNone(store.reserve())
                good = dict(options,b=24,rules={'a':self.interval(0,12)})
                board = engine.generate('B',source,good,1)
                delivered = board_codec.decode(board_codec.encode(board,'result',raw))
                self.assertEqual(engine.validate_candidate('B',delivered,source,params=good,lineage=board),[])
                self.assertEqual((board['_metrics']['a'],board['_metrics']['towerA']),(12,8))
            finally:
                store.db.close()

    def test_ordinary_only_ratio_samples_feasible_totals_and_export(self):
        raw = board_codec.encode(engine.generate('C',None,dict(a=36,b=0,towerCount=2,towerTiles=8,layers=4),1),'source36')
        source = board_codec.decode(raw)
        params = dict(quantityMode='ordinaryOnly',towerRatio=20,b=0,rules={'a':self.interval(36,390)})
        self.assertEqual(engine.preflight('B',source,params),[])
        draws = {engine._plan('B',source,params,random.Random(seed))[0] for seed in range(32)}
        self.assertEqual(draws,{39,42})
        with tempfile.TemporaryDirectory() as folder:
            store = batch_store.Store(Path(folder))
            try:
                sid = store.import_one(raw)['id']
                request = dict(mode='B',params=params,sourceIds=[sid],count=12,seed='ordinaryRatio')
                invalid = dict(request,params=dict(params,rules={'a':self.interval(45,3900)}))
                self.assertFalse(store.preflight(invalid)['canStart'])
                with self.assertRaisesRegex(ValueError,'占比'):
                    store.create_job(invalid)
                self.assertIsNone(store.reserve())
                store.create_job(request)
                for _ in range(12):
                    slot,args = store.reserve()
                    store.finish(slot,args,batch_store.produce(*args),None)
                job = store.state()['jobs'][0]
                self.assertEqual((job['status'],job['done'],job['progress'][0]['attempts']),('completed',12,12))
                delivered = store.export({'ids':[row['id'] for row in job['candidates']]})
                for f in delivered['files']:
                    board = board_codec.decode(Path(f).read_bytes())
                    actual = engine.metrics(board)
                    self.assertIn(actual['a'],draws)
                    self.assertEqual((actual['b'],actual['towerTiles']),(0,8))
            finally:
                store.db.close()

    def test_ordinary_ratio_totals_match_exact_pairs_with_specials_and_both_random(self):
        old = dict(count=39,a=30,b=6,towerTiles=8,towerRatio=800/39)
        bounds = (9,78,6,36)
        for ratio in ({'towerRatio':20},{'towerRatioRange':[19,22]},
                      {'rules':{'towerRatio':{'mode':'keep'}}},
                      {'rules':{'towerRatio':self.interval(7,25)},'towerRatioMin':15},
                      {'towerRatio':0},{'towerRatio':100}):
            expected = set()
            for a,b in product(range(9,79,3),range(6,37,3)):
                total = 3+a+b
                interval = engine._tower_ratio_interval(ratio)
                if interval and not interval[0]<=800/total<interval[1]:
                    continue
                if engine._specified(ratio,'towerRatio') and 8 not in engine._ratio_amounts(ratio,total,old,True):
                    continue
                expected.add(a+b)
            if expected:
                self.assertEqual(set(engine._ordinary_ratio_totals(ratio,old,bounds)),expected)
            else:
                with self.assertRaisesRegex(ValueError,'占比'):
                    engine._ordinary_ratio_totals(ratio,old,bounds)

    def test_source_free_relative_tower_tiles_depend_on_resolved_total(self):
        p = dict(self.params,towerCount=2,towerRegions=['bottom'],
                 rules={'a':self.interval(3,450),'towerTiles':{'mode':'increase','value':2}})
        del p['towerTiles']
        # 48 total gives a default of 10 tower tiles, plus 2 = 12.
        self.assertEqual(engine.preflight('C',None,p),[])
        for seed in range(5):
            a,b,_,_,tiles,*_ = engine._plan('C',None,p,random.Random(seed))
            self.assertEqual((a,b,tiles),(48,0,12))
