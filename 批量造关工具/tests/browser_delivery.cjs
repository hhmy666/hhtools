// Run with Node and Playwright installed. PLAYWRIGHT_PATH / CHROME_PATH can select a local installation.
const assert=require('node:assert/strict');
const fs=require('node:fs/promises');
const os=require('node:os');
const path=require('node:path');
const {spawn,execFileSync}=require('node:child_process');
const {once}=require('node:events');
const {chromium}=require(process.env.PLAYWRIGHT_PATH||'playwright');
const root=path.resolve(__dirname,'..');
const python=process.env.PYTHON||'python3';
const runtime={...process.env,PYTHONDONTWRITEBYTECODE:'1',PYTHONPATH:path.join(root,'scripts')};

async function run(){
  const temp=await fs.mkdtemp(path.join(os.tmpdir(),'levelmaker-delivery-'));
  const server=spawn(python,['-u','scripts/server.py','--data',path.join(temp,'profile')],{cwd:root,env:runtime,stdio:['ignore','pipe','inherit']});
  let browser;
  try{
    const base=await new Promise((resolve,reject)=>{
      server.stdout.once('data',chunk=>resolve(String(chunk).trim()));
      server.once('error',reject);server.once('exit',code=>reject(new Error('服务退出 '+code)));
    });
    browser=await chromium.launch({executablePath:process.env.CHROME_PATH||undefined,headless:true});
    const page=await browser.newPage({viewport:{width:1440,height:960},acceptDownloads:true});
    page.setDefaultTimeout(20000);
    const errors=[];page.on('pageerror',e=>errors.push(String(e)));
    const post=async(name,data)=>{
      const r=await page.request.post(base+'api/'+name,{data});
      assert.ok(r.ok(),name+' '+await r.text());return r.json();
    };
    const get=async endpoint=>(await page.request.get(base+'api/'+endpoint)).json();
    const snap=async name=>{
      if(process.env.REVIEW_DIR)await page.screenshot({path:path.join(process.env.REVIEW_DIR,name+'.png')});
    };
    const sourceFile=process.env.TEST_TEMPLATE;
    const source=sourceFile?await fs.readFile(sourceFile):execFileSync(python,['-c',
      "import engine,board_codec,sys; b=engine.generate('C',None,{},42); sys.stdout.buffer.write(board_codec.encode(b,'sample'))"],{env:runtime});
    await post('settings',{namingRules:{A:'audit{原模板ID}',B:'',C:''}});
    const imported=await post('import',{files:[{name:'sample.bytes',data:source.toString('base64')}]});
    const src=imported.sources[0];
    const cjob=await post('jobs',{mode:'C',params:{a:0,b:24,towerCount:4,towerTiles:24,layers:0},seed:41,count:2});
    await page.goto(base+'#progress/'+cjob.id);
    await page.waitForURL('**/#review/'+cjob.id);
    const job=state=>state.jobs.find(row=>row.id===cjob.id);
    const [old,other]=job(await get('state')).candidates;
    await page.getByRole('button',{name:'返回任务',exact:true}).click();
    const results=page.locator('.progress-hero [data-job-results]');
    assert.deepEqual(await results.evaluate(el=>[getComputedStyle(el).backgroundColor,getComputedStyle(el).color]),['rgb(84, 41, 81)','rgb(255, 255, 255)']);
    await results.click();
    await page.getByRole('button',{name:'一键勾选',exact:true}).click();
    const bulk=page.getByRole('dialog',{name:'一键勾选'});
    assert.ok((await bulk.boundingBox()).width<=510);
    await snap('17-bulk-select');
    await bulk.getByRole('button',{name:'关闭'}).click();
    for(const c of [old,other])await page.locator('[data-export-pick="'+c.id+'"]').click();
    await page.locator('[data-action="export-preview"]').click();
    const check=id=>page.locator('[data-export-check="'+id+'"]');
    assert.equal(await page.locator('#export-check-all').isChecked(),true);
    await check(old.id).uncheck();
    assert.equal(await page.locator('#export-check-all').evaluate(el=>el.indeterminate),true);
    await check(other.id).uncheck();
    assert.equal(await page.locator('[data-action="zip"]').isDisabled(),true);
    assert.equal(await page.locator('[data-action="confirm-export"]').isDisabled(),true);
    const folder=path.join(await fs.realpath(temp),'chosen-output');
    await fs.mkdir(folder);
    await page.locator('#export-dir').fill(folder);
    await page.locator('#export-rule').fill('selected{序号}');
    const previews=[];
    page.on('request',req=>{
      if(req.url().endsWith('/api/export-preview'))previews.push(req.postDataJSON());
    });
    await page.reload();
    await check(old.id).waitFor();
    assert.equal(await check(old.id).isChecked(),false);
    assert.equal(await check(other.id).isChecked(),false);
    assert.equal(await page.locator('#export-dir').inputValue(),folder);
    assert.equal(await page.locator('#export-rule').inputValue(),'selected{序号}');
    assert.equal(await page.locator('[data-action="confirm-export"]').isDisabled(),true);
    assert.deepEqual(previews,[]);
    const pendingFolder=path.join(folder,'typed');
    await page.locator('#export-dir').fill(pendingFolder);
    await page.goBack();await page.locator('.view-review').waitFor();
    await page.reload();await page.locator('.view-review').waitFor();
    await page.goForward();await check(old.id).waitFor();
    assert.equal(await check(old.id).isChecked(),false);
    assert.equal(await check(other.id).isChecked(),false);
    assert.equal(await page.locator('#export-dir').inputValue(),pendingFolder);
    assert.equal(await page.locator('#export-rule').inputValue(),'selected{序号}');
    assert.deepEqual(previews,[]);
    await page.locator('#export-dir').fill(folder);
    await page.getByRole('button',{name:'返回候选',exact:true}).click();
    await page.locator('[data-action="export-preview"]').click();
    assert.equal(await page.locator('#export-check-all').isChecked(),true);
    assert.equal(await page.locator('#export-rule').inputValue(),'');
    assert.equal(await page.locator('#export-dir').inputValue(),path.join((await get('state')).settings.output,'从零构造'));
    await page.goBack();await page.locator('.view-review').waitFor();
    await page.goBack();await check(old.id).waitFor();
    assert.equal(await check(old.id).isChecked(),false);
    assert.equal(await page.locator('#export-rule').inputValue(),'selected{序号}');
    assert.equal(await page.locator('#export-dir').inputValue(),folder);
    await page.locator('#export-check-all').check();
    assert.equal(await check(old.id).isChecked(),true);
    assert.equal(await check(other.id).isChecked(),true);
    const editRow=id=>page.locator('.outcomes tbody tr').filter({has:check(id)});
    await editRow(old.id).getByRole('button',{name:'去编辑',exact:true}).click();
    const modal=page.locator('#board-dialog');
    await modal.getByRole('button',{name:'退出编辑',exact:true}).waitFor();
    const board=await get('board?id='+old.id);
    const canvas=modal.locator('.be-card canvas').last();
    const box=await canvas.boundingBox(),unit=Math.min(box.width/18,box.height/20);
    const at=(x,y)=>({x:(box.width-unit*18)/2+unit*x,y:(box.height-unit*20)/2+unit*y});
    // A bottom-layer view makes the source click independent of tower direction and height.
    await modal.locator('input[aria-label="显示层"]').focus();
    await page.keyboard.press('Home');await page.keyboard.press('ArrowRight');
    const firstTower=board.towers[0];
    // Hover and both mouse buttons use the same projected cell. Right-click does not change the brush.
    await canvas.click({position:at(firstTower.x+1,firstTower.y+1)});
    await modal.getByRole('button',{name:'A 笔刷，共 1 张，还差 2 张成组'}).waitFor();
    await canvas.press('e');await canvas.click({position:at(firstTower.x+1,firstTower.y+1)});
    await modal.getByRole('button',{name:'B 笔刷，共 24 张，还差 0 张成组'}).waitFor();
    await canvas.press('q');
    await canvas.click({position:at(1,1)});
    const dirtyCount=async value=>modal.locator('.be-summary').filter({hasText:'草稿 '+value+' 张'}).waitFor();
    await dirtyCount(board.tiles.length+1);
    await canvas.click({position:at(1,1),button:'right'});await dirtyCount(board.tiles.length);
    await modal.getByRole('button',{name:'无限制'}).click();
    await canvas.click({position:at(1,1)});await canvas.click({position:at(1,1)});
    await modal.getByRole('button',{name:'保存编辑'}).click();
    await modal.locator('.be-save-feedback[data-kind=error]').filter({hasText:'还差 1 张'}).waitFor();
    await dirtyCount(board.tiles.length+2);
    // Reopen the same draft after a page reload.
    await page.reload();
    await page.locator('.table-action[data-edit="'+old.id+'"]').click();
    await dirtyCount(board.tiles.length+2);
    await canvas.click({position:at(1,1),button:'right'});await canvas.click({position:at(1,1),button:'right'});
    await dirtyCount(board.tiles.length);
    await modal.locator('input[aria-label="显示层"]').focus();await page.keyboard.press('Home');await page.keyboard.press('ArrowRight');
    await modal.getByLabel('删除',{exact:true}).check();
    await canvas.click({position:at(firstTower.x+1,firstTower.y+1)});
    await dirtyCount(board.tiles.length-1);
    await modal.getByRole('button',{name:'撤销',exact:true}).click();await dirtyCount(board.tiles.length);
    // Three ordinary A tiles in a stack depart from the initial all-tower plan.
    // The structure check reports full cover, and every delivery path accepts the edit.
    await modal.getByRole('button',{name:'无限制'}).click();
    await canvas.press('q');
    for(let i=0;i<3;i++)await canvas.click({position:at(1,1)});
    await modal.getByRole('button',{name:'检查阵型'}).click();
    await modal.locator('.be-save-feedback').filter({hasText:'A、B 均已成组，可保存'}).filter({hasText:'全遮盖'}).waitFor();
    await modal.getByRole('button',{name:'试玩当前候选'}).click();
    const play=page.locator('.play-dialog');
    const faceButton=play.locator('.play-tile:enabled').filter({has:page.locator('img')}).first();
    await faceButton.waitFor();
    const icon=faceButton.locator('img');
    await icon.evaluate(img=>img.decode());
    const faceUrl=await icon.getAttribute('src');
    await faceButton.click();
    await play.getByText('背包 1 / 7',{exact:true}).waitFor();
    const bagIcon=play.locator('.play-bag li img').first();
    await bagIcon.evaluate(img=>img.decode());
    assert.equal(await bagIcon.getAttribute('src'),faceUrl);
    await snap('14-play');
    await play.getByRole('button',{name:'重新试玩'}).click();
    await play.getByText('背包 0 / 7',{exact:true}).waitFor();await play.getByRole('button',{name:'返回候选'}).click();
    await modal.getByRole('button',{name:'保存编辑'}).click();
    await modal.locator('.be-save-feedback[data-kind=success]').filter({hasText:'已保存候选版本'}).waitFor();
    const edited=job(await get('state')).candidates.find(c=>c.parentId===old.id);
    for(const restored of [old,edited]){
      await modal.getByRole('button',{name:'撤回已保存修改'}).click();
      await modal.locator('.be-save-feedback[data-kind=success]').filter({hasText:'已复用已有版本 · '+restored.name}).waitFor();
      assert.equal(await check(restored.id).isChecked(),true);
      assert.equal(await check(restored.id===old.id?edited.id:old.id).count(),0);
      assert.equal(job(await get('state')).candidates.length,3);
    }
    await modal.getByRole('button',{name:'返回候选列表'}).click();
    assert.ok(edited);assert.equal(await page.locator('[data-download="'+old.id+'"]').count(),0);
    await page.locator('.table-action[data-edit="'+other.id+'"]').click();
    await modal.getByRole('button',{name:'移出本次导出'}).click();
    await modal.getByRole('button',{name:'返回候选列表'}).click();
    assert.deepEqual(await page.locator('[data-export-check]:checked').evaluateAll(rows=>rows.map(r=>r.dataset.exportCheck)),[edited.id]);
    assert.equal(await check(other.id).isChecked(),false);
    assert.equal(await page.locator('[data-download="'+other.id+'"]').isDisabled(),true);
    await page.waitForFunction(()=>document.querySelectorAll('#export-files .break').length===1);
    previews.length=0;
    await page.reload();
    await page.waitForFunction(()=>document.querySelectorAll('#export-files .break').length===1);
    assert.deepEqual(previews,[{ids:[edited.id],output:folder,namingRule:'selected{序号}',scope:{mode:'C',jobId:cjob.id}}]);
    previews.length=0;
    await page.goBack();await page.locator('.view-review').waitFor();
    await page.goForward();await page.waitForFunction(()=>document.querySelectorAll('#export-files .break').length===1);
    assert.deepEqual(previews,[{ids:[edited.id],output:folder,namingRule:'selected{序号}',scope:{mode:'C',jobId:cjob.id}}]);
    assert.equal(await check(old.id).count(),0);
    assert.equal(await check(edited.id).isChecked(),true);
    assert.equal(await check(other.id).isChecked(),false);
    await snap('15-edited-export');
    async function download(button,output){
      const wait=page.waitForEvent('download');await button.click();
      const file=await wait;await file.saveAs(path.join(temp,output));return file.suggestedFilename();
    }
    const selectedFilename=await download(page.locator('[data-download="'+edited.id+'"]'),'selected.bytes');
    assert.equal(await download(page.locator('[data-action="zip"]'),'delivery.zip'),'BatchLevels.zip');
    await page.locator('[data-action="confirm-export"]').click();
    const receipt=page.getByRole('dialog',{name:'导出成功'});
    await receipt.getByText('已导出 1 个模板。',{exact:true}).waitFor();
    await receipt.getByText(folder,{exact:true}).waitFor();
    await snap('18-export-receipt');
    const opener=receipt.getByRole('button',{name:'打开输出模板目录'});
    assert.equal(await opener.getAttribute('data-output'),folder);
    if(process.env.OPEN_TEST_OUTPUT==='1'){
      const opened=page.waitForResponse(r=>r.url().endsWith('/api/open-output'));
      await opener.click();assert.deepEqual(await (await opened).json(),{opened:true});
    }
    await receipt.getByRole('button',{name:'关闭',exact:true}).last().click();
    assert.equal(await receipt.count(),0);
    await post('history',{paths:[folder]});
    // Recolor three unlocked ordinary A tiles after registering the parent as
    // a historical file with exactly the same geometry.
    await page.locator('.table-action[data-edit="'+edited.id+'"]').click();
    await modal.getByRole('button',{name:/^B 笔刷/}).click();
    const level=modal.getByLabel('显示层');
    await level.focus();await page.keyboard.press('Home');
    for(let i=0;i<3;i++){
      await level.focus();await page.keyboard.press('ArrowRight');
      await canvas.click({position:at(1,1)});
    }
    await modal.getByRole('button',{name:'保存编辑'}).click();
    await modal.locator('.be-save-feedback[data-kind=success]').filter({hasText:'已保存候选版本'}).waitFor();
    await modal.getByRole('button',{name:'返回候选列表'}).click();
    const recolored=job(await get('state')).candidates.find(c=>c.parentId===edited.id);
    assert.ok(recolored);assert.equal(recolored.metrics.ordinaryB,3);assert.equal(recolored.metrics.ordinaryA,0);
    await download(page.locator('[data-download="'+recolored.id+'"]'),'recolored.bytes');
    await page.locator('[data-version-for="'+recolored.id+'"]').click();
    const versions=page.getByRole('dialog',{name:'版本管理'});
    const method=versions.getByLabel('导出方式');
    assert.equal(await method.inputValue(),'auto');
    await method.selectOption('custom');
    await versions.getByLabel('自定义名称').fill('bad/name');
    await versions.getByRole('button',{name:'更新预览'}).click();
    await versions.getByText(/自定义名称限/).waitFor();
    await method.selectOption('replace');
    await versions.locator('canvas').nth(1).waitFor();
    await versions.getByText('备份并确认替换').click();
    const backup=(await receipt.getByText(/旧版备份保存在/).textContent()).split('保存在 ')[1];
    assert.deepEqual(await fs.readFile(path.join(backup,selectedFilename)),await fs.readFile(path.join(temp,'selected.bytes')));
    await receipt.getByRole('button',{name:'关闭',exact:true}).last().click();
    const archiveDir=path.join(temp,'external-history'),historyFile=path.join(archiveDir,'旧版.bytes');
    await fs.mkdir(archiveDir);
    execFileSync(python,['-c',`
import pathlib,sys
from board_codec import message,content_digest
from codec.wire import parse_fields
raw=pathlib.Path(sys.argv[1]).read_bytes()
fields=parse_fields(raw)
tiles=iter(reversed([f.raw for f in fields if f.number==6]))
archived=b''.join(next(tiles) if f.number==6 else message(2,b'historical') if f.number==2 else f.raw for f in fields)
assert raw!=archived and content_digest(raw)==content_digest(archived)
pathlib.Path(sys.argv[2]).write_bytes(archived)
`,path.join(temp,'recolored.bytes'),historyFile],{env:runtime});
    await post('history',{paths:[archiveDir]});
    await page.locator('#export-rule').fill('anotherRevision');
    // A different name collides with the newly promoted history entry. Retrying
    // the original name must still catch the independent external duplicate.
    await page.locator('#export-files').getByText(/成品内容完全相同/).waitFor();
    await page.locator('#export-rule').fill('selected{序号}');
    await page.locator('#export-files').getByText(historyFile,{exact:false}).waitFor();
    assert.equal(await page.locator('[data-action=confirm-export]').isDisabled(),true);
    assert.equal(await page.locator('[data-action=zip]').isDisabled(),true);
    assert.equal(await page.locator('[data-download="'+recolored.id+'"]').isDisabled(),true);

    const reg=await post('jobs',{mode:'A',params:{},sourceIds:[src.id],count:2,seed:53});
    await page.goto(base+'#progress/'+reg.id);await page.waitForURL('**/#review/'+reg.id);
    const [a,b]=(await get('state')).jobs.find(j=>j.id===reg.id).candidates;
    const names=[];
    for(const [i,c] of [a,b].entries()){
      const button=page.locator('[data-download="'+c.id+'"]');
      await page.locator('.candidate').filter({has:button}).locator('.candidate-notes summary').click();
      names.push(await download(button,'single'+i+'.bytes'));
    }
    assert.equal(names[1],names[0].replace('_m.bytes','v2_m.bytes'));
    const expected={id:edited.id,old:old.id,selectedFilename,board:await get('board?id='+edited.id),names,
      single:[await get('board?id='+a.id),await get('board?id='+b.id)],folder};
    // An ordinary source tile locked during generation stays marked, and the
    // candidate editor can convert it while preserving its source index.
    const sourceBoard=await get('board?id='+src.id);
    const isOrdinaryA=(t,model)=>t.tile_id===-10&&!t.protected&&
      !model.towers.some(k=>k.x===t.x&&k.y===t.y);
    const lock=sourceBoard.tiles.find(t=>isOrdinaryA(t,sourceBoard)).index;
    const lockedJob=await post('jobs',{mode:'B',params:{lockedIndices:[lock]},sourceIds:[src.id],count:1,seed:53});
    await page.goto(base+'#progress/'+lockedJob.id);await page.waitForURL('**/#review/'+lockedJob.id);
    const [lockedCandidate]=(await get('state')).jobs.find(j=>j.id===lockedJob.id).candidates;
    await page.locator('[data-export-pick="'+lockedCandidate.id+'"]').click();
    await page.locator('[data-action=export-preview]').click();
    await editRow(lockedCandidate.id).getByRole('button',{name:'去编辑',exact:true}).click();
    await modal.getByRole('button',{name:'退出编辑',exact:true}).waitFor();
    await modal.getByRole('button',{name:'返回候选列表'}).click();
    await page.getByRole('button',{name:'返回候选',exact:true}).click();
    const before=await get('board?id='+lockedCandidate.id);
    const toConvert=[before.tiles.find(t=>t.index===lock),...before.tiles.filter(t=>t.index!==lock&&isOrdinaryA(t,before)).slice(0,2)];
    assert.equal(toConvert.length,3);
    await page.locator('[data-edit="'+lockedCandidate.id+'"]').first().click();
    await modal.getByRole('button',{name:'去编辑',exact:true}).click();
    await modal.getByRole('button',{name:/^B 笔刷/}).click();
    for(const t of toConvert){
      await level.evaluate((el,z)=>{el.value=z;el.dispatchEvent(new Event('input'));},t.z);
      await modal.getByLabel('仅看当前层').check();
      const size=await canvas.boundingBox(),step=Math.min(size.width/18,size.height/20);
      await canvas.click({position:{x:(size.width-18*step)/2+(t.x+1)*step,y:(size.height-20*step)/2+(t.y+1)*step}});
    }
    await modal.getByRole('button',{name:'保存编辑'}).click();
    await modal.locator('.be-save-feedback[data-kind=success]').filter({hasText:'锁定的来源普通牌'}).waitFor();
    const changed=(await get('state')).jobs.find(j=>j.id===lockedJob.id).candidates.find(c=>c.parentId===lockedCandidate.id);
    await modal.getByRole('button',{name:'撤回已保存修改'}).click();
    await modal.locator('.be-save-feedback').filter({hasText:'已复用已有版本 · '+lockedCandidate.name}).waitFor();
    assert.equal(await modal.getByRole('button',{name:'上一候选'}).isDisabled(),true);
    await modal.getByRole('button',{name:'下一候选'}).click();
    await modal.getByText(changed.name,{exact:true}).first().waitFor();
    assert.equal(await modal.getByRole('button',{name:'下一候选'}).isDisabled(),true);
    await modal.getByRole('button',{name:'上一候选'}).click();
    await modal.getByText(lockedCandidate.name,{exact:true}).first().waitFor();
    await modal.getByRole('button',{name:'返回候选列表'}).click();
    const after=await get('board?id='+changed.id);
    assert.equal(after.tiles.find(t=>t.index===lock).tile_id,-11);
    // Two batches inherit identical source bytes under different internal IDs.
    // Preview the second candidate before issuing the first; no intervening scan.
    const aliasName=src.name+'copy';
    const alias=execFileSync(python,['-c',`
import sys,board_codec
from codec.wire import parse_fields
raw=sys.stdin.buffer.read()
sys.stdout.buffer.write(b''.join(board_codec.message(2,sys.argv[1].encode()) if f.number==2 else f.raw for f in parse_fields(raw)))
`,aliasName],{input:source,env:runtime});
    const aliasSource=(await post('import',{files:[{name:'copy.bytes',data:alias.toString('base64')}]})).sources[0];
    const aliasJob=await post('jobs',{mode:'B',params:{},sourceIds:[aliasSource.id],count:1,seed:129});
    await page.goto(base+'#progress/'+aliasJob.id);await page.waitForURL('**/#review/'+aliasJob.id);
    const aliasParent=(await get('state')).jobs.find(j=>j.id===aliasJob.id).candidates[0];
    const twin=await post('edit',{id:aliasParent.id,board:after});
    assert.notEqual(twin.id,changed.id);
    const separate=await browser.newPage();
    try{
      await separate.goto(base+'#review/'+aliasJob.id);
      await separate.locator('[data-export-pick="'+twin.id+'"]').click();
      await separate.locator('[data-action=export-preview]').click();
      await separate.locator('#export-rule').fill('copyDelivery');
      await separate.locator('#export-files').getByText(/copyDelivery_m.bytes/).waitFor();
      const request={ids:[changed.id],namingRule:'originalDelivery'};
      const issued=await page.request.post(base+'api/download',{data:request});
      assert.ok(issued.ok(),await issued.statusText());
      const downloaded=await issued.body();
      await separate.locator('[data-action=zip]').click();
      await separate.locator('#export-files').getByText(/已有成品 originalDelivery/).waitFor();
      for(const selector of ['[data-action=zip]','[data-action=confirm-export]','[data-download="'+twin.id+'"]'])
        assert.equal(await separate.locator(selector).isDisabled(),true);
      const retry=await page.request.post(base+'api/download',{data:request});
      assert.ok(retry.ok());assert.deepEqual(await retry.body(),downloaded);
      console.log(src.name+' / '+aliasName+' · 分批交付查重、旧预览拦截、原 ID 字节一致');
    }finally{await separate.close();}

    const output=execFileSync(python,['-c',`
import json,pathlib,sys,zipfile,board_codec,engine
base=pathlib.Path(sys.argv[1])
expected=json.load(sys.stdin)
def contents(b):
    return sorted((t['x'],t['y'],t['z'],t['tile_id']) for t in b['tiles']), sorted((t['x'],t['y'],t['direction']) for t in b['towers'])
with zipfile.ZipFile(base/'delivery.zip') as archive:
    names=archive.namelist()
    assert len(names)==2, names
    model,= [p for p in names if p.endswith('_m.bytes')]
    manifest,= [p for p in names if p.endswith('.manifest.json')]
    assert pathlib.PurePosixPath(manifest).parent.as_posix()=='manifest'
    assert (pathlib.Path(expected['folder'])/manifest).is_file()
    assert not list(pathlib.Path(expected['folder']).glob('*.manifest.json'))
    m=json.loads(archive.read(manifest))
    assert m['candidateId']==expected['id'] and m['parentCandidateId']==expected['old'],m
    assert '手工精修' in m['structure'] and any('全遮盖' in s for s in m['structureWarnings']),m
    raw=archive.read(model)
    assert model==expected['selectedFilename'] and (base/'selected.bytes').read_bytes()==raw
    board=board_codec.decode(raw)
    assert model==board['template_id']+'_m.bytes' and contents(board)==contents(expected['board'])
    promoted=board_codec.decode((pathlib.Path(expected['folder'])/model).read_bytes())
    recolored=board_codec.decode((base/'recolored.bytes').read_bytes())
    assert promoted['template_id']==board['template_id'] and contents(promoted)==contents(recolored)
    assert engine.fingerprint(recolored)==engine.fingerprint(board)
    assert sum(t['tile_id']==engine.B for t in recolored['tiles'])==len(board['tiles'])
models=[]
for i,name in enumerate(expected['names']):
    board=board_codec.decode((base/f'single{i}.bytes').read_bytes())
    assert name==board['template_id']+'_m.bytes' and contents(board)==contents(expected['single'][i])
    models.append(engine.fingerprint(board))
assert models[0]!=models[1]
print('ZIP 和目录仅含指定新版，两次单独下载：',*expected['names'])
`,temp],{env:runtime,input:JSON.stringify(expected)});
    assert.deepEqual(errors,[]);console.log(String(output).trim());

    // Let SQLite commit, then refresh while the browser is still waiting for the receipt.
    for(const fullSessionUnavailable of [false,true]){
      const receiptPage=await browser.newPage();
      if(fullSessionUnavailable)await receiptPage.addInitScript(()=>{
        const save=Storage.prototype.setItem;
        Storage.prototype.setItem=function(key,value){
          if(key==='batch-ui-v2')throw new DOMException('Session full','QuotaExceededError');
          return save.call(this,key,value);
        };
      });
      const atJob=(url,id)=>['#progress/'+id,'#review/'+id].includes(url.hash);
      async function configure(count){
        await receiptPage.goto(base+'#config/C');
        await receiptPage.locator('#connection.online').waitFor();
        await receiptPage.locator('[data-action=back-entry]').click();
        await receiptPage.locator('[data-option=count]').fill(String(count));
      }
      async function create(endpoint){
        if(endpoint==='control'){
          await receiptPage.goto(base+'#review/'+cjob.id);
          await receiptPage.locator('[data-action=back-progress]').click();
          await receiptPage.locator('[data-control=recreate]').click();
          await receiptPage.locator('[data-generate-choice=keep]').click();
        }else{
          await configure(1);
          await receiptPage.locator('#generate').click();
        }
      }
      try{
        for(const endpoint of ['jobs','control']){
          const submitted=[],receipts=[];
          let first,queried,release;
          const committed=new Promise(resolve=>{first=resolve;});
          const checking=new Promise(resolve=>{queried=resolve;});
          const waiting=new Promise(resolve=>{release=resolve;});
          const url='**/api/'+endpoint,lookup='**/api/job-receipt?**';
          await receiptPage.route(url,async route=>{
            const index=submitted.length;
            submitted.push(route.request().postDataJSON());
            const response=await route.fetch();
            assert.ok(response.ok(),await response.text());
            receipts[index]=await response.json();
            if(index===0){first();return;} // Abandon the committed receipt during reload.
            await route.fulfill({response});
          });
          await receiptPage.route(lookup,async route=>{
            const response=await route.fetch();
            queried(await response.json());await waiting;
            await route.fulfill({response});
          });
          const countBefore=(await get('state')).jobs.length;
          async function receiptStep(promise,step){
            let timer;
            const deadline=new Promise((_,reject)=>{
              timer=setTimeout(()=>reject(Error(endpoint+' '+step+' '+receiptPage.url())),30000);
            });
            try{return await Promise.race([promise,deadline]);}
            finally{clearTimeout(timer);}
          }
          await create(endpoint);await receiptStep(committed,'等待提交');
          if(endpoint==='jobs')await receiptPage.locator('[data-option=count]').fill('3');
          await receiptPage.reload();
          assert.deepEqual((await receiptStep(checking,'等待回执查询')).receipt,receipts[0]);
          const locked=receiptPage.locator(endpoint==='jobs'?'#generate':'[data-control=recreate]');
          await locked.waitFor();
          assert.equal(await locked.isDisabled(),true);
          assert.equal(submitted.length,1);assert.equal(submitted[0].seed,undefined);
          assert.match(submitted[0].submissionId,/^[0-9a-f]{32}$/);
          assert.equal((await get('state')).jobs.length,countBefore+1);
          release();await receiptPage.waitForURL(u=>atJob(u,receipts[0].id));
          await create(endpoint);
          await receiptPage.waitForURL(u=>receipts[1]&&atJob(u,receipts[1].id));
          assert.notEqual(submitted[1].submissionId,submitted[0].submissionId);
          assert.notEqual(receipts[1].id,receipts[0].id);
          assert.equal((await get('state')).jobs.length,countBefore+2);
          let unsent;
          await receiptPage.route(url,r=>{
            unsent=r.request().postDataJSON();
            return r.fulfill({status:503,json:{error:'本次请求未到达服务'}});
          },{times:1});
          await create(endpoint);
          await receiptPage.getByText('本次请求未到达服务',{exact:true}).waitFor();
          const retried=receiptPage.waitForResponse(r=>r.url().endsWith('/api/'+endpoint));
          await receiptPage.reload();
          const retriedResult=await (await retried).json();
          await receiptPage.waitForURL(u=>atJob(u,retriedResult.id));
          assert.deepEqual(submitted[2],unsent);
          assert.equal((await get('state')).jobs.length,countBefore+3);
          await receiptPage.unroute(url);await receiptPage.unroute(lookup);
        }
        // A failed lookup is not evidence that the first request never committed.
        // On a successful empty lookup, preserve the current form, including edits.
        const startingCount=(await get('state')).jobs.length,attempts=[];
        receiptPage.on('request',req=>{
          if(req.url().endsWith('/api/jobs'))attempts.push(req.postDataJSON());
        });
        await configure(2);
        await receiptPage.route('**/api/jobs',r=>r.fulfill({status:503,json:{error:'本次创建失败'}}),{times:1});
        await receiptPage.locator('#generate').click();
        await receiptPage.getByText('本次创建失败',{exact:true}).waitFor();
        await receiptPage.locator('[data-option=count]').fill('7');
        await receiptPage.route('**/api/job-receipt?**',r=>r.fulfill({status:503,json:{error:'回执查询暂不可用'}}),{times:1});
        await receiptPage.reload();
        await receiptPage.getByText('回执查询暂不可用',{exact:true}).waitFor();
        assert.equal(await receiptPage.locator('[data-option=count]').inputValue(),'7');
        await receiptPage.reload();
        await receiptPage.getByText('上次提交尚无批次回执，已保留修改后的参数。',{exact:true}).waitFor();
        assert.equal(await receiptPage.locator('[data-option=count]').inputValue(),'7');
        assert.equal(attempts.length,1);assert.equal((await get('state')).jobs.length,startingCount);
        const created=receiptPage.waitForResponse(r=>r.url().endsWith('/api/jobs'));
        await receiptPage.locator('#generate').click();
        const result=await (await created).json();
        await receiptPage.waitForURL(u=>atJob(u,result.id));
        assert.deepEqual(attempts.map(r=>r.count),[2,7]);
        assert.notEqual(attempts[0].submissionId,attempts[1].submissionId);
        assert.equal((await get('state')).jobs.length,startingCount+1);
        console.log((fullSessionUnavailable?'会话已满':'正常会话')+' · 配置和任务详情均找回原批次，503 后保留新草稿，主动提交独立建批');
      }finally{await receiptPage.close();}
    }
  }finally{
    try{if(browser)await browser.close();}
    finally{if(server.exitCode===null){const exited=once(server,'exit');server.kill('SIGTERM');await exited;}
      await fs.rm(temp,{recursive:true,force:true});}
  }
}
run().catch(e=>{console.error(e);process.exitCode=1;});
