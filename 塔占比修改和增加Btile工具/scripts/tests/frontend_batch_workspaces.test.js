'use strict';
const test=require('node:test');
const assert=require('node:assert/strict');
const batches=require('../../frontend/assets/batch-workspaces.js');
const id='job-'+'a'.repeat(32),workspace='workspace-'+'b'.repeat(32);
test('batch split counts preserve every template and differ by at most one',()=>{
  assert.deepEqual(batches.splitCounts(300,3),[100,100,100]);
  assert.deepEqual(batches.splitCounts(302,3),[101,101,100]);
  assert.throws(()=>batches.splitCounts(2,3));
  assert.throws(()=>batches.splitCounts(10,0));
});
test('automatic batch count follows parallel capacity, caps at input count, and permits manual choices',()=>{
  assert.equal(batches.resolveBatchCount(241,'',3),3);
  assert.equal(batches.resolveBatchCount(2,'auto',8),2);
  assert.equal(batches.resolveBatchCount(241,'5',3),5);
  assert.throws(()=>batches.resolveBatchCount(2,'3',3));
});
test('embedded batches have explicit trusted identity and independent storage keys',()=>{
  const context=batches.embeddingContext(batches.frameUrl(id,workspace,'第1批').split('?')[1]);
  assert.equal(context.embedded,true);assert.equal(context.jobId,id);assert.equal(context.workspaceId,workspace);
  assert.notEqual(batches.storageKey(context,'current-job'),batches.storageKey({embedded:false},'current-job'));
  assert.notEqual(batches.storageKey(context,'current-job'),batches.storageKey({...context,jobId:'job-'+'c'.repeat(32)},'current-job'));
  assert.equal(batches.embeddingContext('?embedded=1&job_id=wrong').embedded,false);
});
test('overall progress counts templates rather than averaging child percentages',()=>{
  assert.deepEqual(batches.progressView({progress:{completed:101,total:300,percent:34},jobs:[{progress:{completed:100,total:100}},{progress:{completed:1,total:200}}]}),{completed:101,total:300,percent:33});
  assert.equal(batches.progressView({preparation_status:'preparing',progress:{completed:0,total:300}}).percent,0);
  assert.equal(batches.progressView({progress:{completed:100,total:300,percent:100}}).percent,33);
  assert.equal(batches.progressView({status:'running',progress:{completed:300,total:300}}).percent,99);
});
test('cross-frame events require the registered same-origin sender and job identity',()=>{
  const sender={};const frame={contentWindow:sender};
  const event={origin:'http://127.0.0.1:8766',source:sender,data:{type:'tower-batch-state',job_id:id}};
  assert.equal(batches.acceptFrameEvent(event,'http://127.0.0.1:8766',new Map([[id,frame]])),id);
  assert.equal(batches.acceptFrameEvent({...event,origin:'https://example.com'},event.origin,new Map([[id,frame]])),null);
  assert.equal(batches.acceptFrameEvent({...event,source:{}},event.origin,new Map([[id,frame]])),null);
  assert.equal(batches.acceptFrameEvent({...event,data:{...event.data,job_id:'job-'+'c'.repeat(32)}},event.origin,new Map([[id,frame]])),null);
});
test('known terminal export failure can restart while partial results remain reviewable',()=>{
  assert.equal(batches.exportTaskResult({status:'running'}),null);
  const result={ok:false,items:[{status:'failed'}]};
  assert.equal(batches.exportTaskResult({status:'failed',result}),result);
  assert.throws(()=>batches.exportTaskResult({status:'failed',error:{message:'目标已变化'}}),error=>error.terminalExportFailure&&error.message==='目标已变化');
});

