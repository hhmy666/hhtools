import sqlite3
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1] / 'scripts'))
from batch_store import Store
import board_codec


class PresetStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = Store(self.temp.name)

    def tearDown(self):
        self.store.db.close()
        self.temp.cleanup()

    def save(self,name,params=None,**config):
        return self.store.save_preset({'name':name,'config':dict({'mode':'C','params':params or {}},**config)})['id']

    def source(self,name,offset=0):
        board = {'width':17,'height':19,'towers':[],'tiles':[
            {'x':x+offset,'y':y,'z':z,'tile_id':-10} for x,y,z in [(7,9,0),(9,9,0),(8,9,1)]]}
        return self.store.import_one(board_codec.encode(board,name))['id']

    def test_persistence_rename_conflicts_and_source_scoped_load(self):
        first,other = self.source('first'),self.source('other',2)
        params = {'normalStyle':'groups','groupLayout':'row','groupCount':3,'groupTiles':[3,6,3]}
        ident = self.save('  三组  ',params,mode='B',sourceIds=[first],count=6,seed='123',
                          overrides={first:{'count':7,'params':{'lockedIndices':[0]}}})
        self.assertEqual(self.store.state()['presets'],[{'id':ident,'mode':'B','name':'三组'}])
        with self.assertRaisesRegex(ValueError,'同名'):
            self.save('三组',{},mode='B',sourceIds=[first])
        second = self.save('四组',{},mode='B',sourceIds=[other])
        with self.assertRaisesRegex(ValueError,'同名'):
            self.store.rename_preset({'id':second,'name':'三组'})
        cursor=self.store.state()['cursor']
        self.store.rename_preset({'id':ident,'name':'横排三组'})
        self.assertIn('横排三组',[p['name'] for p in self.store.state(cursor)['presets']])
        self.store.db.close()
        self.store=Store(self.temp.name)
        loaded=self.store.load_preset({'id':ident,'mode':'B','sourceIds':[other]})
        self.assertEqual(loaded,dict(mode='B',sourceIds=[other],params=params,count=6,seed='123',workers='auto',overrides={}))
        self.assertEqual(self.store.load_preset({'id':ident,'mode':'B','sourceIds':[other,first]})['overrides'],
                         {first:{'count':7,'params':{'lockedIndices':[0]}}})
        with self.assertRaisesRegex(ValueError,'模式'):
            self.store.load_preset({'id':ident,'mode':'A','sourceIds':[first]})
        legacy_lock = self.save('单源锁位',{'lockedIndices':[0]},mode='B',sourceIds=[first])
        common=self.store.load_preset({'id':legacy_lock,'mode':'B','sourceIds':[other]})
        self.assertNotIn('lockedIndices',common['params'])
        self.assertEqual(common['overrides'],{})

    def test_batch_uses_current_sources_for_each_preset_and_only_matching_overrides(self):
        first,other,third=self.source('first'),self.source('other',2),self.source('third',4)
        one=self.save('保留源牌',mode='B',sourceIds=[first,other],count=2,
                      overrides={first:{'count':1,'params':{'lockedIndices':[0]}},other:{'count':4}})
        two=self.save('统一方案',mode='B',sourceIds=[other],count=3)
        selection=dict(mode='B',sourceIds=[first,third],presetIds=[one,two])
        preview=self.store.preflight_presets(selection)
        self.assertEqual(preview['target'],9)
        self.assertTrue(preview['valid'])
        self.store.create_preset_jobs(dict(selection,token=preview['token']))
        jobs={job['presetId']:job for job in self.store.state()['jobs']}
        self.assertEqual([j['sources'] for j in jobs.values()],[[first,third],[first,third]])
        self.assertEqual(jobs[one]['overrides'],{first:{'count':1,'params':{'lockedIndices':[0]}}})
        self.assertEqual(jobs[two]['overrides'],{})
        self.assertEqual({j['presetId']:j['target'] for j in jobs.values()},{one:3,two:6})

    def test_two_presets_freeze_configs_and_atomically_retry_even_after_restart(self):
        first,second=self.save('宽底',{'shape':'wide'},count=2,seed='one'),self.save('阶梯',{'shape':'step'},count=4)
        selection=dict(mode='C',sourceIds=[],presetIds=[first,second])
        preview=self.store.preflight_presets(selection)
        self.assertEqual((preview['valid'],preview['target']),(True,6))
        body=dict(selection,token=preview['token'])
        # Simulate the second job failing inside SQLite, after the first was inserted.
        with self.store.db:
            self.store.db.execute("""CREATE TRIGGER fail_second BEFORE INSERT ON jobs WHEN new.preset_name='阶梯'
                                  BEGIN SELECT RAISE(ABORT,'test failure'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.create_preset_jobs(body)
        self.assertEqual(self.store.state()['jobs'],[])
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM slots').fetchone()[0],0)
        with self.store.db:
            self.store.db.execute('DROP TRIGGER fail_second')
        barrier=threading.Barrier(2)
        def submit(_):
            barrier.wait(timeout=5)
            return self.store.create_preset_jobs(body)
        with ThreadPoolExecutor(2) as pool:
            result,retry=pool.map(submit,range(2))
        self.assertEqual(result,retry)
        self.assertEqual(len(result['jobs']),2)
        self.store.rename_preset({'id':first,'name':'新名称'})
        self.store.db.close()
        self.store=Store(self.temp.name)
        self.assertEqual(self.store.create_preset_jobs(body),result)
        jobs={j['presetId']:j for j in self.store.state()['jobs']}
        self.assertEqual((jobs[first]['target'],jobs[first]['params'],jobs[first]['presetName'],jobs[first]['seedText']),
                         (2,{'shape':'wide'},'宽底','one'))
        self.assertEqual((jobs[second]['target'],jobs[second]['params'],jobs[second]['presetName']),
                         (4,{'shape':'step'},'阶梯'))
        replay=self.store.control({'id':jobs[first]['id'],'action':'recreate'})
        self.assertEqual(next(j for j in self.store.state()['jobs'] if j['id']==replay['id'])['presetName'],'宽底')

    def test_delete_leaves_created_jobs_and_invalidates_unsubmitted_preview(self):
        ident = self.save('将删除')
        selection = dict(mode='C',sourceIds=[],presetIds=[ident])
        submitted = dict(selection,token=self.store.preflight_presets(selection)['token'])
        unsubmitted = dict(selection,token=self.store.preflight_presets(selection)['token'])
        result = self.store.create_preset_jobs(submitted)
        cursor = self.store.state()['cursor']
        self.assertEqual(self.store.delete_preset({'id':ident}),{'id':ident})
        self.assertEqual(self.store.state(cursor)['presets'],[])
        self.assertEqual(self.store.create_preset_jobs(submitted),result)
        self.assertEqual(self.store.state()['jobs'][0]['presetName'],'将删除')
        with self.assertRaisesRegex(ValueError,'找不到所选配置'):
            self.store.create_preset_jobs(unsubmitted)
        with self.assertRaisesRegex(ValueError,'找不到所选配置'):
            self.store.delete_preset({'id':ident})

    def test_preflight_guards_invalid_and_changed_requests(self):
        first=self.save('可用')
        bad=self.save('数量冲突',{'a':2})
        selection=dict(mode='C',sourceIds=[],presetIds=[first,bad])
        preview=self.store.preflight_presets(selection)
        self.assertFalse(preview['valid'])
        self.assertTrue(preview['jobs'][1]['rows'][0]['errors'])
        self.assertNotIn('token',preview)
        with self.assertRaisesRegex(ValueError,'先检查'):
            self.store.create_preset_jobs(selection)
        selection['presetIds']=[first]
        token=self.store.preflight_presets(selection)['token']
        self.store.rename_preset({'id':first,'name':'已更名'})
        with self.assertRaisesRegex(ValueError,'重新检查'):
            self.store.create_preset_jobs(dict(selection,token=token))
        with self.assertRaisesRegex(ValueError,'重新检查'):
            self.store.create_preset_jobs(dict(selection,presetIds=[bad],token=token))
        self.assertEqual(self.store.state()['jobs'],[])


if __name__=='__main__':
    unittest.main()
