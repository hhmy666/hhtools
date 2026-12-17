// Real browser lifecycle, isolated profile and persisted candidate history.
const assert=require('node:assert/strict');
const fs=require('node:fs/promises');
const path=require('node:path');
const os=require('node:os');
const {spawn}=require('node:child_process');
const {once}=require('node:events');
const {chromium}=require(process.env.PLAYWRIGHT_PATH||'playwright');

async function run(){
  const profile=await fs.mkdtemp(path.join(os.tmpdir(),'batch-life-'));
  const browser=await chromium.launch({executablePath:process.env.CHROME_PATH,headless:true});
  const context=await browser.newContext();
  context.setDefaultTimeout(18000);
  const errors=[];
  context.on('weberror',e=>errors.push(String(e.error())));
  let server,base;
  async function start(){
    const t=Date.now();
    server=spawn(process.env.PYTHON||'python3',['-Bu','scripts/server.py','--desktop','--data',profile],
      {cwd:path.resolve(__dirname,'..'),stdio:['ignore','pipe','inherit']});
    base=String((await once(server.stdout,'data'))[0]).trim();
    const page=await context.newPage();
    const state=page.waitForResponse(r=>r.url().includes('api/state?session=1'));
    await page.goto(base);
    const home=await (await state).json();
    assert.equal(home.jobs.length,0);
    await page.locator('.step-rail [data-step=import].current').waitFor();
    console.log('启动到导入页',Date.now()-t,'ms');
    return page;
  }
  async function waitPages(n){
    for(let i=0;i<60;i++){
      const res=await context.request.get(base+'api/instance');
      if((await res.json()).pages===n)return;
      await new Promise(resolve=>setTimeout(resolve,100));
    }
    assert.fail('连接数应为 '+n);
  }
  try{
    const page=await start();
    const other=await context.newPage();
    await other.goto(base);
    await waitPages(2);
    await other.close();
    await waitPages(1);
    const job=await (await context.request.post(base+'api/jobs',{data:{mode:'C',params:{a:96,b:0,towerCount:0,towerTiles:0,layers:8},count:2,seed:42}})).json();
    await page.goto(base+'#progress/'+job.id);
    await page.reload();
    await page.waitForURL(url=>url.hash==='#review/'+job.id);
    await page.locator('.candidate').first().waitFor();
    await waitPages(1);
    await page.locator('.candidate [data-sim]').first().click();
    await page.locator('#trials').fill('300');
    await page.locator('#run-sim').click();
    await page.locator('[data-live-lab] [data-lab=pause]').waitFor();
    await page.reload();
    await page.locator('dialog[open] .sim-output [data-pressure]').first().waitFor();
    await waitPages(1);
    const before=await (await context.request.get(base+'api/state')).json();
    const ids=before.jobs[0].candidates.map(c=>c.id);
    assert.ok(ids.length);
    assert.ok(before.hasPending);
    await page.close();
    await waitPages(0);
    await new Promise(resolve=>setTimeout(resolve,8000));
    const instance=(await (await context.request.get(base+'api/instance')).json()).instance;
    await context.request.get(base+'api/instance',{headers:{'X-Batch-Launch':instance}});
    await new Promise(resolve=>setTimeout(resolve,3000));
    const reopened=await context.newPage();
    await reopened.goto(base);
    await waitPages(1);
    const end=once(server,'exit'),closed=Date.now();
    await reopened.close();
    await waitPages(0);
    const timeout=setTimeout(()=>server.kill(),16500);
    try{assert.deepEqual(await end,[0,null]);}finally{clearTimeout(timeout);}
    const elapsed=Date.now()-closed;
    assert.ok(elapsed>=9900&&elapsed<16500);
    console.log('末页关闭至退出',elapsed,'ms');
    const fresh=await start();
    await fresh.locator('[data-nav=jobs]').click();
    await fresh.locator('[data-progress="'+job.id+'"]').first().waitFor();
    const full=await (await context.request.get(base+'api/state')).json();
    assert.deepEqual(full.jobs[0].candidates.map(c=>c.id),ids);
    assert.deepEqual(errors,[]);
    console.log('刷新接续、重启和历史候选一致');
  }finally{
    await browser.close();
    if(server&&server.exitCode===null){const exited=once(server,'exit');server.kill();await exited;}
    await fs.rm(profile,{recursive:true,force:true});
  }
}
run().catch(e=>{console.error(e);process.exitCode=1;});