function controllerHarness(request){
  const elements=new Map(),storage=new Map(),timers=new Map(),listeners={},delays=[];let sequence=0;
  function element(id){
    const classes=new Set();
    if(!elements.has(id))elements.set(id,{id,hidden:id==='batch-workspace',value:'',dataset:{},children:[],listeners:{},classList:{contains:value=>classes.has(value),toggle(){},add:value=>classes.add(value),remove:value=>classes.delete(value)},parentElement:{children:[],querySelector:()=>null},querySelectorAll:()=>[],querySelector:()=>null,
      style:{setProperty(key,value){this[key]=value;}},getBoundingClientRect:()=>({top:500,height:600}),addEventListener(type,listener){this.listeners[type]=listener;},setAttribute(){},append(child){this.children.push(child);},remove(){},focus(){},scrollIntoView(){}});
    return elements.get(id);
  }
  const document={getElementById:element,querySelectorAll:()=>[],body:element('body'),activeElement:null,createElement:()=>({...element('frame'+ ++sequence),contentWindow:{scrollX:0,scrollY:320,postMessage(){},scrollTo(x,y){this.scrollX=x;this.scrollY=y;}}})};
  const window={innerHeight:720,scrollY:0,scrollTo(value){this.scrollY=value.top;},location:{origin:'http://127.0.0.1'},localStorage:{getItem:key=>storage.get(key),setItem:(key,value)=>storage.set(key,value),removeItem:key=>storage.delete(key)},setTimeout(fn,delay){delays.push(delay);const id=++sequence;timers.set(id,fn);return id;},clearTimeout:id=>timers.delete(id),addEventListener:(type,fn)=>listeners[type]=fn,requestAnimationFrame:fn=>fn(),crypto:{randomUUID:()=>String(++sequence)}};
  const fs=require('node:fs'),vm=require('node:vm');
  const source=fs.readFileSync(require('node:path').join(__dirname,'../../frontend/assets/app.js'),'utf8');
  const begin=source.indexOf('function setDialogPending('),end=source.indexOf('\nfunction abortableDelay(',begin);
  const pendingContext={all:()=>[element('workspace-export-directory'),element('workspace-export-confirm')]};
  vm.runInNewContext(source.slice(begin,end),pendingContext);
  element('workspace-export-confirm').disabled=true;
  const controller=batches.createController({document,window,request,openDialog(){},closeDialog(){},setDialogPending:pendingContext.setDialogPending});
  return {controller,element,timers,listeners,window,delays};
}
const workspaceState=id=>({workspace_id:id,status:'succeeded',jobs:[],progress:{completed:1,total:1}});
const deferred=()=>{let resolve,reject;const promise=new Promise((yes,no)=>{resolve=yes;reject=no;});return {promise,resolve,reject};};

test('opening a later workspace ignores a slower earlier response',async()=>{
  const first=deferred(),second=deferred(),a='workspace-'+'a'.repeat(32),b='workspace-'+'b'.repeat(32);
  const {controller}=controllerHarness(url=>url.endsWith(a)?first.promise:second.promise);
  const loadingA=controller.load(a),loadingB=controller.load(b);
  second.resolve(workspaceState(b));await loadingB;first.resolve(workspaceState(a));await loadingA;
  assert.equal(controller.workspace().workspace_id,b);
});

test('an old in-flight poll does not suppress polling the newly opened workspace',async()=>{
  const old=deferred(),a='workspace-'+'a'.repeat(32),b='workspace-'+'b'.repeat(32);let currentPolls=0;
  const {controller}=controllerHarness(url=>{
    if(url.endsWith(a))return old.promise;
    if(url.endsWith(b)){currentPolls++;return Promise.resolve(workspaceState(b));}
    return Promise.resolve({generation_concurrency:3});
  });
  await controller.load(a,workspaceState(a));const pending=controller.refresh();
  await controller.load(b,workspaceState(b));await controller.refresh();
  assert.equal(currentPolls,1);old.resolve(workspaceState(a));await pending;
  assert.equal(controller.workspace().workspace_id,b);
});

