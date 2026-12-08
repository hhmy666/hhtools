const test=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const source=fs.readFileSync(require('node:path').join(__dirname,'../../frontend/assets/app.js'),'utf8');
function load(context,name){const start=source.search(new RegExp(`(?:async )?function ${name}\\(`));assert.notEqual(start,-1,`${name} implemented`);const next=source.slice(start+1).search(/\n(?:async )?function /);vm.runInNewContext(source.slice(start,next<0?source.length:start+1+next),context);}
test('bulk rerun sends every selected row while preserving each naming rule and advanced tower counts',async()=>{
 const rows=[{key:'a',parameters:{naming_rule:'one{原模板ID}',new_id:'customA',retained_counts:[1,2]}},{key:'b',outputId:'exportedBv2',parameters:{naming_rule:'two{原模板ID}',retained_counts:null}},{key:'c',parameters:{}}];
 const calls=[],feedback=[];let closed=false;
 const state={currentJobId:'job',rerunKey:'a',rerunKeys:['a','b'],currentJob:{id:'job',templates:rows},resultSelection:['a','b'],requestGeneration:1};
 const context={state,encodeURIComponent,asText:(v,f)=>v||f,asArray:v=>v||[],byId:()=>({}),rerunDefaults:()=>({ratio:0,strategy:'top_first',retained_counts:[99],naming_rule:'wrong'}),
  setDialogPending(){},invalidatePlans(){},apiRequest:async(url,options)=>{calls.push({url,defaults:options.json.defaults});return {status:'queued'};},closeDialog(){closed=true;},schedulePoll(){},showToast(){},showFeedback:(...args)=>feedback.push(args)};
 load(context,'trackRerunSubmission');load(context,'renderRerunProgress');load(context,'submitRerun');await context.submitRerun({preventDefault(){},currentTarget:{}});
 assert.equal(calls.length,2);assert.match(calls[1].url,/\/rerun\/b$/);assert.equal(calls[0].defaults.naming_rule,'one{原模板ID}');assert.deepEqual(calls[0].defaults.retained_counts,[1,2]);assert.equal(calls[1].defaults.retained_counts,null);assert.equal(rows[2].parameters.naming_rule,undefined);assert.equal(closed,true);
 assert.equal(calls[0].defaults.new_id,'customA');assert.equal(calls[1].defaults.new_id,'exportedBv2');
});
test('partial batch rejection preserves delivery selection and retries only rejected submissions',async()=>{
 const state={currentJobId:'job',rerunKey:'a',rerunKeys:['a','b'],currentJob:{id:'job',templates:[{key:'a',parameters:{}},{key:'b',parameters:{}}]},resultSelection:['a','b'],requestGeneration:1};
 const messages=[];
 const context={state,encodeURIComponent,asText:(v,f)=>v||f,asArray:v=>v||[],byId:()=>({}),rerunDefaults:()=>({ratio:0}),setDialogPending(){},invalidatePlans(){},apiRequest:async url=>{if(url.endsWith('/b'))throw Error('该模板已在队列中');return {};},closeDialog(){},openDialog(){},schedulePoll(){},showToast(){},showFeedback:(_id,message)=>messages.push(message)};
 load(context,'trackRerunSubmission');load(context,'renderRerunProgress');load(context,'submitRerun');await context.submitRerun({preventDefault(){},currentTarget:{}});
 assert.deepEqual(Array.from(state.resultSelection),['a','b']);assert.deepEqual(Array.from(state.rerunKeys),['b']);assert.match(messages.join(' '),/1.*已提交|已提交.*1/);assert.match(messages.join(' '),/该模板已在队列中/);
});

