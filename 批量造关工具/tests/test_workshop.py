import ast
import json
import random
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1]/'scripts'
sys.path.insert(0,str(SCRIPTS))
import assessment
import batch_store
import board_codec
import engine
import experiment
import layers
import level_table


class WorkshopTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name).resolve()
        self.store=batch_store.Store(self.root/'profile')
        self.addCleanup(self.store.db.close)
        self.repo=self.root/'repo'
        self.repo.mkdir()
        self.config=self.root/'csv'
        shutil.copytree(experiment.DEFAULTS,self.config)
        self.store.update_settings({'repo':str(self.repo),'csv':str(self.config)})
        self.params=dict(a=96,b=0,towerCount=0,towerTiles=0,layers=8)
        self.table=self.config/'config_level.csv'
        self.table.write_bytes(('\ufeff'+','.join(level_table.REQUIRED)+'\r\nstring\r\n说明\r\n').encode())

    def candidate(self):
        self.store.create_job(dict(mode='C',params=self.params,count=1,seed=42))
        slot,args=self.store.reserve()
        board=engine.generate('C',None,self.params,42)
        self.store.finish(slot,args,(board,engine.fingerprint(board),engine.metrics(board)),None)
        return self.store.state()['jobs'][0]['candidates'][0]['id'],board

    def test_dual_axis(self):
        for style in ({},dict(normalStyle='ring'),dict(normalStyle='groups',groupLayout='corners',groupCount=4)):
            params=dict(self.params,a=72,layers=5,towerRegions=[],symmetry='both',**style)
            self.assertEqual(engine.preflight('C',None,params),[])
            board=engine.generate('C',None,params,42)
            self.assertTrue({'x','y'}<=set(engine._normal_symmetries(engine._parts(board)[0])))
        self.assertFalse(engine._matches_axis('both',['center']))
        self.assertFalse(engine._matches_axis('both',['x']))

    def test_dual_axis_center_and_four_corners(self):
        counts=[6,7,10,8,7,8]
        engine._balance_dual_floors(counts,{3:{(8,9)},5:{(8,9)}},24,random.Random(42))
        self.assertEqual(sum(counts),46)
        self.assertEqual(counts[0],6)
        self.assertEqual([i for i,n in enumerate(counts) if n%2],[3,5])
        p=dict(self.params,a=90,layers=5,symmetry='both',normalStyle='groups',groupLayout='corners',groupCount=4)
        self.assertIn('四角等量',' '.join(engine.preflight('C',None,p)))

    def test_level_choices(self):
        with self.table.open('a') as out:
            for i,template in enumerate(['sample','other','sample']):
                out.write(','.join([f'L{i}','',template,'0',*['8|0|100|0']*10,'',''])+'\n')
        self.assertEqual(level_table.read(self.store,{'template':'sample'})['levels'],['L0','L2'])
        self.assertEqual(level_table.read(self.store,{'template':'none'})['levels'],[])

    def test_curves(self):
        for profile in layers.PROFILES:
            values=[18,None,None,None,None,None,None,6] if profile=='custom' else None
            expected=layers.allocate(96,8,profile,values)
            params=dict(self.params,layerTrend=profile)
            if values:
                params['layerCounts']=values
            self.assertEqual(engine.preflight('C',None,params),[])
            board=engine.generate('C',None,params,42)
            self.assertEqual([x//4 for x in engine.metrics(board)['layerAreas'].values()],expected)
        for values in ([1], [1]*8, [True]+[None]*7, [None]*7+[97]):
            self.assertTrue(engine.preflight('C',None,dict(self.params,layerTrend='custom',layerCounts=values)))

    def test_history(self):
        cid,board=self.candidate()
        paths=[]
        for i in range(4):
            path=self.repo/f'item{i}_m.bytes'
            path.write_bytes(board_codec.encode(board,f'item{i}'))
            paths.append(path)
        matches=assessment.assess(self.store,dict(ids=[cid]))[cid]['matches']
        self.assertEqual([v['percent'] for v in matches],[100]*3)
        paths[-1].unlink()
        self.store.catalog.stamp=None
        self.store.catalog.refresh(self.store,self.repo)
        self.assertEqual(len(self.store.catalog.closest(board,'item1')),2)
        self.store.update_settings(dict(repo=''))
        self.assertEqual(assessment.assess(self.store,dict(ids=[cid]))[cid]['status'],'未检查')

    def test_isolated_forecast(self):
        for path in (SCRIPTS/'predictor').rglob('*.py'):
            ast.parse(path.read_text(),feature_version=(3,10))
        self.store.update_settings(dict(csv=''))
        self.assertTrue(experiment.options(self.store)['builtin'])
        cid,board=self.candidate()
        item=dict(slot=1,level=300,code='8|0|100|0',strategy=1,trials=5,entropy=111)
        result=experiment.simulate(self.store,dict(id=cid,tasks=[item,item]))
        self.assertEqual(result[0],result[1])
        self.assertEqual(result[0]['bins'][0]['reached'],5)
        self.assertEqual(experiment.validate(board,'8|0|100|4'),(8,0,100,0))
        self.assertEqual(experiment.validate(board,'20|0|100|4'),(19,0,100,0))
        for bad in (dict(strategy=999),dict(trials=0),dict(slot=11),dict(code='8|-1|100|0'),dict(code='0|0|100|4')):
            with self.assertRaises(ValueError):
                experiment.simulate(self.store,dict(id=cid,tasks=[dict(item,**bad)]))

    def test_table(self):
        cid,_=self.candidate()
        query=dict(ids=[cid])
        self.store.export(query)
        query['previewToken']=self.store.preview_export(query)['previewToken']
        row=dict(id=cid,level='test1',des='批次,{生成方式}-{模板ID}',codes=['8|0|100|0']*10)
        body=dict(action='add',rows=[row],query=query)
        body['token']=level_table.write(self.store,body)['token']
        before=self.table.read_bytes()
        with patch.object(level_table,'table',side_effect=[RuntimeError('test')]):
            with self.assertRaises(RuntimeError):
                level_table.write(self.store,body,True)
        original=level_table.table
        def fail_read(*args):
            if self.table.read_bytes()!=before:
                raise ValueError('readback')
            return original(*args)
        with patch.object(level_table,'table',side_effect=fail_read):
            with self.assertRaisesRegex(ValueError,'readback'):
                level_table.write(self.store,body,True)
        self.assertEqual(self.table.read_bytes(),before)
        body['token']=level_table.write(self.store,body)['token']
        saved=level_table.write(self.store,body,True)
        self.assertEqual(Path(saved['backup']).read_bytes(),before)
        with self.assertRaises(ValueError):
            level_table.write(self.store,body)
        self.assertTrue(self.table.read_bytes().startswith(before))
        for action in ('params','replace'):
            body['action']=action
            row['des']='新描述'
            row['codes'][0]='9|1|100|0'
            body['token']=level_table.write(self.store,body)['token']
            level_table.write(self.store,body,True)
            data=level_table.read(self.store,row)
            self.assertEqual(data['codes'],row['codes'])
            self.assertEqual(data['des']=='新描述',action=='replace')
