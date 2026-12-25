// Exercise filters, comparison and undoable geometry edits using fixed browser fixtures.
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const path = require('node:path');
const {chromium} = require(process.env.PLAYWRIGHT_PATH || 'playwright');
const frontend = path.resolve(__dirname, '../frontend');
const board = {
  width:17, height:19,
  tiles:[[3,5,0],[7,9,0],[9,9,0],[8,9,1],[12,13,0],[12,13,1]].map(([x,y,z])=>({x,y,z,tile_id:-10})),
  towers:[{x:12,y:13,direction:1}]
};
const sourceBoard=structuredClone(board);
sourceBoard.tiles.push({x:3,y:5,z:1,tile_id:-10},{x:1,y:15,z:2,tile_id:-11});
const metrics = {count:6, a:6, b:0, layers:2, towerCount:1, towerRatio:33.33, metricVersion:4,
                 layerAreas:{0:12,1:4},visibleAreas:{0:8,1:4}};
const source = {id:'src',name:'来源样本',metrics};
const job = {id:'main',mode:'B',sources:['src'],params:{},status:'completed',progress:[{source:'src',target:4}],
             candidates:Array.from({length:4},(_,i)=>({id:'c'+i,name:'样本'+i,sourceId:'src',metrics}))};
const cropBoard={width:17,height:19,
  tiles:[[3,5,0],[7,5,0],[11,9,0],[11,9,1],[11,13,0],[11,13,1]].map(([x,y,z],index)=>({x,y,z,tile_id:-10,index})),
  towers:[{x:11,y:9,direction:0,index:0},{x:11,y:13,direction:2,index:1}]};
const cropJob={...job,id:'crop',mode:'D',candidates:[{id:'rotations',name:'分区旋转',sourceId:'src',metrics:{...metrics,
  crop:{rotation:0,normalRotation:-90,towerRotation:0,rotationScope:'normal',removed:0,before:[10,10],after:[10,10]}}}]};