test('rerun progress counts only accepted attempt IDs and preserves disclosure state', () => {
  const elements = new Map();
  const byId = id => {
    if (!elements.has(id)) elements.set(id, {open:false});
    return elements.get(id);
  };
  const state = {rerunProgress:{jobId:'job', targets:new Map([
    ['a', {attempt:2}], ['b', {attempt:4}],
  ])}};
  const context = {state, byId, TERMINAL_TEMPLATE_STATES:new Set(['verified', 'failed'])};
  load(context, 'renderRerunProgress');
  const unrelated = Array.from({length:50}, (_, i) => ({key:String(i), attemptId:1, status:'verified'}));
  const rows = [...unrelated, {key:'a', attemptId:1, status:'verified'}, {key:'b', attemptId:4, status:'verified'}];
  assert.equal(context.renderRerunProgress({id:'job', templates:rows}), true);
  assert.equal(byId('rerun-progress-count').textContent, '1 / 2');
  assert.equal(byId('rerun-progress-panel').open, false);
  rows[50] = {key:'a', attemptId:2, status:'failed'};
  assert.equal(context.renderRerunProgress({id:'job', templates:rows}), false);
  assert.equal(byId('rerun-progress-count').textContent, '2 / 2');
  assert.match(byId('rerun-progress-note').textContent, /1 个未成功/);
});

test('rerun closes immediately, tracks pending source IDs, and permits another template submission',async()=>{
 const nodes=new Map(),node=id=>{if(!nodes.has(id))nodes.set(id,{open:false});return nodes.get(id);};
 const state={currentJobId:'job',rerunKey:'a',rerunKeys:['a'],rerunSession:1,currentJob:{id:'job',templates:[{key:'a',templateId:'originalA',parameters:{}},{key:'b',templateId:'originalB',parameters:{}}]}};
 const requests=[];let closed=0;
 const context={state,byId:node,encodeURIComponent,asText:(v,f)=>v||f,rerunDefaults:()=>({ratio:0}),setDialogPending(){},invalidatePlans(){},closeDialog(){closed++;},schedulePoll(){},showFeedback(){},showToast(){},openDialog(){},TERMINAL_TEMPLATE_STATES:new Set(['verified','failed']),apiRequest:()=>new Promise(resolve=>requests.push(resolve))};
 ['trackRerunSubmission','renderRerunProgress','submitRerun'].forEach(n=>load(context,n));
 const one=context.submitRerun({preventDefault(){},currentTarget:{}});
 assert.equal(closed,1,'dialog must close before a slow backend response');
 assert.match(node('rerun-progress-templates').textContent,/originalA/);assert.match(node('rerun-progress-title').textContent,/提交/);
 state.rerunKey='b';state.rerunKeys=['b'];state.rerunSession=2;
 const two=context.submitRerun({preventDefault(){},currentTarget:{}});assert.equal(requests.length,2);
 requests[0]({attempt_id:2});requests[1]({attempt_id:3});await Promise.all([one,two]);
 assert.equal(state.rerunProgress.targets.size,2);assert.equal(closed,2,'an older response cannot close a new dialog');
});

test('finished progress can be dismissed across polls, and a new submission makes it visible',()=>{
 const nodes=new Map(),byId=id=>{if(!nodes.has(id))nodes.set(id,{});return nodes.get(id);};
 const state={rerunProgress:{jobId:'job',dismissed:true,targets:new Map([['a',{attempt:2,label:'originalA'}]])}};
 const context={state,byId,TERMINAL_TEMPLATE_STATES:new Set(['verified'])};
 ['renderRerunProgress','trackRerunSubmission'].forEach(n=>load(context,n));
 context.renderRerunProgress({id:'job',templates:[{key:'a',attemptId:2,status:'verified'}]});
 assert.equal(byId('rerun-progress-panel').hidden,true);
 context.trackRerunSubmission('job','b',3,'originalB');
 context.renderRerunProgress({id:'job',templates:[]});assert.equal(byId('rerun-progress-panel').hidden,false);
 assert.equal(byId('dismiss-rerun-progress').hidden,true,'running work cannot be dismissed');
});
