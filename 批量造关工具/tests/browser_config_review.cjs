// Browser interaction regression using frozen historical plans and real frontend assets.
const assert=require('node:assert/strict');
const fs=require('node:fs/promises');
const path=require('node:path');
const {chromium}=require(process.env.PLAYWRIGHT_PATH||'playwright');
const root=path.join(__dirname,'..','frontend');
const metrics={count:90,a:72,b:18,layers:4,towerCount:2,towerRatio:20,metricVersion:4};
const source={id:'src',name:'sample',metrics};
const job={
  id:'job_legacy',mode:'B',status:'completed',sources:['src'],params:{towerRatio:20,towerRatioMin:15.5,towerRatioMax:22.25,towerRegion:'top',towerDirection:0},
  progress:[{source:'src',target:6}],candidates:Array.from({length:6},(_,i)=>({id:'c'+i,name:'Sample'+i,sourceId:'src',metrics,...(i===4?{parentId:'c0',metrics:{...metrics,structureWarnings:['悬空牌 (2,4)','相邻层全遮盖']}}:{})}))
};

async function run(){
  const browser=await chromium.launch({executablePath:process.env.CHROME_PATH||undefined,headless:true});
  try{
    for(const viewport of [{width:1280,height:760},{width:390,height:795}]){
      const page=await browser.newPage({viewport});
      const errors=[];page.on('pageerror',err=>errors.push(String(err)));
      let request,exportIds=[],duplicateSelection=false,failNextCreate=false,failedSubmission;
      const heldRequests=new Map();
      function delayNext(endpoint='preflight'){
        let received,release;
        const started=new Promise(resolve=>{received=resolve;});
        const wait=new Promise(resolve=>{release=resolve;});
        heldRequests.set(endpoint,{received,wait});
        return {started,release};
      }
      async function waitIfHeld(endpoint,body){
        const hold=heldRequests.get(endpoint);
        if(hold){heldRequests.delete(endpoint);hold.received(body);await hold.wait;}
      }
      const jobs=[job],submissions=[],sources=[source];
      let failImportRefresh=false,queueDone=1;
      await page.route('http://batch.test/**',async route=>{
        const url=new URL(route.request().url()),resource=url.pathname;
        if(resource==='/api/state'&&failImportRefresh){
          failImportRefresh=false;
          return route.fulfill({status:503,json:{error:'刷新失败'}});
        }
        if(resource==='/api/state')return route.fulfill({json:{
          apiVersion:46,cursor:jobs.length+':'+sources.length,...url.searchParams.get('since')===jobs.length+':'+sources.length?{unchanged:true}:{sources,jobs,settings:{maxWorkers:2}}
        }});
        if(resource==='/api/import'){
          const {files,ids}=route.request().postDataJSON();
          await waitIfHeld('import',{files,ids});
          if(files.length===87)failImportRefresh=true;
          const added=[...ids.filter(name=>!['missingID','sameBoard'].includes(name)),
            ...files.map(file=>file.name.replace('_m.bytes',''))].map(name=>({id:'s_'+name,name,metrics}));
          for(const row of added)if(!sources.some(previous=>previous.id===row.id))sources.push(row);
          const errors=ids.includes('missingID')?[{name:'missingID',error:'仓库未找到该模板。'}]:[];
          const duplicates=ids.includes('sameBoard')?[{name:'sameBoard',templateId:'sameBoard',kept:'backgroundOK',
            keptId:'s_backgroundOK',keptInput:'backgroundOK',reason:'sameContent'}]:[];
          return route.fulfill({json:{sources:added,errors,duplicates}});
        }
        if(resource==='/api/jobs'||resource==='/api/control'){
          const body=route.request().postDataJSON(),i=jobs.length,id='round'+i;
          if(failNextCreate){failNextCreate=false;failedSubmission=body;return route.fulfill({status:503,json:{error:'本次创建失败'}});}
          submissions.push(body);
          jobs.unshift({...job,id,mode:body.mode||job.mode,status:i===4?'failed':i===1?'partial':'completed',retainedFrom:body.retainedFrom,
            candidates:i===4?[]:[{id:'n'+i,name:'New'+i,sourceId:'src',metrics}]});
          await waitIfHeld('jobs',body);
          return route.fulfill({json:{id}});
        }
        if(resource==='/api/lab-tasks')return route.fulfill({json:{jobs:Array.from({length:25},(_,i)=>({
          id:'sim'+i,kind:'simulation',name:'sample'+i,created:123456,status:'running',done:queueDone,target:99
        }))}});
        if(resource==='/api/assess')return route.fulfill({json:{}});
        if(resource==='/api/board')return route.fulfill({json:{tiles:[],towers:[]}});
        if(resource==='/api/job-receipt')return route.fulfill({json:{receipt:null}});
        if(resource==='/api/export-preview'){
          const {ids}=route.request().postDataJSON();exportIds=ids;
          if(duplicateSelection&&ids.includes('c0')&&ids.includes('n1'))return route.fulfill({status:400,json:{error:'Sample0 与 New1 的成品内容完全相同，请只勾选其中一个。'}});
          return route.fulfill({json:{files:ids.map(id=>id+'_m.bytes'),previewToken:'preview'}});
        }
        if(resource==='/api/preflight'){
          request=route.request().postDataJSON();
          if(request.params.remodel)return route.fulfill({json:{canStart:true,rows:request.sourceIds.map(sourceId=>({sourceId,errors:[]}))}});
          const invalid=request.mode==='C'&&request.count===9;
          await waitIfHeld('preflight',request);
          return route.fulfill({json:{canStart:!invalid,rows:[{sourceId:invalid?'':'src',errors:invalid?['方案冲突']:[]}]}});
        }
        const file=resource==='/'?'index.html':resource.slice(1);
        return route.fulfill({body:await fs.readFile(path.join(root,file)),contentType:{
          '.html':'text/html; charset=utf-8','.js':'text/javascript; charset=utf-8','.css':'text/css'
        }[path.extname(file)]});
      });
      const steps=page.locator('.step-rail button');
      async function checkSteps(keys,active){
        assert.deepEqual(await steps.evaluateAll(els=>els.map(el=>el.dataset.step)),keys);
        assert.equal(await page.locator('.step-rail .current').getAttribute('data-step'),active);
        assert.deepEqual(await steps.locator('span').allTextContents(),keys.map((k,i)=>i<keys.indexOf(active)?'✓':String(i+1)));
      }
      const scratch=['config','progress','export'];
      await page.goto('http://batch.test/#review/job_legacy');
      await page.locator('[data-filter=name]').waitFor();
      await checkSteps(['import',...scratch],'progress');
      await page.locator('[data-filter=name]').fill('sam');
      await page.locator('[data-review-filters] summary').click();
      await page.locator('[data-filter=minCount]').fill('80');
      await page.locator('[data-page="1"]').click();
      await page.locator('[data-export-pick=c4]').click();
      await page.locator('[data-compare-pick=c4]').click();
      await page.locator('[data-plan-for]').click();
      assert.ok((await page.locator('#board-dialog').boundingBox()).width<=510);
      await page.locator('#edit-plan').click();
      assert.equal(await page.locator('#policy-towerRatio').inputValue(),'fixed');
      assert.equal(await page.locator('[data-option=towerRatioMin]').inputValue(),'15.5');
      assert.equal(await page.locator('.ratio-bounds label').first().evaluate(el=>getComputedStyle(el).fontSize),'12px');
      assert.equal(await page.locator('[data-option=towerRatioMax]').inputValue(),'22.25');
      await page.locator('[data-action=preflight]').click();
      assert.equal(request.params.towerRatio,20);assert.equal(request.params.towerRatioMax,22.25);
      assert.equal(request.params.towerRatioMin,15.5);
      assert.equal(request.params.towerDirection,0);
      assert.equal(request.params.towerRegion,'top');
      assert.equal(request.params.towerRegions,undefined);
      assert.equal(request.params.centerTowerDirection,undefined);
      assert.equal(request.params.towerOutsideNormal,undefined);
      await page.locator('[data-action=return-candidates]').click();
      async function assertList(){
        assert.match(await page.locator('.pager').innerText(),/第 2 \/ 2 组/);
        assert.equal(await page.locator('[data-filter=name]').inputValue(),'sam');
        assert.equal(await page.locator('[data-filter=minCount]').inputValue(),'80');
        assert.equal(await page.locator('[data-review-filters]').getAttribute('open'),'');
        assert.equal(await page.locator('[data-export-pick=c4]').textContent(),'移出导出');
        assert.equal(await page.locator('[data-compare-pick=c4]').textContent(),'移出对比');
      }
      await assertList();
      await page.locator('.review-toolbar [data-restore]').click();
      const policy=page.locator('#policy-towerRatio');
      await policy.evaluate(el=>{el.scrollIntoView({block:'center'});el.focus({preventScroll:true});});
      const position=()=>page.evaluate(()=>[window.scrollY,document.querySelector('#params-panel').scrollTop,document.activeElement.id]);
      const before=await position();
      assert.ok((viewport.width>750?before[1]:before[0])>0);
      await policy.selectOption('bounds');
      const after=await position();
      assert.equal(after[2],'policy-towerRatio');
      for(const index of [0,1])assert.ok(Math.abs(before[index]-after[index])<=1,JSON.stringify({before,after}));
      await page.locator('[data-option=towerRatioMin]').fill('16');
      const manual=delayNext();
      await page.locator('[data-action=preflight]').click();
      assert.equal((await manual.started).params.towerRatioMin,16);
      await page.locator('[data-option=towerRatioMin]').fill('16.75');
      manual.release();
      await page.waitForFunction(()=>document.querySelector('#feedback').textContent.includes('通过'));
      assert.equal(request.params.towerRatioMin,16.75);
      assert.equal(request.params.towerRatioMax,22.25);
      assert.equal(request.params.towerRatio,undefined);
      assert.equal(request.params.rules?.towerRatio,undefined);
      await page.locator('#scope-select').selectOption('src');
      await page.locator('[data-region=left]').click();
      await page.locator('[data-region=center]').click();
      await page.locator('[data-region=right]').click();
      await page.locator('[data-option=towerDirection]').selectOption('');
      await page.locator('[data-option=centerTowerDirection]').selectOption('2');
      await page.getByLabel('沿非塔外圈摆塔',{exact:true}).check();
      const localCheck=page.waitForRequest(req=>req.url().endsWith('/api/preflight'));
      await page.locator('[data-action=preflight]').click();
      const local=(await localCheck).postDataJSON();
      assert.equal(local.params.towerDirection,0);
      assert.equal(local.params.towerOutsideNormal,undefined);
      assert.equal(local.overrides.src.params.towerDirection,undefined);
      assert.equal(local.overrides.src.params.centerTowerDirection,2);
      assert.equal(local.overrides.src.params.towerOutsideNormal,true);
      await page.locator('[data-action=return-candidates]').click();
      await page.locator('[data-return-choice=keep]').click();
      await assertList();
      await page.locator('.review-toolbar [data-restore]').click();
      await page.locator('[data-option=count]').fill('7');
      await page.goBack();
      await page.locator('[data-return-choice=clear]').click();
      assert.equal(await page.locator('[data-export-pick=c4]').textContent(),'加入导出');
      assert.equal(await page.locator('[data-compare-pick=c4]').textContent(),'加入对比');
      await page.locator('[data-export-pick=c4]').click();
      await page.locator('[data-action=export-preview]').click();
      await page.locator('.outcomes [data-restore]').click();
      await page.locator('[data-option=count]').fill('8');
      await page.reload();
      await page.locator('[data-action=return-candidates]').click();
      await page.locator('[data-return-choice=clear]').click();
      const item=page.locator('[data-export-check=c4]');
      const tag=page.locator('.outcomes [data-warnings=c4]'),tip=page.getByRole('tooltip');
      await tag.hover();assert.equal(await tip.locator('li').count(),2);assert.match(await tip.innerText(),/悬空牌/);
      await page.keyboard.press('Escape');assert.equal(await tip.isVisible(),false);
      await tag.focus();assert.match(await tip.innerText(),/全遮盖/);

      assert.equal(await item.isChecked(),false);
      await item.check();assert.equal(await item.isChecked(),true);
      await page.locator('.outcomes [data-restore]').click();
      await page.locator('[data-option=count]').fill('2');
      await page.locator('[data-action=generate]').click();
      await page.getByText('取消生成',{exact:true}).click();
      assert.equal(submissions.length,0);
      assert.equal(await page.locator('[data-option=count]').inputValue(),'2');
      const generate=delayNext();
      await page.locator('[data-action=generate]').click();
      assert.equal((await generate.started).count,2);
      await page.locator('[data-option=count]').fill('3');
      generate.release();
      await page.locator('[data-generate-choice=keep]').waitFor();
      assert.equal(request.count,3);
      // Other UI events may change the draft while the retention decision is open.
      await page.locator('[data-option=count]').evaluate(el=>{el.value='4';el.dispatchEvent(new Event('input',{bubbles:true}));});
      const rechecked=page.waitForRequest(r=>r.url().endsWith('/api/preflight'));
      await page.locator('[data-generate-choice=keep]').click();
      assert.equal((await rechecked).postDataJSON().count,4);
      await page.locator('[data-generate-choice=keep]').click();
      await page.locator('[data-job-results=round1]').click();
      assert.equal(submissions[0].count,4);
      assert.equal(submissions[0].retainedFrom,job.id);
      assert.match(await page.locator('.group-tabs').innerText(),/7 个候选/);
      await page.reload();
      await page.locator('[data-export-pick=c0]').click();
      await page.locator('[data-export-pick=n1]').click();
      await page.locator('[data-action=export-preview]').click();
      await page.locator('#export-files').getByText('n1_m.bytes',{exact:false}).waitFor();
      assert.deepEqual(new Set(exportIds),new Set(['c0','c4','n1']));
      duplicateSelection=true;
      await page.locator('[data-action=refresh-export]').click();
      await page.locator('#export-files').getByText(/完全相同/).waitFor();
      assert.equal(await page.locator('[data-export-name=c0]').textContent(),'Sample0');
      assert.equal(await page.locator('[data-action=confirm-export]').isDisabled(),true);
      await page.locator('[data-export-check=n1]').uncheck();
      await page.waitForFunction(()=>!document.querySelector('[data-action=confirm-export]').disabled);
      assert.deepEqual(new Set(exportIds),new Set(['c0','c4']));
      duplicateSelection=false;
      await page.locator('[data-export-check=n1]').check();
      await page.waitForFunction(()=>!document.querySelector('[data-action=confirm-export]').disabled);

      await page.locator('.outcomes tr').filter({has:page.locator('[data-export-check=c0]')}).locator('[data-restore]').click();
      await page.reload();
      await page.locator('[data-action=generate]').click();
      await page.locator('[data-generate-choice=keep]').click();
      await page.waitForURL('**/#review/round2');
      assert.equal(submissions[1].retainedFrom,'round1');
      assert.match(await page.locator('.group-tabs').innerText(),/8 个候选/);
      await page.locator('.review-toolbar [data-restore]').click();
      await page.locator('[data-action=generate]').click();
      await page.locator('[data-generate-choice=new]').click();
      await page.waitForURL('**/#review/round3');
      assert.equal(submissions[2].retainedFrom,undefined);
      assert.match(await page.locator('.group-tabs').innerText(),/1 个候选/);
      assert.match(await page.locator('.review-toolbar').innerText(),/已选 0 个候选/);
      await page.locator('[data-filter=job]').selectOption('round2');
      await page.reload();
      assert.match(await page.locator('.group-tabs').innerText(),/8 个候选/);
      await page.locator('[data-action=back-progress]').click();
      await page.locator('[data-control=recreate]').click();
      await page.locator('[data-generate-choice=keep]').click();
      await page.locator('[data-job-results=round4]').click();
      assert.equal(submissions[3].retainedFrom,'round2');
      assert.equal(submissions[3].action,'recreate');
      assert.match(await page.locator('.group-tabs').innerText(),/8 个候选/);
      assert.equal(await page.locator('.review-toolbar [data-restore]').getAttribute('data-restore'),'round4');
      await page.goto('http://batch.test/#settings');
      const heights=await page.locator('.settings-grid').evaluate(grid=>[...grid.children].map(c=>c.getBoundingClientRect().toJSON()));
      if(viewport.width>750)assert.ok(Math.abs(heights[0].bottom-heights[1].bottom)<=1);
      else assert.ok(heights[0].bottom<=heights[1].top);
      await page.locator('[data-action=help]').click();
      const guide=page.locator('#help-dialog'),body=guide.locator('.guide-body');
      const active=()=>guide.locator('[aria-current=location]').getAttribute('data-section');
      assert.equal(await active(),'settings');
      assert.equal(await guide.locator('.guide-head p, [data-chapter] h3 + p').count(),0);
      assert.equal(await body.locator('h3 + dl').count(),await guide.locator('nav [data-section]').count());
      await guide.locator('[data-section=start]').click();
      await body.hover();
      await page.mouse.wheel(0,1000);
      await page.waitForFunction(()=>document.querySelector('#help-dialog [aria-current=location]').dataset.section!=='start');
      const term=guide.locator('input');
      await term.fill('悬空');assert.ok(await body.locator('section').count()>0);
      await term.fill('层间结构');
      const currentHit=()=>body.locator('mark[aria-current=true]');
      assert.equal(await currentHit().innerText(),'层间结构');
      assert.ok(await currentHit().evaluate(el=>el.getBoundingClientRect().top>=el.closest('.guide-body').getBoundingClientRect().top));
      await guide.locator('#guide-next').click();
      assert.match(await guide.locator('#guide-counter').innerText(),/^2 /);
      await guide.locator('#guide-prev').click();
      assert.match(await guide.locator('#guide-counter').innerText(),/^1 /);
      await term.press('Enter');await term.press('Shift+Enter');
      for(const [query,expected] of [['失败fuuu','失败 FUUU'],['１２x１４','12 × 14'],['模板id','模板 ID'],['A种类','A 种类'],['0-15','0-15'],['塔占比下限','塔占比下限'],['塔占比上限','塔占比上限']]){
        await term.fill(query);
        assert.equal(await currentHit().innerText(),expected);
        assert.ok(await currentHit().isVisible());
      }
      await term.fill('<img>');assert.equal(await body.locator('mark,img').count(),0);
      await term.fill('zzzzxxx');assert.match(await body.innerText(),/没有找到/);
      await term.fill('');await guide.locator('[data-section=trouble]').click();assert.equal(await active(),'trouble');
      await guide.locator('#guide-close').click();
      for(const [id,centerParam,expected] of [
        ['originalCenter',{},'向下'],['independentCenter',{centerTowerDirection:null},'自动选择']
      ]){
        jobs.push({...job,id,params:{towerRegions:['top','center'],towerDirection:2,...centerParam}});
        await page.goto('http://batch.test/#review/'+id);
        await page.reload();
        await page.locator('[data-plan-for="'+id+'"]').click();
        const detail=page.locator('.plan-readout');
        assert.equal(await detail.getByText('中心塔展开方向',{exact:true}).locator('+ dd').innerText(),expected);
        assert.equal(await detail.getByText('外围塔展开方向',{exact:true}).locator('+ dd').innerText(),'向下');
        await page.locator('#edit-plan').click();
        const req=page.waitForRequest(r=>r.url().endsWith('/api/preflight'));
        await page.locator('[data-action=preflight]').click();
        const restored=(await req).postDataJSON().params;
        assert.equal(restored.centerTowerDirection,centerParam.centerTowerDirection);
        assert.equal(restored.towerDirection,2);
      }
      await page.locator('[data-mode=C]').click();
      await checkSteps(scratch,'config');
      assert.deepEqual(await steps.evaluateAll(els=>els.map(el=>el.disabled)),[false,true,true]);
      await page.locator('#policy-towerRatio').selectOption('bounds');
      await page.locator('[data-option=towerRatioMin]').fill('80');
      await page.locator('[data-option=towerRatioMax]').fill('10');
      const lastCheck=request;
      await page.locator('[data-action=preflight]').click();
      await page.locator('#feedback.error').filter({hasText:'塔占比区间的上限必须大于下限。'}).waitFor();
      assert.equal(request,lastCheck);
      await page.locator('[data-action=back-entry]').click();
      assert.equal(await page.locator('#policy-towerRatio').inputValue(),'auto');
      assert.equal(await page.locator('#feedback').textContent(),'');
      await page.locator('[data-option=count]').fill('9');
      await page.locator('[data-action=preflight]').click();
      await page.locator('[data-preflight-status].error-text').filter({hasText:'方案冲突'}).waitFor();
      const oldCheck=delayNext();
      await page.locator('[data-action=preflight]').click();await oldCheck.started;
      await page.locator('[data-action=back-entry]').click();
      assert.equal(await page.locator('[data-option=count]').inputValue(),'12');
      assert.equal(await page.locator('[data-preflight-status]').textContent(),'已配置');
      assert.equal(await page.locator('#feedback').textContent(),'');
      const oldResponse=page.waitForResponse(r=>r.url().endsWith('/api/preflight'));
      oldCheck.release();await (await oldResponse).finished();
      assert.equal(await page.locator('[data-preflight-status]').textContent(),'已配置');
      assert.equal(await page.locator('#feedback').textContent(),'');
      const superseded=delayNext();
      await page.locator('[data-action=generate]').click();await superseded.started;
      await page.locator('[data-option=count]').fill('2');
      await page.locator('[data-action=preflight]').click();
      await page.getByText('参数检查通过。',{exact:true}).waitFor();
      const supersededResponse=page.waitForResponse(r=>r.url().endsWith('/api/preflight'));
      superseded.release();await (await supersededResponse).finished();
      await page.waitForFunction(()=>!document.querySelector('#generate')?.disabled);
      assert.equal(submissions.length,4);
      const abandoned=delayNext(),countBefore=submissions.length,nextJob='round'+jobs.length;
      await page.locator('[data-action=generate]').click();await abandoned.started;
      await page.locator('[data-nav=settings]').click();
      await page.locator('[data-mode=C]').click();
      const abandonedResponse=page.waitForResponse(r=>r.url().endsWith('/api/preflight'));
      abandoned.release();await (await abandonedResponse).finished();
      const fresh=delayNext(),submitted=delayNext('jobs');
      await page.locator('[data-option=count]').fill('4');
      await page.locator('[data-action=generate]').click();
      assert.equal((await fresh.started).count,4);
      await page.locator('[data-option=count]').fill('5');
      fresh.release();
      assert.equal((await submitted.started).count,5);
      const preflightButton=page.locator('[data-action=preflight]');
      assert.equal(await preflightButton.isDisabled(),true);
      await page.locator('[data-mode=C][aria-current=page]').click();
      await page.locator('[data-step=config]').click();
      await page.locator('[data-region=center]').click();
      assert.equal(await preflightButton.isDisabled(),true);
      assert.equal(await page.locator('#generate').isDisabled(),true);
      await preflightButton.evaluate(button=>button.click());
      await page.locator('#generate').evaluate(button=>button.click());
      submitted.release();
      await page.waitForURL('**/#review/'+nextJob);
      assert.equal(submissions.length,countBefore+1);
      assert.equal(submissions.at(-1).count,5);
      await page.locator('[data-mode=C]').click();
      await page.locator('#reset-task').click();
      failNextCreate=true;
      await page.locator('#generate').click();
      await page.getByText('本次创建失败',{exact:true}).waitFor();
      assert.equal(await preflightButton.isEnabled(),true);
      assert.equal(await page.locator('#generate').isEnabled(),true);
      const leaving=delayNext('jobs');
      await page.locator('#generate').click();
      assert.deepEqual(await leaving.started,failedSubmission);
      await page.locator('[data-nav=settings]').click();
      await page.locator('[data-mode=C]').click();
      assert.equal(await page.locator('#generate').isDisabled(),true);
      assert.equal(await preflightButton.isDisabled(),true);
      const otherJob='round'+jobs.length;
      await page.locator('[data-action=back-entry]').click();
      await page.locator('#generate').click();
      await page.waitForURL('**/#review/'+otherJob);
      const stateAfterOlderReceipt=page.waitForResponse(r=>new URL(r.url()).pathname==='/api/state');
      leaving.release();await (await stateAfterOlderReceipt).finished();
      assert.equal(new URL(page.url()).hash,'#review/'+otherJob);
      {
        await page.locator('[data-mode=A]').click();
        await page.locator('#source-ids').fill('earlier');
        const importing=delayNext('import');
        await page.locator('#import-button').click();
        assert.deepEqual((await importing.started).ids,['earlier']);
        await page.locator('[data-mode=D]').click();
        await page.locator('[data-mode=A]').click();
        assert.ok(await page.locator('#import-button').isDisabled());
        importing.release();
        await page.waitForURL('**/#config/A');
        await page.locator('#feedback').getByText('已导入 1 个模板',{exact:true}).waitFor();
        await page.locator('[data-action=back-entry]').click();
        assert.equal(await page.locator('.previous-sources').count(),0);
        await page.locator('#source-ids').fill('backgroundOK missingID sameBoard');
        const background=delayNext('import');
        await page.locator('#import-button').click();
        await background.started;
        await page.locator('[data-mode=D]').click();
        const refreshed=page.waitForResponse(async r=>r.url().includes('/api/state')&&
          (await r.json()).sources?.some(source=>source.name==='backgroundOK'));
        background.release();
        await refreshed;
        assert.match(new URL(page.url()).hash,/D$/);
        await page.locator('[data-mode=A]').click();
        await page.waitForURL('**/#config/A');
        const summary=page.getByRole('region',{name:'本次导入'});
        await summary.getByText('成功 1 份 · 合并重复 1 份 · 失败 1 份',{exact:true}).waitFor();
        await summary.getByText(/查看合并明细/).click();
        await summary.getByText(/ID 不同，牌面内容相同/).waitFor();
        await summary.getByText(/查看失败项/).click();
        await summary.getByText('missingID',{exact:true}).waitFor();
        await summary.getByText(/仓库未找到该模板/).waitFor();
        await page.reload();
        await summary.getByText('成功 1 份 · 合并重复 1 份 · 失败 1 份',{exact:true}).waitFor();
        await summary.getByText(/查看合并明细/).click();
        await summary.getByText('sameBoard',{exact:true}).waitFor();
        await summary.getByText(/查看失败项/).click();
        await summary.getByText('missingID',{exact:true}).waitFor();
        await page.locator('[data-action=back-entry]').click();
        await page.locator('[data-import-tab=files]').click();
        await page.locator('#source-files').evaluate(input=>{
          const transfer=new DataTransfer(),blob=new Blob([new Uint8Array(1024*1024)]);
          for(let i=0;i<24;i++)transfer.items.add(new File([blob],i+'_m.bytes'));
          input.files=transfer.files;
          input.dispatchEvent(new Event('change',{bubbles:true}));
        });
        await page.locator('#import-button').click();
        await page.getByText(/请求超过 32 MiB/).waitFor();
        const names=Array.from({length:87},(_,index)=>'upload'+(index+1));
        await page.locator('#source-files').setInputFiles(names.map(name=>({
          name:name+'_m.bytes',mimeType:'application/octet-stream',buffer:Buffer.from('test')
        })));
        await page.locator('#import-button').click();
        await page.waitForURL('**/#config/A');
        const list=page.locator('.config-source-list');
        assert.equal(await list.locator('tbody tr').count(),87);
        await page.locator('#feedback').filter({hasText:'已按本次导入回执恢复清单'}).waitFor();
        await summary.getByText('成功 87 份 · 合并重复 0 份 · 失败 0 份',{exact:true}).waitFor();
        assert.equal(await summary.locator('summary').count(),0);
        assert.equal(await list.locator('tbody tr').filter({hasText:'earlier'}).count(),0);
        assert.ok(await list.evaluate(el=>el.clientHeight>=245));
        const row=list.locator('[data-source-row=s_upload45]');
        await row.scrollIntoViewIfNeeded();
        const before=await list.evaluate(el=>el.scrollTop);
        await row.locator('[data-config-source]').click();
        await page.locator('.chosen-row').filter({hasText:'upload45'}).waitFor();
        assert.equal(await page.locator('.source-preview').count(),0);
        await row.locator('[data-individual]').click();
        const scopeHeader=page.locator('.scope-heading');
        assert.equal(await scopeHeader.locator('.scope-badge').innerText(),'upload45');
        await page.locator('[data-action=batch-scope]').click();
        assert.equal(await scopeHeader.locator('button').innerText(),'仅改 upload45');
        assert.equal(await scopeHeader.locator('.scope-badge').innerText(),'87 个模板');
        assert.ok(await scopeHeader.evaluate(el=>el.scrollWidth<=el.clientWidth));
        assert.equal(await list.evaluate(el=>el.scrollTop),before);
        if(viewport.width>=1280){
          assert.equal(await page.locator('.method-row').count(),0);
          const ends=await page.locator('.source-matrix,#params-panel').evaluateAll(nodes=>nodes.map(el=>el.getBoundingClientRect().bottom));
          assert.ok(Math.abs(ends[0]-ends[1])<=1,JSON.stringify(ends));
          await page.locator('[data-tower-kind=reduce]').waitFor();
        }
        await page.locator('[data-option=count]').fill('17');
        for(const entry of ['B','C','D']){
          if(entry==='B'){
            await page.locator('[data-action=back-entry]').click();
            const buttons=await page.locator('.method-row button').evaluateAll(nodes=>nodes.map(el=>el.getBoundingClientRect().toJSON()));
            assert.equal(buttons.length,3);
            assert.ok(buttons.every(b=>Math.abs(b.width-buttons[0].width)<1 && b.top===buttons[0].top));
            if(process.env.REVIEW_DIR)await page.screenshot({path:path.join(process.env.REVIEW_DIR,'methods.png')});
            await page.locator('[data-method=global]').click();
            await page.locator('[data-action=reuse]').click();
            await page.waitForURL('**/#config/B');
            await page.locator('[data-action=back-entry]').click();
            await page.locator('[data-method=reduce]').click();
            await page.locator('[data-action=reuse]').click();
          }else{
            await page.locator('[data-mode='+entry+']').click();
            await page.locator('[data-mode=A]').click();
          }
          await page.waitForURL('**/#config/A');
          assert.equal(await page.locator('[data-option=count]').inputValue(),'17');
          assert.equal(await row.evaluate(el=>el.classList.contains('chosen-row')),true);
          assert.equal(await list.evaluate(el=>el.scrollTop),before);
        }
        const payload=page.waitForRequest(r=>r.url().endsWith('/api/preflight'));
        await page.locator('[data-action=preflight]').click();
        assert.deepEqual((await payload).postDataJSON().sourceIds,names.map(name=>'s_'+name));
        await page.locator('[data-action=back-entry]').click();
        await page.locator('[data-method=global]').click();
        await page.locator('[data-action=reuse]').click();
        // Rebuild before the browser delivers the asynchronous details toggle event.
        await page.locator('[data-advanced]').evaluate(panel=>{
          panel.querySelector('summary').click();
          const style=panel.querySelector('[data-option=normalStyle]');
          style.value='groups';
          style.dispatchEvent(new Event('change',{bubbles:true}));
        });
        assert.ok(await page.locator('[data-advanced]').evaluate(panel=>panel.open));
        await page.selectOption('[data-option=normalStyle]','auto');
        assert.equal(await page.locator('[data-option=symmetry] option[value=both]').count(),1);
        const formation=page.locator('.formation');
        assert.equal(await formation.locator('.shape-picker svg').count(),5);
        assert.equal(await formation.locator('#tower-outside-normal').count(),1);
        await formation.locator('input[value=waist]').check();
        const style=formation.locator('[data-option=normalStyle]');
        await style.selectOption('groups');
        assert.equal(await formation.locator('.shape-picker').count(),0);
        const area=formation.locator('#policy-baseArea');
        await area.selectOption('keep');
        assert.equal(await formation.locator('.base-area-rule .rule-values').innerText(),'');
        for(const [policy,n] of [['fixed',1],['random',2]]){
          await area.selectOption(policy);
          const controls=await formation.locator('.base-area-rule :is(select,input)').evaluateAll(els=>els.map(e=>e.getBoundingClientRect().toJSON()));
          assert.equal(controls.length,n+1);
          assert.ok(controls.every((b,i)=>b.top===controls[0].top&&b.height===controls[0].height&&(!i||b.left>controls[i-1].right)));
        }
        await formation.locator('[data-option=groupBudget]').selectOption('fixed');
        const rows=await formation.locator('.field :is(select,input),.region-grid').evaluateAll(nodes=>nodes.map(el=>el.getBoundingClientRect().toJSON()));
        assert.ok(rows.length>=10&&rows.every((r,i)=>Math.abs(r.left-rows[0].left)<=1&&Math.abs(r.right-rows[0].right)<=1&&(!i||r.top>rows[i-1].bottom)),JSON.stringify(rows));
        assert.ok(await formation.evaluate(el=>el.scrollWidth-el.clientWidth<=1));
        await style.selectOption('auto');
        assert.equal(await formation.locator('input[value=waist]').isChecked(),true);
        await page.locator('[data-action=back-entry]').click();
        await page.locator('[data-method=reduce]').click();
        await page.locator('[data-action=reuse]').click();
        const foreignJobs=['C','D'].map(mode=>({...job,id:'isolated'+mode,mode,retainedFrom:null,
          candidates:[{id:'choice'+mode,name:'isolated'+mode,sourceId:mode==='D'?'src':null,metrics},
            ...(mode==='D'?[{id:'duplicateD',name:'duplicateD',sourceId:'src',metrics:{...metrics,deliveredDuplicate:'previousDelivery'}}]:[])]}));
        const positions={...job,id:'positionC',mode:'C',retainedFrom:null,candidates:Array.from({length:8},(_,i)=>
          ({id:'position'+i,name:'position'+i,sourceId:i<4?'src':'s_earlier',metrics}))};
        jobs.unshift(...foreignJobs,positions);
        await page.reload();
        await page.locator('[data-mode=A][aria-current=page]').waitFor();
        assert.equal(await row.evaluate(el=>el.classList.contains('chosen-row')),true);
        assert.equal(await page.locator('.sidebar [data-nav=review]').count(),0);
        await page.goto('http://batch.test/#review/isolatedD');
        await page.getByRole('button',{name:/已有相同成品/}).hover();
        await page.getByRole('tooltip').getByText(/previousDelivery/).waitFor();
        assert.equal(await page.locator('[data-download=duplicateD]').isDisabled(),true);
        await page.getByRole('button',{name:'仅全选推荐方案'}).click();
        await page.locator('#export-files').getByText(/choiceD_m.bytes/).waitFor();
        assert.deepEqual(exportIds,['choiceD']);
        await page.goto('http://batch.test/#review/isolatedC');
        assert.equal(await page.locator('[data-filter=job] option[value=isolatedD]').count(),0);
        assert.equal(await page.locator('.view-review .outcomes').count(),0);
        await checkSteps(scratch,'progress');
        const exportStep=page.locator('.step-rail [data-step=export]');
        const pickC=page.locator('[data-export-pick=choiceC]');
        assert.ok(await exportStep.isDisabled());
        await pickC.click();
        assert.ok(await exportStep.isEnabled());
        await pickC.click();
        assert.ok(await exportStep.isDisabled());
        await pickC.click();
        await exportStep.click();
        await page.waitForURL('**/#export/isolatedC');
        await page.locator('#export-files').getByText(/choiceC_m.bytes/).waitFor();
        await checkSteps(scratch,'export');
        assert.deepEqual(exportIds,['choiceC']);
        assert.equal(await page.locator('[data-export-check=choiceD]').count(),0);
        await page.locator('[data-mode=D]').click();
        await page.waitForURL('**/#review/isolatedD');
        assert.equal(await page.locator('[data-export-check=choiceD]').isChecked(),true);
        await page.locator('#export-files').getByText(/choiceD_m.bytes/).waitFor();
        assert.deepEqual(exportIds,['choiceD']);
        await page.locator('[data-mode=C]').click();
        await page.waitForURL('**/#export/isolatedC');
        await page.getByRole('button',{name:'返回候选',exact:true}).click();
        await page.waitForURL('**/#review/isolatedC');
        await page.locator('[data-filter=job]').selectOption('positionC');
        await page.locator('[data-filter=name]').fill('position');
        await page.locator('[data-review-filters] summary').click();
        await page.locator('[data-filter=minCount]').fill('10');
        await page.locator('[data-group="positionC/s_earlier"]').click();
        await page.locator('[data-page="1"]').click();
        const scroll=await page.evaluate(()=>{window.scrollTo(0,320);return window.scrollY;});
        if(viewport.width<700)assert.ok(scroll>0);
        await page.locator('[data-mode=D]').evaluate(el=>el.click());
        await page.locator('[data-mode=C]').evaluate(el=>el.click());
        await page.waitForURL('**/#review/positionC');
        assert.equal(await page.locator('[data-filter=name]').inputValue(),'position');
        assert.equal(await page.locator('[data-filter=minCount]').inputValue(),'10');
        assert.match(await page.locator('.group-tabs .selected').innerText(),/earlier/);
        assert.match(await page.locator('.pager').innerText(),/2 \/ 2/);
        assert.equal(await page.evaluate(()=>window.scrollY),scroll);
        await page.locator('[data-filter=job]').selectOption('isolatedC');
        assert.equal(await page.locator('[data-filter=name]').inputValue(),'');
        await page.locator('[data-filter=job]').selectOption('positionC');
        assert.equal(await page.locator('[data-filter=name]').inputValue(),'position');
        assert.match(await page.locator('.pager').innerText(),/2 \/ 2/);
      }
      // Let both queue polling loops update while the user is looking at a scrolled table.
      await page.goto('http://batch.test/#jobs');
      await page.locator('[data-lab-job=sim0]').first().waitFor();
      // Queue filters must stay in one row even when the editor uses two options.
      const checkFilters=async()=>{
        const filters=await page.locator('[data-queue-filter]').evaluateAll(nodes=>nodes.map(el=>{
          const {x,y,width,height}=el.getBoundingClientRect();
          return {x,y,width,height,clipped:el.scrollWidth>el.clientWidth+1};
        }));
        assert.equal(filters.length,5);
        const first=filters[0];
        assert.ok(filters.every((b,i)=>b.y===first.y&&b.height===first.height&&Math.abs(b.width-first.width)<1&&
          !b.clipped&&(!i||b.x>=filters[i-1].x+filters[i-1].width)),JSON.stringify(filters));
        const status=await page.locator('#queue-status').boundingBox();
        const width=page.viewportSize().width;
        if(width>=1024){
          assert.ok(Math.abs(status.y+status.height/2-first.y-first.height/2)<1);
          assert.ok(first.x>=0&&filters.at(-1).x+filters.at(-1).width<status.x);
        }
        assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
      };
      await checkFilters();
      if(viewport.width>=1024){
        for(const width of [1920,1440,1024]){
          await page.setViewportSize({width,height:viewport.height});
          await checkFilters();
        }
        await page.setViewportSize(viewport);
      }
      const filter=key=>page.locator(`[data-queue-filter="${key}"]`);
      for(const key of ['target','rule','simulation','generate','']){
        await filter(key).click();
        assert.equal(await page.locator('[data-queue-filter][aria-pressed=true]').getAttribute('data-queue-filter'),key);
        assert.equal(await page.locator('.job-layout').count(),Number(!key||key==='generate'));
        assert.equal(await page.locator('#lab-jobs .queue-table').count(),Number(!key||key==='simulation'));
        await checkFilters();
      }
      const status=page.locator('#queue-status');
      await status.selectOption('completed');
      assert.equal(await page.locator('#lab-jobs .queue-table').count(),0);
      assert.ok(await page.locator('.job-layout [data-progress]').count());
      await status.selectOption('');
      await page.locator('[data-lab-job=sim0]').first().waitFor();
      const columns=await page.locator('.queue-table').evaluateAll(tables=>tables.map(t=>
        [...t.rows[0].cells].map(cell=>[cell.getBoundingClientRect().x,cell.getBoundingClientRect().width])));
      assert.equal(columns.length,2);
      assert.equal(columns[0].length,6);
      assert.deepEqual(columns[0],columns[1]);
      const queuePosition=init=>page.evaluate(init=>{
        const filters=document.querySelector('.queue-filters');
        const lab=document.querySelector('#lab-jobs .table-wrap'),list=document.querySelector('.job-layout');
        if(init){
          list.querySelector('[data-progress]').focus({preventScroll:true});
          filters.scrollLeft=90;lab.scrollTo(110,220);list.scrollLeft=140;window.scrollTo(0,200);
        }
        return [lab.scrollLeft,lab.scrollTop,list.scrollLeft,scrollY,document.activeElement.dataset.progress,filters.scrollLeft];
      },init);
      const beforePoll=await queuePosition(true);
      assert.ok(beforePoll[1]>0&&beforePoll[3]>0&&beforePoll[4]);
      if(viewport.width<700)assert.ok(beforePoll[0]>0&&beforePoll[5]>0);
      queueDone=2;
      jobs.push({...job,id:'poll_update',candidates:[]});
      await page.locator('[data-progress="poll_update"]').waitFor();
      await page.waitForFunction(()=>document.querySelector('#lab-jobs')?.innerText.includes('2 / 99'));
      assert.deepEqual(await queuePosition(false),beforePoll);
      await checkFilters();
      assert.deepEqual(errors,[]);
      console.log(viewport.width+'px · 参数恢复、候选保留与跨轮导出、重建、建批回执防重和本地预检提示清除通过');
      await page.close();
    }
  }finally{await browser.close();}
}
run().catch(err=>{console.error(err);process.exitCode=1;});
