"""HTTP integration for grouped jobs and same-origin independent workbenches."""
import io
import threading
import time
import zipfile
from scripts.tests.test_api import ApiContractCase
from scripts.tests.project_fixtures import read_project_fixture


class WorkspaceApiTests(ApiContractCase):
    def test_shared_naming_applies_to_all_batches_zip_and_disk_without_changing_content(self):
        from scripts.tower_reducer.template_reader import decode_template
        self.start_server()
        group=self.create_workspace()
        path=f"/api/workspaces/{group['workspace_id']}"
        identities=lambda doc:tuple(field.raw for index,field in enumerate(doc.fields)
                                    if index!=doc.template_id_field_index)
        original={}
        for child in group['jobs']:
            job=self.repository.get(child['job_id'])
            for record in job.artifact_records():
                original[identities(decode_template(job.read_artifact(record['id'])))]=True
        downloaded=self.request('POST',path+'/download',json_body={'naming_rule':'noT{原模板ID}'})
        self.assertEqual(downloaded[0],200,downloaded[3][:200])
        archive=zipfile.ZipFile(io.BytesIO(downloaded[3]))
        self.assertEqual(len(archive.namelist()),3)
        for name in archive.namelist():
            doc=decode_template(archive.read(name))
            self.assertTrue(name.startswith('noT'))
            self.assertEqual(name,doc.template_id+'_m.bytes')
            self.assertIn(identities(doc),original)
        preview=self.request('POST',path+'/export',json_body={'action':'preview',
            'export_root':str(self.export_root),'naming_rule':'noT{原模板ID}'})
        self.assertEqual(preview[0],200,preview[3])
        data=preview[2]
        self.assertEqual({row['filename'] for row in data['items']},set(archive.namelist()))
        written=self.request('POST',path+'/export',json_body={'action':'commit',
            'plan_id':data['plan_id'],'confirmation_token':data['confirmation_token'],'conflict_decisions':{}})
        self.assertEqual(written[0],200,written[3]);self.assertTrue(written[2]['ok'])
        for name in archive.namelist():
            self.assertEqual((self.export_root/name).read_bytes(),archive.read(name))

    def test_stop_workspace_ends_real_running_and_queued_workers_through_http(self):
        from scripts.tower_reducer.api import ApiLimits
        from scripts.tower_reducer.cancellation import SearchCancelled
        entered=threading.Event()
        class BlockingCompute:
            name='blocking-test'
            def run_template(self, application, job, key, cancelled):
                entered.set()
                deadline=time.monotonic()+5
                while not cancelled() and time.monotonic()<deadline:
                    time.sleep(.005)
                if cancelled():
                    raise SearchCancelled()
                raise RuntimeError('test worker was not stopped')
            def active_pids(self): return {}
            def close(self): pass
        self.start_server(limits=ApiLimits(active_jobs=1),compute_backend=BlockingCompute())
        raw=read_project_fixture('hr0029_m.bytes')
        imported=self.import_files([(f'copy{i}_m.bytes',raw) for i in range(3)])
        created=self.request('POST','/api/workspaces',json_body={'import_id':imported['import_id'],
            'defaults':{'ratio':0},'overrides':{},'batch_count':3,'request_id':'stop-running-workspace'})[2]
        path='/api/workspaces/'+created['workspace_id']
        self.assertTrue(entered.wait(3))
        deadline=time.monotonic()+5
        while time.monotonic()<deadline:
            group=self.request('GET',path)[2]
            if group['preparation_status']=='ready':break
            time.sleep(.005)
        self.assertEqual((group['running_count'],group['queued_count']),(1,2))
        stopped=self.request('POST',path+'/stop',json_body={})
        self.assertEqual(stopped[0],202,stopped[3])
        for child in group['jobs']:
            self.assertEqual(self.wait_job(child['job_id'])['status'],'interrupted')
        self.assertEqual(self.request('GET',path)[2]['progress']['percent'],100)

    def create_workspace(self):
        raw=read_project_fixture('hr0029_m.bytes')
        body,content_type=self.multipart([
            ('hr0029_m.bytes',read_project_fixture('hr0029_m.bytes')),
            ('copy2_m.bytes',raw),
            ('copy3_m.bytes',raw),
        ])
        imported=self.request('POST','/api/import',body=body,headers={'Content-Type':content_type})
        self.assertEqual(imported[0],200,imported[3])
        payload={'import_id':imported[2]['import_id'],'defaults':{'ratio':0},'overrides':{},'batch_count':3,'request_id':'workspace-api-regression'}
        response=self.request('POST','/api/workspaces',json_body=payload)
        self.assertEqual(response[0],202,response[3]);workspace=response[2]
        self.assertEqual(self.request('POST','/api/workspaces',json_body=payload)[2]['workspace_id'],workspace['workspace_id'])
        deadline=time.monotonic()+10
        while time.monotonic()<deadline:
            current=self.request('GET','/api/workspaces/'+workspace['workspace_id'])[2]
            if current['preparation_status']=='ready' and current['status'] in {'succeeded','partial_failed','failed'}:return current
            time.sleep(.03)
        self.fail('workspace did not finish: '+str(current))

    def test_group_routes_preserve_child_owner_and_combined_delivery(self):
        self.start_server();group=self.create_workspace();workspace=group['workspace_id']
        self.assertEqual(len(group['jobs']),3);self.assertEqual(group['progress']['total'],3)
        self.assertEqual(group['progress']['percent'],100)
        bootstrap=self.request('GET','/api/history')[2]
        self.assertEqual(bootstrap['batch_workspaces'][0]['workspace_id'],workspace)
        plan=self.request('POST',f'/api/workspaces/{workspace}/export',json_body={'action':'preview','export_root':str(self.export_root)})
        self.assertEqual(plan[0],200,plan[3]);data=plan[2]
        self.assertEqual(len({row['job_id'] for row in data['items']}),3)
        result=self.request('POST',f'/api/workspaces/{workspace}/export',json_body={'action':'commit','plan_id':data['plan_id'],'confirmation_token':data['confirmation_token'],'conflict_decisions':{}})
        self.assertEqual(result[0],200,result[3]);self.assertTrue(result[2]['ok'],result[2])
        self.assertFalse(any(row['has_unexported'] for row in self.request('GET',f'/api/workspaces/{workspace}')[2]['jobs']))
        downloaded=self.request('POST',f'/api/workspaces/{workspace}/download',json_body={})
        self.assertEqual(downloaded[0],200,downloaded[3][:200])
        self.assertTrue(zipfile.ZipFile(io.BytesIO(downloaded[3])).namelist())
        attached=self.request('POST',f'/api/workspaces/{workspace}/jobs',json_body={'job_id':group['jobs'][0]['job_id']})
        self.assertEqual(attached[0],200);self.assertEqual(len(attached[2]['jobs']),3)

    def test_execution_routes_validate_values_and_embedding_stays_same_origin(self):
        self.start_server()
        response=self.request('PUT','/api/execution',json_body={'generation_concurrency':3})
        self.assertEqual(response[0],200,response[3]);self.assertEqual(response[2]['effective_concurrency'],3)
        self.assertEqual(self.request('GET','/api/execution')[2]['generation_concurrency'],3)
        self.assertEqual(self.request('PUT','/api/execution',json_body={'generation_concurrency':4})[0],200)
        bootstrap=self.request('GET','/api/bootstrap')[2]
        self.assertEqual(bootstrap['limits']['active_jobs'],4)
        self.assertEqual(bootstrap['execution']['effective_concurrency'],4)
        self.assertEqual(self.request('PUT','/api/execution',json_body={'generation_concurrency':0})[0],400)
        headers=self.request('GET','/')[1]
        self.assertEqual(headers['x-frame-options'],'SAMEORIGIN')
        self.assertIn("frame-src 'self'",headers['content-security-policy'])
        self.assertIn("frame-ancestors 'self'",headers['content-security-policy'])
        self.assertEqual(self.request('POST','/api/workspaces',json_body={},same_origin=False,csrf=False)[0],403)

    def test_stop_workspace_route_is_scoped_and_preserves_completed_outputs(self):
        self.start_server()
        group=self.create_workspace()
        path=f"/api/workspaces/{group['workspace_id']}/stop"
        self.assertEqual(self.request('POST',path,json_body={},same_origin=False,csrf=False)[0],403)
        self.assertEqual(self.request('POST',path,json_body={'job_id':'other'})[0],400)
        stopped=self.request('POST',path,json_body={})
        self.assertEqual(stopped[0],202,stopped[3])
        self.assertTrue(stopped[2]['stop_requested'])
        self.assertEqual(stopped[2]['jobs'],group['jobs'])
