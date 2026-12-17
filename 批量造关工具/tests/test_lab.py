import sys
import time
import unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import lab
import test_workshop
import level_table
import board_codec


class FailureMetricTests(unittest.TestCase):
    def test_only_failed_games_with_valid_first_dead_end_count(self):
        from predictor.scripts.report_metrics import aggregate_report_rows
        rows = [dict(uid=1, wins=1, dead_end=80), dict(uid=2, wins=0, dead_end=None)]
        for group in (rows[:1], rows):
            result = aggregate_report_rows(group)
            self.assertEqual(result['failure_fuuu_samples'], 0)
            self.assertIsNone(result['failure_fuuu'])
            self.assertIsNone(result['failure_dead_end_progress_percent'])
        rows.append(dict(uid=3, wins=0, dead_end=51))
        self.assertEqual(aggregate_report_rows(rows)['failure_fuuu'], 1)
        rows.append(dict(uid=4, wins=0, dead_end=50))
        result = aggregate_report_rows(rows)
        self.assertEqual(result['failure_fuuu_samples'], 2)
        self.assertEqual(result['failure_fuuu'], .5)
        self.assertEqual(result['failure_dead_end_progress_percent'], 50.5)


class LabTests(unittest.TestCase):
    candidate = test_workshop.WorkshopTests.candidate

    def setUp(self):
        test_workshop.WorkshopTests.setUp(self)
        self.service=lab.Lab(self.store)
        self.addCleanup(self.service.close)
        self.id,self.board=self.candidate()

    def wait(self, job):
        for _ in range(600):
            result=self.service.request(dict(id=job['id'],detail=True))
            if result['summary']['status'] not in ('running','queued'):
                self.assertEqual(result['summary']['status'],'completed',result['results'])
                return result
            time.sleep(.05)
        self.fail('任务未完成')

    def test_effective_params_and_partial_save(self):
        for a,b,want in [(132,0,'13|5|100|0'),(0,18,'0|5|100|6'),(0,0,'0|5|100|0'),(21,18,'7|5|100|6')]:
            board = dict(tiles=[dict(tile_id=-10)]*a+[dict(tile_id=-11)]*b)
            self.assertEqual(lab.experiment.effective_code(board,'13|5|100|8'),want)
        rows=[dict(slot=1,code='13|5|100|4'),dict(slot=2,code='bad'),dict(slot=3,code='11|5|100|4')]
        body=dict(kind='simulation',items=[dict(id=self.id,rows=rows)],level=300,strategy=1,trials=3,workers=1)
        job=self.service.start(body)
        for _ in range(300):
            data=self.service.request(dict(id=job['id'],after=0))
            if data['summary']['status']=='partial':
                break
            time.sleep(.02)
        self.assertEqual(data['summary']['done'],3)
        results={r['slot']:r for r in data['results']}
        self.assertIn('error',results[2])
        self.assertEqual(results[1]['code'],'13|5|100|0')
        self.assertEqual(results[3]['code'],'11|5|100|0')
        saved=['13|5|100|0','12|2|100|0']+[None]*8
        self.service.save(dict(items=[dict(id=self.id,codes=saved)]))
        plan=dict(id=self.id,codes=['13|5|100|4','bad','10|3|100|2']+[None]*7,expected=saved)
        preview=self.service.save(dict(items=[dict(id='missing',codes=saved),plan],preview=True))
        self.assertEqual(self.service.plan(self.id,''),saved)
        self.assertEqual(len(preview['errors']),2)
        self.assertEqual(preview['accepted'][0]['index'],1)
        self.assertEqual(preview['accepted'][0]['codes'][:3],saved[:2]+['10|3|100|0'])

    def test_seed_cache(self):
        r=dict(slot=3,code='8|0|100|0')
        body=dict(kind='simulation',items=[dict(id=self.id,rows=[r])],level=300,strategy=1,trials=3,workers=1)
        result=self.wait(self.service.start(body))['results'][0]
        self.assertEqual(result['slot'],3)
        r.update(goal=max(1,round(result['mean_cost'])),direction='both',tolerance=100,seeds='0-15',a=0,b=0)
        job=self.wait(self.service.start(dict(body,kind='target')))
        self.assertEqual(job['summary']['reused'],1)
        self.assertEqual(job['results'][0]['attempted'],1)
        self.assertTrue(job['results'][0]['matched'])
        self.assertEqual(job['summary']['computed'],0)
        self.assertEqual(self.service.plan(self.id,''),[None]*10)
        self.assertEqual(self.wait(self.service.start(dict(body,trials=4)))['summary']['computed'],1)

    def test_library(self):
        path=self.repo/'test_m.bytes'
        path.write_bytes(board_codec.encode(self.board,'test',None))
        obj=self.service.inputs(dict(ids=['test']))['items'][0]
        key=obj['id']
        params=['8|0|100|0']*10
        query=dict(library=True,ids=[key])
        body=dict(query=query,action='add',rows=[dict(id=key,level='L1',des='test',codes=params)])
        token=level_table.write(self.store,body)['token']
        level_table.write(self.store,dict(body,token=token),True)
        body['rows'][0]['level']='L2'
        token=level_table.write(self.store,body)['token']
        level_table.write(self.store,dict(body,token=token),True)
        batch=self.service.inputs(dict(levels=['L1','L2','L1','missing']))
        self.assertEqual(len(batch['items']),2)
        self.assertEqual(len(batch['errors']),1)
        self.assertEqual(batch['merged'],['L1'])
        self.service.save(dict(items=[dict(id=key,levelId='L1',codes=params[:3]+[None]*7)]))
        self.assertEqual(self.service.plan(key,'L1')[2],params[2])
        self.assertIsNone(self.service.plan(key,'L2')[2])
        mixed=dict(action='params',query=dict(library=True,ids=[key,key]),
                   rows=[dict(id=key,level='L1',codes=['bad']*10),
                         dict(id=key,level='L2',codes=['7|0|100|5']*10)])
        review=level_table.write(self.store,mixed)
        self.assertEqual(len(review['errors']),1)
        self.assertEqual(len(review['changes']),1)
        level_table.write(self.store,dict(mixed,token=review['token']),True)
        self.assertEqual(level_table.read(self.store,dict(level='L1'))['codes'],params)
        self.assertEqual(level_table.read(self.store,dict(level='L2'))['codes'],['7|0|100|0']*10)
        path.write_bytes(board_codec.encode(self.board,'other',None))
        with self.assertRaisesRegex(ValueError,'不一致'):
            level_table.write(self.store,dict(body,action='params'))

    def test_pruning(self):
        row=dict(code='7|0|100|5',slot=3)
        fixed=[None,'7|0|100|5',None,'6|0|100|4']+[None]*6
        options=lab.feasible({2:row},dict(a=90,b=24),None,fixed)
        self.assertEqual(set(options[2]),{(7,5),(6,5),(7,4),(6,4)})
        self.assertEqual(list(lab.seed_range('0-15')),list(range(16)))
        with self.assertRaises(ValueError):
            lab.seed_range('0-32')
        fixed[3]='8|0|100|4'
        with self.assertRaisesRegex(ValueError,'冲突'):
            lab.feasible({2:row},dict(a=90,b=24),None,fixed)

    def test_dynamic_dispatch_and_control(self):
        # Hold the first worker and finish only the second. Its replacement
        # must start without waiting for the first one.
        from concurrent.futures import Future
        from queue import Queue
        work = Queue()

        class Pool:
            def submit(self, fn, data, root, task):
                future = Future()
                work.put((task['slot'], future))
                return future

            def shutdown(self, **kwargs):
                pass

        self.service.limit = 2
        self.service.pool = Pool()
        rows = [dict(slot=i,code='8|0|100|0') for i in range(1,6)]
        job = self.service.start(dict(kind='simulation',items=[dict(id=self.id,rows=rows)],
                                      level=300,strategy=1,trials=3,workers=2))
        slot,slow = work.get(timeout=3)
        second,fast = work.get(timeout=3)
        self.assertEqual((slot,second),(1,2))
        fast.set_result(dict(code=rows[1]['code'],mean_cost=200))
        third,following = work.get(timeout=3)
        self.assertEqual(third,3)
        live = self.service.request(dict(id=job['id'],after=0))
        self.assertEqual(live['summary']['status'],'running')
        self.assertEqual([r['slot'] for r in live['results']],[2])
        self.assertEqual(self.service.request(dict(id=job['id'],after=1,action='pause'))['results'],[])
        following.set_result(dict(code=rows[2]['code'],mean_cost=301))
        for _ in range(100):
            if self.service.request(dict(id=job['id']))['summary']['done']==2:
                break
            time.sleep(.01)
        self.assertTrue(work.empty())
        paused = self.service.request(dict(id=job['id'],after=1))
        self.assertEqual([r['slot'] for r in paused['results']],[3])
        self.service.request(dict(id=job['id'],action='resume'))
        fourth,started = work.get(timeout=3)
        self.assertEqual(fourth,4)
        self.service.request(dict(id=job['id'],action='stop'))
        slow.set_result(dict(code=rows[0]['code'],mean_cost=100))
        started.set_result(dict(code=rows[3]['code'],mean_cost=401))
        stopped = self.service.request(dict(id=job['id'],detail=True))
        self.assertEqual(stopped['summary']['status'],'stopped')
        self.assertEqual(self.service.request(dict(id=job['id'],after=2))['results'],[])
        with self.assertRaises(ValueError):
            self.service.request(dict(id=job['id'],after=-1))
        self.assertEqual([r['slot'] for r in stopped['results']],[2,3])

    def test_plan_conflict_and_seed_priority(self):
        plan = dict(id=self.id,codes=['8|0|100|0']+[None]*9,expected=[None]*10)
        self.service.save(dict(items=[plan]))
        with self.assertRaisesRegex(ValueError,'另一处'):
            self.service.save(dict(items=[plan]))
        plan['expected']=list(plan['codes'])
        plan['codes'][1] = '9|0|100|0'
        with self.assertRaisesRegex(ValueError,'冲突'):
            self.service.save(dict(items=[plan]))
        pairs = lab.options_for(dict(code='8|0|100|6'),dict(a=90,b=24))
        self.assertEqual(pairs[:5],[(8,6),(9,6),(7,6),(8,7),(8,5)])
        for direction,accepted in [('both',[1800,2000,2200]),('up',[2000,2200]),('down',[1800,2000])]:
            rule = dict(direction=direction,tolerance=10,goal=2000)
            valid = [n for n in (1799,1800,2000,2200,2201) if lab.loss(dict(mean_cost=n),rule)[0]==0]
            self.assertEqual(valid,accepted)
