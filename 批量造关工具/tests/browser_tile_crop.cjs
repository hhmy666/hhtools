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
    await page.locator('#source-files').setInputFiles(['rotate15','rotateTrim','trimOne','skipTower'].map(n=>path.join(profile,n+'_m.bytes')));
    await page.locator('#import-button').click();
    await page.waitForURL('**/#config/D');
    const choices=page.locator('.crop-source-table');
    assert.equal(await choices.locator('tbody tr').count(),4);
    const skipRow=choices.getByRole('row').filter({has:page.getByRole('rowheader',{name:'skipTower',exact:true})});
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
    assert.equal(jobs().candidates.length,3);
    assert.equal(item('rotate15').metrics.crop.removed,0);
    assert.equal(item('rotate15').metrics.crop.rotation,90);
    assert.deepEqual(item('rotate15').metrics.crop.before,[14,12]);
    assert.deepEqual(item('rotate15').metrics.crop.after,[12,14]);
    assert.equal(item('rotate15').metrics.crop.targetColumns,null);
    const table=page.locator('.crop-results');
    const row=id=>table.locator('tbody tr').filter({has:page.locator('[data-export-check="'+id+'"],[data-crop-pick="'+id+'"]')});
    async function checkRowOrder(){
      assert.deepEqual(await table.locator('tbody [data-preview]').evaluateAll(nodes=>nodes.map(el=>el.dataset.preview)),submitted.sourceIds);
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
    assert.equal(await table.locator('tbody tr').count(),3);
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
    const center=page.locator('[data-center-job]'),selectAll=table.locator('#export-check-all');
    assert.ok(await center.isDisabled());
    await selectAll.check();
    assert.equal(await table.locator('[data-export-check]:checked').count(),3);
    assert.match(await page.locator('#export-selection-count').innerText(),/已选 3 个 · 可居中 3 个 · 可导出 2 个/);
    await page.waitForFunction(()=>document.querySelectorAll('#export-files .break').length===2);
    assert.ok(await row(item('trimOne').id).locator('[data-download]').isDisabled());
    const mixedFolder=path.join(await fs.realpath(profile),'mixed-output');
    await page.locator('#export-dir').fill(mixedFolder);
    await page.waitForFunction(dir=>[...document.querySelectorAll('#export-files .break')].length===2&&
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
    await modal.getByText('已导出 2 个模板。',{exact:true}).waitFor();
    assert.deepEqual((await fs.readdir(mixedFolder)).filter(n=>n.endsWith('.bytes')).sort(),mixedNames);
    await modal.getByRole('button',{name:'关闭',exact:true}).last().click();
    await selectAll.uncheck();
    await row(item('trimOne').id).getByRole('checkbox').check();
    assert.ok(await center.isEnabled());
    for(const action of ['zip','confirm-export'])assert.ok(await page.locator('[data-action="'+action+'"]').isDisabled());
    await row(item('rotateTrim').id).getByRole('checkbox').check();
    assert.ok(await selectAll.evaluate(el=>el.indeterminate));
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
    await row(invalid.id).getByRole('button',{name:'阵型对比'}).click();
    await modal.getByRole('button',{name:'查看候选摘要'}).click();
    await checkValidation(modal,invalid,'click');
    await modal.getByRole('button',{name:'返回候选列表'}).click();
    await page.evaluate(()=>history.replaceState(history.state,'','#review'));
    await page.reload();
    await page.waitForURL('**/#review/'+jobId);
    await table.locator('tbody tr').last().waitFor();
    await checkRowOrder();
    await row(invalid.id).locator('[data-edit-now]').click();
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
    assert.equal(jobs().candidates.length,3);
    const edited=item('trimOne');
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
    assert.deepEqual(errors,[]);
    console.log('D 模式确认、预览、批量居中、逐行精修和旧地址恢复通过；结果名称、单文件、ZIP 与目录导出一致，未选模板未导出');
  }finally{
    await browser?.close();
    if(server&&server.exitCode===null){const exited=once(server,'exit');server.kill();await exited;}
    await fs.rm(profile,{recursive:true,force:true});
  }
}
run().catch(e=>{console.error(e);process.exitCode=1;});