test('editing the export directory invalidates the previously confirmed destination',async()=>{
  const id='workspace-'+'a'.repeat(32),calls=[];
  const {controller,element}=controllerHarness(async(url,options)=>{
    calls.push(options?.json);return {plan_id:'plan-a',confirmation_token:'token',items:[{classification:'create',filename:'a_m.bytes'}]};
  });
  await controller.load(id,workspaceState(id));element('export-directory').value='/tmp/first';
  await element('workspace-export-all').listeners.click();
  assert.equal(element('workspace-export-confirm').disabled,false);
  element('workspace-export-directory').value='/tmp/second';element('workspace-export-directory').listeners.input();
  await element('workspace-export-confirm').listeners.click();
  assert.deepEqual(calls.map(row=>[row.action,row.export_root]),[['preview_start','/tmp/first'],['preview_start','/tmp/second']]);
});

test('all-batch export refreshes the matching saved preview without dropping a manual draft',async()=>{
  const fs=require('node:fs'),vm=require('node:vm');
  const app=fs.readFileSync(require('node:path').join(__dirname,'../../frontend/assets/app.js'),'utf8');
  const begin=app.indexOf('async function refreshBatchOutput('),end=app.indexOf('\nfunction cancelPolling(',begin);
  const tiles=[{index:1,x:4,y:5,z:0}],draft={additions:[{x:6,y:5,z:0}]};
  const state={currentJobId:'job-a',previewTemplateKey:'tile-a',previewRequest:1,templatePreview:{artifact_id:'old',output:{tiles}},manualDraft:draft,resultPreviewCache:new Map([['old',{}]])};let loaded=0,rendered=0;
  const context={state,encodeURIComponent,invalidatePlans(){},loadJob:async()=>loaded++,apiRequest:async()=>({artifact_id:'renamed',output:{tiles}}),renderTemplatePreview(){rendered++;},showToast(){}};
  vm.runInNewContext(app.slice(begin,end),context);await context.refreshBatchOutput();
  assert.equal(loaded,1);assert.equal(rendered,1);assert.equal(state.templatePreview.artifact_id,'renamed');assert.equal(state.manualDraft,draft);assert.equal(state.resultPreviewCache.size,0);
});

test('all-batch export refresh does not rebase a draft onto changed tile content',async()=>{
  const fs=require('node:fs'),vm=require('node:vm');
  const app=fs.readFileSync(require('node:path').join(__dirname,'../../frontend/assets/app.js'),'utf8');
  const begin=app.indexOf('async function refreshBatchOutput('),end=app.indexOf('\nfunction cancelPolling(',begin);
  const preview={artifact_id:'old',output:{tiles:[{x:1}]}},draft={};
  const state={currentJobId:'job-a',previewTemplateKey:'tile-a',previewRequest:1,templatePreview:preview,manualDraft:draft,resultPreviewCache:new Map()};
  const context={state,encodeURIComponent,invalidatePlans(){},loadJob:async()=>{},apiRequest:async()=>({artifact_id:'other',output:{tiles:[{x:2}]}}),renderTemplatePreview(){},showToast(){}};
  vm.runInNewContext(app.slice(begin,end),context);await context.refreshBatchOutput();
  assert.equal(state.templatePreview,preview);assert.equal(state.manualDraft,draft);assert.equal(state.manualError,true);
});

test('batch editor dialogs use the full viewport then restore both outer and child scroll positions',async()=>{
  const {controller,element,listeners,window}=controllerHarness(async()=>({}));
  const data={...workspaceState(workspace),jobs:[{job_id:id,label:'批次 1',status:'succeeded',progress:{completed:1,total:1}}]};
  await controller.load(workspace,data);
  const frame=element('batch-frames').children[0];
  const event={origin:'http://127.0.0.1',source:frame.contentWindow,data:{type:'tower-batch-modal',job_id:id,open:true}};
  window.scrollY=1600;
  await listeners.message(event);assert.equal(frame.classList.contains('is-modal'),true);
  frame.contentWindow.scrollY=0;window.scrollY=0;
  await listeners.message({...event,data:{...event.data,open:false}});
  assert.equal(frame.classList.contains('is-modal'),false);assert.equal(frame.contentWindow.scrollY,320);
  assert.equal(window.scrollY,1600);
});

