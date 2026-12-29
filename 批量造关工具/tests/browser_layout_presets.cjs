// Exercise layout configuration through to exported bytes, using a temporary profile.
const assert=require('node:assert/strict');
const fs=require('node:fs/promises');
const os=require('node:os');
const path=require('node:path');
const {spawn,execFileSync}=require('node:child_process');
const {once}=require('node:events');
const {chromium}=require(process.env.PLAYWRIGHT_PATH||'playwright');
const root=path.resolve(__dirname,'..'),python=process.env.PYTHON||'python3';
async function run(){
  const profile=await fs.mkdtemp(path.join(os.tmpdir(),'levelmaker-layout-'));
  const server=spawn(python,['-Bu','scripts/server.py','--data',profile],{cwd:root,stdio:['ignore','pipe','inherit']});
  let browser;
  try{
    const base=await new Promise((resolve,reject)=>{
      server.stdout.once('data',b=>resolve(String(b).trim()));server.once('error',reject);server.once('exit',c=>reject(Error('server exit '+c)));
    });
    browser=await chromium.launch({executablePath:process.env.CHROME_PATH,headless:true});
    const page=await browser.newPage({viewport:{width:1366,height:900}});
    page.setDefaultTimeout(15000);
    const errors=[];page.on('pageerror',err=>errors.push(String(err)));
    const screenshot=async name=>{
      if(process.env.PRESET_SCREENSHOTS)await page.screenshot({path:path.join(process.env.PRESET_SCREENSHOTS,name+'.png')});
    };
    await page.goto(base+'#config/C');
    await page.locator('#connection.online').waitFor();
    const opt=k=>page.locator('[data-option="'+k+'"]');
    async function fixed(key,value){
      await page.locator('#policy-'+key).selectOption('fixed');
      await page.locator('[data-rule-val="'+key+'"][data-side=value]').fill(String(value));
    }
    await opt('count').waitFor();
    assert.equal(await page.locator('#workers-hint,#tower-outside-hint').count(),0);
    const shape=id=>page.locator('.shape-picker input[value='+id+']');
    assert.equal(await page.locator('.shape-picker svg').count(),5);
    for(const id of ['wide','waist','step','wings','auto']){
      await shape(id).check();
      assert.equal((await checkParams()).shape,id);
    }
    assert.equal(await page.locator('.base-area-rule .hint').count(),0);
    for(const policy of ['fixed','random']){
      await page.selectOption('#policy-baseArea',policy);
      const controls=await page.locator('.base-area-rule :is(input,select)').evaluateAll(els=>els.map(e=>e.getBoundingClientRect().toJSON()));
      assert.equal(controls.length,policy==='fixed'?2:3);
      assert.ok(controls.slice(1).every(c=>c.x>controls[0].right&&c.y===controls[0].y&&c.height===controls[0].height));
    }
    await page.selectOption('#policy-baseArea','auto');
    const layers=page.locator('.layer-stack span');
    for(const trend of ['decrease','increase','column','hourglass']){
      await opt('layerTrend').selectOption(trend);
      const widths=await layers.evaluateAll(nodes=>nodes.map(el=>el.getBoundingClientRect().width));
      assert.ok(widths.length>2);
      if(trend==='decrease')assert.ok(widths[0]<widths.at(-1));
      if(trend==='increase')assert.ok(widths[0]>widths.at(-1));
      if(trend==='column')assert.ok(widths.every(w=>w===widths[0]));
      if(trend==='hourglass')assert.ok(widths[1]<widths[0]&&widths[1]<widths.at(-1));
    }
    await opt('layerTrend').selectOption('auto');
    assert.equal(await page.locator('.source-matrix,.new-board-info').count(),0);
    for(const [width,height] of [[1910,970],[1280,800],[1366,900]]){
      await page.setViewportSize({width,height});
      const aligned=await page.locator('.formation .shape-picker>div,.formation .region-grid,.formation select,.formation #tower-outside-normal')
        .evaluateAll(els=>els.map(e=>e.getBoundingClientRect().left));
      assert.ok(Math.max(...aligned)-Math.min(...aligned)<1,JSON.stringify(aligned));
      const layout=await page.evaluate(()=>{
        const rect=s=>document.querySelector(s).getBoundingClientRect();
        return [document.documentElement.scrollHeight-innerHeight,rect('.preset-panel').height-62,
          Math.abs(rect('.preset-panel h3').y+rect('.preset-panel h3').height/2-rect('#preset-name').y-rect('#preset-name').height/2),
          rect('#params-panel').bottom-rect('.submit-strip').top];
      });
      assert.ok(layout.every(delta=>delta<=1),JSON.stringify({width,height,layout}));
    }
    await opt('count').fill('1');
    await page.locator('[data-region=bottom]').click();
    await opt('symmetry').selectOption('center');
    await page.locator('#preset-name').fill('下方双塔');
    await page.locator('[data-preset-action=save]').click();
    const presetChip=name=>page.locator('.preset-chip').filter({has:page.getByRole('button',{name,exact:true})});
    const presetDialog=page.getByRole('dialog',{name:'自定义配置',exact:true});
    async function openPreset(name){
      await presetChip(name).getByRole('button',{name,exact:true}).click();
      await presetDialog.getByRole('heading',{name,exact:true}).waitFor();
      await presetDialog.getByRole('button',{name:'载入',exact:true}).waitFor();
    }
    const chipBounds=await presetChip('下方双塔').boundingBox();
    const saveBounds=await page.getByRole('button',{name:'保存当前配置',exact:true}).boundingBox();
    assert.ok(chipBounds.x>saveBounds.x+saveBounds.width&&Math.abs(chipBounds.y-saveBounds.y)<8);
    await openPreset('下方双塔');
    assert.ok((await presetDialog.boundingBox()).width<=510);
    assert.equal(await presetDialog.getByText('候选数量',{exact:true}).locator('+ dd').innerText(),'1 个');
    assert.equal(await presetDialog.getByText('非塔对称方式',{exact:true}).locator('+ dd').innerText(),'中心对称');
    await presetDialog.getByRole('button',{name:'重命名',exact:true}).click();
    const renameBounds=await presetDialog.locator('.preset-detail-controls').evaluate(actions=>
      Array.from(actions.children,el=>el.getBoundingClientRect().toJSON()));
    assert.ok(renameBounds[0].right<=renameBounds[1].left && renameBounds[1].right<=renameBounds[2].left);
    await page.locator('#preset-rename').fill('全塔在下');
    await page.locator('[data-preset-action=confirm-rename]').click();
    await presetDialog.getByRole('heading',{name:'全塔在下',exact:true}).waitFor();
    await presetDialog.getByRole('button',{name:'关闭',exact:true}).click();
    await presetChip('全塔在下').waitFor();
    await page.locator('[data-region=auto]').click();
    await opt('symmetry').selectOption('x');
    for(const [k,v] of Object.entries({a:36,b:0,layers:6,towerCount:0,towerTiles:0}))await fixed(k,v);
    await opt('normalStyle').selectOption('groups');
    assert.equal(await page.locator('.shape-picker').count(),0);
    const [symmetry,trend]=await Promise.all([opt('symmetry').boundingBox(),opt('layerTrend').boundingBox()]);
    assert.ok(symmetry.y<trend.y&&symmetry.x===trend.x&&symmetry.height===trend.height&&symmetry.width===trend.width);
    await opt('groupBudget').selectOption('fixed');
    await page.locator('[data-group-tiles="0,2"]').fill('8');
    await page.locator('[data-group-tiles="1"]').fill('20');
    await page.locator('#preset-name').fill('横排中厚');
    await page.locator('[data-preset-action=save]').click();
    await presetChip('横排中厚').waitFor();
    await page.locator('#preset-name').fill('待删除配置');
    await page.locator('[data-preset-action=save]').click();
    const disposable=presetChip('待删除配置');
    await disposable.getByRole('checkbox').check();
    await page.locator('[data-preset-action=check]').click();
    await page.locator('.preset-report').waitFor();
    await openPreset('待删除配置');
    page.once('dialog',dialog=>dialog.dismiss());
    await presetDialog.getByRole('button',{name:'删除',exact:true}).click();
    assert.equal(await disposable.count(),1);
    page.once('dialog',dialog=>dialog.accept());
    await presetDialog.getByRole('button',{name:'删除',exact:true}).click();
    await disposable.waitFor({state:'detached'});
    assert.equal(await page.locator('.preset-report').count(),0);
    await page.reload();
    await presetChip('横排中厚').waitFor();
    assert.equal(await disposable.count(),0);
    await fixed('baseArea',8);
    await page.locator('[data-action=generate]').click();
    await page.getByText('3 组至少需要 3 张底牌，即 12 格',{exact:false}).first().waitFor();
    await fixed('baseArea',24);
    await page.locator('#policy-a').selectOption('random');
    const aLimit=side=>page.locator('[data-rule-val="a"][data-side="'+side+'"]');
    await aLimit('max').fill('450');
    await aLimit('min').fill('39');
    await page.locator('[data-action=generate]').click();
    await page.getByText('无塔时 A、B 合计须为 36 张',{exact:false}).first().waitFor();
    assert.equal((await(await page.request.get(base+'api/state')).json()).jobs.length,0);
    await aLimit('min').fill('3');
    await checkParams();
    await page.locator('#policy-baseArea').selectOption('auto');
    await fixed('a',48);
    await fixed('layers',2);
    await opt('groupCount').fill('5');
    await opt('groupCount').press('Tab');
    for(const [indices,n] of [['0,4',3],['1,3',3],['2',36]]){
      await page.locator('[data-group-tiles="'+indices+'"]').fill(String(n));
    }
    await page.locator('[data-action=preflight]').click();
    await page.getByText('第 3 组目标 36 张，当前布局最多 16 张。',{exact:false}).first().waitFor();
    await fixed('a',78);
    await opt('groupLayout').selectOption('sides');
    for(const [indices,n] of [['0',20],['1,2',19],['3',20]]){
      await page.locator('[data-group-tiles="'+indices+'"]').fill(String(n));
    }
    await page.locator('[data-action=generate]').click();
    await page.getByText('左组目标 19 张、最多 18 张；右组目标 19 张、最多 18 张',{exact:false}).first().waitFor();
    await opt('normalStyle').selectOption('ring');
    await fixed('a',24);
    await fixed('layers',4);
    for(const area of [4,8,12]){
      await fixed('baseArea',area);
      await page.locator('[data-action=generate]').click();
      await page.getByText('当前环形至少需要 16 格底座',{exact:false}).first().waitFor();
    }
    await opt('symmetry').selectOption('center');
    await fixed('baseArea',20);
    await page.locator('[data-action=generate]').click();
    await page.getByText('底座面积须为 8 的倍数',{exact:false}).first().waitFor();
    await fixed('baseArea',24);
    assert.equal(await page.getByText('底座面积须为 8 的倍数',{exact:false}).count(),0);
    assert.equal((await checkParams()).baseArea,24);
    assert.equal((await(await page.request.get(base+'api/state')).json()).jobs.length,0);
    await page.locator('[data-action=back-entry]').click();
    const outside=page.getByLabel('沿非塔外圈摆塔',{exact:true});
    assert.equal(await outside.isChecked(),false);
    await opt('count').fill('1');
    await opt('seed').fill('7');
    for(const [k,v] of Object.entries({a:30,b:18,layers:4,towerCount:5,towerTiles:18}))await fixed(k,v);
    for(const region of ['top','left','center','right','bottom'])await page.locator('[data-region='+region+']').click();
    await opt('centerTowerDirection').selectOption('0');
    assert.equal(await page.getByLabel('外围塔展开方向',{exact:true}).inputValue(),'');
    await outside.check();
    await page.locator('#preset-name').fill('四边外圈与中心塔');
    await page.locator('[data-preset-action=save]').click();
    await presetChip('四边外圈与中心塔').waitFor();
    for(const region of ['top','left','right','bottom'])await page.locator('[data-region='+region+']').click();
    assert.equal(await outside.count(),0);
    await page.locator('[data-region=top]').click();
    assert.equal(await outside.isChecked(),false);
    async function checkParams(){
      const request=page.waitForRequest(r=>r.url().endsWith('/api/preflight'));
      await page.locator('[data-action=preflight]').click();
      await page.getByText('参数检查通过。',{exact:true}).waitFor();
      return (await request).postDataJSON().params;
    }
    async function savePreset(name){
      await page.locator('#preset-name').fill(name);
      await page.locator('[data-preset-action=save]').click();
      await presetChip(name).waitFor();
    }
    async function loadPreset(name){
      await openPreset(name);
      await presetDialog.getByRole('button',{name:'载入',exact:true}).click();
      await page.getByText('已载入「'+name+'」。',{exact:true}).waitFor();
      assert.equal(await presetDialog.count(),0);
    }
    const mixedCases=[['上方朝上',['top','center'],'0'],['上方朝下',['center','top'],'2']];
    for(const [name,order,direction] of mixedCases){
      await page.locator('[data-action=back-entry]').click();
      await opt('count').fill('1');await opt('seed').fill('7');
      await fixed('towerCount',2);await fixed('towerTiles',8);
      for(const region of order)await page.locator('[data-region='+region+']').click();
      const outer=page.getByLabel('外围塔展开方向',{exact:true}),center=page.getByLabel('中心塔展开方向',{exact:true});
      assert.equal(await outer.inputValue(),'');
      assert.equal(await center.inputValue(),'');
      await outer.selectOption(direction);
      const independent=await checkParams();
      assert.equal(independent.centerTowerDirection,null);
      assert.equal(independent.towerDirection,Number(direction));
      if(direction==='0')await savePreset('自动中心与上方朝上');
      await center.selectOption('1');
      await outer.selectOption('');
      const automatic=await checkParams();
      assert.equal(automatic.centerTowerDirection,1);
      assert.equal(automatic.towerDirection,undefined);
      await outer.selectOption(direction);
      await savePreset(name);
    }
    // Historical presets omitted the center field and inherited the representative direction.
    const legacy=await page.request.post(base+'api/presets/save',{data:{name:'沿用原方向',config:{mode:'C',count:1,
      params:{towerRegions:['top','center'],towerDirection:2,towerCount:2,towerTiles:8}}}});
    assert.ok(legacy.ok(),await legacy.text());
    await page.reload();
    await loadPreset('沿用原方向');
    assert.equal(await opt('centerTowerDirection').inputValue(),'inherit');
    assert.equal(Object.hasOwn(await checkParams(),'centerTowerDirection'),false);
    await loadPreset('自动中心与上方朝上');
    assert.equal(await opt('centerTowerDirection').inputValue(),'');
    assert.equal(await opt('towerDirection').inputValue(),'0');
    assert.equal((await checkParams()).centerTowerDirection,null);
    for(const [name,,direction] of mixedCases){
      await loadPreset(name);
      assert.equal(await opt('centerTowerDirection').inputValue(),'1');
      assert.equal(await opt('towerDirection').inputValue(),direction);
    }
    await loadPreset('四边外圈与中心塔');
    await page.waitForFunction(()=>document.querySelector('#tower-outside-normal')?.checked);
    assert.equal(await opt('centerTowerDirection').inputValue(),'0');
    const firstChip=await page.locator('.preset-chip').first().boundingBox();
    const saveButton=await page.getByRole('button',{name:'保存当前配置',exact:true}).boundingBox();
    assert.ok(firstChip.x>saveButton.x+saveButton.width&&Math.abs(firstChip.y-saveButton.y)<8);
    await screenshot('presets-desktop');
    await page.setViewportSize({width:390,height:844});
    await openPreset('四边外圈与中心塔');
    const mobileBounds=await presetDialog.boundingBox();
    assert.ok(mobileBounds.x>=12&&mobileBounds.x+mobileBounds.width<=378);
    await screenshot('preset-mobile');
    await page.keyboard.press('Escape');
    await presetDialog.waitFor({state:'hidden'});
    await page.setViewportSize({width:1366,height:900});
    await loadPreset('全塔在下');
    await page.waitForFunction(()=>document.querySelector('[data-region=bottom]')?.getAttribute('aria-pressed')==='true');
    const names=['全塔在下','横排中厚','四边外圈与中心塔',...mixedCases.map(([name])=>name)];
    for(const name of names)await presetChip(name).getByRole('checkbox').check();
    await page.locator('[data-preset-action=check]').click();
    await page.locator('[data-preset-action=submit]').click();
    await page.waitForURL('**/#jobs');
    await page.getByRole('heading',{name:'任务队列',exact:true}).waitFor();
    assert.equal(await page.getByRole('button',{name:'创建任务',exact:true}).count(),0);
    const deadline=Date.now()+120000;
    let state;
    do{
      state=await(await page.request.get(base+'api/state')).json();
      if(state.jobs.length===names.length&&state.jobs.every(j=>['completed','partial','stopped','failed'].includes(j.status)))break;
      await new Promise(resolve=>setTimeout(resolve,200));
    }while(Date.now()<deadline);
    assert.equal(state.jobs.length,names.length);
    for(const job of state.jobs){
      assert.equal(job.status,'completed',JSON.stringify(job.rejections));
      const cid=job.candidates[0].id;
      const response=await page.request.post(base+'api/download',{data:{ids:[cid]}});
      assert.ok(response.ok(),await response.statusText());
      const report=JSON.parse(execFileSync(python,['-B','-c',`
import json,sys,board_codec,engine,normal_layout
b=board_codec.decode(sys.stdin.buffer.read())
n,t=engine._parts(b)
groups=normal_layout._components(n)
report=dict(towers=t,height=b['height'],topEdges=[min(engine._rect(*stack,client)[1] for client in (True,False)) for stack in t],groups=sorted([(len(g),max(z for x,y,z in g)+1) for g in groups]))
if json.loads(sys.argv[1]):
    report['outerError']=engine._perimeter_error(n,[stack for stack in t if stack[:2]!=(8,9)])
print(json.dumps(report))
`,JSON.stringify(!!job.params.towerOutsideNormal)],{env:{...process.env,PYTHONPATH:path.join(root,'scripts')},input:await response.body()}));
      if(job.presetName==='横排中厚'){
        assert.deepEqual(report.groups.map(g=>g[0]),[8,8,20]);assert.equal(report.groups[2][1],6);
        assert.ok(report.groups[0][1]<report.groups[2][1]);assert.equal(report.towers.length,0);
      }else if(job.presetName==='四边外圈与中心塔'){
        assert.equal(report.towers.length,5);
        assert.equal(report.towers.find(([x,y])=>x===8&&y===9)?.[3],0);
        assert.equal(report.outerError,'');
        await page.goto(base+'#review/'+job.id);
        await page.locator('[data-plan-for]').click();
        const detail=page.locator('.plan-readout');
        for(const [label,value] of [['中心塔展开方向','向上'],['外围塔展开方向','自动镜像'],['沿非塔外圈摆塔','开启']]){
          assert.equal(await detail.getByText(label,{exact:true}).locator('+ dd').innerText(),value);
        }
        await page.locator('#edit-plan').click();
        assert.equal(await opt('centerTowerDirection').inputValue(),'0');
        assert.equal(await outside.isChecked(),true);
      }else if(mixedCases.some(([name])=>name===job.presetName)){
        const outer=job.presetName==='上方朝上'?0:2;
        const [upper,middle]=report.towers.toSorted((a,b)=>a[1]-b[1]);
        assert.equal(report.towers.length,2);
        assert.equal(upper[3],outer);assert.equal(middle[3],1);
        assert.deepEqual(middle.slice(0,2),[8,9]);
        await page.goto(base+'#review/'+job.id);
        await page.locator('[data-plan-for]').click();
        const readout=page.locator('.plan-readout');
        assert.equal(await readout.getByText('外围塔展开方向',{exact:true}).locator('+ dd').innerText(),outer===0?'向上':'向下');
        assert.equal(await readout.getByText('中心塔展开方向',{exact:true}).locator('+ dd').innerText(),'向左');
        await page.locator('#edit-plan').click();
        assert.equal(await opt('towerDirection').inputValue(),String(outer));
        assert.equal(await opt('centerTowerDirection').inputValue(),'1');
      }else{
        assert.equal(job.presetName,'全塔在下');assert.equal(report.towers.length,2);
        // Verify both base and unfolded top against the canvas middle.
        for(const top of report.topEdges)assert.ok(top>=(report.height+1)/2);
      }
      console.log(job.presetName,JSON.stringify(report));
    }
    assert.deepEqual(errors,[]);
  }finally{
    await browser?.close();
    if(server.exitCode===null){const exited=once(server,'exit');server.kill();await exited;}
    await fs.rm(profile,{recursive:true,force:true});
  }
}
run().catch(e=>{console.error(e);process.exitCode=1;});