async function run(){
  const browser = await chromium.launch({executablePath:process.env.CHROME_PATH,headless:true});
  try {
    const page = await browser.newPage({viewport:{width:1440,height:960},deviceScaleFactor:2});
    page.setDefaultTimeout(5000);
    const errors = [];
    page.on('pageerror',err=>errors.push(String(err)));
    await page.addInitScript(()=>{
      const stroke=CanvasRenderingContext2D.prototype.strokeRect;
      CanvasRenderingContext2D.prototype.strokeRect=function(...rect){
        if(this.strokeStyle==='#68856d'){
          const box=this.canvas.getBoundingClientRect(),unit=Math.min(box.width/18,box.height/20);
          if(unit>0)this.canvas.dataset.testFrame=rect.map(v=>Number((v/unit).toFixed(2))).join(',');
        }
        return stroke.apply(this,rect);
      };
    });
    await page.route('http://batch.test/**',async route=>{
      const url = new URL(route.request().url());
      if(url.pathname==='/api/strategies')return route.fulfill({json:{strategies:{1:{progress:[100],bag:[100]}},pools:[{start:0,list1:[],list2:[]}],enabled:false}});
      if(url.pathname==='/api/assess')return route.fulfill({json:{}});
      if(url.pathname==='/api/state') return route.fulfill({json:{apiVersion:44,cursor:'1',
        ...(url.searchParams.get('since')==='1'?{unchanged:true}:{sources:[source],jobs:[job,cropJob],settings:{maxWorkers:2}})}});
      if(url.pathname==='/api/board'){
        const id=url.searchParams.get('id');
        return route.fulfill({json:id==='src'?sourceBoard:id==='rotations'?cropBoard:board});
      }
      if(url.pathname==='/api/validate') return route.fulfill({json:{errors:[],warnings:[]}});
      const filename = path.join(frontend,url.pathname==='/'?'index.html':url.pathname);
      const mime = {'.html':'text/html','.js':'text/javascript','.css':'text/css'}[path.extname(filename)];
      return route.fulfill({body:await fs.readFile(filename),contentType:mime});
    });
    await page.goto('http://batch.test/#review/main');
    const cards = page.locator('.candidate');
    const select = (field,value)=>page.locator(`[data-filter=${field}]`).selectOption(value);
    const fill = (field,value)=>page.locator(`[data-filter=${field}]`).fill(value);
    await cards.first().waitFor();
    assert.equal(await page.locator('[data-filter=mode]').count(),0);
    assert.deepEqual(await page.locator('[data-filter=source] option').evaluateAll(options=>options.map(o=>o.value)),['','src']);
    await select('source','src');
    assert.equal(await cards.count(),3);
    await select('job','main');
    await page.locator('[data-review-filters] summary').click();
    for(const [field,wrong,right] of [['minCount','7','6'],['minLayers','3','2'],['minTower','34','33']]){
      await fill(field,wrong); assert.equal(await cards.count(),0);
      await fill(field,right); assert.equal(await cards.count(),3);
    }
    await fill('name','样本3'); assert.equal(await cards.count(),1);
    await fill('name','');
    for(const id of ['c0','c1','c2']) await page.locator(`[data-compare-pick=${id}]`).click();
    await page.locator('[data-page="1"]').click();
    await page.locator('[data-compare-pick=c3]').click();
    await page.getByText('最多可并排对比 3 个候选。',{exact:true}).waitFor();
    await page.locator('[data-action=compare]').click();
    const modal = page.locator('#board-dialog');
    await modal.locator('#compare-layer').selectOption('0');
    assert.equal(await modal.locator('[data-compare]').count(),4);  // source plus three selected candidates
    assert.equal(await modal.locator('.layer-table').count(),4);
    const tables = await modal.locator('.layer-table tbody').allTextContents();
    assert.ok(tables.every(table=>table.includes('第 1 层128')));
    await modal.locator('[data-action=close-board]').click();
    await page.locator('.candidate [data-edit=c3]').first().click();
    const clickButton = name=>modal.getByRole('button',{name,exact:true}).click();
    const cycle=(label,n)=>modal.getByRole('button',{name:'定位'+label+'（'+n+'）'});
    const level=modal.getByLabel('显示层');
    assert.equal(await cycle('全遮盖',0).isDisabled(),true);
    await clickButton('去编辑');
    const originalWidth=(await modal.boundingBox()).width;
    await clickButton('全屏');
    await modal.getByRole('button',{name:'退出全屏',exact:true}).waitFor();
    assert.ok((await modal.boundingBox()).width>originalWidth);
    await clickButton('退出全屏');
    await modal.getByRole('button',{name:'全屏',exact:true}).waitFor();
    assert.equal((await modal.boundingBox()).width,originalWidth);
    await modal.locator('.board-workbench').evaluate(el=>{el.requestFullscreen=()=>Promise.reject(new Error('测试窗口不支持全屏'));});
    await clickButton('全屏');
    await modal.getByRole('button',{name:'退出全屏',exact:true}).waitFor();
    assert.ok((await modal.boundingBox()).width>originalWidth);
    await page.keyboard.press('Escape');
    await modal.getByRole('button',{name:'全屏',exact:true}).waitFor();
    assert.equal((await modal.boundingBox()).width,originalWidth);
    assert.equal(await modal.locator('select,.be-coord-input').count(),0);
    assert.equal(await modal.getByLabel('标记挪动').isChecked(),false);
    assert.match(await modal.locator('.be-summary').innerText(),/原模板 8 张 → 候选 6 张 → 草稿 6 张/);
    const sequence=await modal.locator('.be-actions').first().getByRole('button').allTextContents();
    assert.ok(sequence.indexOf('下一候选')<sequence.indexOf('定位全遮盖（2）'));
    assert.ok(sequence.indexOf('定位悬空（1）')<sequence.indexOf('检查阵型'));
    assert.ok(await modal.getByRole('button',{name:'检查阵型'}).evaluate(el=>el.nextElementSibling?.textContent==='试玩当前候选'));
    assert.ok(await modal.locator('.be-tools').evaluate(el=>new Set([...el.children].filter(c=>!c.hidden).map(c=>Math.round(c.getBoundingClientRect().y+c.getBoundingClientRect().height/2))).size<=2));
    const sourceCanvas=modal.locator('.be-card canvas').first();
    const canvasWidth=await sourceCanvas.evaluate(el=>el.width);
    await page.setViewportSize({width:1063,height:775});
    await page.waitForFunction(oldWidth=>{
      const el=document.querySelector('.be-card canvas'),box=el.getBoundingClientRect();
      return el.width!==oldWidth&&el.width===Math.round(box.width*devicePixelRatio)&&el.height===Math.round(box.height*devicePixelRatio);
    },canvasWidth);
    const markerColors=await sourceCanvas.evaluate(el=>{
      const pixels=el.getContext('2d').getImageData(0,0,el.width,el.height).data;
      const colors=new Set();
      for(let i=0;i<pixels.length;i+=4){
        if(pixels[i]===180&&pixels[i+1]===35&&pixels[i+2]===56)colors.add('red');
        if(pixels[i]===36&&pixels[i+1]===94&&pixels[i+2]===219)colors.add('blue');
      }
      return [...colors].sort();
    });
    assert.deepEqual(markerColors,['blue','red']);
    await page.setViewportSize({width:1440,height:960});
    await cycle('悬空',1).click();
    assert.equal(await level.inputValue(),'2');
    assert.match(await modal.locator('p[role=status]').innerText(),/原模板.*1,15,2/);
    await cycle('全遮盖',2).click();assert.equal(await level.inputValue(),'0');
    await cycle('全遮盖',2).click();assert.equal(await level.inputValue(),'1');
    await clickButton('无限制');
    const canvas = modal.locator('.be-card canvas').last();
    async function at(x,y,options={}){
      const {width,height} = await canvas.boundingBox(), unit=Math.min(width/18,height/20);
      await canvas.click({...options,position:{x:(width-18*unit)/2+(x+1)*unit,y:(height-20*unit)/2+(y+1)*unit}});
    }
    async function current(){
      const payload = page.waitForRequest(req=>req.url().endsWith('/api/validate'));
      await clickButton('检查阵型');
      return (await payload).postDataJSON().board;
    }
    const letters=modal.locator('.be-structures button');
    assert.equal(await letters.count(),12);
    assert.ok(await letters.evaluateAll(nodes=>new Set(nodes.map(n=>n.offsetTop)).size===1 &&
      nodes.every(n=>n.scrollWidth<=n.clientWidth+1)));
    await letters.first().click();
    await at(3,5);
    assert.equal((await current()).tiles.at(-1).tile_id,-12);
    assert.equal(await letters.first().textContent(),'C 1 (2)');
    await clickButton('撤销');
    await canvas.press('e');await at(3,5);
    assert.match(await modal.locator('.be-summary').innerText(),/原模板 8 张 → 候选 6 张 → 草稿 7 张/);
    const countsBox=await modal.locator('.be-summary').boundingBox();
    const draftBox=await modal.getByText('草稿已修改，可撤销或保存编辑。',{exact:true}).boundingBox();
    assert.ok(Math.abs(countsBox.y-draftBox.y)<4 && draftBox.x>=countsBox.x+countsBox.width,
      '草稿提示在张数右侧同一行');
    const stacked=structuredClone(board);stacked.tiles.push({x:3,y:5,z:1,tile_id:-11});
    assert.deepEqual(await current(),stacked);
    await cycle('全遮盖',2).click();
    assert.equal(await level.inputValue(),'0');assert.match(await modal.locator('.be-located').innerText(),/原模板 \/ 新模板.*第 1 层 \(3, 5\)/);
    await cycle('全遮盖',2).click();assert.equal(await level.inputValue(),'1');
    await modal.locator('[data-kind=fullyCovered] summary').click();
    await modal.getByRole('button',{name:'原模板 / 新模板 · (3,5) · 第 1 层'}).click();assert.equal(await level.inputValue(),'0');
    await clickButton('下一层');await canvas.press('q');await at(3,5);
    assert.equal((await current()).tiles.at(-1).tile_id,-10);
    await at(3,5,{button:'right'});assert.deepEqual(await current(),board);
    assert.match(await modal.locator('.be-card').last().locator('figcaption').innerText(),/全遮盖 0 张/);
    await page.evaluate(()=>{
      const write=Storage.prototype.setItem;
      Storage.prototype.setItem=function(key,value){
        if(!key.startsWith('level-maker-draft/'))return write.call(this,key,value);
        Storage.prototype.setItem=write;
        throw new DOMException('quota','QuotaExceededError');
      };
    });
    await at(1,15);
    await modal.locator('.be-save-feedback').filter({hasText:'最新修改仅在当前页面中'}).waitFor();
    await modal.getByRole('button',{name:'返回候选列表'}).click();
    await page.getByRole('dialog',{name:'保存本次编辑吗？'}).getByText(/未能暂存到浏览器/).waitFor();
    await page.getByRole('button',{name:'继续编辑',exact:true}).click();
    await cycle('悬空',2).click();assert.match(await modal.locator('p[role=status]').innerText(),/新模板.*1,15,1/);
    await clickButton('撤销');assert.deepEqual(await current(),board);
    await clickButton('重做');assert.equal((await current()).tiles.at(-1).z,1);
    await modal.getByLabel('删除',{exact:true}).check();await at(1,15);
    assert.deepEqual(await current(),board);assert.match(await modal.locator('.be-card').last().locator('figcaption').innerText(),/悬空 0 张/);
    await clickButton('无限制');
    await clickButton('顺时针 90°');
    const rotated = await current();
    assert.deepEqual(rotated.tiles,board.tiles.map(t=>({...t,x:17-t.y,y:t.x+1})));
    assert.deepEqual(rotated.towers,[{x:4,y:13,direction:0}]);
    await clickButton('逆时针 90°'); assert.deepEqual(await current(),board);
    await clickButton('左右镜像');
    const mirrored = await current();
    assert.deepEqual(mirrored.tiles,board.tiles.map(t=>({...t,x:16-t.x})));
    assert.deepEqual(mirrored.towers,[{x:4,y:13,direction:3}]);
    await clickButton('撤销');
    for(let i=0;i<3;i++) await modal.getByRole('button',{name:'整体平移 →'}).click();
    const shifted = await current();
    assert.deepEqual(shifted.tiles,board.tiles.map(t=>({...t,x:t.x+3})));
    await clickButton('居中');
    const centered = await current();
    const point = centered.tiles[0];
    const dx = point.x-board.tiles[0].x, dy=point.y-board.tiles[0].y;
    assert.deepEqual(centered.tiles,board.tiles.map(t=>({...t,x:t.x+dx,y:t.y+dy})));
    assert.deepEqual(centered.towers,board.towers.map(t=>({...t,x:t.x+dx,y:t.y+dy})));
    assert.ok(Math.abs((3+12)/2+dx-8)<=.5 && Math.abs((5+13)/2+dy-9)<=.5);

    await level.focus(); await page.keyboard.press('Home'); await page.keyboard.press('ArrowRight');
    for(const [label,predicate] of [['删除本层',z=>z!==0],['删除本层以上',z=>z===0]]){
      await clickButton(label);
      const confirm = modal.getByRole('dialog');
      await confirm.getByRole('button',{name:'取消'}).click();
      assert.deepEqual(await current(),centered);
      await clickButton(label); await confirm.getByRole('button',{name:/删除 \d+ 张/}).click();
      assert.deepEqual((await current()).tiles,centered.tiles.filter(t=>predicate(t.z)));
      await clickButton('撤销'); assert.deepEqual(await current(),centered);
    }
    await clickButton('返回候选列表');
    await clickButton('关闭不保存');
    await page.goto('http://batch.test/#review/crop');
    const cropRow=page.locator('tr[data-board-mode=D]');
    await cropRow.locator('[data-crop-tag=rotated]').filter({hasText:'已旋转'}).waitFor();
    assert.match(await cropRow.locator('[data-crop-summary]').innerText(),/非塔区逆时针旋转 90°/);
    const frame='canvas[data-test-frame="3,3,12,14"]';
    await cropRow.locator(frame).nth(1).waitFor();
    await cropRow.locator('[data-preview]').click();
    await modal.locator('.compare-grid '+frame).waitFor();
    await clickButton('关闭');
    await cropRow.locator('[data-edit-now]').click();
    await modal.locator('.be-card '+frame).nth(1).waitFor();
    await clickButton('试玩当前候选');
    await page.locator('.play-field '+frame).waitFor();
    await page.getByRole('button',{name:'返回候选',exact:true}).click();
    const scope=modal.getByRole('combobox',{name:'旋转范围'});
    const size=modal.locator('.be-card').last().locator('.be-projected-size');
    assert.equal(await size.innerText(),'草稿外框 10 × 10.2 格 · 符合 12 × 14 间隔');
    assert.ok((await scope.boundingBox()).width<115);
    assert.ok(await modal.locator('.be-tools').evaluate(el=>el.scrollWidth<=el.clientWidth+1));
    await clickButton('神奇画笔');
    const chosen=modal.locator('.be-magic-tools .be-label');
    await at(11,9);await at(11,13);
    assert.equal(await chosen.innerText(),'已选 4 张');
    await clickButton('选区平移 ←');
    const brushed=await current();
    assert.deepEqual(brushed.tiles,cropBoard.tiles.map((t,i)=>i<2?t:{...t,x:t.x-1}));
    assert.deepEqual(brushed.towers,cropBoard.towers.map(t=>({...t,x:t.x-1})));
    await clickButton('顺时针 90°');
    const turned=await current();
    assert.deepEqual(turned.tiles.slice(0,2),cropBoard.tiles.slice(0,2));
    assert.deepEqual(turned.towers.map(t=>[t.x,t.y,t.direction]),[[12,11,3],[8,11,1]]);
    await clickButton('撤销');assert.deepEqual(await current(),brushed);
    await clickButton('撤销');assert.deepEqual(await current(),cropBoard);
    await at(11,9);
    await clickButton('选中塔转向右');
    assert.equal(await chosen.innerText(),'已选 2 张');
    assert.deepEqual(await current(),{...cropBoard,towers:[{...cropBoard.towers[0],direction:3},cropBoard.towers[1]]});
    await clickButton('撤销');assert.deepEqual(await current(),cropBoard);
    await clickButton('下一层');
    await modal.getByLabel('仅看当前层').check();
    await at(11,9);assert.equal(await chosen.innerText(),'已选 2 张');
    await at(11,9,{modifiers:['Shift']});assert.equal(await chosen.innerText(),'已选 0 张');
    async function stroke(from,to){
      await canvas.scrollIntoViewIfNeeded();
      const bounds=await canvas.boundingBox(),u=Math.min(bounds.width/18,bounds.height/20);
      const screen=([x,y])=>[bounds.x+bounds.width/2+(x-8)*u,bounds.y+bounds.height/2+(y-9)*u];
      await page.mouse.move(...screen(from));await page.mouse.down();
      await page.mouse.move(...screen(to),{steps:6});await page.mouse.up();
    }
    await stroke([3,5],[7,5]);assert.equal(await chosen.innerText(),'已选 2 张');
    await clickButton('拖动选区');await stroke([3,5],[4,6]);
    const dragged=await current();
    assert.deepEqual(dragged.tiles,cropBoard.tiles.map((t,i)=>i<2?{...t,x:t.x+1,y:t.y+1}:t));
    await clickButton('撤销');assert.deepEqual(await current(),cropBoard);
    await clickButton('神奇画笔');await clickButton('无限制');
    await clickButton('放置向左塔底座');await at(7,15);
    const added=await current();
    assert.deepEqual(added.towers.at(-1),{x:7,y:15,direction:1});
    assert.deepEqual(added.tiles.slice(-2),[0,1].map(z=>({x:7,y:15,z,tile_id:-10})));
    await clickButton('撤销');assert.deepEqual(await current(),cropBoard);
    await clickButton('重做');assert.deepEqual(await current(),added);
    await clickButton('撤销');await clickButton('放置向左塔底座');
    assert.equal(await scope.inputValue(),'board');
    await clickButton('顺时针 90°');
    const whole=await current();
    assert.deepEqual(whole.tiles,cropBoard.tiles.map(t=>({...t,x:17-t.y,y:t.x+1})));
    await clickButton('撤销');assert.deepEqual(await current(),cropBoard);
    await scope.selectOption('normal');await clickButton('顺时针 90°');
    const normals=await current();
    assert.equal(await size.innerText(),'草稿外框 8 × 12.2 格 · 符合 12 × 14 间隔');
    assert.deepEqual(normals.tiles.slice(0,2),cropBoard.tiles.slice(0,2).map(t=>({...t,x:5,y:t.x})));
    assert.deepEqual(normals.tiles.slice(2),cropBoard.tiles.slice(2));
    assert.deepEqual(normals.towers,cropBoard.towers);
    await clickButton('撤销');assert.deepEqual(await current(),cropBoard);
    await clickButton('重做');assert.deepEqual(await current(),normals);
    await clickButton('逆时针 90°');assert.deepEqual(await current(),cropBoard);
    await scope.selectOption('towers');await clickButton('逆时针 90°');
    const towers=await current();
    assert.equal(await size.innerText(),'草稿外框 12.2 × 8 格 · 超过 12 × 14 间隔');
    assert.deepEqual(towers.tiles.slice(0,2),cropBoard.tiles.slice(0,2));
    assert.deepEqual(towers.tiles.slice(2),cropBoard.tiles.slice(2).map(t=>({...t,x:t.y,y:11})));
    assert.deepEqual(towers.towers,cropBoard.towers.map(t=>({...t,x:t.y,y:11,direction:(t.direction+1)%4})));
    await clickButton('撤销');assert.deepEqual(await current(),cropBoard);
    await scope.selectOption('towerDirections');await clickButton('顺时针 90°');
    assert.deepEqual(await current(),{...cropBoard,towers:cropBoard.towers.map(t=>({...t,direction:(t.direction+3)%4}))});
    assert.deepEqual(errors,[]);
    console.log('候选筛选、三项对比、笔刷、整板与分区旋转、塔原位转向、镜像、居中、删层及撤销通过');
  } finally { await browser.close(); }
}
run().catch(err=>{console.error(err);process.exitCode=1;});