test('each batch remembers its own outer scroll position and polling never resets it',async()=>{
  const other='job-'+'c'.repeat(32);
  const data={...workspaceState(workspace),jobs:[id,other].map((job_id,index)=>({job_id,label:`批次 ${index+1}`,status:'succeeded',progress:{completed:1,total:1}}))};
  const {controller,window}=controllerHarness(async(url)=>url==='/api/execution'?{}:data);
  await controller.load(workspace,data);
  window.scrollY=1600;controller.activate(other);assert.equal(window.scrollY,0);
  window.scrollY=400;controller.activate(id);assert.equal(window.scrollY,1600);
  await controller.refresh();assert.equal(window.scrollY,1600);
  controller.activate(other);assert.equal(window.scrollY,400);
});

test('each batch tab contains its own labelled compact progress',async()=>{
  const {controller,element}=controllerHarness(async()=>({}));
  await controller.load(workspace,{...workspaceState(workspace),jobs:[{job_id:id,label:'批次 1',status:'running',progress:{completed:2,total:8}}]});
  assert.match(element('batch-tabs').innerHTML,/<progress[^>]*value="25"[^>]*aria-label="批次 1进度"/);
});

test('trusted child height expands the page and ignores invalid or foreign reports',async()=>{
  const {controller,element,listeners}=controllerHarness(async()=>({}));
  await controller.load(workspace,{...workspaceState(workspace),jobs:[{job_id:id,label:'批次 1',status:'running',progress:{completed:2,total:8}}]});
  const frame=element('batch-frames').children[0];
  const event={origin:'http://127.0.0.1',source:frame.contentWindow,data:{type:'tower-batch-layout',job_id:id,height:4200}};
  await listeners.message(event);
  assert.equal(frame.style['--batch-content-height'],'4200px');
  await listeners.message({...event,data:{...event.data,height:-1}});
  await listeners.message({...event,origin:'https://example.com',data:{...event.data,height:9000}});
  assert.equal(frame.style['--batch-content-height'],'4200px');
});

test('stop all invokes only the selected workspace and refreshes the group',async()=>{
  const calls=[];
  const data={...workspaceState(workspace),status:'running',jobs:[{job_id:id,label:'批次 1',status:'running',progress:{completed:2,total:8}}]};
  const {controller,element}=controllerHarness(async(url,options)=>{calls.push([url,options]);return {...data,stop_requested:true};});
  await controller.load(workspace,data);
  assert.equal(element('workspace-stop-all').disabled,false);
  await element('workspace-stop-all').listeners.click();
  assert.equal(calls[0][0],`/api/workspaces/${workspace}/stop`);
  assert.equal(calls[0][1].method,'POST');
});

test('embedded layout reports content height only to its parent, without a viewport-height feedback loop',()=>{
  const sent=[],callbacks=[],parent={postMessage:(data,origin)=>sent.push([data,origin])};
  let height=2400;
  const document={querySelector:()=>({getBoundingClientRect:()=>({height})})};
  const listeners={};
  const window={parent,location:{origin:'http://127.0.0.1'},requestAnimationFrame:fn=>fn(),addEventListener:(type,fn)=>listeners[type]=fn,
    ResizeObserver:class {constructor(fn){callbacks.push(fn);}observe(){}},};
  batches.mountEmbeddedLayout({document,window,context:{embedded:true,jobId:id}});
  assert.equal(sent.at(-1)[0].height,2400);
  height=1200;callbacks[0]();assert.equal(sent.at(-1)[0].height,1200);
  height=0;callbacks[0]();assert.equal(sent.at(-1)[0].height,1200);
  assert.equal(sent[0][1],'http://127.0.0.1');
});

test('finished groups poll infrequently and trusted child changes refresh immediately',async()=>{
 const id='workspace-'+'a'.repeat(32),job='job-'+'b'.repeat(32);let calls=0;
 const value={...workspaceState(id),preparation_status:'ready',jobs:[{job_id:job,status:'succeeded',revision:1,progress:{completed:1,total:1}}]};
 const h=controllerHarness(async()=>{calls++;return value;});await h.controller.load(id,value);
 assert.equal(h.delays.at(-1),15000);
 const frame=h.element('batch-frames').children[0];
 await h.listeners.message({origin:'http://127.0.0.1',source:frame.contentWindow,data:{type:'tower-batch-state',job_id:job,revision:2}});
 assert.ok(calls>0);
});

