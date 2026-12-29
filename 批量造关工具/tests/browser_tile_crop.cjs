// Use real imports, the worker, the manual editor and a decoded download in an isolated profile.
const assert=require('node:assert/strict');
const fs=require('node:fs/promises');
const os=require('node:os');
const path=require('node:path');
const {spawn,execFileSync}=require('node:child_process');
const {once}=require('node:events');
const {chromium}=require(process.env.PLAYWRIGHT_PATH||'playwright');
const root=path.resolve(__dirname,'..'),python=process.env.PYTHON||'python3';
const env={...process.env,PYTHONPATH:path.join(root,'scripts'),PYTHONDONTWRITEBYTECODE:'1'};

async function run(){
  const profile=await fs.mkdtemp(path.join(os.tmpdir(),'levelmaker-crop-'));
  let browser,server;
  try{
    const legacy=JSON.parse(execFileSync(python,['-c',`
import json,pathlib,sys
from board_codec import encode
from batch_store import Store, produce
sys.path.insert(0,str(pathlib.Path.cwd()/'tests'))
from crop_plan_fixtures import n6244, xkd061
for fixture in (n6244,xkd061):
    (pathlib.Path(sys.argv[1])/(fixture.__name__+'_m.bytes')).write_bytes(fixture())
only_clip=dict(tiles=[dict(x=x,y=y,z=0,tile_id=-10) for x,y in [(2,5),(4,5),(6,5),(8,5),(14,5),(8,17)]],towers=[])
(pathlib.Path(sys.argv[1])/'onlyClip_m.bytes').write_bytes(encode(only_clip,'onlyClip'))
manual_clip=dict(tiles=[dict(x=x,y=5,z=0,tile_id=10000 if x==2 else -10) for x in (2,4,6,8)],towers=[])
(pathlib.Path(sys.argv[1])/'manualClip_m.bytes').write_bytes(encode(manual_clip,'manualClip'))
valid_clip=dict(tiles=[dict(x=x,y=5,z=z,tile_id=k) for x,z,k in
    [(2,0,-10),(3,1,-11),(7,0,-10),(7,1,-10)]],towers=[])
(pathlib.Path(sys.argv[1])/'validClip_m.bytes').write_bytes(encode(valid_clip,'validClip'))
for name,points in {
    'rotate15':[(0,1),(12,1),(0,11),(12,11),(6,7),(8,7)],
    'rotateTrim':[(0,0),(0,2),(0,4),(12,0),(12,2),(12,4),(3,18),(7,18),(10,18)],
    'skipTower':[(4,2),(4,6),(4,8)],
    'trimOne':[(0,0),(12,16),(4,5),(6,5),(8,5),(10,5)]
}.items():
    board={'tiles':[dict(x=x,y=y,z=0,tile_id=-10) for x,y in points],'towers':[]}
    if name=='skipTower':
        board['towers']=[dict(x=4,y=8,direction=2)]
        board['tiles'].extend(dict(x=4,y=8,z=z,tile_id=-10) for z in [1,2,3])
    if name=='rotate15':
        board['tiles'].extend(dict(x=x,y=y,z=1,tile_id=-10) for x,y in [(6,7),(4,4),(10,10)])
    if name=='trimOne':
        board['tiles'][-1].update(x=8,y=5,z=1)
    (pathlib.Path(sys.argv[1])/(name+'_m.bytes')).write_bytes(encode(board,name))
    if name=='skipTower':
        (pathlib.Path(sys.argv[1])/'alias_m.bytes').write_bytes(encode(board,'towerAlias'))
        (pathlib.Path(sys.argv[1])/'copy_m.bytes').write_bytes(encode(board,name))
for name,extra in [('repeatLeft',(0,18)),('repeatRight',(14,18))]:
    points=[(x,y) for x in range(2,13,2) for y in range(2,13,2)]+[extra]
    board={'tiles':[dict(x=x,y=y,z=0,tile_id=-10) for x,y in points],'towers':[]}
    (pathlib.Path(sys.argv[1])/(name+'_m.bytes')).write_bytes(encode(board,name))
fit=[(x,y) for x in range(2,13,2) for y in range(3,14,2)]
for name,points in [('wideCollision',fit+[(0,18)]),('fitCollision',fit),('safeSeparate',[(3,10),(5,10),(7,10)])]:
    board={'tiles':[dict(x=x,y=y,z=0,tile_id=-10) for x,y in points],'towers':[]}
    (pathlib.Path(sys.argv[1])/(name+'_m.bytes')).write_bytes(encode(board,name))
cover_points=[(2,2,0),(2,2,1),(5,5,0),(11,5,0),(5,11,0),(11,11,0),(8,7,0),
              (6,6,1),(10,6,1),(6,10,1),(10,10,1),(7,7,2),(9,7,2),(7,9,2),(9,9,2)]
for name,tiles in {
    'fixCover':[(*point,-10) for point in cover_points],
    'protectedCover':[(2,2,0,10000),(2,2,1,10000),(5,3,0,-10)],
    'alreadyClean':[(4,9,0,-10),(6,9,0,-10),(8,9,0,-10)],
}.items():
    board={'tiles':[dict(x=x,y=y,z=z,tile_id=k) for x,y,z,k in tiles],'towers':[]}
    (pathlib.Path(sys.argv[1])/(name+'_m.bytes')).write_bytes(encode(board,name))
store=Store(pathlib.Path(sys.argv[1]))
raw=encode({'tiles':[dict(x=x,y=5,z=0,tile_id=-10) for x in (2,8,12)],'towers':[]},'old14')
source=store.import_one(raw)['id']
job=store.create_job(dict(mode='D',sourceIds=[source]))['id']
slot,args=store.reserve()
store.finish(slot,args,produce(*args),None)
candidate,=store.state()['jobs'][0]['candidates']
board=store.board(candidate['id'])
max(board['tiles'],key=lambda t:t['x'])['x']+=2
metrics=candidate['metrics']
metrics['crop']['after']=[14,2]
metrics['crop'].pop('scale',None)
metrics['deliveryErrors']=[]
with store.db:
    store.db.execute('UPDATE candidates SET board=?,metrics=? WHERE id=?',(json.dumps(board),json.dumps(metrics),candidate['id']))
    store.db.execute('PRAGMA user_version=3')
protected=store.import_one(encode({'tiles':[dict(x=x,y=7,z=0,tile_id=k) for x,k in
    [(1,10000),(12,10000),(5,-10)]],'towers':[]},'lockedWidth'))['id']
manual_job=store.create_job(dict(mode='D',sourceIds=[protected]))['id']
slot,args=store.reserve()
store.finish(slot,args,None,'保留特殊牌或扩展字段的原始位置、方向后，无法满足宽高与向下塔限制')
store.db.close()
print(json.dumps(dict(job=job,id=candidate['id'],manualJob=manual_job)))
`,profile],{env,encoding:'utf8'}));
    server=spawn(python,['-Bu','scripts/server.py','--data',profile],{cwd:root,env,stdio:['ignore','pipe','inherit']});
    const base=await new Promise((resolve,reject)=>{
      server.stdout.once('data',b=>resolve(String(b).trim()));server.once('error',reject);server.once('exit',c=>reject(Error('server exit '+c)));
    });
    browser=await chromium.launch({executablePath:process.env.CHROME_PATH,headless:true});
    const page=await browser.newPage({viewport:{width:1366,height:900},acceptDownloads:true});
    page.setDefaultTimeout(15000);
    const errors=[];page.on('pageerror',e=>errors.push(String(e)));
    const state=async()=> (await page.request.get(base+'api/state')).json();
    await page.goto(base+'#review/'+legacy.job);
    const oldRow=page.locator('.crop-results tbody tr').filter({has:page.locator('[data-export-check="'+legacy.id+'"]')});
    await oldRow.waitFor();
    assert.ok(await oldRow.getByRole('checkbox').isDisabled());
    assert.match(await oldRow.locator('[data-crop-summary]').innerText(),/参考目标列数 14/);
    assert.match(await oldRow.locator('[data-crop-summary]').innerText(),/1(?:\.0+)?×/);
    assert.match(await oldRow.locator('.crop-tags').innerText(),/不可导出/);
    await page.locator('#reset-task').click();
    await page.waitForURL('**/#import/D');
    await page.locator('[data-import-tab=files]').click();
    await page.locator('#source-files').setInputFiles(['rotate15','rotateTrim','trimOne','skipTower','alias','copy'].map(n=>path.join(profile,n+'_m.bytes')));
    await page.locator('#import-button').click();
    await page.waitForURL('**/#config/D');
    const choices=page.locator('.crop-source-table');
    assert.equal(await choices.locator('tbody tr').count(),4);
    const skipRow=choices.getByRole('row').filter({has:page.getByRole('rowheader',{name:'skipTower',exact:true})});
    const receipt=page.getByRole('region',{name:'本次导入'});
    await receipt.getByText(/查看合并明细/).click();
    assert.match(await receipt.innerText(),/towerAlias.*alias_m.bytes.*skipTower.*ID 不同，牌面内容相同/);
    assert.match(await receipt.innerText(),/skipTower.*copy_m.bytes.*skipTower.*ID 和牌面内容均相同/);
    const search=page.getByRole('searchbox',{name:'搜索模板 ID'});
    await search.fill(' TOWERALIAS ');
    await skipRow.waitFor();
    assert.equal(await choices.locator('tbody tr:visible').count(),1);
    await page.locator('#process-all').uncheck();
    assert.equal(await page.locator('#process-count').innerText(),'3');
    await search.fill('no-such-id');
    await page.getByText(/未找到匹配模板/).waitFor();
    assert.ok(await page.locator('#process-all').isDisabled());
    await search.fill('rotate');
    assert.equal(await choices.locator('tbody tr:visible').count(),2);
    assert.ok(await page.locator('#process-all').isChecked());
    await search.fill('');
    assert.equal(await choices.locator('tbody tr:visible').count(),4);
    assert.ok(!(await skipRow.getByRole('checkbox').isChecked()));
    await skipRow.getByRole('checkbox').check();
    await choices.getByRole('columnheader',{name:'原外沿宽 × 高（间隔）'}).waitFor();
    await skipRow.getByText('2 × 8.6',{exact:true}).waitFor();
    assert.equal(await page.locator('#crop-columns').count(),0);
    assert.ok((await skipRow.locator('canvas').boundingBox()).width>=80);
    await page.locator('#process-all').uncheck();
    assert.ok(await page.locator('#generate').isDisabled());
    await page.locator('#process-all').check();
    const skip=skipRow.getByRole('checkbox');
    const excluded=await skip.getAttribute('data-process-source');
    await skip.uncheck();
    await page.reload();
    await choices.waitFor();
    assert.equal(await skip.isChecked(),false);
    assert.equal(await page.locator('#process-count').innerText(),'3');
    assert.ok(await page.locator('#process-all').evaluate(el=>el.indeterminate));
    const modal=page.locator('#board-dialog');
    await page.getByRole('button',{name:'预览 rotate15',exact:true}).click();
    const preview=modal.locator('canvas[data-compare]');
    await preview.waitFor();
    assert.match(await modal.locator('.compare-grid article > small').innerText(),/整副牌 14 × 12 个间隔/);
    await modal.getByRole('button',{name:'定位全遮盖（2）'}).click();
    assert.match(await modal.locator('.be-located').innerText(),/第 1 层 \(6, 7\) · 1 \/ 2/);
    await modal.getByRole('button',{name:'定位全遮盖（2）'}).click();
    assert.equal(await modal.locator('#compare-layer').inputValue(),'1');
    assert.match(await modal.locator('.be-located').innerText(),/第 2 层 \(6, 7\) · 2 \/ 2/);
    await modal.getByRole('button',{name:'定位悬空（2）'}).click();
    assert.match(await modal.locator('.be-located').innerText(),/第 2 层 \(4, 4\) · 1 \/ 2/);
    const slider=modal.getByRole('slider',{name:'显示层'});
    const onlyLayer=modal.getByRole('checkbox',{name:'仅看当前层'});
    assert.equal(await slider.getAttribute('aria-valuetext'),'2 层');
    await onlyLayer.check();
    await modal.getByRole('button',{name:'上一层'}).click();
    assert.equal(await slider.inputValue(),'0');
    await modal.getByRole('button',{name:'下一层'}).click();
    assert.ok(await modal.getByRole('button',{name:'下一层'}).isDisabled());
    await slider.fill('0');
    assert.equal(await slider.getAttribute('aria-valuetext'),'1 层');
    await modal.getByRole('button',{name:'无限制'}).click();
    assert.ok(await onlyLayer.isDisabled());
    assert.equal(await onlyLayer.isChecked(),false);
    assert.equal(await slider.getAttribute('aria-valuetext'),'全部层');
    assert.equal(await modal.locator('.be-located').innerText(),'');
    assert.ok((await modal.boundingBox()).width<=650);
    assert.ok((await preview.boundingBox()).width>=480);
    await modal.locator('#compare-width').selectOption({label:'放大'});
    assert.ok((await preview.boundingBox()).width>=580);
    await page.setViewportSize({width:390,height:795});
    const mobileBox=await modal.boundingBox(),mobileCanvas=await preview.boundingBox();
    assert.ok(mobileBox.x>=0&&mobileBox.x+mobileBox.width<=390);
    assert.ok(mobileCanvas.width>=300&&mobileCanvas.x+mobileCanvas.width<=mobileBox.x+mobileBox.width);
    assert.ok(await modal.evaluate(el=>el.scrollWidth<=el.clientWidth));
    await modal.getByRole('button',{name:'关闭'}).click();
    await page.setViewportSize({width:1366,height:900});
    const req=page.waitForRequest(r=>r.method()==='POST'&&r.url().endsWith('/api/jobs'));
    await page.locator('#generate').click();
    const submitted=(await req).postDataJSON();
    assert.deepEqual(submitted.params,{});
    assert.equal(submitted.mode,'D');assert.equal(submitted.count,1);assert.equal(submitted.sourceIds.length,3);assert.ok(!submitted.sourceIds.includes(excluded));
    await page.waitForURL('**/#review/*');
    let snapshot=await state();
    const jobId=snapshot.jobs[0].id;
    const sourceId=name=>snapshot.sources.find(s=>s.name===name).id;
    const jobs=()=>snapshot.jobs.find(j=>j.id===jobId);
    const item=name=>jobs().candidates.find(c=>c.sourceId===sourceId(name));
    assert.equal(jobs().candidates.length,4);
    assert.equal(item('rotate15').metrics.crop.removed,0);
    assert.equal(item('rotate15').metrics.crop.rotation,90);
    assert.deepEqual(item('rotate15').metrics.crop.before,[14,12]);
    assert.deepEqual(item('rotate15').metrics.crop.after,[12,14]);
    assert.equal(item('rotate15').metrics.crop.targetColumns,null);
    const table=page.locator('.crop-results');
    const row=id=>table.locator('tbody tr').filter({has:page.locator('[data-export-check="'+id+'"],[data-crop-pick="'+id+'"]')});
    async function checkRowOrder(){
      assert.deepEqual(await table.locator('tbody [data-preview]').evaluateAll(nodes=>nodes.map(el=>el.dataset.preview)),submitted.sourceIds.flatMap(id=>id===sourceId('trimOne')?[id,id]:[id]));
    }
    async function checkValidation(scope,candidate,openWith){
      const {deliveryErrors,structureWarnings}=candidate.metrics;
      const issues=[...new Set([...deliveryErrors,...structureWarnings])];
      const badges=scope.locator('.crop-tags .status'),first=badges.first();
      assert.equal(await first.innerText(),deliveryErrors.length?'待编辑 · 暂不可导出':'可导出');
      const colors=await badges.evaluateAll(nodes=>nodes.map(node=>getComputedStyle(node).color));
      assert.equal(colors[0],deliveryErrors.length?'rgb(120, 87, 0)':'rgb(38, 114, 78)');
      assert.equal(await first.evaluate(el=>getComputedStyle(el).backgroundColor),
        deliveryErrors.length?'rgb(255, 243, 191)':'rgb(234, 247, 237)');
      assert.ok(colors.slice(1).every(color=>color==='rgb(81, 86, 91)'));
      assert.equal(await scope.locator('.warning-tag').count(),Number(issues.length>0));
      for(const issue of issues)assert.ok(!(await scope.innerText()).includes(issue));
      if(!issues.length)return;
      await first[openWith]();
      const tip=page.getByRole('tooltip');await tip.waitFor();
      assert.equal(await first.getAttribute('aria-describedby'),await tip.getAttribute('id'));
      assert.deepEqual(await tip.locator('li').allTextContents(),issues);
      assert.ok(await tip.evaluate(el=>{const box=el.getBoundingClientRect();return el.contains(document.elementFromPoint(box.x+8,box.y+8));}));
      await page.keyboard.press('Escape');
      await tip.waitFor({state:'hidden'});
    }
    await table.locator('tbody tr').last().waitFor();
    assert.equal(await table.count(),1);
    assert.equal(await table.locator('tbody tr').count(),4);
    await checkRowOrder();
    assert.equal(await page.locator('.step-rail button').count(),3);
    assert.equal(await page.locator('.candidate,.group-tabs,.pager,.group-pager,[data-action=export-preview]').count(),0);
    await page.getByRole('heading',{name:'处理结果与导出',exact:true}).waitFor();
    const foreign=await page.request.post(base+'api/jobs',{data:{mode:'C',params:{a:0,b:24,towerCount:4,towerTiles:24,layers:0},seed:41,count:1}});
    assert.ok(foreign.ok());
    for(const name of ['rotate15','rotateTrim'])await row(item(name).id).getByRole('button',{name:'加入对比'}).click();
    await page.getByRole('button',{name:'对比候选 2/3'}).click();
    await modal.locator('canvas[data-compare]').nth(1).waitFor();
    assert.equal(await modal.locator('canvas[data-compare]').count(),2);
    await modal.getByRole('button',{name:'定位全遮盖（2）'}).click();
    assert.match(await modal.locator('.be-located').innerText(),/候选.*第 1 层/);
    await modal.getByRole('button',{name:'定位悬空（2）'}).click();
    assert.equal(await modal.locator('#compare-layer').inputValue(),'1');
    await modal.getByRole('button',{name:'关闭'}).click();
    const foreignJob=await foreign.json();
    await page.goto(base+'#review/'+foreignJob.id);
    await page.locator('.candidate[data-board-mode=C] [data-export-pick]').first().click();
    await page.locator('[data-mode=D]').click();
    await page.waitForURL('**/#review/'+jobId);
    assert.equal(await table.locator('[data-export-check]:checked').count(),0);
    const ordered=await table.locator('[data-export-name]').allTextContents();
    await table.locator('[data-edit-now]').first().click();
    const checkResolution=async()=>{
      const boards=modal.locator('.be-card canvas');
      await boards.nth(1).waitFor();
      for(const canvas of await boards.all()){
        const [width,height,w,h]=await canvas.evaluate(el=>{
          const rect=el.getBoundingClientRect(),ratio=Math.max(2,devicePixelRatio);
          return [el.width,el.height,Math.round(rect.width*ratio),Math.round(rect.height*ratio)];
        });
        assert.deepEqual([width,height],[w,h]);
      }
    };
    await checkResolution();
    for(let i=0;i<ordered.length;i++){
      await modal.locator('.be-card h3 small').last().filter({hasText:ordered[i]}).waitFor();
      assert.equal(await modal.getByRole('button',{name:'上一候选'}).isDisabled(),i===0);
      if(i+1<ordered.length)await modal.getByRole('button',{name:'下一候选'}).click();
      else assert.ok(await modal.getByRole('button',{name:'下一候选'}).isDisabled());
    }
    await modal.getByRole('button',{name:'上一候选'}).click();
    await modal.locator('.be-card h3 small').last().filter({hasText:ordered.at(-2)}).waitFor();
    await modal.getByRole('button',{name:'返回候选列表'}).click();
    for(const [name,trimmed] of [['rotate15',false],['rotateTrim',true]]){
      const result=row(item(name).id);
      await result.locator('[data-crop-tag=rotated]').waitFor();
      await checkValidation(result,item(name),'hover');
      assert.equal(await result.locator('[data-crop-tag=trimmed]').count(),Number(trimmed));
      assert.equal(await result.locator('.tiny-pair canvas').count(),2);
      assert.match(await result.locator('[data-crop-summary]').innerText(),/外沿宽 × 高.*个间隔/);
      const resultId=await result.locator('[data-export-name]').innerText();
      assert.equal(resultId,item(name).name);
      await result.locator('[data-edit-now]').click();
      await modal.getByRole('button',{name:/^A 笔刷/}).waitFor();
      assert.equal(await modal.locator('.be-card h3 small').last().innerText(),resultId);
      if(name==='rotate15')assert.match(await modal.locator('.be-card figcaption').last().innerText(),/草稿外框 12 × 14 格 · 符合 12 × 14 间隔/);
      assert.match(await modal.locator('.be-summary').innerText(),/原模板 \d+ 张 → 候选 \d+ 张 → 草稿 \d+ 张/);
      const tags=modal.locator('.be-fields > .crop-tags');
      await tags.waitFor();
      await checkValidation(modal,item(name),'focus');
      assert.ok(await tags.evaluate(el=>Math.abs(el.getBoundingClientRect().right-el.parentElement.getBoundingClientRect().right)<2));
      await modal.getByRole('button',{name:'返回候选列表'}).click();
    }
    const center=page.locator('[data-center-job]'),recommend=page.getByRole('button',{name:'仅全选推荐方案'}),clearCrop=page.getByRole('button',{name:'清空选择'});
    const allCrop=page.getByRole('button',{name:'全选',exact:true});
    assert.ok(await allCrop.evaluate(el=>el.nextElementSibling.dataset.action==='recommend-crop'));
    assert.equal(await table.locator('#export-check-all').count(),0);
    assert.ok(await center.isDisabled());
    await allCrop.click();
    assert.equal(await table.locator('[data-export-check]:checked').count(),4);
    assert.match(await page.locator('#export-selection-count').innerText(),/已选 4 个 · 可居中 4 个 · 可导出 3 个/);
    await page.locator('#crop-receipt summary').getByText('不参与导出（1）').waitFor();
    await recommend.click();
    assert.equal(await table.locator('[data-export-check]:checked').count(),3);
    const grouped=jobs().candidates.find(c=>c.metrics.cropPlan?.kind==='grouping'&&c.metrics.cropPlan.recommended);
    await row(grouped.id).getByText('方案二 · 成组修补 · 推荐',{exact:true}).waitFor();
    assert.ok(await row(grouped.id).getByRole('checkbox').isChecked());
    assert.equal(await row(item('trimOne').id).getByRole('checkbox').isChecked(),false);
    assert.match(await page.locator('#export-selection-count').innerText(),/已选 3 个 · 可居中 3 个 · 可导出 3 个/);
    await page.waitForFunction(()=>document.querySelectorAll('#export-files .break').length===3);
    assert.ok(await row(item('trimOne').id).locator('[data-download]').isDisabled());
    const mixedFolder=path.join(await fs.realpath(profile),'mixed-output');
    await page.locator('#export-dir').fill(mixedFolder);
    await page.waitForFunction(dir=>[...document.querySelectorAll('#export-files .break')].length===3&&
      [...document.querySelectorAll('#export-files .break')].every(el=>el.textContent.startsWith(dir+'/')),mixedFolder);
    const mixedNames=(await page.locator('#export-files .break').allTextContents()).map(f=>path.basename(f)).sort();
    const mixedIds=jobs().candidates.filter(c=>!c.metrics.deliveryErrors.length).map(c=>c.id);
    for(const [button,endpoint] of [[row(mixedIds[0]).locator('[data-download]'),'download'],[page.locator('[data-action=zip]'),'export-zip']]){
      const request=page.waitForRequest(r=>r.method()==='POST'&&r.url().endsWith('/api/'+endpoint));
      const downloaded=page.waitForEvent('download');
      await button.click();
      assert.deepEqual((await request).postDataJSON().ids,mixedIds);
      assert.equal(await (await downloaded).failure(),null);
    }
    await page.locator('[data-action=confirm-export]').click();
    await modal.getByText('已导出 3 个模板。',{exact:true}).waitFor();
    assert.deepEqual((await fs.readdir(mixedFolder)).filter(n=>n.endsWith('.bytes')).sort(),mixedNames);
    await modal.getByRole('button',{name:'关闭',exact:true}).last().click();
    await clearCrop.click();
    await row(item('trimOne').id).getByRole('checkbox').check();
    assert.ok(await center.isEnabled());
    for(const action of ['zip','confirm-export'])assert.ok(await page.locator('[data-action="'+action+'"]').isDisabled());
    await row(item('rotateTrim').id).getByRole('checkbox').check();
    await recommend.click();
    assert.equal(await row(item('trimOne').id).getByRole('checkbox').isChecked(),false);
    assert.ok(await row(grouped.id).getByRole('checkbox').isChecked());
    await clearCrop.click();
    for(const name of ['trimOne','rotateTrim'])await row(item(name).id).getByRole('checkbox').check();
    await center.click();
    await page.waitForFunction(()=>document.querySelector('[data-center-progress] progress')?.value===100);
    snapshot=await state();
    const centered=item('rotateTrim');
    assert.equal(centered.metrics.crop.centered,true);
    const centerRow=row(centered.id);
    assert.ok(await centerRow.getByRole('checkbox').isChecked());
    await checkRowOrder();
    for(const action of ['trimmed','rotated','centered']){
      await centerRow.locator('[data-crop-tag="'+action+'"]').waitFor();
    }
    await centerRow.locator('[data-edit-now]').click();
    for(const action of ['trimmed','rotated','centered']){
      await modal.locator('[data-crop-tag="'+action+'"]').waitFor({state:'attached'});
    }
    await modal.getByRole('button',{name:'返回候选列表'}).click();
    const invalid=item('trimOne');
    assert.ok(invalid.metrics.crop.centered);
    assert.equal(invalid.metrics.crop.removed,1);
    assert.ok(invalid.metrics.deliveryErrors.length);
    assert.ok(invalid.metrics.structureWarnings.length);
    assert.ok(await row(invalid.id).getByRole('checkbox').isChecked());
    assert.ok(await row(invalid.id).locator('[data-download]').isDisabled());
    await page.waitForFunction(()=>document.querySelectorAll('#export-files .break').length===1);
    assert.match(await page.locator('#export-selection-count').innerText(),/已选 2 个 · 可居中 2 个 · 可导出 1 个/);
    await checkValidation(row(invalid.id),invalid,'focus');
    assert.equal(await row(invalid.id).getByRole('button',{name:'阵型对比',exact:true}).count(),0);
    assert.equal(await row(invalid.id).getByRole('button',{name:'去编辑',exact:true}).count(),1);
    await row(invalid.id).locator('.tiny-pair button[data-edit]').click();
    await modal.getByRole('button',{name:'查看候选摘要'}).click();
    await checkValidation(modal,invalid,'click');
    await modal.getByRole('button',{name:'返回候选列表'}).click();
    await page.evaluate(()=>history.replaceState(history.state,'','#review'));
    await page.reload();
    await page.waitForURL('**/#review/'+jobId);
    await table.locator('tbody tr').last().waitFor();
    await checkRowOrder();
    const viewport=page.viewportSize();
    await page.setViewportSize({width:930,height:710});
    const editButton=id=>row(id).locator('[data-edit-now]');
    await editButton(invalid.id).evaluate(el=>el.scrollIntoView({block:'center',inline:'end'}));
    const listPosition=id=>editButton(id).evaluate(el=>[el.closest('.outcomes').scrollLeft,el.closest('tr').getBoundingClientRect().top]);
    const beforeEdit=await listPosition(invalid.id);
    assert.ok(beforeEdit[0]>0);
    // A finish-only check would miss a one-frame jump followed by a late scroll correction.
    await editButton(invalid.id).evaluate(el=>{
      const name=el.closest('tr').querySelector('.wrap-cell strong').textContent;
      window.editPositions=[];
      function measure(){
        const row=[...document.querySelectorAll('.outcomes tr')].find(tr=>tr.querySelector('.wrap-cell strong')?.textContent===name);
        window.editPositions.push(row?[row.closest('.outcomes').scrollLeft,row.getBoundingClientRect().top]:[]);
        window.editFrame=requestAnimationFrame(measure);
      }
      measure();
    });
    await editButton(invalid.id).click();
    await checkValidation(modal,invalid,'focus');
    await modal.getByRole('button',{name:/^B 笔刷/}).click();
    const canvas=modal.locator('.be-card canvas').last(),box=await canvas.boundingBox();
    const unit=Math.min(box.width/18,box.height/20);
    const position={x:(box.width-unit*18)/2+unit*7,y:(box.height-unit*20)/2+unit*10};
    await canvas.click({position});
    await modal.getByRole('button',{name:/^B 笔刷，共 1 张/}).waitFor();
    await modal.getByRole('button',{name:/^A 笔刷/}).click();
    await canvas.click({position,modifiers:['Shift']});
    await modal.getByRole('button',{name:'神奇画笔'}).click();
    await canvas.click({position});
    assert.equal(await modal.locator('.be-magic-tools .be-label').innerText(),'已选 1 张');
    await modal.getByRole('button',{name:'选区平移 ↓'}).click();
    await modal.getByRole('button',{name:'保存编辑'}).click();
    await modal.locator('.be-save-feedback[data-kind=success]').waitFor();
    await modal.getByRole('button',{name:'返回候选列表'}).click();
    snapshot=await state();
    assert.equal(jobs().candidates.length,4);
    const edited=item('trimOne');
    const afterEdit=await listPosition(edited.id);
    const samples=await page.evaluate(async()=>{
      await new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)));
      cancelAnimationFrame(window.editFrame);
      return window.editPositions;
    });
    for(const frame of [...samples,afterEdit]){
      assert.ok(frame.length===2&&frame.every((v,i)=>Math.abs(v-beforeEdit[i])<=1),JSON.stringify({beforeEdit,frame}));
    }
    await page.setViewportSize(viewport);
    assert.equal(edited.metrics.count,6);assert.equal(edited.metrics.deliveryErrors.length,0);
    assert.equal(edited.metrics.crop.targetColumns,null);
    await row(edited.id).getByRole('checkbox').check();
    await checkRowOrder();
    const output=path.join(profile,'selected-output');
    await page.locator('#export-dir').fill(output);
    await page.locator('#export-rule').fill('delivery{原模板ID}');
    await page.reload();
    await page.waitForFunction(()=>document.querySelectorAll('#export-files .break').length===2);
    await checkRowOrder();
    assert.equal(await page.locator('#export-dir').inputValue(),output);
    assert.equal(await row(edited.id).getByRole('checkbox').isChecked(),true);
    assert.equal(await row(item('rotate15').id).locator('[data-download]').isDisabled(),true);
    assert.deepEqual((await page.locator('#export-files .break').allTextContents()).map(f=>path.basename(f)).sort(),['deliveryrotateTrim_m.bytes','deliverytrimOne_m.bytes']);
    assert.equal(await row(item('rotate15').id).locator('[data-export-name]').innerText(),'deliveryrotate15');
    assert.equal(await row(edited.id).locator('[data-export-name]').innerText(),'deliverytrimOne');

    const exportRow=page.locator('tr').filter({has:page.locator('[data-export-check="'+centered.id+'"]')});
    for(const action of ['trimmed','rotated','centered']){
      await exportRow.locator('[data-crop-tag="'+action+'"]').waitFor();
    }
    await exportRow.locator('[data-edit-now]').click();
    assert.equal(await modal.locator('.be-card h3 small').last().innerText(),'deliveryrotateTrim');
    await modal.getByRole('button',{name:'返回候选列表'}).click();
    const downloaded=page.waitForEvent('download');
    await page.locator('[data-download="'+edited.id+'"]').click();
    const file=path.join(profile,'delivered.bytes');
    const single=await downloaded;
    assert.equal(single.suggestedFilename(),'deliverytrimOne_m.bytes');
    await single.saveAs(file);
    const zipDownload=page.waitForEvent('download');
    await page.locator('[data-action=zip]').click();
    const zipFile=path.join(profile,'selected.zip');
    await (await zipDownload).saveAs(zipFile);
    execFileSync(python,['-c',`import sys,zipfile
with zipfile.ZipFile(sys.argv[1]) as archive:
    assert sorted(archive.namelist())==['deliveryrotateTrim_m.bytes','deliverytrimOne_m.bytes','manifest/deliveryrotateTrim.manifest.json','manifest/deliverytrimOne.manifest.json']`,zipFile],{env});
    await page.locator('[data-action=confirm-export]').click();
    await modal.getByRole('heading',{name:'导出成功'}).waitFor();
    assert.deepEqual((await fs.readdir(output)).sort(),['deliveryrotateTrim_m.bytes','deliverytrimOne_m.bytes','manifest']);

    execFileSync(python,['-c',`
import pathlib,sys
from board_codec import decode
from tile_crop import dimensions
b=decode(pathlib.Path(sys.argv[1]).read_bytes())
assert len(b['tiles'])==6 and all(t['tile_id']==-10 for t in b['tiles'])
assert any((t['x'],t['y'])==(6,10) for t in b['tiles'])
assert all((t['x'],t['y'])!=(6,9) for t in b['tiles'])
w,h=dimensions(b)
assert w<=12 and h<=14
`,file],{env});
    await modal.getByRole('button',{name:'关闭',exact:true}).last().click();
    await page.locator('[data-mode=C]').click();
    await page.waitForURL('**/#review/'+foreignJob.id);
    await page.locator('[data-mode=D]').click();
    await page.waitForURL('**/#review/'+jobId);
    assert.equal(await table.locator('[data-export-check]:checked').count(),2);
    await page.locator('#export-dir').fill(output);
    await page.locator('#export-rule').fill('delivery{原模板ID}');
    await page.evaluate(()=>history.replaceState(history.state,'','#export'));
    await page.reload();
    await page.waitForURL('**/#review/'+jobId);
    assert.equal(await table.locator('[data-export-check]:checked').count(),2);
    assert.equal(await page.locator('#export-rule').inputValue(),'delivery{原模板ID}');
    await page.locator('[data-step=config]').click();
    let firstRequest;
    await page.route('**/api/jobs',async route=>{
      firstRequest=route.request().postDataJSON();
      await route.fulfill({status:503,json:{error:'测试临时中断'}});
    },{times:1});
    await page.locator('#generate').click();
    await page.locator('#feedback').filter({hasText:'测试临时中断'}).waitFor();
    const stricterResponse=page.waitForResponse(r=>r.request().method()==='POST'&&r.url().endsWith('/api/jobs'));
    await page.reload();
    const retried=await stricterResponse;
    assert.deepEqual(retried.request().postDataJSON(),firstRequest);
    const next=await retried.json();
    await page.waitForURL('**/#review/'+next.id);
    const stricter=(await state()).jobs.find(j=>j.id===next.id);
    const cropped=stricter.candidates.find(c=>c.sourceId===sourceId('rotate15')).metrics.crop;
    assert.deepEqual(stricter.params,{});
    assert.deepEqual(cropped.after,[12,14]);
    assert.ok(cropped.scale.factor>1);
    const defaultSummary=await table.locator('[data-crop-summary]').first().innerText();
    assert.match(defaultSummary,/参考目标列数 14/);
    assert.match(defaultSummary,/标准棋盘.*×/);
    await page.goto(base+'#progress/'+legacy.manualJob);
    await page.getByRole('button',{name:'重试失败模板'}).click();
    await page.waitForURL('**/#review/'+legacy.manualJob);
    const manualRow=table.getByRole('row').filter({hasText:'lockedWidth'});
    const manualTag=manualRow.getByRole('button',{name:/待人工处理/});
    await manualTag.click();
    const tip=page.getByRole('tooltip');
    await tip.getByText('宽度超出 1 个间隔',{exact:true}).waitFor();
    await tip.getByText(/牌型 ID 10000.*第 1 层 \(1, 7\)/).waitFor();
    await page.keyboard.press('Escape');
    assert.ok(await manualRow.getByRole('button',{name:'单文件下载'}).isDisabled());
    await manualRow.getByRole('button',{name:'去编辑'}).click();
    const manualCanvas=modal.locator('.be-card canvas').last();
    await manualCanvas.click({position:{x:120,y:120}});
    await modal.getByRole('button',{name:'保存编辑'}).click();
    await modal.locator('.be-save-feedback[data-kind=success]').waitFor();
    await modal.getByRole('button',{name:'返回候选列表'}).click();
    await page.reload();
    await manualRow.getByText('已保存人工草稿',{exact:false}).waitFor();
    assert.ok(await manualRow.getByRole('button',{name:'单文件下载'}).isDisabled());
    await page.locator('#reset-task').click();
    await page.waitForURL('**/#import/D');
    await page.locator('[data-import-tab=files]').click();
    await page.locator('#source-files').setInputFiles(['repeatLeft','repeatRight','skipTower'].map(n=>path.join(profile,n+'_m.bytes')));
    await page.locator('#import-button').click();
    await page.waitForURL('**/#config/D');
    await page.locator('#generate').click();
    await page.waitForURL('**/#review/*');
    const duplicates=table.locator('tbody tr').filter({has:page.locator('[data-batch-duplicate]')});
    await duplicates.last().waitFor();
    assert.equal(await duplicates.count(),2);
    const left=duplicates.nth(0).locator('[data-export-check]'), right=duplicates.nth(1).locator('[data-export-check]');
    await allCrop.click();
    await page.reload();
    await page.waitForFunction(()=>document.querySelectorAll('#export-files .break').length===2);
    assert.ok(await left.isChecked()&&await right.isChecked());
    assert.equal(await table.locator('[data-export-check]:checked').count(),3);
    await page.locator('#crop-receipt summary').click();
    await page.locator('#crop-receipt').getByText(/本批重复/).waitFor();
    await recommend.click();
    await page.getByText('只导出已勾选且标有「可导出」的新模板。',{exact:true}).waitFor();
    await page.waitForFunction(()=>!document.querySelector('[data-action=confirm-export]').disabled);
    assert.ok(await left.isChecked());
    assert.equal(await right.isChecked(),false);
    assert.equal(await table.locator('[data-export-check]:checked').count(),2);
    assert.ok(await page.locator('[data-action=zip]').isEnabled());
    await right.check();
    await page.waitForFunction(()=>!document.querySelector('[data-action=confirm-export]').disabled);
    assert.equal(await left.isChecked(),false);
    assert.ok(await right.isChecked());
    await page.reload();
    await page.waitForFunction(()=>!document.querySelector('[data-action=confirm-export]').disabled);
    assert.ok(await right.isChecked());
    const previewNames=(await page.locator('#export-files .break').allTextContents()).map(file=>path.basename(file)).sort();
    assert.equal(previewNames.length,2);
    const zip=page.waitForEvent('download');
    await page.locator('[data-action=zip]').click();
    const duplicateZip=path.join(profile,'deduplicated.zip');
    await (await zip).saveAs(duplicateZip);
    execFileSync(python,['-c',`import json,sys,zipfile
with zipfile.ZipFile(sys.argv[1]) as archive:
    names=sorted(p for p in archive.namelist() if p.endswith('.bytes'))
    assert names == sys.argv[2:], names
    sources=sorted(json.loads(archive.read(p))['sourceId'] for p in archive.namelist() if p.endswith('.manifest.json'))
    assert sources == ['repeatRight','skipTower'], sources`,duplicateZip,...previewNames],{env});
    await page.locator('#reset-task').click();
    await page.waitForURL('**/#import/D');
    await page.locator('[data-import-tab=files]').click();
    await page.locator('#source-files').setInputFiles(['wideCollision','fitCollision','safeSeparate'].map(n=>path.join(profile,n+'_m.bytes')));
    await page.locator('#import-button').click();
    await page.waitForURL('**/#config/D');
    await page.locator('#generate').click();
    await page.waitForURL('**/#review/*');
    const blocked=table.locator('tbody tr').filter({has:page.getByText('wideCollision',{exact:true})});
    const valid=table.locator('tbody tr').filter({has:page.getByText('fitCollision',{exact:true})});
    await blocked.getByRole('button',{name:/待编辑/}).hover();
    await page.getByRole('tooltip').getByText(/与已导入来源模板 fitCollision/).waitFor();
    assert.ok(await blocked.locator('[data-download]').isDisabled());
    await valid.locator('[data-batch-duplicate]').getByText(/默认保留此项/).waitFor();
    await recommend.click();
    await page.waitForFunction(()=>!document.querySelector('[data-action=confirm-export]').disabled);
    assert.ok(await page.locator('[data-action=zip]').isEnabled());
    assert.equal(await blocked.locator('[data-export-check]').isChecked(),false);
    assert.equal(await valid.locator('[data-export-check]').isChecked(),true);
    assert.equal(await table.locator('[data-export-check]:checked').count(),2);
    const validDownload=page.waitForEvent('download');
    await page.locator('[data-action=zip]').click();
    const collisionZip=path.join(profile,'collision.zip');
    await (await validDownload).saveAs(collisionZip);
    execFileSync(python,['-c',`import json,sys,zipfile
with zipfile.ZipFile(sys.argv[1]) as archive:
    assert sorted(json.loads(archive.read(p))['sourceId'] for p in archive.namelist() if p.endswith('.manifest.json')) == ['fitCollision','safeSeparate']`,collisionZip],{env});

    await page.locator('#reset-task').click();
    await page.waitForURL('**/#import/D');
    await page.locator('[data-import-tab=files]').click();
    await page.locator('#source-files').setInputFiles(['fixCover','protectedCover','alreadyClean'].map(n=>path.join(profile,n+'_m.bytes')));
    await page.locator('#import-button').click();
    await page.waitForURL('**/#config/D');
    await page.locator('#generate').click();
    await page.waitForURL('**/#review/*');
    const coverJob=new URL(page.url()).hash.split('/').at(-1);
    const coverResults=async()=> (await state()).jobs.find(j=>j.id===coverJob).candidates;
    const prior=await coverResults();
    await allCrop.click();
    await page.getByRole('button',{name:'一键修复全遮盖（3）'}).click();
    await page.locator('[data-repair-progress] summary').getByText(/100%.*3\/3/).waitFor();
    await page.locator('[data-repair-progress]').getByText(/已修复 1 个模板，1 个无需修复。有 1 个未能修复/).waitFor();
    const repaired=await coverResults();
    assert.notEqual(repaired[0].id,prior[0].id);
    assert.deepEqual(repaired.slice(1).map(c=>c.id),prior.slice(1).map(c=>c.id));
    assert.ok(repaired[0].metrics.crop.coverRepaired);
    const fixedRow=row(repaired[0].id);
    assert.ok(await fixedRow.getByRole('checkbox').isChecked());
    await fixedRow.getByText('已修复全遮盖',{exact:true}).waitFor();
    await fixedRow.getByRole('button',{name:'在原模板基础上编辑'}).click();
    await modal.getByRole('heading',{name:'在原模板基础上编辑'}).waitFor();
    await modal.getByLabel('原模板棋盘',{exact:true}).waitFor();
    await modal.getByLabel('原模板副本棋盘',{exact:true}).waitFor();
    assert.match(await modal.locator('.be-summary').innerText(),/新增 0 张，删除 0 张，挪动 0 张，换型 0 张/);
    await modal.getByRole('button',{name:'整体平移 →',exact:true}).click();
    await modal.getByRole('button',{name:'保存编辑'}).click();
    const choice=modal.getByRole('dialog',{name:'如何保存本次编辑？'});
    await choice.getByRole('button',{name:'继续编辑'}).click();
    assert.equal((await coverResults()).length,3);
    await modal.getByRole('button',{name:'保存编辑'}).click();
    await choice.getByRole('button',{name:'另存新模板'}).click();
    await modal.locator('.be-save-feedback[data-kind=success]').getByText(/已另存新模板/).waitFor();
    await modal.getByRole('button',{name:'返回候选列表'}).click();
    const copied=(await coverResults()).at(-1);
    assert.ok(copied.cropSlot>0);
    assert.ok(await fixedRow.getByRole('checkbox').isChecked());
    assert.equal(await row(copied.id).getByRole('checkbox').isChecked(),false);
    await fixedRow.getByRole('button',{name:'在原模板基础上编辑'}).click();
    await modal.getByRole('button',{name:'整体平移 ↓',exact:true}).click();
    await modal.getByRole('button',{name:'保存编辑'}).click();
    await choice.getByRole('button',{name:'替换当前候选'}).click();
    await modal.locator('.be-save-feedback[data-kind=success]').getByText(/已替换当前候选/).waitFor();
    await modal.getByRole('button',{name:'返回候选列表'}).click();
    await page.reload();
    const versions=await coverResults();
    assert.equal(versions.length,4);
    assert.equal(versions[0].parentId,repaired[0].id);
    assert.equal(versions[3].id,copied.id);
    await row(versions[0].id).waitFor();
    assert.ok(await row(versions[0].id).getByRole('checkbox').isChecked());
    assert.equal(await fixedRow.count(),0);

    await page.locator('#reset-task').click();
    await page.waitForURL('**/#import/D');
    await page.locator('[data-import-tab=files]').click();
    await page.locator('#source-files').setInputFiles(['n6244','xkd061'].map(n=>path.join(profile,n+'_m.bytes')));
    await page.locator('#import-button').click();
    await page.waitForURL('**/#config/D');
    await page.locator('#generate').click();
    await page.waitForURL('**/#review/*');
    const planRows=table.locator('tbody tr');
    await table.getByText('方案二 · 塔对齐 · 推荐',{exact:true}).waitFor();
    assert.equal(await planRows.count(),3);
    await planRows.nth(0).getByText('方案一 · 保牌',{exact:true}).waitFor();
    await planRows.nth(0).getByText('总牌 102 → 96 张',{exact:false}).waitFor();
    await planRows.nth(1).getByText('总牌 102 → 93 张',{exact:false}).waitFor();
    await planRows.nth(2).getByText('总牌 96 → 96 张',{exact:false}).waitFor();
    await recommend.click();
    assert.equal(await planRows.nth(0).getByRole('checkbox').isChecked(),false);
    assert.equal(await planRows.nth(1).getByRole('checkbox').isChecked(),true);
    await page.waitForFunction(()=>document.querySelectorAll('#export-files .break').length===2);
    // A still-symmetric edit crosses the cut budget in both directions.
    const saveAligned=async draft=>{
      const id=await planRows.nth(1).locator('[data-export-check]').getAttribute('data-export-check');
      await page.evaluate(({id,draft})=>{
        sessionStorage.setItem('level-maker-draft/'+id,JSON.stringify({board:draft}));
      },{id,draft});
      await page.reload();
      await planRows.nth(1).locator('[data-edit-now]').click();
      await modal.getByRole('button',{name:'保存编辑'}).click();
      await modal.locator('.be-save-feedback[data-kind=success]').getByText(/推荐已更新/).waitFor();
      await modal.getByRole('button',{name:'返回候选列表'}).click();
    };
    const originalId=await planRows.nth(1).locator('[data-export-check]').getAttribute('data-export-check');
    const originalAligned=await (await page.request.get(base+'api/board?id='+originalId)).json();
    const reduced=structuredClone(originalAligned);
    reduced.tiles=reduced.tiles.filter(t=>t.z<9||!reduced.towers.some(h=>t.x===h.x&&t.y===h.y));
    assert.equal(reduced.tiles.length,81);
    await saveAligned(reduced);
    assert.ok(await planRows.nth(0).getByRole('checkbox').isChecked());
    assert.equal(await planRows.nth(1).getByRole('checkbox').isChecked(),false);
    await saveAligned(originalAligned);
    assert.equal(await planRows.nth(0).getByRole('checkbox').isChecked(),false);
    assert.ok(await planRows.nth(1).getByRole('checkbox').isChecked());
    await planRows.nth(0).getByRole('checkbox').check();
    await page.waitForFunction(()=>document.querySelectorAll('#export-files .break').length===3);

    const alignedId=await planRows.nth(1).locator('[data-export-check]').getAttribute('data-export-check');
    const board=await (await page.request.get(base+'api/board?id='+alignedId)).json();
    const tower=board.towers[0];
    board.tiles=board.tiles.filter(t=>t.x!==tower.x||t.y!==tower.y||t.z<9);
    await page.evaluate(({alignedId,board})=>{
      sessionStorage.setItem('level-maker-draft/'+alignedId,JSON.stringify({board}));
    },{alignedId,board});
    await page.reload();
    await planRows.nth(1).locator('[data-edit-now]').click();
    await modal.getByRole('button',{name:'保存编辑'}).click();
    await modal.locator('.be-save-feedback[data-kind=success]').getByText(/推荐已失效/).waitFor();
    await modal.getByRole('button',{name:'返回候选列表'}).click();
    await planRows.nth(1).getByText('方案二 · 手动选择',{exact:true}).waitFor();
    await planRows.nth(1).getByText('已精修',{exact:true}).waitFor();
    await planRows.nth(1).getByText(/自动生成时.*上下各一对塔/).waitFor();
    assert.ok(await planRows.nth(0).getByRole('checkbox').isChecked());
    assert.equal(await planRows.nth(1).getByRole('checkbox').isChecked(),false);
    await clearCrop.click();
    await recommend.click();
    assert.equal(await table.locator('[data-export-check]:checked').count(),1);
    assert.ok(await planRows.nth(2).getByRole('checkbox').isChecked());
    await planRows.nth(1).getByRole('checkbox').check();
    await page.waitForFunction(()=>document.querySelectorAll('#export-files .break').length===2);

    await page.locator('#reset-task').click();
    await page.waitForURL('**/#import/D');
    await page.locator('[data-import-tab=files]').click();
    await page.locator('#source-files').setInputFiles(path.join(profile,'onlyClip_m.bytes'));
    await page.locator('#import-button').click();
    await page.waitForURL('**/#config/D');
    const pureButton=page.getByRole('button',{name:'去纯削',exact:true});
    assert.ok(await pureButton.evaluate(el=>el.nextElementSibling.id==='generate'));
    await page.locator('#process-all').uncheck();
    assert.ok(await pureButton.isDisabled());
    await page.locator('#process-all').check();
    await page.route('**/api/jobs',async route=>{
      assert.equal(route.request().postDataJSON().params.cropStrategy,'pure');
      return route.fulfill({status:503,json:{error:'纯削提交临时中断'}});
    },{times:1});
    await pureButton.click();
    await page.locator('#feedback').filter({hasText:'纯削提交临时中断'}).waitFor();
    const pureRequest=page.waitForRequest(r=>r.method()==='POST'&&r.url().endsWith('/api/jobs'));
    await page.reload();
    assert.deepEqual((await pureRequest).postDataJSON().params,{cropStrategy:'pure'});
    await page.waitForURL('**/#review/*');
    const pureJob=new URL(page.url()).hash.split('/').at(-1);
    await table.locator('[data-crop-tag=pure]').waitFor();
    await table.getByText('总牌 6 → 3 张',{exact:false}).waitFor();
    assert.equal(await planRows.count(),1);
    const pureCandidate=(await state()).jobs.find(j=>j.id===pureJob).candidates[0];
    assert.equal(pureCandidate.metrics.crop.clipRemoved,3);
    await recommend.click();
    await page.waitForFunction(()=>!document.querySelector('[data-action=confirm-export]').disabled);
    await page.locator('[data-step=config]').click();
    await page.waitForURL('**/#config/D');
    const regularRequest=page.waitForRequest(r=>r.method()==='POST'&&r.url().endsWith('/api/jobs'));
    await page.locator('#generate').click();
    assert.deepEqual((await regularRequest).postDataJSON().params,{});
    await page.waitForURL(url=>url.hash.startsWith('#review/')&&!url.hash.endsWith(pureJob));
    assert.equal(await table.locator('[data-crop-tag=pure]').count(),0);
    await page.locator('#reset-task').click();
    await page.waitForURL('**/#import/D');
    await page.locator('[data-import-tab=files]').click();
    await page.locator('#source-files').setInputFiles(['manualClip','validClip'].map(n=>path.join(profile,n+'_m.bytes')));
    await page.locator('#import-button').click();
    await pureButton.click();
    await page.waitForURL('**/#review/*');
    await table.getByText('待人工处理',{exact:true}).waitFor();
    await page.locator('#export-rule').fill('result{序号}');
    await page.getByRole('button',{name:'更新预览'}).click();
    await table.getByText('result2',{exact:true}).waitFor();
    assert.deepEqual(await table.locator('[data-export-name]').allTextContents(),['result1','result2']);
    assert.ok(await page.locator('[data-action=confirm-export]').isDisabled());
    await allCrop.click();
    await page.locator('#export-files').getByText(/result2_m.bytes/).waitFor();
    assert.equal(await table.locator('[data-export-check]:checked').count(),2);
    assert.match(await page.locator('#export-selection-count').innerText(),/已选 2 个 · 可居中 1 个 · 可导出 1 个/);
    assert.ok(await planRows.first().locator('[data-download]').isDisabled());
    const warningRow=planRows.last();
    await warningRow.getByRole('button',{name:/可导出，查看/}).click();
    for(const text of ['悬空','全遮盖'])await page.getByRole('tooltip').getByText(new RegExp(text)).first().waitFor();
    await page.keyboard.press('Escape');
    const warningDownload=page.waitForEvent('download');
    await warningRow.locator('[data-download]').click();
    const downloadedWarning=await warningDownload;
    assert.equal(downloadedWarning.suggestedFilename(),'result2_m.bytes');
    assert.equal(await downloadedWarning.failure(),null);
    const mixedZip=page.waitForEvent('download');
    await page.locator('[data-action=zip]').click();
    assert.equal(await (await mixedZip).failure(),null);
    await page.locator('#crop-receipt').getByText(/manualClip.*待人工处理/).waitFor();
    const mixedExport=page.waitForRequest(r=>r.url().endsWith('/api/export'));
    await page.locator('[data-action=confirm-export]').click();
    assert.deepEqual((await mixedExport).postDataJSON().ids,[await planRows.last().locator('[data-export-check]').getAttribute('data-export-check')]);
    await modal.getByText('已导出（1）',{exact:true}).waitFor();
    await modal.getByText(/validClip.*result2_m.bytes/).waitFor();
    await modal.getByText('未导出（1）',{exact:true}).waitFor();
    await modal.getByText(/manualClip.*待人工处理/).waitFor();
    assert.deepEqual(errors,[]);
    await page.close();
    console.log('D 模式纯削与一键处理、双方案、批量居中、全遮盖修复、编辑及导出通过');
  }finally{
    await browser?.close();
    if(server&&server.exitCode===null){const exited=once(server,'exit');server.kill();await exited;}
    await fs.rm(profile,{recursive:true,force:true});
  }
}
run().catch(e=>{console.error(e);process.exitCode=1;});
