'use strict';
const test=require('node:test'),assert=require('node:assert/strict'),vm=require('node:vm'),fs=require('node:fs');
const source=fs.readFileSync(require('node:path').join(__dirname,'../../frontend/assets/app.js'),'utf8');
const VM=require('../../frontend/assets/view-model.js');
function load(name,context){const start=source.indexOf(`function ${name}(`),end=source.indexOf('\nfunction ',start+1);vm.runInNewContext(source.slice(start,end),context);}
test('manual edits and batch centering have independent badges',()=>{
 for(const row of [{edited:true},{edited:true,centered:true}])assert.equal(VM.normalizeTemplate(row,'one',0).adjusted,true);
 const centered=VM.normalizeTemplate({edited:false,centered:true,plan_summary:{translation:{dx:0,dy:1}}},'one',0);
 assert.equal(centered.adjusted,false);assert.equal(centered.centered,true);
 assert.equal(VM.normalizeTemplate({edited:false,centered:false},'one',0).adjusted,false);
});
test('pinning keeps selected order stable across updated job payloads',()=>{
 const rows=[{key:'a'},{key:'b'},{key:'c'}];
 const pinned=VM.orderResultRows(rows,['c','a','b']);
 assert.deepEqual(pinned.map(row=>row.key),['c','a','b']);
 assert.deepEqual(rows.map(row=>row.key),['a','b','c']);
 assert.deepEqual(VM.orderResultRows([{key:'a'},{key:'b'},{key:'c'},{key:'d'}],['c','a','b']).map(row=>row.key),['c','a','b','d']);
});
test('closing comparison restores its replaced row focus without scrolling to the export heading',()=>{
 const focus=[],scroll=[],region={scrollLeft:0},shell={inert:true};
 const row={dataset:{previewTemplate:'one'},focus:options=>focus.push(options)};
 const context={state:{currentJobId:'job',previewReturnPosition:{jobId:'job',key:'one',x:0,y:1500,tableX:90}},
  translationPending:()=>false,all:()=>[row],byId:id=>id==='app-shell'?shell:{closest:()=>region},window:{scrollTo:(...args)=>scroll.push(args)}};
 load('closeDialog',context);
 context.closeDialog({id:'template-preview-dialog',open:true,dataset:{},close(){this.open=false;}});
 assert.deepEqual(JSON.parse(JSON.stringify(focus)),[{preventScroll:true}]);assert.deepEqual(scroll,[[0,1500]]);assert.equal(region.scrollLeft,90);
});
test('thumbnail requests remain bounded across rerenders and stale artifacts never paint',async()=>{
 let observer;const requests=[],buttons=Array.from({length:6},(_,i)=>({dataset:{resultThumbnail:String(i),artifact:'a'+i},isConnected:true,innerHTML:''}));
 const state={currentJobId:'job',resultPreviewCache:new Map(),resultPreviewWork:{active:0,queue:[],inflight:new Set()}};
 const context={state,window:{IntersectionObserver:class{constructor(fn){this.fn=fn;observer=this;}observe(){}unobserve(){}disconnect(){}},TowerTemplatePreview:{thumbnailMarkup:b=>b?'real':'none'}},
  all:()=>buttons,byId:()=>({}),encodeURIComponent,apiRequest:url=>new Promise(resolve=>requests.push({url,resolve}))};
 load('observeResultThumbnails',context);context.observeResultThumbnails({id:'job'});
 observer.fn(buttons.map(target=>({target,isIntersecting:true})));assert.equal(requests.length,4);
 context.observeResultThumbnails({id:'job'});observer.fn(buttons.map(target=>({target,isIntersecting:true})));assert.equal(requests.length,4);
 requests[0].resolve({artifact_id:'stale',source:{},output:{}});await new Promise(setImmediate);
 assert.equal(buttons[0].innerHTML,'');assert.equal(requests.length,5);
 requests[1].resolve({artifact_id:'a1',source:{},output:{}});await new Promise(setImmediate);
 assert.match(buttons[1].innerHTML,/real/);assert.equal(requests.length,6);
});