test('all-batch preview reads the shared bottom naming and directory, including after switching batches',async()=>{
 const calls=[],other='job-'+'c'.repeat(32);
 const h=controllerHarness(async(url,options)=>{calls.push(options?.json);return {plan_id:'plan-a',items:[{classification:'create',filename:'noTa_m.bytes'}]};});
 await h.controller.load(workspace,{...workspaceState(workspace),jobs:[id,other].map(job_id=>({job_id,status:'succeeded',progress:{completed:1,total:1}}))});
 h.element('export-directory').value='/tmp/shared-output';
 h.element('export-naming-rule').value='noT{原模板ID}';h.element('export-naming-rule').dataset.edited='true';
 h.controller.activate(other);
 await h.element('workspace-export-all').listeners.click();
 assert.equal(calls[0].export_root,'/tmp/shared-output');
 assert.equal(calls[0].naming_rule,'noT{原模板ID}');
 assert.equal(h.element('workspace-export-directory').value,'/tmp/shared-output');
 assert.equal(h.element('preview-export-bottom-button').textContent,'导出全部批次');
 assert.equal(h.element('preview-export-bottom-button').disabled,false);
 assert.equal(h.element('download-zip-button').textContent,'下载全部批次 ZIP');
});

test('all-batch ZIP uses the same edited naming and omits a naming override until edited',async()=>{
 const calls=[];const h=controllerHarness(async(url,options)=>{calls.push([url,options]);return {};});
 h.window.URL={createObjectURL:()=>'/zip',revokeObjectURL(){}};
 await h.controller.load(workspace,workspaceState(workspace));
 await h.element('workspace-download-all').listeners.click();
 h.element('export-naming-rule').dataset.edited='true';h.element('export-naming-rule').value='noT{原模板ID}';
 await h.element('workspace-download-all').listeners.click();
 assert.equal(calls[0][0],`/api/workspaces/${workspace}/download`);
 assert.deepEqual(calls.map(x=>x[1].json),[{}, {naming_rule:'noT{原模板ID}'}]);
});

test('shared settings invalidate the old preview and dialog directory edits update the bottom config',async()=>{
 const calls=[];const h=controllerHarness(async(url,options)=>{calls.push(options?.json);return {plan_id:'plan-a',items:[{classification:'create'}]};});
 await h.controller.load(workspace,workspaceState(workspace));h.element('export-directory').value='/tmp/first';
 await h.element('workspace-export-all').listeners.click();
 h.element('export-naming-rule').value='changed{原模板ID}';h.element('export-naming-rule').dataset.edited='true';
 h.controller.invalidateDeliverySettings();
 assert.equal(h.element('workspace-export-confirm').textContent,'重新预览');
 h.element('workspace-export-directory').value='/tmp/second';h.element('workspace-export-directory').listeners.input();
 assert.equal(h.element('export-directory').value,'/tmp/second');
 await h.element('workspace-export-confirm').listeners.click();
 assert.equal(calls.at(-1).action,'preview_start');assert.equal(calls.at(-1).naming_rule,'changed{原模板ID}');assert.equal(calls.at(-1).export_root,'/tmp/second');
});

test('a lost all-batch preview response can reopen and retry the original request',async()=>{
 const calls=[];const h=controllerHarness(async(url,options)=>{calls.push(options.json);if(calls.length===1)throw new Error('connection lost');return {plan_id:'plan-a',items:[]};});
 await h.controller.load(workspace,{...workspaceState(workspace),jobs:[{job_id:id,status:'succeeded'}]});h.element('export-directory').value='/tmp/output';
 await h.element('workspace-export-all').listeners.click();
 assert.equal(h.element('workspace-export-all').disabled,false);
 await h.element('workspace-export-all').listeners.click();
 assert.deepEqual(calls[0],calls[1]);
});
