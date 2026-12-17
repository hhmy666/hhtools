// Exercise the trial dialog within an already-modal candidate editor.
const assert=require('node:assert/strict');
const fs=require('node:fs/promises');
const path=require('node:path');
const {chromium}=require(process.env.PLAYWRIGHT_PATH||'playwright');
const frontend=path.resolve(__dirname,'../frontend');
const faces=[1000,1001,1002,1003,1004,1005,1006,1007,1000,1000];
const board={towers:[],tiles:faces.map((tile_id,i)=>({x:i%6*2,y:Math.floor(i/6)*3,z:0,tile_id}))};
async function run(){
  const browser=await chromium.launch({executablePath:process.env.CHROME_PATH,headless:true});
  try{
    const page=await browser.newPage({viewport:{width:1280,height:900}});
    page.setDefaultTimeout(5000);
    const errors=[];
    page.on('pageerror',err=>errors.push(String(err)));
    await page.route('https://batch.test/**',async route=>{
      const url=new URL(route.request().url());
      if(url.pathname==='/')return route.fulfill({contentType:'text/html',body:`<!doctype html>
        <meta charset="utf-8"><link rel="stylesheet" href="/styles.css"><link rel="stylesheet" href="/board.css">
        <dialog id="board-dialog"><button>试玩当前候选</button></dialog>
        <script type="module">import {openPlay} from '/play.js';
        window.draft=${JSON.stringify(board)};
        const editor=document.querySelector('dialog'),launch=editor.querySelector('button');
        editor.showModal();
        launch.onclick=()=>openPlay(draft,'测试候选',()=>launch.focus());
        </script>`});
      if(url.pathname==='/api/strategies')return route.fulfill({json:{strategies:{1:{progress:[100],bag:[100]}},pools:[{start:0,list1:[],list2:[]}],enabled:false}});
      const ext=path.extname(url.pathname);
      return route.fulfill({contentType:{'.js':'text/javascript','.css':'text/css','.png':'image/png','.woff2':'font/woff2'}[ext],
        body:await fs.readFile(path.join(frontend,url.pathname))});
    });
    await page.goto('https://batch.test/');
    const launch=page.locator('#board-dialog button');
    await launch.click();
    const dialog=page.locator('.play-dialog');
    const tool=name=>dialog.getByRole('button',{name,exact:true});
    const boardTiles=dialog.locator('.play-tile');
    const shownFace=()=>boardTiles.evaluateAll(buttons=>buttons.map(b=>b.dataset.face));
    const status=dialog.locator('[role=status]');
    await tool('撤回').waitFor();
    assert.equal(await tool('撤回').isDisabled(),true);
    for(let i=0;i<7;i++)await boardTiles.first().click();
    assert.match(await status.textContent(),/背包已满/);
    await tool('背包+1').click();
    assert.equal(await dialog.locator('.play-bag li').count(),8);
    assert.equal(await tool('背包+1').isDisabled(),true);
    await tool('弹簧×3').click();
    const staged=dialog.getByRole('group',{name:'整理区'}).getByRole('button');
    assert.equal(await staged.count(),3);
    await staged.first().click();await tool('撤回').click();assert.equal(await staged.count(),3);
    await tool('抓钩×3').click();
    assert.equal(await boardTiles.count(),0);assert.equal(await staged.count(),6);
    await tool('磁铁').click();
    assert.match(await status.textContent(),/已吸入 2 张/);
    await tool('重新试玩').click();
    assert.deepEqual(await shownFace(),faces.map(String));
    assert.equal(await dialog.locator('.play-bag li').count(),7);
    await page.evaluate(()=>{Math.random=()=>0;});
    await tool('洗牌').click();
    const shuffled=await shownFace();
    assert.notDeepEqual(shuffled,faces.map(String));
    assert.deepEqual([...shuffled].sort(),faces.map(String).sort());
    assert.match(await boardTiles.first().getAttribute('aria-label'),new RegExp('图案 '+shuffled[0]));
    await boardTiles.first().locator('img').evaluate(img=>img.decode());
    const faceUrl=await boardTiles.first().locator('img').getAttribute('src');
    await boardTiles.first().click();
    assert.equal(await dialog.locator('.play-bag img').getAttribute('src'),faceUrl);
    const width=(await dialog.locator('.play-field').boundingBox()).width;
    await tool('全屏').click();
    await tool('退出全屏').waitFor();
    const expandedArea=await dialog.evaluate(el=>{
      const surface=document.fullscreenElement||el;
      const {width,height}=surface.getBoundingClientRect();
      return el.classList.contains('play-expanded')&&width>=innerWidth-1&&height>=innerHeight-1;
    });
    assert.ok(expandedArea,'试玩应占满可用视口');
    assert.ok((await dialog.locator('.play-field').boundingBox()).width>width);
    await page.keyboard.press('Escape');
    await tool('全屏').waitFor();
    assert.equal(await page.evaluate(()=>document.fullscreenElement===null),true);
    await tool('全屏').click();await tool('返回候选').click();
    await dialog.waitFor({state:'detached'});
    assert.equal(await launch.evaluate(b=>document.activeElement===b),true);
    assert.deepEqual(await page.evaluate(()=>window.draft),board);
    // Browser/embedding environments without the API still get a viewport-sized trial.
    await page.evaluate(()=>{Element.prototype.requestFullscreen=undefined;});
    await page.setViewportSize({width:390,height:844});
    await launch.click();await tool('全屏').click();
    const box=await dialog.boundingBox();
    assert.ok(box.width>=389&&box.height>=843);
    assert.equal(await dialog.evaluate(el=>el.scrollWidth<=el.clientWidth),true);
    await page.keyboard.press('Escape');await tool('全屏').waitFor();
    await page.keyboard.press('Escape');await dialog.waitFor({state:'detached'});
    assert.equal(await launch.evaluate(b=>document.activeElement===b),true);
    assert.deepEqual(errors,[]);
    console.log('试玩道具、整理区、满包救局、洗牌图案、全屏与返回焦点验证通过。');
  }finally{await browser.close();}
}
run().catch(error=>{console.error(error);process.exitCode=1;});
