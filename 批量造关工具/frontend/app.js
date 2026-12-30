import {workshop} from './workshop.js';
import {layoutFields,shapePicker,layoutWords,regionText,countFields,directionNames,centerOnly} from './layout-fields.js';
import {createPresetPanel} from './presets.js';
import {createRepositorySync,syncDestinations} from './repository-sync.js';
import { showGuide } from './help.js';
import { drawBoard, mountBoard, hitTile, cropSummary, cropStatusTags, cropCanExport, cropValidationIssues, templateSize } from './board.js';

import { boardState } from './board-view.js';
import { boardIssueGroups, renderIssueControls } from './board-issues.js';

const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];
const esc = value => String(value ?? '').replace(/[&<>"']/g, ch => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[ch]));
const iconPaths = {
  eye:'<path d="M2 12Q12 -3 22 12Q12 27 2 12Z"/><circle cx="12" cy="12" r="3"/>',
  crop:'<path d="M5 3v14a2 2 0 0 0 2 2h14M3 5h14a2 2 0 0 1 2 2v14"/>',
  move:'<path d="M12 2v20M2 12h20m-20 0 3-3m-3 3 3 3m17-3-3-3m3 3-3 3M12 2 9 5m3-3 3 3m-3 17-3-3m3 3 3-3"/>',layers:'<path d="m3 8 9-5 9 5-9 5zM3 12l9 5 9-5M3 16l9 5 9-5"/>',
  plus:'<path d="M12 5v14M5 12h14"/>', queue:'<circle cx="12" cy="12" r="8"/><path d="M12 7v5l3 2"/>',
  grid:'<rect x="3" y="3" width="7" height="7" rx="1"/><rect x="14" y="3" width="7" height="7" rx="1"/><rect x="3" y="14" width="7" height="7" rx="1"/><rect x="14" y="14" width="7" height="7" rx="1"/>',
  settings:'<path d="M4 7h8m5 0h3M4 17h3m5 0h8"/><circle cx="14.5" cy="7" r="2.5"/><circle cx="9.5" cy="17" r="2.5"/>',
  book:'<path d="M3 5q5-2 9 2 4-4 9-2v13q-5-2-9 2-4-4-9-2zM12 7v13"/>',
  close:'<path d="m6 6 12 12M18 6 6 18"/>', arrow:'<path d="M4 12h15m-6-6 6 6-6 6"/>',
  search:'<circle cx="10.5" cy="10.5" r="6.5"/><path d="m16 16 4 4"/>', upload:'<path d="M12 16V4m-5 5 5-5 5 5M4 15v5h16v-5"/>',
  file:'<path d="M6 3h8l4 4v14H6zM14 3v5h5M9 13h6m-6 4h6"/>', play:'<path d="m8 5 11 7-11 7z"/>',
  box:'<path d="m12 3 9 5-9 5-9-5zm-9 5v9l9 5 9-5V8m-9 5v9"/>', download:'<path d="M12 3v12m-5-5 5 5 5-5M4 16v4h16v-4"/>'
};
const icon = name => `<svg class="icon" aria-hidden="true" viewBox="0 0 24 24">${iconPaths[name] || ''}</svg>`;
$$('[data-icon]').forEach(node => { node.innerHTML = icon(node.dataset.icon); });
const modes = {
  A: {name:'局部搬牌',intro:'在源关中移动少量卡牌，对比轮廓和开局亮牌的变化。'},
  B: {name:'重排各层与塔',intro:'沿用源关牌量，重新组织各层结构、塔位与展开方向。'},
  C: {name:'从零构造',intro:'从空棋盘开始，按目标牌量、层数和阵型生成新关。'},
  D: {name:'Tile 放大模板修改',intro:'将普通牌和展开的塔收进 12 × 14 个网格间隔。'}
};
const statuses = {queued:'排队中',running:'运行中',paused:'已暂停',stopped:'已停止',completed:'已完成',partial:'部分完成',failed:'失败'};
const params = {
  a:{name:'A 类牌数',unit:'张',step:3,min:0,max:null,default:72},
  b:{name:'B 类牌数',unit:'张',step:3,min:0,max:null,default:18},
  layers:{name:'非塔层数',unit:'层',step:1,min:0,max:50,default:4},
  towerCount:{name:'塔数',unit:'座',step:1,min:0,max:16,default:2},
  towerTiles:{name:'塔内张数',unit:'张',step:1,min:0,max:null,default:18},
  baseArea:{name:'底座面积',unit:'格',step:4,min:4,max:360,default:96},
  towerRatio:{name:'塔牌占比',unit:'%',step:1,min:0,max:100,default:20}
};
const policyNames = {auto:'自动',keep:'保持原值',fixed:'指定值',increase:'增加',decrease:'减少',random:'随机区间'};
const data = {sources:[],jobs:[],settings:{}};
const sessionWarnings=new Set();
function warnSession(action,error){
  if(sessionWarnings.has(action))return;
  sessionWarnings.add(action);
  console.warn(action,error);
}
const repositorySync=createRepositorySync({api,esc,settings:()=>data.settings,selectionQuery:deliveryQuery,
  isUpdating:()=>waitingForCrop(checkedExportIds()),note});
const drafts = {};
const picked = new Set();
const exportChecked = new Set();
const autoCropIds = new Set();
let exportEntryKey='',exportInputTimer,cropDeliveryId='',deliveryScope=null;
let returnContext=null;
const cache = new Map();
const compositions=new WeakMap();
const filters = {name:'',source:'',job:'',minCount:'',minLayers:'',minTower:'',minOutline:'',maxOutline:'',minHighlight:'',maxHighlight:''};
let view = 'home', mode = 'A', importTab = 'ids', uploadFiles = [], idInput = '', importIssue = '';
let currentPage = 1, queueStatus = '', notificationTimer, boardToken = 0;
let routeRevision=0,generatingRoute=null,preflightSequence=0;
const submittingDrafts=new WeakSet(),importingDrafts=new WeakSet();
const pendingRecreates=new Map(),recreatingJobs=new Set();
const cropOperations=new Map();
const serviceId=document.querySelector('meta[name=batch-session]')?.content;
let sessionOnly=!!serviceId&&!/^#(jobs|progress|review|export)\b/.test(location.hash);
if(serviceId){
  // The launcher reads the session from the URL without touching the route.
  const url=new URL(location.href);
  if(url.searchParams.get('batch')!==serviceId){
    url.searchParams.set('batch',serviceId);
    history.replaceState(history.state,'',url);
  }
  let controller,retry;
  async function connect(){
    const current=controller=new AbortController();
    try{
      const response=await fetch('/api/page',{method:'POST',headers:{'Content-Type':'application/json'},
        body:JSON.stringify({instance:serviceId}),signal:current.signal});
      if(!response.ok)return;
      const reader=response.body.getReader();
      while(!(await reader.read()).done){ /* server tracks the open connection even in hidden tabs */ }
    }catch(error){if(current.signal.aborted)return;}
    if(!current.signal.aborted)retry=setTimeout(connect,1000);
  }
  window.addEventListener('pagehide',()=>{clearTimeout(retry);controller.abort();});
  window.addEventListener('pageshow',event=>{if(event.persisted)connect();});
  window.addEventListener('beforeunload',event=>{
    if(!$('#active-count').hidden||data.hasPending||document.querySelector('[data-live-lab]')||
       (picked.size&&!exported)||submittingDrafts.has(draft())||importingDrafts.has(draft())){
      event.preventDefault();event.returnValue=true;
    }
  });
  connect();
}

let stateCursor='', syncTail=Promise.resolve(), pendingSync=0;
const pageSize=3, compared=new Set();
let currentJob='',shownSource='',scope='',sourceLayer=-1,sourceOnly=false,reviewGroup='',preflight=null,exportPlan=null,exportRule='',exportOutput='',useDefaultExportRule=true,exported=null;
let exportRevision=0, exportTimer, exportError='', historyDraft=null, historyReport=null, historyBusy=false;
const namingHint='可用 {原模板ID}、{模式}、{序号}。每个模板名可用英文字母和数字，最长 180 个字符。遇到已导入或已使用的名称，自动顺延 v2、v3。';
import {profiles,bars,chart} from './layers.js';
const newPlan=()=>({count:12,structureMode:'keep',structureGroups:'',remodel:null,rules:{},symmetry:'auto',shape:'auto',towerDirection:'',centerTowerDirection:'',towerOutsideNormal:false,quantityMode:'combined',layerTrend:'auto',layerCounts:[],towerRegions:[],legacyTowerRegion:null,normalStyle:'auto',groupLayout:'row',groupCount:3,groupTiles:[],groupBudget:'auto',lockTowers:false,towerRatioMin:'',towerRatioMax:'',layerTargets:[],widthDelta:'',heightDelta:'',aMinOutline:'',aMinHighlight:'',aMinReveal:''});
function draft(key=mode) {
  return drafts[key]??={...newPlan(),sourceIds:new Set(),plans:{},locks:{},seed:'',workers:'auto'};
}
const presetPanel=createPresetPanel({
  api,esc,render,note,readDraft:payload,context:()=>({mode,sourceIds:[...draft().sourceIds],presets:data.presets||[]}),
  openHost,closeBoard,planRows,sourceName:id=>sourceById(id)?.name||id,
  applyDraft:applyPresetDraft,refresh:()=>sync(true),onCreated:async jobs=>{
    await sync(true);
    if(jobs.length===1)navigate('progress',jobs[0].id);
    else navigate('jobs');
  }
});
const importDrafts={}, configViews={}, modePages={}, reviewPages={};
const configList=()=>$('.config-source-list,.table-wrap:has(.crop-source-table)');
function reviewPosition(){
  return {filters:{...filters},page:currentPage,group:reviewGroup,
    expanded:Boolean($('[data-review-filters]')?.open),scroll:window.scrollY};
}
function rememberReviewPage(){
  if(view==='review'&&jobById(filters.job))reviewPages[filters.job]=reviewPosition();
}
function rememberModePage(){
  if(!['import','config','progress','review','export'].includes(view))return;
  const [route,key]=location.hash.slice(1).split('/');
  if(!key||!['import','config','progress','review','export'].includes(route))return;
  if((view==='progress'||view==='review')&&!jobById(view==='review'?filters.job:currentJob))return;
  if(view==='export'&&!deliveryScope)return;
  modePages[mode]={hash:location.hash,state:history.state};
}
function captureConfigView(){
  const panel=$('#params-panel'),list=configList(),presets=$('.preset-list');
  if($('.view-config')?.dataset.configMode!==mode)return;
  const state=configViews[mode]??={};
  const advanced=panel?.querySelector('[data-advanced]');
  if(advanced)state.advancedOpen=advanced.open;
  if(panel)state.paramsTop=panel.scrollTop;
  if(list){state.listTop=list.scrollTop;state.listLeft=list.scrollLeft;}
  if(presets)state.presetTop=presets.scrollTop;
  state.pageTop=window.scrollY;
}
function resetConfigPreview(sourceId=''){
  shownSource=sourceId;scope='';sourceLayer=-1;sourceOnly=false;
  delete configViews[mode];
  const list=$('.config-source-list');
  if(list)list.scrollTop=0;
}
function switchMode(next){
  if(mode===next)return;
  captureConfigView();
  importDrafts[mode]={importTab,uploadFiles,idInput,importIssue};
  Object.assign(configViews[mode]??={}, {shownSource,scope,sourceLayer,sourceOnly,preflight,returnContext});
  const saved=importDrafts[next]||{}, configView=configViews[next]||{};
  mode=next;
  ({importTab='ids',uploadFiles=[],idInput='',importIssue=''}=saved);
  ({shownSource='',scope='',sourceLayer=-1,sourceOnly=false,preflight=null,returnContext=null}=configView);
}
const activePlan=()=>draft().plans[scope]||draft();
const sourceById=id=>data.sources.find(x=>x.id===id);
const jobById=id=>data.jobs.find(x=>x.id===id);
function reviewBatchIds(head){
  const jobs=new Map(data.jobs.map(job=>[job.id,job])),ids=new Set();
  for(let id=head;id&&!ids.has(id);id=jobs.get(id)?.retainedFrom)ids.add(id);
  return ids;
}
function reviewCandidates(head){
  const ids=reviewBatchIds(head);
  return data.jobs.filter(job=>ids.has(job.id)).flatMap(job=>job.candidates||[]);
}
const srcName=id=>sourceById(id)?.name||'从零构造';
const paramsFor=(j,id)=>j?.overrides?.[id]?.params||j?.params||{};
function selectedSources(){
  const sources=new Map(data.sources.map(source=>[source.id,source]));
  return [...draft().sourceIds].map(id=>sources.get(id)).filter(Boolean);
}
function items() {
  return data.jobs.flatMap(job => (job.candidates || []).map(c => ({...c, jobId:job.id, mode:job.mode})));
}
function statusTag(status) { return `<span class="status ${Object.hasOwn(statuses,status) ? status : ''}">${esc(statuses[status] || status)}</span>`; }
const shortId=id=>String(id).replace(/^job[_-]?/,'').slice(0,8);
const opts = (entries,value) => entries.map(([id,name]) => `<option value="${esc(id)}" ${String(value)===String(id)?'selected':''}>${esc(name)}</option>`).join('');
const fmt = value => value == null ? '—' : Number.isFinite(value) ? String(Number(value.toFixed(1))) : String(value);
function note(message,error=false,source='') {
  const box=$('#feedback'); clearTimeout(notificationTimer);
  box.dataset.source=source;box.textContent=message; box.classList.toggle('error',error);
  notificationTimer=setTimeout(()=>{box.textContent='';},error?11000:5000);
}
const minimumApiVersion=46;
async function requireCurrentService(){
  if(!stateCursor)await syncTail;
  if(Number(data.apiVersion||0)<minimumApiVersion)throw new Error('请重新启动批量造关工具并刷新页面，以使用新版后台。');
}
async function api(path,body) {
  if(body!==undefined)await requireCurrentService();
  const response=await fetch('/api/'+path,body===undefined?{cache:'no-store'}:{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
  const result=await response.json().catch(()=>({error:`服务返回 HTTP ${response.status}`}));
  if(!response.ok || result?.error){
    const error=new Error(result?.error || `请求失败（${response.status}）`);
    if(result?.partialExport)error.partialExport=result.partialExport;
    throw error;
  }
  return result;
}
async function loadBoard(id) {
  if(!cache.has(id)&&cache.size>=150)cache.delete(cache.keys().next().value);
  if(!cache.has(id)) cache.set(id,api('board?id='+encodeURIComponent(id)).catch(err=>{cache.delete(id);throw err;}));
  return cache.get(id);
}
function sync(force=false) {
  pendingSync++;
  const apply=async()=>{
    try {
      const recent=sessionOnly;
      const params=new URLSearchParams();
      if(stateCursor&&stateCursor.startsWith('session-')===recent)params.set('since',stateCursor);
      if(recent)params.set('session','1');
      const next=await api('state'+(params.size?'?'+params:''));
      if(next.hasPending!==undefined)data.hasPending=next.hasPending;
      const settingsChanged=next.settings&&JSON.stringify(next.settings)!==JSON.stringify(data.settings);
      const sourceCount=data.sources.length, jobCount=data.jobs.length;
      let revisionsChanged=false;
      const cropUpdates=new Map((next.jobs||[]).filter(job=>job.mode==='D').map(job=>[job.id,job]));
      if(cropUpdates.size&&(picked.size||compared.size||exportChecked.size)){
        for(const previous of data.jobs){
          const update=cropUpdates.get(previous.id);if(!update)continue;
          const slotKey=c=>`${c.sourceId}/${c.cropSlot??0}`;
          const bySlot=new Map(update.candidates.map(c=>[slotKey(c),c]));
          for(const old of previous.candidates){
            if(!picked.has(old.id)&&!compared.has(old.id)&&!exportChecked.has(old.id))continue;
            const latest=bySlot.get(slotKey(old));
            if(latest&&latest.id!==old.id){replaceCandidateSelection(old.id,{...latest,mode:'D'});revisionsChanged=true;}
          }
        }
      }
      const presetsChanged=next.presets && JSON.stringify(next.presets)!==JSON.stringify(data.presets||[]);
      const changed=next.delta?Boolean(next.jobs?.length||next.sources?.length):!next.unchanged;
      if(next.schedulerError!==undefined&&next.schedulerError!==data.schedulerError){
        if(next.schedulerError)note(next.schedulerError,true);
        else if(data.schedulerError)note('本地任务调度已恢复。');
        data.schedulerError=next.schedulerError;
      }
      if(next.delta){
        const jobs=new Map(data.jobs.map(j=>[j.id,j]));
        for(const row of next.jobs||[]){
          const previous=jobs.get(row.id);
          const candidates=new Map((row.mode==='D'?[]:previous?.candidates||[]).map(c=>[c.id,c]));
          for(const c of row.candidates||[]){
            if(row.mode!=='D'&&!candidates.has(c.id)&&exportChecked.has(c.id))revisionsChanged=true;
            candidates.set(c.id,c);
          }
          jobs.set(row.id,{...previous,...row,candidates:[...candidates.values()]});
        }
        data.jobs=[...jobs.values()].sort((a,b)=>(b.order||0)-(a.order||0));
        const incoming=next.sources||[],ids=new Set(incoming.map(s=>s.id));
        data.sources=[...incoming,...data.sources.filter(s=>!ids.has(s.id))];
        if(next.settings)data.settings=next.settings;
        if(next.presets)data.presets=next.presets;
        if(next.historyCount!=null)data.historyCount=next.historyCount;
      }else if(!next.unchanged)Object.assign(data,next);
      for(const job of cropUpdates.values()){
        if(refreshAutomaticPlans(job))revisionsChanged=true;
      }
      if(revisionsChanged)invalidateExport();
      const firstState=!stateCursor;
      stateCursor=next.cursor||'';
    const active=data.jobs.filter(j=>['queued','running'].includes(j.status)).length+(next.activeSimulations||0);
    $('#active-count').textContent=String(active); $('#active-count').hidden=!active;
    const connection=$('#connection');
    connection.className=data.schedulerError?'local-status offline':'local-status online';
    connection.innerHTML=data.schedulerError?'<i></i>任务调度异常':'<i></i>本地服务已连接';
    connection.title=data.schedulerError||'';
    if(!next.delta&&!next.unchanged)$('#version-notice').hidden=Number(next.apiVersion||0)>=minimumApiVersion;
    const requestedReview=view==='review'&&jobById(filters.job);
    if(requestedReview&&(firstState||requestedReview.mode==='D'||modePages[requestedReview.mode]?.hash!==location.hash)
      || !next.delta&&!next.unchanged&&(view==='review'&&location.hash==='#review'||view==='export'&&!deliveryScope)){
      route();return true;
    }
    if(openCompletedResults())return true;
    if(force || (view==='config' && presetsChanged) || (changed && ['jobs','progress'].includes(view))){render();rememberModePage();}
    else if(changed && view==='review'){
      if(sourceCount!==data.sources.length) $('[data-filter=source]').innerHTML=opts(reviewSources(),filters.source);
      if(jobCount!==data.jobs.length) $('[data-filter=job]').innerHTML=opts(reviewJobs(),filters.job);
      if(!document.querySelector('dialog[open]'))updateReview();
    }
    if(view==='export'&&(settingsChanged||revisionsChanged||cropUpdates.has(cropDeliveryId))){
      // Publishing a file also refreshes this crop batch's allocated names.
      // Keep its receipt visible while updating the suggested names.
      invalidateExport({refreshNamesOnly:!settingsChanged&&!revisionsChanged});
      saveExportEntry();render();scheduleExportPreview(0);
    }else if(view==='export'&&!next.delta&&!next.unchanged&&!exportPlan){
      scheduleExportPreview(0);
    }
    return true;
  } catch(err) {
    if($('#connection').title!==err.message)console.warn('刷新本地状态失败',err);
    $('#connection').title=err.message;
    $('#connection').className='local-status offline'; $('#connection').innerHTML='<i></i>服务未连接';
    if(force) note(err.message,true);
    return false;
    }finally{pendingSync--;}
  };
  syncTail=syncTail.then(apply,apply);
  return syncTail;
}
function empty(title,body='',glyph='box') {return `<div class="empty"><span class="empty-icon">${icon(glyph)}</span><strong>${esc(title)}</strong>${body?`<span>${esc(body)}</span>`:''}</div>`;}
function heading(title,body,action='') {return `<header class="page-heading"><div><h1>${esc(title)}</h1><p>${esc(body)}</p></div>${action}</header>`;}
function reviewAction(job,primary=false) {return (job.candidates?.length||(job.retainedFrom&&reviewCandidates(job.retainedFrom).length))?`<button class="${primary?'primary':'inline-action'}" data-job-results="${esc(job.id)}">查看候选</button>`:'';}
function queueHeader(type,name,progress){
  return `<table class="queue-table"><colgroup><col><col><col><col><col><col></colgroup>
    <thead><tr><th>${type}</th><th>${name}</th><th>提交时间</th><th>${progress}</th><th>状态</th><th>操作</th></tr></thead>`;
}
const submittedAt=seconds=>seconds?new Date(seconds*1000).toLocaleString():'—';
function jobTable(jobs){
  return `<div class="job-layout">${queueHeader('生成方式','批次','候选')}<tbody>${jobs.map(j=>`<tr><td>${esc(jobTitle(j))}</td><td title="${esc(j.id)}">${esc(j.presetName||shortId(j.id))}${j.presetName?'<small>'+esc(shortId(j.id))+'</small>':''}</td><td>${submittedAt(j.createdAt)}</td><td>${esc(j.done)} / ${esc(j.target)}</td><td>${statusTag(j.status)}</td><td><div class="actions"><button class="inline-action" data-progress="${esc(j.id)}">任务详情</button>${reviewAction(j)}</div></td></tr>`).join('')}</tbody></table></div>`;
}
const duration=seconds=>Number.isFinite(seconds)?[Math.floor(seconds/60),Math.floor(seconds%60)].map(n=>String(n).padStart(2,'0')).join(':'):'—';
const localTime=seconds=>seconds?new Date(seconds*1000).toLocaleTimeString('zh-CN',{hour12:false}):'—';
function progressPage(){
  const job=jobById(currentJob);
  if(!job)return empty('正在读取任务','可从任务队列选择其他批次。','queue');
  const live=['running','queued'].includes(job.status),rows=job.progress||[];
  const closed=r=>(r.done||0)+(r.failed||0)+(r.stopped||0),done=rows.filter(r=>closed(r)>=r.target).length;
  const sum=k=>rows.reduce((n,r)=>n+(r[k]||0),0);
  const completedSlots=sum('done')+sum('failed')+sum('stopped'),pending=Math.max(0,job.target-completedSlots-sum('working'));
  const percent=job.target?Math.round(completedSlots*100/job.target):0;
  const crop=job.mode==='D';
  const evidence=[['准备模板',rows.length+' 个工作项',rows.length>0],[crop?'计算模板尺寸与裁减':'并行搜索与校验',sum('working')?sum('working')+' 个计算中':(job.status==='completed'?'已完成':'等待计算'),sum('working')>0||job.status==='completed'],[crop?'生成结果':'通过复验',sum('done')+(crop?' 个模板完成':' 个目标候选'),sum('done')>0],['登记候选',job.candidates.length+' 个版本入库',job.candidates.length>0]];
  const action=(code,label,cls='secondary')=>`<button class="${cls}" data-control="${code}" data-job="${esc(job.id)}" ${code==='recreate'&&recreatingJobs.has(job.id)?'disabled':''}>${label}</button>`;
  const now=rows.find(r=>r.working>0);
  const title={running:'正在生成候选',queued:'候选生成已排队',paused:'候选生成已暂停',completed:'候选生成完成',partial:'候选部分完成',failed:'候选生成失败',stopped:'候选生成已终止'}[job.status]||'候选生成任务';
  return rail('progress')+`<section class="panel progress-hero"><div class="page-heading"><div><small>${esc(jobTitle(job))} · ${job.params?.cropStrategy==='pure'?'纯削 · ':''}${job.presetName?esc(job.presetName)+' · ':''}批次 ${esc(shortId(job.id))}</small><h2>${title}</h2><p>${live?(sum('working')?(crop?'正在逐个处理模板，结果可陆续查看。':'正在搜索并校验，合格候选会陆续入库。'):'正在等待工作进程领取任务。'):esc(job.error||(crop?'每个处理成功的模板可单独审查、编辑和导出。':'可查看已生成候选，或调整参数后重新生成。'))}</p></div><div class="actions">
    ${live?action('pause','暂停'):''}${job.status==='paused'?action('resume','继续'):''}${live||job.status==='paused'?action('stop','终止任务','danger'):''}
    ${['partial','failed'].includes(job.status)&&(!crop||rows.some(r=>r.failed>(r.invalid||0)))?action('resume',crop?'重试失败模板':'追加搜索'):''}<button class="secondary" data-restore="${esc(job.id)}">${crop?'返回模板清单':'返回修改参数'}</button>${!crop&&!live&&job.status!=='paused'?action('recreate','按原方案再生成'):''}${reviewAction(job,true)}</div></div>
    <div class="split-line"><h3>${esc(job.done)} / ${esc(job.target)} 个${crop?'模板':'候选'} · ${done} / ${rows.length} 个工作项已处理</h3><strong>处理进度 ${percent}%</strong></div><progress class="big-progress" value="${percent}" max="100"></progress>
    <small>总用时 <span data-elapsed="${Number(job.elapsedSeconds)||0}" data-tick="${live&&job.activeSince?Date.now():0}">${duration(job.elapsedSeconds)}</span></small>
    <div class="progress-kpis"><div><small>当前处理</small><strong>${now?esc(srcName(now.source)):(live?'等待计算槽':esc(statuses[job.status]))}</strong></div><div><small>尝试次数</small><strong>${rows.reduce((n,r)=>n+(r.attempts||0),0)}</strong></div><div><small>任务状态</small>${statusTag(job.status)}</div></div>
    <div class="phase-rail">${evidence.map(([label,detail,reached],i)=>`<div class="${reached?'done':''}"><span>${reached&&i!==1?'✓':i+1}</span>${label}<small>${detail}</small></div>`).join('')}</div></section>
    <div class="progress-grid"><section class="panel"><div class="split-line"><h3>实时日志</h3><button class="inline-action" data-action="logs">查看全部</button></div><div class="log-list">${logRows(job.logs||[])||'<p class="hint">等待任务日志。</p>'}</div></section>
    <section class="panel"><div class="split-line"><h3>任务概览</h3>${statusTag(job.status)}</div><div class="progress-kpis slot-summary">${[[crop?'已处理':'合格',sum('done')],['待计算',pending],['计算中',sum('working')],['失败',sum('failed')],['已终止',sum('stopped')]].map(([label,n])=>`<div><small>${label}</small><strong>${n}</strong></div>`).join('')}</div>
    ${(job.rejections||[]).slice(0,4).map(r=>`<p class="hint">${esc(r.reason)} · ${esc(r.count)} 次</p>`).join('')}</section></div>
    <section class="panel"><h3>模板进度</h3><div class="table-wrap"><table><thead><tr><th>来源</th><th>已找到 / 目标</th><th>失败 / 终止</th><th>尝试次数</th><th>最近结果</th></tr></thead><tbody>${rows.map(r=>`<tr><td>${esc(srcName(r.source))}</td><td>${esc(r.done)} / ${esc(r.target)}</td><td>${r.failed||0} / ${r.stopped||0}</td><td>${esc(r.attempts)}</td><td class="wrap-cell">${esc(r.error||'—')}</td></tr>`).join('')}</tbody></table></div></section>`;
}
const logRows=rows=>rows.map(r=>`<div><time>${esc(localTime(r.time))}</time><span>${r.sourceId?esc(srcName(r.sourceId))+' · ':''}${esc(r.message)}</span></div>`).join('');
async function allLogs(){
  const job=currentJob,{host,token}=openHost();let before=null;
  host.innerHTML=`<div class="dialog-heading"><h2>任务日志</h2><button class="icon-button" data-action="close-board" aria-label="关闭">${icon('close')}</button></div><div class="log-list"></div><button class="secondary" id="more-log">读取更早记录</button>`;
  async function more(){const btn=$('#more-log',host);btn.disabled=true;try{
    const r=await api('logs?id='+encodeURIComponent(job)+(before?'&before='+encodeURIComponent(before):'')+'&limit=50');if(token!==boardToken)return;
    $('.log-list',host).insertAdjacentHTML('beforeend',logRows(r.logs));before=r.logs.at(-1)?.id;btn.hidden=r.logs.length<50;
  }catch(err){dialogError(err);}finally{btn.disabled=false;}}
  $('#more-log',host).onclick=more;await more();
}
let taskFilter='',queueTimer,taskRows=null,taskRequest=0;
function jobsPage(){
  const jobs=data.jobs.filter(j=>!queueStatus||j.status===queueStatus);
  const generate=!taskFilter||taskFilter==='generate';
  return heading('任务队列','')+
    `<div class="section-heading"><div class="queue-filters"><div role="group" aria-label="按任务类型筛选">${[['','全部'],['generate','造关'],['simulation','通关模拟'],['rule','按规则配置'],['target','按目标消耗配置']].map(([key,title])=>`<button data-queue-filter="${key}" aria-pressed="${key===taskFilter}">${title}</button>`).join('')}</div></div>
    <select id="queue-status" aria-label="按任务状态筛选">${opts([['','全部状态'],...Object.entries(statuses)],queueStatus)}</select></div>
    ${taskFilter==='generate'?'':`<div id="lab-jobs">${taskTable(taskRows)}</div>`}
    ${generate?`<h3>生成批次 <span class="meta">${jobs.length} 项</span></h3><section class="panel">${jobs.length?jobTable(jobs):empty('没有匹配的任务',queueStatus?'可更换状态筛选。':'从左侧选择生成方式后可创建任务。','queue')}</section>`:''}`;
}
function taskTable(jobs){
  if(!jobs)return '';
  const types={simulation:'通关模拟',rule:'按规则配置',target:'按目标消耗配置'};
  const rows=jobs.filter(j=>(!taskFilter||taskFilter===j.kind)&&(!queueStatus||queueStatus===j.status));
  return rows.length?`<section class="panel"><div class="table-wrap">${queueHeader('任务类型','模板','进度')}<tbody>${rows.map(j=>{
    const action=(key,t)=>`<button class="inline-action" data-lab-job="${esc(j.id)}" data-op="${key}">${t}</button>`;
    return `<tr><td>${types[j.kind]}</td><td>${esc(j.name)}${j.templates>1?' 等 '+j.templates+' 份':''}</td><td>${submittedAt(j.created)}</td><td>${j.done} / ${j.target}</td><td>${j.status==='running'?'计算中':statusTag(j.status)}</td><td><div class="actions">${action('view','查看详情')}${['queued','running','paused'].includes(j.status)?(j.status==='paused'?action('resume','继续'):action('pause','暂停'))+action('stop','停止'):''}</div></td></tr>`;
  }).join('')}</tbody></table></div></section>`:taskFilter&&jobs?'<p>没有匹配的任务</p>':'';
}
async function refreshTasks(){
  const request=++taskRequest;
  clearTimeout(queueTimer);
  const dest=$('#lab-jobs');
  if(!dest)return;
  try{
    const {jobs}=await api('lab-tasks',{});
    if(!dest.isConnected||request!==taskRequest)return;
    const markup=taskTable(jobs);
    if(taskTable(taskRows)!==markup||dest.dataset.error){
      const restore=keepRegions(['#lab-jobs .table-wrap']),focus=keepControls(dest);
      delete dest.dataset.error;
      dest.innerHTML=markup;
      restore();focus?.();
    }
    taskRows=jobs;
    if(jobs.some(j=>['queued','running','paused'].includes(j.status)))queueTimer=setTimeout(refreshTasks,1500);
  }catch(e){
    if(request!==taskRequest||!dest.isConnected)return;
    if(taskRows)note(e.message,true);
    else {dest.dataset.error='1';dest.textContent=e.message;}
    queueTimer=setTimeout(refreshTasks,4000);
  }
}


function rail(stage) {
  const crop=mode==='D'&&(stage!=='export'||cropDeliveryId)&&(stage!=='review'||jobById(filters.job)?.mode==='D');
  const steps=crop?{import:'导入模板',config:'确认模板',progress:'处理结果与导出'}:
    {...(mode==='C'?{}:{import:'导入模板'}),config:'配置方案',progress:'生成候选',export:'验证导出'};
  const current=stage==='review'||crop&&stage==='export'?'progress':stage;
  const index=Object.keys(steps).indexOf(current);
  const reviewJob=['progress','review','export'].includes(stage)&&jobById(currentJob);
  const batch=reviewJob||jobById(draft().reviewOrigin);
  const disabled={
    config:mode!=='C'&&!reviewJob&&!draft().sourceIds.size,
    progress:!batch,
    export:stage!=='export'&&(!batch||!scopedRows(pickedItems(),{mode:batch.mode,jobId:batch.id}).some(canExport))
  };
  return `<nav class="step-rail" aria-label="生成流程">${Object.entries(steps).map(([key,label],i)=>
    `<button data-step="${key}" class="${i===index?'current':i<index?'done':''}" ${disabled[key]?'disabled':''} ${key===current?'aria-current="step"':''}><span>${i<index?'✓':i+1}</span>${label}</button>`).join('')}</nav>`;
}
function structureLine(m){
  return m.structures?' · '+Object.entries(m.structures).map(([k,v])=>k+' '+v).join(' / '):'';
}
function metricLine(m={}) {return `${fmt(m.count)} 张 · A ${fmt(m.a)} / B ${fmt(m.b)}${structureLine(m)} · ${fmt(m.layers)} 层 · ${fmt(m.towerCount)} 塔（${fmt(m.towerRatio)}%）`;}
import {entries,entryOf,titleOf,controls,packRemodel,readout} from './remodel.js';

const jobTitle=job=>titleOf(job?.params?.remodel)||modes[job?.mode||mode]?.name;
let importChoice='',sourceMode='A';
const selectedEntry=()=>importChoice||entryOf(draft().remodel)||(mode==='B'?'global':'reduce');

function methods(){
  const n=draft().sourceIds.size;
  return `<div class="method-row" role="group" aria-label="改造方式">${Object.entries(entries).map(([k,[name,hint]])=>
    `<button data-method="${k}" aria-pressed="${selectedEntry()===k}"><strong>${name}</strong><span>${hint}</span></button>`).join('')}</div>
    ${n?`<div class="reuse-list"><strong>已导入 ${n} 个模板</strong><button class="secondary" data-action="reuse">沿用清单并配置 ${icon('arrow')}</button></div>`:''}`;
}

function configureSources(from,entry,reuse){
  const key=entry==='global'?'B':'A';
  const existing=drafts[key];
  const same=existing&&entryOf(existing.remodel)===entry;
  const target=same?existing:{...newPlan(),remodel:{kind:entry},plans:{},locks:{},workers:from.workers,seed:from.seed,count:from.count};
  const keep=reuse&&same&&target.sourceIds.size===from.sourceIds.size&&[...from.sourceIds].every(id=>target.sourceIds.has(id));
  if(!keep){
    target.plans={};target.locks={};
    delete target.reviewOrigin;delete target.pendingSubmission;
    delete configViews[key];
  }
  target.sourceIds=new Set(from.sourceIds);
  target.importReceipt=from.importReceipt;
  drafts[key]=target;
  switchMode(key);
  if(!keep)resetConfigPreview([...target.sourceIds][0]);
  returnContext=null;clearPreflight();importChoice='';
  navigate('config',key);
}

let estimateTimer,estimateRevision=0;
function filterSources(){
  const select=$('#plan-filter');
  if(!select)return;
  const rows=$$('[data-source-row]');
  for(const row of rows)row.hidden=!!select.value&&row.dataset.status!==select.value;
  const first=rows.find(row=>!row.hidden);
  $('#plan-empty').hidden=!!first;
  if(first&&!rows.some(row=>!row.hidden&&row.dataset.sourceRow===shownSource)){
    shownSource=first.dataset.sourceRow;scope=draft().plans[shownSource]?shownSource:'';
    sourceLayer=-1;render();
  }
}
function showEstimates(rows){
  const index=new Map(rows.map(row=>[row.sourceId,row]));
  for(const tr of $$('[data-source-row]')){
    const row=index.get(tr.dataset.sourceRow),v=row?.estimate;
    const message=row?.skip||row?.errors?.join(' · ')||'';
    const status=row?.skip?'已满足':message?'参数冲突':row?'可处理':'';
    tr.dataset.status=status;
    const cell=$('[data-preflight-status]',tr);
    cell.textContent=status||'计算中…';
    cell.classList.toggle('error-text',status==='参数冲突');
    cell.title=message;
    const old=sourceById(tr.dataset.sourceRow)?.metrics;
    const ratio=n=>Number(n).toFixed(1)+'%';
    $('[data-estimate]',tr).textContent=v?`${old.count} → ${v.total}`:old.count;
    $('[data-ratio]',tr).textContent=v?`${ratio(old.towerRatio)} → ${ratio(v.tower*100/v.total)}`:ratio(old.towerRatio);
    if(tr.dataset.sourceRow===shownSource){
      const summary=$('#plan-summary');
      summary.textContent=srcName(shownSource)+' · '+(message||(v?`预计 ${v.total} 张 · A ${v.a} / B ${v.b}${v.structureCount!=null?` · 结构块 ${v.structureCount} 张`:""} · 塔牌 ${v.tower} 张（${(100*v.tower/v.total).toFixed(1)}%）`:''));
      summary.classList.toggle('error-text',status==='参数冲突');
    }
  }
  updateEstimateSummary(rows);
  filterSources();
}
function updateEstimateSummary(rows){
  const usable=rows.filter(row=>!row.skip&&!row.errors?.length);
  const target=usable.reduce((n,row)=>n+Number((draft().plans[row.sourceId]||draft()).count),0);
  $('#target-count').textContent=target+' 个';
  $('#plan-counts').textContent=(draft().planFilter?'按整批生成 · ':'')+'可处理 '+usable.length+' · 已满足 '+rows.filter(row=>row.skip).length+' · 参数冲突 '+rows.filter(row=>row.errors?.length).length;
  if(rows.length&&!submittingDrafts.has(draft())&&generatingRoute!==routeRevision)$('#generate').disabled=!usable.length||!canGenerate();
}
function requestEstimates(){
  clearTimeout(estimateTimer);
  const seq=++estimateRevision;
  if(!$('#plan-summary')||!stateCursor)return;
  const current=()=>seq===estimateRevision&&$('#plan-summary');
  estimateTimer=setTimeout(async()=>{
    if(!current())return;
    try{
      const body=payload(),report=await api('preflight',body);
      if(current()){preflight=report;showEstimates(report.rows);}
    }catch(error){
      if(current())showEstimates([...draft().sourceIds].map(sourceId=>({sourceId,errors:[error.message]})));
    }
  },280);
}

const importUI={
  upload:(zone,input='')=>`<label class="upload" ${zone}>${icon('upload')}<strong>选择或拖入模板文件</strong><small>支持同时导入多个 _m.bytes</small><input type="file" ${input} class="sr" multiple accept=".bytes"></label>`,
  caption:`解析模板 ${icon('arrow')}`,
  parse:(attrs,disabled)=>`<button class="secondary full" ${attrs} ${disabled?'disabled':''}>${importUI.caption}</button>`,
  path:()=>`<div class="source-path"><span data-icon="file">${icon('file')}</span><div><strong>导入时只读源模板</strong><small class="break">${esc(data.settings.repo||'使用模板 ID 前请先指定仓库目录')}</small></div><button class="inline-action" data-nav="settings">配置路径</button></div>`
};
function importPage(){
  const files=importTab==='files';
  return rail('import')+`<div class="import-shell">${heading(mode==='D'?modes.D.name:'导入关卡模板',mode==='D'?modes.D.intro+' 可批量输入模板 ID 或上传文件。':'')}
    ${mode==='D'?'':methods()}
    <section class="panel" id="source-panel"><div class="segments"><button data-import-tab="ids" aria-pressed="${!files}" class="${!files?'selected':''}">输入模板 ID</button><button data-import-tab="files" aria-pressed="${files}" class="${files?'selected':''}">上传模板文件</button></div>
    ${files?`${importUI.upload('id="drop-zone"','id="source-files"')}${uploadFiles.length?`<p class="hint break">${uploadFiles.map(f=>esc(f.name)).join('、')}</p>`:''}`:
    `<label class="field">模板 ID<textarea id="source-ids" rows="6" placeholder="每行一个模板 ID，例如：&#10;hr0029&#10;model17&#10;model35" spellcheck="false">${esc(idInput)}</textarea></label><div class="split-line hint"><span id="ids-count">已输入 ${idInput.trim()?idInput.trim().split(/[\s,，;；]+/).length:0} 项</span><span>精确查找 模板ID_m.bytes</span></div>`}
    ${importUI.parse('data-action="import" id="import-button"',files?!uploadFiles.length:!idInput.trim())}
    ${importUI.path()}
    ${importIssue?`<p class="error-note">${esc(importIssue)}</p>`:''}</section>
    </div>`;
}
function getRule(k,plan=activePlan()) {
  const rules=plan.rules, p=params[k];
  const rule=rules[k] ??= {mode:'auto',value:String(p.default),min:String(p.default),max:String(p.default)};
  if(k==='towerRatio'&&rule.mode==='auto'&&hasRatioBounds(plan))rule.mode='bounds';
  return rule;
}
function numberInput(k,field,v,p,min=p.min) {
  const label=p.name+({value:'数值',min:'下限',max:'上限'}[field]);
  return `<input type="number" aria-label="${label}" data-rule-val="${k}" data-side="${field}" value="${esc(v)}" step="${field==='value'?p.step:1}" min="${min}" ${p.max===null?'':`max="${p.max}"`} required>`;
}
function hasRatioBounds(plan){
  return ['towerRatioMin','towerRatioMax'].some(key=>plan[key]!=null&&plan[key]!=='');
}
function ratioBoundsFields(plan){
  return `<div class="ratio-bounds">${[['towerRatioMin','下限（含）'],['towerRatioMax','上限（不含）']].map(([key,label])=>
    `<label>${label}<input type="number" step="any" min="0" max="100" data-option="${key}" value="${esc(plan[key])}" placeholder="不限"></label>`).join('')}</div>`;
}
function ruleRow(k,p) {
  const r=getRule(k), policies=Object.entries(policyNames).filter(([id])=>mode!=='C'||!['keep','increase','decrease'].includes(id));
  if(k==='towerRatio'){
    const random=policies.findIndex(([id])=>id==='random');
    policies.splice(random,1,['bounds','指定区间']);
    if(['random','range'].includes(r.mode))policies.push([r.mode,'按整数目标抽取（旧方案）']);
  }
  const relative=['increase','decrease'].includes(r.mode);
  const derived=k==='baseArea'||k==='towerTiles';
  if(mode==='C'&&!derived)policies.find(([id])=>id==='auto')[1]=`自动（约 ${p.default} ${p.unit}）`;
  let input='';
  if(['random','range'].includes(r.mode)||relative) input=`<div class="range">${numberInput(k,'min',r.min,p,relative?0:p.min)} 至 ${numberInput(k,'max',r.max,p,relative?0:p.min)}</div>`;
  else if(r.mode!=='auto'&&r.mode!=='keep') input=`<div class="range">${numberInput(k,'value',r.value,p,relative?0:p.min)}<small>${p.unit}</small></div>`;
  if(k==='towerRatio'){
    if(r.mode==='bounds')input=ratioBoundsFields(activePlan());
    else if(hasRatioBounds(activePlan()))input+=`<small>原方案同时限定实际占比</small>${ratioBoundsFields(activePlan())}`;
  }
  return `<div class="rule${k==='baseArea'?' base-area-rule':''}"><label for="policy-${k}">${p.name}</label><select id="policy-${k}" data-policy="${k}">${opts(policies,r.mode)}</select><div class="rule-values">${input}</div></div>`;
}
function compactPlan(p){
  if(p.remodel)return titleOf(p.remodel)+' · '+p.count+' 个候选';
  const rules=Object.entries(p.rules).filter(([,r])=>r.mode!=='auto');
  const label=([k,r])=>params[k].name+' '+(r.mode==='bounds'?`[${p.towerRatioMin||'0'}, ${p.towerRatioMax||'不限'})%`:r.mode==='fixed'?r.value:r.mode==='keep'?'保持':policyNames[r.mode]+' '+r.min+(r.min===r.max?'':'–'+r.max));
  return [rules.length?rules.slice(0,3).map(label).join(' · '):'自动选取合法参数',p.count+' 个候选'].join(' · ');
}
function paintPreflight(){
  if($('#plan-summary')){
    if(preflight){clearTimeout(estimateTimer);estimateRevision++;showEstimates(preflight.rows);}
    return;
  }
  const errors=new Map((preflight?.rows||[]).map(row=>[row.sourceId||'',row.errors]));
  for(const cell of $$('[data-preflight-status]')){
    const messages=errors.get(cell.dataset.preflightStatus);
    cell.textContent=messages?.length?messages.join('；'):'已配置';
    cell.classList.toggle('error-text',Boolean(messages?.length));
  }
}
function clearPreflight(){
  if($('#plan-summary'))requestEstimates();
  if(preflight){preflight=null;paintPreflight();}
  const feedback=$('#feedback');
  if(feedback.dataset.source==='preflight'){
    clearTimeout(notificationTimer);feedback.textContent='';feedback.classList.remove('error');delete feedback.dataset.source;
  }
  if(view==='config'&&submissionFallback().submissionDraft){
    // Some handlers update the plan after clearing the previous validation.
    queueMicrotask(()=>{if(view==='config'&&submissionFallback().submissionDraft)saveSubmissionFallback();});
  }
}
function cropSourceIds(){
  const excluded=new Set(draft().excludedSourceIds);
  return [...draft().sourceIds].filter(id=>!excluded.has(id));
}
function cropSourceTable(sources,checked,merges){
  const aliases=new Map();
  for(const item of merges){
    if(!aliases.has(item.keptId))aliases.set(item.keptId,new Set());
    const names=aliases.get(item.keptId);
    names.add(item.templateId);names.add(item.name);names.add(item.keptInput);
  }
  const row=s=>{
    const id=esc(s.id),name=esc(s.name),m=s.metrics;
    const terms=[s.name,...(aliases.get(s.id)||[])].join('\n').toLowerCase();
    return `<tr data-source-terms="${esc(terms)}"><td><input type="checkbox" data-process-source="${id}" aria-label="处理 ${name}" ${checked.has(s.id)?'checked':''}></td>
      <td><button class="source-thumb" data-preview="${id}" aria-label="预览 ${name}"><canvas data-thumb="${id}"></canvas></button></td>
      <th scope="row">${name}</th><td data-template-size>…</td><td>${fmt(m.count)}</td><td>${fmt(m.a)} / ${fmt(m.b)}</td>
      <td>${fmt(m.layers)}</td><td>${fmt(m.towerCount)}</td><td>${fmt(m.towerRatio)}%</td></tr>`;
  };
  return `<div class="table-wrap"><table class="crop-source-table"><thead><tr>
    <th><label class="check"><input type="checkbox" id="process-all"><span id="process-all-label">全选</span></label></th>
    <th>阵型预览</th><th>原模板 ID</th><th>原外沿宽 × 高（间隔）</th><th>总牌数</th><th>A / B</th><th>非塔层数</th><th>塔数</th><th>塔牌占比</th>
    </tr></thead><tbody>${sources.map(row).join('')}</tbody></table></div>`;
}
function updateSourceSearch(submitting){
  const term=$('#source-search').value.trim().toLowerCase();
  const rows=$$('.crop-source-table tbody tr');
  let matches=0,selected=0;
  for(const row of rows){
    const check=$('[data-process-source]',row);
    check.disabled=submitting;
    row.hidden=!row.dataset.sourceTerms.includes(term);
    if(row.hidden)continue;
    matches++;
    if(check.checked)selected++;
  }
  const all=$('#process-all');
  all.checked=matches>0&&matches===selected;
  all.indeterminate=selected>0&&selected<matches;
  all.disabled=submitting||!matches;
  $('#process-all-label').textContent=term?'全选匹配项':'全选';
  $('#source-search-result').textContent=!term?'':(matches?`匹配 ${matches} / ${rows.length} 个模板`:'未找到匹配模板')+' · 处理时包含筛选外已勾选的模板';
}
function importSummary(receipt){
  if(!receipt)return '';
  const merges=receipt.merges||[];
  const identity=(id,input)=>`<strong>${esc(id)}</strong>${input===id||input===id+'_m.bytes'?'':'（'+esc(input)+'）'}`;
  const count=`成功 ${receipt.success} 份 · 合并重复 ${receipt.merges?.length??receipt.duplicates} 份 · 失败 ${receipt.errors.length} 份`;
  return `<section class="panel import-summary" aria-label="本次导入">
    <div class="split-line"><h3>本次导入</h3><span>${count}</span></div>
    ${!merges.length&&receipt.duplicates?'<small>旧版只记录了合并数量，重新导入这批模板可查看明细。</small>':''}
    ${merges.length?`<details><summary>查看合并明细（${merges.length}）</summary>
      <ul>${merges.map(item=>`<li>${identity(item.templateId,item.name)} → 保留 ${identity(item.kept,item.keptInput)} · ${item.reason==='sameIdAndContent'?'ID 和牌面内容均相同':'ID 不同，牌面内容相同'}</li>`).join('')}</ul></details>`:''}
    ${receipt.errors.length?`<details><summary>查看失败项（${receipt.errors.length}）</summary>
      <ul>${receipt.errors.map(item=>`<li><strong>${esc(item.name)}</strong> · ${esc(item.error)}</li>`).join('')}</ul></details>`:''}</section>`;
}
function scopeHeader(d,sources,src){
  const name=esc(src.name);
  const badge=scope?name:`${sources.filter(s=>!d.plans[s.id]).length} 个模板`;
  return `<header class="scope-heading">
    <h3>${scope?icon('file')+'单独方案':'统一方案'}</h3>
    <span class="scope-badge" title="${badge}">${badge}</span>
    <button class="inline-action" data-action="${scope?'batch-scope':'single-scope'}" title="${scope?'返回统一方案':'仅改 '+name}">
      <span>${scope?'返回统一方案':'仅改 '+name}</span>${icon('arrow')}</button>
  </header>`;
}
function config(){
  const d=draft(),p=activePlan(),sources=selectedSources();
  const imported=importSummary(d.importReceipt);
  if(mode==='D'){
    const back=returnContext?'<button class="secondary" data-action="return-candidates">返回审查</button>':'';
    return rail('config')+heading(modes.D.name,'整副牌最多占 12 × 14 个间隔，普通牌占 2 × 2 个间隔，塔每叠一张向外延伸 0.2 个间隔。原本成排的塔优先保留在非塔区同一侧，可旋转、收紧间距或少量削顶。',back)+
      imported+`<section class="panel"><div class="split-line crop-source-heading"><h3>待处理模板 · ${sources.length} 个</h3>
      <label class="search-field">${icon('search')}<input type="search" id="source-search" aria-label="搜索模板 ID" placeholder="搜索模板 ID" value="${esc(configViews.D?.sourceSearch)}"></label>
      <button class="inline-action" data-action="back-entry">重新选择模板</button></div>
      <small id="source-search-result" role="status"></small>
      ${cropSourceTable(sources,new Set(cropSourceIds()),d.importReceipt?.merges||[])}
      </section><div class="submit-strip panel"><div><strong>已选 <span id="process-count">${expected()}</span> 个模板</strong><small id="pure-crop-hint">纯削先裁掉虚线框外的牌，再局部对齐和修补。一键处理会尝试旋转阵型、调整塔的位置和朝向，尽量少删牌。</small></div><div class="actions"><button class="secondary" data-action="pure-crop" id="pure-crop" aria-describedby="pure-crop-hint" ${canGenerate()?'':'disabled'}>去纯削</button><button class="primary" data-action="generate" id="generate" aria-describedby="pure-crop-hint" ${canGenerate()?'':'disabled'}>一键处理 ${icon('arrow')}</button></div></div>`;
  }
  if(stateCursor&&!sources.some(s=>s.id===shownSource))shownSource=sources[0]?.id||'';
  const src=sourceById(shownSource);
  const sel=(k,name,values)=>`<label class="field"><span id="option-label-${k}">${name}</span><select data-option="${k}" aria-labelledby="option-label-${k}">${opts(values,p[k])}</select></label>`;
  const num=(k,name,placeholder='自动',bounds='step="1"')=>`<label class="field">${name}<input type="number" ${bounds} data-option="${k}" value="${esc(p[k])}" placeholder="${esc(placeholder)}"></label>`;
  const r=p.remodel,global=r?.kind==='global',preserving=r&&!global;
  const form=r&&controls(r,esc,opts),fixedTowers=global&&['locked','remove'].includes(r.towers);
  const runFields=`<div class="fields"><label class="field">${mode==='C'?'候选数量':'每模板候选数量'}<input type="number" min="1" max="500" step="1" required data-option="count" value="${esc(p.count)}"></label>
  <label class="field">并行工作进程<select id="batch-workers">${opts([['auto','自动'],...Array.from({length:data.settings.maxWorkers||1},(_,i)=>[i+1,(i+1)+' 个'])],d.workers)}</select></label></div>`;
  const showAdvanced=global||Boolean(form?.advanced);
  const displayRow=s=>{
    const custom=d.plans[s.id],id=esc(s.id),m=s.metrics;
    if(r)return `<tr data-source-row="${id}" class="${shownSource===s.id?'chosen-row':''}">
      <td><button class="inline-action" data-config-source="${id}" aria-pressed="${shownSource===s.id}">${esc(s.name)}</button>
        <details data-structure="${id}"><summary>${m.towerCount} 塔 · 非塔 ${m.layers} 层</summary>
          <small>A ${m.a} / B ${m.b}${structureLine(m)}</small><p class="hint">读取中…</p></details></td>
      <td data-ratio>${Number(m.towerRatio).toFixed(1)}%</td><td data-estimate>${m.count}</td>
      <td><span data-plan-owner>${custom?'单独方案':'统一方案'}</span><small><span data-source-count="${id}">${esc((custom||d).count)}</span> 个候选</small></td>
      <td data-preflight-status="${id}">计算中…</td>
      <td><div class="source-actions"><button title="${global?'查看原模板与锁定位置':'查看原模板'}" aria-label="查看原模板 ${esc(s.name)}" data-preview="${id}">${icon('eye')}</button>
      <button title="单独设置" aria-label="单独设置 ${esc(s.name)}" data-individual>${icon('settings')}</button></div></td></tr>`;
    return `<tr data-source-row="${esc(s.id)}" class="${shownSource===s.id?'chosen-row':''}">
    <td><button class="inline-action" data-config-source="${esc(s.id)}" aria-pressed="${shownSource===s.id}">${esc(s.name)}</button><small data-plan-owner>${esc(metricLine(s.metrics))}</small></td>
    <td>${custom?'单独方案':'统一方案'}</td>
    <td data-source-count="${esc(s.id)}">${esc((custom||d).count)}</td><td data-preflight-status="${esc(s.id)}">已配置</td></tr>`;};
  const seedField=`<label class="field">批次随机种子<input type="text" maxlength="120" data-option="seed" placeholder="自动生成" value="${esc(d.seed)}"></label>`;
  const back=returnContext?`<button class="secondary" data-action="return-candidates">返回${returnContext.view==='export'?'验证导出':'候选列表'}</button>`:`<button class="secondary" data-action="back-entry">${mode==='C'?'重新配置':'返回导入'}</button>`;
  return rail('config')+heading(r?entries[entryOf(d.remodel)][0]:'配置成品方案',r||mode==='C'?'':modes[mode].name+' · 先设置批次统一方案，再按需调整单个模板。',back)+
  `${r?`<div class="remodel-tools">${imported}
    <details class="saved-plans" ${$('.saved-plans')?.open?'open':''}><summary>自定义配置</summary>${presetPanel.html()}</details></div>`:mode==='C'?presetPanel.html():`${imported}<section class="panel batch-line"><small>批次统一方案</small><strong>${esc(compactPlan(d))}</strong><button class="inline-action" data-action="batch-scope">${icon('settings')} 编辑统一方案</button></section>
  ${presetPanel.html()}`}
  <div class="config-work ${mode==='C'?'scratch-work':r?'remodel-work preserve-work':''}">${mode==='C'?'':`<div class="panel source-matrix"><div class="panel-title plan-filter"><h3>${r?'模板清单':'生成清单'} <small>${sources.length} 个模板</small></h3>${r?`<select id="plan-filter" aria-label="按处理状态筛选">${opts([['','全部状态'],...['可处理','已满足','参数冲突'].map(k=>[k,k])],d.planFilter||'')}</select>`:''}</div>
  <div class="table-wrap config-source-list"><table><thead><tr><th>模板</th>${r?'<th>塔占比</th><th>总牌量</th><th>方案</th><th>状态</th><th>操作</th>':`<th>成品方案</th><th>目标候选</th><th>状态</th>`}</tr></thead><tbody>${sources.map(displayRow).join('')}</tbody></table></div>
  ${r?'<div id="plan-empty" hidden>没有符合条件的模板</div>':''}
  ${r?'<p id="plan-summary" role="status"></p>':src?sourcePreview(src):
  ''}</div>`}
  <section class="panel plan-editor" id="params-panel">
  ${mode==='C'?'<div class="plan-column">':r&&src?scopeHeader(d,sources,src):`
  <div class="panel-title"><small>${scope?'当前模板方案':'批次统一方案'}</small><h3>${scope?esc(srcName(scope)):'默认成品方案'}</h3></div>
  ${src?`<label class="field">编辑范围<select id="scope-select">${opts([['','批次统一方案'],[shownSource,'仅 '+src.name]],scope)}</select></label>${scope?'<button class="inline-action" data-action="inherit">恢复使用统一方案</button>':''}`:''}`}
  ${mode==='C'||r?'':runFields}
  ${r?form.basic+(global&&r.totalMode==='ab'?'<div class="rules">'+['a','b'].map(k=>ruleRow(k,params[k])).join('')+'</div>':'')+
    `<div class="remodel-fields">${sel('structureMode','结构块',[['keep','保留原位'],['shuffle','随阵型重排'],['custom','指定组数并重排']])}${seedField}</div>
    <div data-structure-groups ${p.structureMode==='custom'?'':'hidden'}><label class="field">C 到 N 各自组数（每组 3 张）<input data-option="structureGroups" value="${esc(p.structureGroups)}" placeholder="1,1,1,0,0,0,0,0,0,0,0,0"></label><small>填 1 个数统一设置全部 12 种，或依次填 12 个组数。保持预计总量，先扣 A 再扣 B，减少的结构块补回 A。</small></div>${runFields}`+
    (scope?`<button class="inline-action" data-action="inherit" ${d.plans[scope]?'':'hidden'}>清除单独设置</button>`:'')+
    (showAdvanced?`<details class="remodel-advanced" data-advanced ${configViews[mode]?.advancedOpen?'open':''}><summary>高级配置</summary>${form.advanced}`:''):''}
  ${preserving?'':`${global?'<div class="plan-column">':''}<h4>数量与塔</h4>${mode!=='C'&&!global?sel('quantityMode','数量模式',[['combined','塔与普通牌同时调'],['ordinaryOnly','只增删普通 A/B'],['preserveTotal','总量守恒改塔']]):''}
  <div class="rules">${(global?['layers',...(fixedTowers?[]:[...(r.towers==='count'?[]:['towerCount']),'towerTiles','towerRatio'])]:['a','b','layers','towerCount','towerTiles','towerRatio']).map(k=>ruleRow(k,params[k])).join('')}</div>
  ${mode==='C'?`<h4>生成设置</h4>${runFields}${seedField}`:''}
  ${mode==='C'||global?'</div>':''}
  <div class="plan-column formation">
  <h4>阵型与逐层面积</h4>
  ${!p.normalStyle||p.normalStyle==='auto'?shapePicker(p.shape):''}
  <div class="fields">
  ${sel('symmetry','非塔对称方式',[['auto','自动选择'],['x','左右对称'],['y','上下对称'],['center','中心对称'],['both','双轴对称']])}
  ${sel('layerTrend','逐层牌量分布',Object.entries(profiles))}
  </div><div id="layer-chart"></div><div id="layer-inputs"></div>${layoutFields(p,sel,num,esc,ruleRow('baseArea',params.baseArea),mode==='C'||global?'':`<label class="check"><input type="checkbox" id="lock-towers" ${p.lockTowers?'checked':''}>锁定源塔坐标、层高与方向</label>`,fixedTowers)}
  ${mode!=='C'?`<div class="fields">${num('widthDelta','宽度增减 (半格)','0 表示保持')}${num('heightDelta','高度增减 (半格)','0 表示保持')}</div>
    <h4>指定非塔层变化</h4><p class="hint">相对源模板填写增减，0 为保持，留空为不限。</p>
    ${p.layerTargets.map((r,i)=>`<div class="layer-target"><div class="fields">${[['layer','层号'],['visibleDelta','可见面积增减'],['widthDelta','宽度增减'],['heightDelta','高度增减']].map(([key,title])=>`<label class="field">${title}<input type="number" data-target-key="${key}" data-target-row="${i}" step="1" ${key==='layer'?'min="1" required':''} value="${esc(r[key]??'')}"></label>`).join('')}</div><button class="inline-action" data-remove-target="${i}">移除此层</button></div>`).join('')}
    <button class="secondary" data-action="add-target">${icon('plus')} 添加层目标</button>`:''}
  </div>
  ${mode==='A'?`<h4>局部搬牌验收</h4><div class="fields three-fields">${num('aMinOutline','最低轮廓变化（%）','默认 15','min="0" max="100" step="any"')}${num('aMinHighlight','最少高亮变化（张）','默认 4','min="0" step="1"')}${num('aMinReveal','后续揭露变化（%）','默认 5','min="0" max="100" step="any"')}</div>`:''}
  `}
  ${mode==='C'||r?'':seedField}${showAdvanced?'</details>':''}</section></div>
  <div class="submit-strip panel"><div><strong>${mode==='C'?'从零构造':sources.length+' 个模板'} · <span id="target-count">${expected()} 个</span>候选</strong>${r?'<small id="plan-counts">正在检查清单…</small>':mode==='C'?'<small data-preflight-status="" role="status">已配置</small>':'<small>提交前检查各模板的参数冲突</small>'}</div><div class="actions"><button class="secondary" data-action="preflight">检查参数</button><button class="primary" data-action="generate" id="generate" ${canGenerate()?'':'disabled'}>确认清单并生成 ${icon('arrow')}</button></div></div>`;
}
function expected() {const d=draft();if(mode==='D')return cropSourceIds().length;return mode==='C'?Number(d.count)||0:[...d.sourceIds].reduce((n,id)=>n+Number(d.plans[id]?.count??d.count),0);}
function canGenerate(){
  const d=draft();
  return expected()>0 && expected()<=5000 && Number.isInteger(Number(d.count)) && Number(d.count)<=500;
}
function updateSummary() {
  if($('#layer-chart')){
    const p=activePlan(),n=p.rules.layers?.mode==='fixed'?Number(p.rules.layers.value):0;
    $('#layer-chart').innerHTML=chart(p);
    const inputs=$('#layer-inputs'),key=p.layerTrend+n;
    if(inputs.dataset.key!==key){
      inputs.dataset.key=key;
      inputs.innerHTML=p.layerTrend!=='custom'?'':!(n>0&&n<=50)?'<small>请先指定非塔层数。</small>':'<small>留空自动分配剩余张数</small><div class="layer-inputs">'+Array.from({length:n},(_,i)=>`<label>第 ${i+1} 层<input type="number" min="1" max="4000" data-layer-count="${i}" value="${esc(p.layerCounts?.[i]??'')}"></label>`).join('')+'</div>';
    }
  }
  if($('#selected-source-count')) $('#selected-source-count').textContent=draft().sourceIds.size+' 个';
  if($('#target-count')){
    $('#target-count').textContent=expected()+' 个';
    if($('.batch-line strong'))$('.batch-line strong').textContent=compactPlan(draft());
    for(const cell of $$('[data-source-count]'))cell.textContent=(draft().plans[cell.dataset.sourceCount]||draft()).count;
  }
  if($('#generate')){
    const submitting=submittingDrafts.has(draft());
    $('#generate').disabled=submitting||generatingRoute===routeRevision||!canGenerate();
    if(mode==='D'){
      $('#pure-crop').disabled=$('#generate').disabled;
      $('#process-count').textContent=expected();
      updateSourceSearch(submitting);
    }
    if(preflight&&$('#plan-summary'))updateEstimateSummary(preflight.rows);
    if(submitting&&mode!=='D')$('[data-action="preflight"]').disabled=true;
  }
}
function pack(d=activePlan()) {
  const remodel=d.remodel&&packRemodel(d.remodel);
  const structures=remodel&&d.structureMode&&d.structureMode!=='keep'
    ?{structureMode:d.structureMode,structureGroups:d.structureGroups}:{};
  if(remodel&&remodel.kind!=='global')return {remodel,...structures};
  const fixedTowers=remodel&&['locked','remove'].includes(remodel.towers);
  if(remodel){
    const rules={...d.rules};
    if(remodel.totalMode!=='ab'){delete rules.a;delete rules.b;}
    if(fixedTowers||remodel.towers==='count')delete rules.towerCount;
    if(fixedTowers){delete rules.towerRatio;delete rules.towerTiles;}
    d={...d,rules,...(fixedTowers?{towerRatioMin:'',towerRatioMax:'',towerRegions:[],towerDirection:'',towerOutsideNormal:false,legacyTowerRegion:null}:{})};
  }
  const result={symmetry:d.symmetry,shape:d.normalStyle&&d.normalStyle!=='auto'?'auto':d.shape,quantityMode:d.quantityMode,layerTrend:d.layerTrend};
  if(d.legacyTowerRegion)result.towerRegion=d.legacyTowerRegion;
  else if(!Array.isArray(d.towerRegions)&&d.towerRegion)result.towerRegion=d.towerRegion;
  else {
    result.towerRegions=[...(d.towerRegions||[])];
    if(result.towerRegions.includes('center') && d.centerTowerDirection!=='inherit'){
      result.centerTowerDirection=d.centerTowerDirection===''?null:Number(d.centerTowerDirection);
    }
    if(!centerOnly(result.towerRegions) && d.towerOutsideNormal)result.towerOutsideNormal=true;
  }
  if(d.normalStyle&&d.normalStyle!=='auto')result.normalStyle=d.normalStyle;
  if(d.normalStyle==='groups'){
    result.groupCount=Number(d.groupCount);result.groupLayout=d.groupLayout;
    if(!Number.isInteger(result.groupCount)||result.groupCount<2||result.groupCount>7)throw new Error('组数须为 2 至 7 的整数。');
    if(d.groupBudget==='fixed'){
      const sizes=Array(result.groupCount).fill(0);
      for(const {indices} of countFields(d)){const value=Number(d.groupTiles?.[indices[0]]);for(const i of indices)sizes[i]=value;}
      if(sizes.some(n=>!Number.isInteger(n)||n<2))throw new Error('请填写每组的非塔牌张数，每组至少 2 张。');
      result.groupTiles=sizes;
    }
  }
  for(const key of ['widthDelta','heightDelta',...(mode==='A'?['aMinOutline','aMinHighlight','aMinReveal']:[])])if(mode!=='C'&&d[key]!==''&&d[key]!=null)result[key]=Number(d[key]);
  if(mode!=='C'&&d.layerTargets.length)result.layerTargets=d.layerTargets.map(row=>Object.fromEntries(Object.entries(row).filter(([,v])=>v!=='').map(([k,v])=>[k,Number(v)])));
  if(d.lockTowers&&mode!=='C')result.lockTowers=true;
  for(const key of ['towerRatioMin','towerRatioMax']){
    if(d[key]==null||d[key]==='')continue;
    const percent=Number(d[key]);
    if(!Number.isFinite(percent)||percent<0||percent>100)throw new Error('塔占比界限须在 0 到 100 之间。');
    result[key]=percent;
  }
  if(d.towerRatioMin!==''&&d.towerRatioMax!==''&&Number(d.towerRatioMin)>=Number(d.towerRatioMax))throw new Error('塔占比区间的上限必须大于下限。');
  if(d.towerDirection!=='') result.towerDirection=Number(d.towerDirection);
  for(const [k,p] of Object.entries(params)){
    const r=getRule(k,d);
    if(k==='towerRatio'&&r.mode==='bounds'&&!hasRatioBounds(d))throw new Error('请填写塔牌占比区间的下限或上限。');
    if(r.mode==='auto'||r.mode==='bounds')continue;
    if(r.mode==='keep'){
      result.rules??={};result.rules[k]={mode:'keep'};continue;
    }
    const value=(field,minimum,step)=>{
      const x=Number(r[field]); if(r[field]===''||!Number.isInteger(x)||x<minimum||(p.max!==null&&x>p.max)||x%step!==0) throw new Error(`请检查${p.name}，输入有效的${step>1?` ${step} 的倍数`:'整数'}。`);return x;
    };
    if(r.mode==='fixed') result[k]=value('value',p.min,p.step);
    else {
      result.rules??={};
      if(['random','range','increase','decrease'].includes(r.mode)){
        const floor=['random','range'].includes(r.mode)?p.min:0;
        const min=value('min',floor,1),max=value('max',floor,1);
        if(min>max) throw new Error(p.name+'下限大于上限。');
        result.rules[k]={mode:r.mode,min,max};
      } else result.rules[k]={mode:r.mode,value:value('value',0,p.step)};
    }
  }
  if(d.layerTrend==='custom'){
    if(!result.layers)throw Error('自定义分布需要指定非塔层数');
    result.layerCounts=Array.from({length:result.layers},(_,i)=>d.layerCounts?.[i]??null);
    if(result.layerCounts[0]!=null&&getRule('baseArea',d).mode==='auto')result.baseArea=result.layerCounts[0]*4;
  }
  if(remodel)Object.assign(result,{remodel},structures);
  return result;
}
function historyResult(){
  if(historyReport.error)return `<p class="error-text">${esc(historyReport.error)}</p>`;
  const r=historyReport,matches=(r.matches||[]).slice(0,50),errors=(r.errors||[]).slice(0,50);
  const failed=r.errorCount??errors.length;
  return `<div class="history-summary">${[['读取',r.scanned],['新增',r.added],['重复',r.duplicate],['失败',failed]].map(([label,count])=>`<div>${label}<strong>${esc(count)}</strong></div>`).join('')}</div>
    ${r.matches?.length?`<details class="history-details"><summary>相同阵型 · ${esc(r.matchCount??r.matches.length)} 项</summary><dl>${matches.map(m=>`<dt>${esc(m.path)}</dt><dd>${esc(m.matchedPath)}</dd>`).join('')}</dl>${r.matchCount>matches.length?`<small>显示前 ${matches.length} 项</small>`:''}</details>`:''}
    ${failed?`<details class="history-details"><summary>无法读取 · ${esc(failed)} 项</summary>${errors.map(e=>`<p>${esc(e.name)} · ${esc(e.error)}</p>`).join('')}${failed>errors.length?`<small>显示前 ${errors.length} 项</small>`:''}</details>`:''}
    ${r.matchCount>matches.length||failed>errors.length?'<button class="inline-action" data-action="download-history">下载完整扫描结果</button>':''}`;
}
function showHistory(){
  if(!historyReport||historyBusy||$('dialog[open]'))return;
  const title=historyReport.error?'扫描失败':'扫描完成';
  const {host}=openHost(title);
  host.classList.add('compact-dialog');
  host.innerHTML=`<div class="dialog-heading"><h2>${title}</h2><button class="icon-button" aria-label="关闭" data-action="close-board">${icon('close')}</button></div>
    <div id="history-result">${historyResult()}</div>`;
  host.querySelector('button').focus();
}
function historyActions(){
  return `<button type="submit" class="secondary" ${historyBusy?'disabled':''}>${historyBusy?'扫描中…':'扫描并登记'}</button>
    <button type="button" class="inline-action" data-action="show-history" ${!historyReport||historyBusy?'hidden':''}>查看上次结果</button>`;
}
function settingsPage(){
  const s=data.settings;
  const path=(name,label,value,kind,required=false)=>`<label class="field">${label}<span class="path-control"><input name="${name}" form="settings-form" ${required?'required':''} value="${esc(value)}" placeholder="输入本机绝对路径"><button type="button" class="secondary" data-pick-dir="${kind}" data-field="${name}">选择目录</button></span></label>`;
  const paths=historyDraft??(s.historyPaths||[]).join('\n');
  return heading('设置','')+`<div class="settings-grid"><div class="settings-source"><section class="panel stack"><h3>本地仓库</h3>${path('repo','模板仓库目录',s.repo,'repo')}
    ${path('csv','CSV 配置目录',s.csv||'','csv')}<small>留空使用示例配置，仅供体验。正式模拟和写表请选本机项目 CSV 目录。</small>
    ${path('tileRepo','Tile 关卡编辑器模板目录',s.tileRepo,'tileRepo')}<small>选择 Tile/Assets/Resources/TileMatchLevelData 或包含它的仓库根目录。</small>
    <fieldset class="sync-defaults"><legend>默认勾选的同步目标</legend>
    ${syncDestinations.map(t=>`<label class="check"><input type="checkbox" name="defaultSyncTargets" form="settings-form" value="${t.id}" ${s.defaultSyncTargets?.includes(t.id)?'checked':''}>${t.label}</label>`).join('')}</fieldset></section>
    <section class="panel stack"><h3>历史模板登记</h3><p class="hint">可添加模板仓库或历史输出目录，连同子目录一起查重。已登记 <b id="history-count">${esc(data.historyCount??0)}</b> 个指纹。</p>
    <form class="stack" id="history-form"><label class="field">扫描目录<textarea id="history-paths" name="paths" rows="3" required placeholder="每行一个目录的绝对路径">${esc(paths)}</textarea></label>
    <div class="actions"><button type="button" class="secondary" data-action="pick-history">添加目录</button><span class="history-actions">${historyActions()}</span></div></form></section></div>
    <form id="settings-form" class="panel stack"><h3>命名与导出</h3>${Object.entries(modes).map(([k,m])=>`<label class="field">${k==='A'?'塔占比修改与增加 A/B Tile':k==='B'?'全局重排':m.name}默认命名规则<input name="naming${k}" value="${esc(s.namingRules?.[k]||'')}" placeholder="使用候选名"></label>`).join('')}
    <small>${namingHint}</small>${path('output','默认导出目录',s.output,'output',true)}</form></div>
    <div class="end-actions"><button class="primary" type="submit" form="settings-form">保存设置</button></div>`;
}
function selectedHistoryPaths(){
  return [...new Set($('#history-paths').value.split(/\r?\n/).map(path=>path.trim()).filter(Boolean))];
}
function reviewJobs(){
  const reviewMode=jobById(filters.job)?.mode||mode;
  return data.jobs.filter(job=>job.mode===reviewMode&&(job.candidates?.length||job.retainedFrom)).map(job=>
    [job.id,`${job.presetName?job.presetName+' · ':''}批次 ${shortId(job.id)}`]);
}
function reviewSources(){
  const ids=new Set(reviewCandidates(filters.job).map(candidate=>candidate.sourceId));
  return [['','全部来源'],...data.sources.filter(source=>ids.has(source.id)).map(source=>[source.id,source.name])];
}
function reviewShell() {
  return rail('review')+heading('选择候选',jobTitle(jobById(filters.job))+' · 查看生成结果，勾选需要导出的候选。',`<div class="actions"><button class="secondary" data-action="back-progress">返回任务</button><button class="secondary" data-sim="batch">批量模拟</button><button class="secondary" data-configure="batch">配置模板参数</button><button class="secondary" data-action="bulk-select">一键勾选</button></div>`)+
  `<section class="panel"><div class="review-filters">
  <label class="search-field">${icon('search')}<input type="search" data-filter="name" aria-label="搜索候选" placeholder="搜索候选名称或 ID" value="${esc(filters.name)}"></label>
  <select aria-label="源模板" data-filter="source">${opts(reviewSources(),filters.source)}</select>
  <select aria-label="生成批次" data-filter="job">${opts(reviewJobs(),filters.job)}</select></div>
  <details data-review-filters style="margin-top:12px"><summary>指标筛选与排序</summary><div class="filter-fields">
  ${[['minCount','最少总牌数'],['minLayers','最少非塔层数'],['minTower','最低塔占比（%）'],['minOutline','最小轮廓差异（%）'],['maxOutline','最大轮廓差异（%）'],['minHighlight','最小亮牌变化（张）'],['maxHighlight','最大亮牌变化（张）']].map(([k,label])=>`<label class="field">${label}<input type="number" min="0" step="any" data-filter="${k}" value="${esc(filters[k])}" placeholder="不限"></label>`).join('')}
  <label class="field">排列方式<select data-filter="sort">${opts([['','默认顺序'],['outlineDelta','轮廓差异从大到小'],['towerRatio','塔牌占比从高到低'],['highlightDelta','亮牌变化从大到小'],['changedLayers','变化层数从多到少']],filters.sort||'')}</select></label></div></details></section>
  <div id="review-content"></div>`;
}
function filtered() {
  const term=filters.name.trim().toLowerCase(),batchIds=reviewBatchIds(filters.job);
  const list=items().filter(c=>{
    const m=c.metrics||{};
    const source=filters.source==='~'?!c.sourceId:!filters.source||c.sourceId===filters.source;
    const tests=[['minCount','count',true],['minLayers','layers',true],['minTower','towerRatio',true],['minOutline','outlineDelta',true],['maxOutline','outlineDelta',false],['minHighlight','highlightDelta',true],['maxHighlight','highlightDelta',false]];
    return (!term||[c.name,c.id].some(v=>String(v||'').toLowerCase().includes(term)))&&source&&batchIds.has(c.jobId)&&tests.every(([f,k,isMin])=>filters[f]===''||(m[k]!=null&&(isMin?m[k]>=+filters[f]:m[k]<=+filters[f])));
  });
  return filters.sort?list.sort((a,b)=>(b.metrics?.[filters.sort]??-1)-(a.metrics?.[filters.sort]??-1)):list;
}
function validationTag(c){
  if(c.mode==='D')return cropStatusTags(c.id,c.metrics).outerHTML;
  if(!c.parentId)return c.metrics?.metricVersion===4?'<span class="status completed">结构通过</span>':'<span class="status partial">导出前复验</span>';
  const issues=c.metrics?.structureWarnings||[];
  if(!issues.length)return '<span class="status completed">手工精修</span>';
  return `<button type="button" class="status partial warning-tag" data-warnings="${esc(c.id)}">手工精修 · ${issues.length} 条提示</button>`;
}

const warningTip=document.createElement('div');
warningTip.id='candidate-warnings';warningTip.className='warning-tip';warningTip.setAttribute('role','tooltip');
warningTip.hidden=true;document.body.append(warningTip);
let warningAnchor=null,warningPinned=false;
function hideWarnings(){
  warningAnchor?.removeAttribute('aria-describedby');warningAnchor=null;warningPinned=false;warningTip.hidden=true;
}
function positionWarnings(){
  if(!warningAnchor)return;
  if(!warningAnchor.isConnected){hideWarnings();return;}
  const rect=warningAnchor.getBoundingClientRect(),width=warningTip.offsetWidth,height=warningTip.offsetHeight;
  const left=Math.max(8,Math.min(rect.left,document.documentElement.clientWidth-width-8));
  warningTip.style.left=left+'px';
  warningTip.style.top=(rect.bottom+height<=window.innerHeight-8?rect.bottom:Math.max(8,rect.top-height))+'px';
}
function showWarnings(anchor){
  if(warningAnchor===anchor)return;
  hideWarnings();
  const c=items().find(c=>c.id===anchor.dataset.warnings);
  const issues=c?.mode==='D'?cropValidationIssues(c.metrics):c?.metrics?.structureWarnings;
  if(!issues?.length)return;
  const list=document.createElement('ul');
  for(const text of issues){const item=document.createElement('li');item.textContent=text;list.append(item);}
  (anchor.closest('dialog')||document.body).append(warningTip);
  warningTip.replaceChildren(list);warningAnchor=anchor;warningTip.hidden=false;
  warningTip.scrollTop=0;anchor.setAttribute('aria-describedby',warningTip.id);positionWarnings();
}
for(const type of ['pointerover','focusin','click'])document.addEventListener(type,event=>{
  const anchor=event.target.closest('.warning-tag');
  if(anchor){
    if(type==='click'&&anchor===warningAnchor&&warningPinned){hideWarnings();return;}
    showWarnings(anchor);if(type==='click')warningPinned=true;
  }
  else if(!warningTip.contains(event.target)&&type!=='pointerover')hideWarnings();
});
for(const type of ['pointerout','focusout'])document.addEventListener(type,event=>{
  if(!warningAnchor||!warningAnchor.contains(event.target)&&!warningTip.contains(event.target))return;
  if(type==='pointerout'&&(warningPinned||warningAnchor===document.activeElement))return;
  if(!warningAnchor.contains(event.relatedTarget)&&!warningTip.contains(event.relatedTarget))hideWarnings();
});
document.addEventListener('keydown',event=>{
  if(!warningAnchor)return;
  if(event.key==='Escape'){event.preventDefault();hideWarnings();}
  else if(event.target===warningAnchor&&['ArrowDown','ArrowUp'].includes(event.key)){
    event.preventDefault();warningTip.scrollBy(0,event.key==='ArrowDown'?32:-32);
  }
});
document.addEventListener('scroll',positionWarnings,true);window.addEventListener('resize',positionWarnings);
import {assessor} from './assessment.js';
const lab=workshop({api,esc,openHost,loadBoard,readImportFiles,importUI});
const assess=assessor({api,esc,openHost,loadBoard});
function candidate(c){
  const m=c.metrics||{},seq=jobById(c.jobId)?.candidates.findIndex(x=>x.id===c.id)+1;
  const round=jobById(filters.job)?.retainedFrom?(c.jobId===filters.job?'本轮':'已保留')+' · '+shortId(c.jobId)+' · ':'';
  const source=sourceById(c.sourceId), original=source?.metrics;
  const changes=source?`<small>新增 ${fmt(m.addedTiles)} · 删除 ${fmt(m.removedTiles)} · 移动 ${fmt(m.movedTiles)} 张</small>`:'';
  const extra=`<details class="candidate-notes"><summary>生成与验收明细</summary>
    ${source?`<small>原模板 ${esc(source.name)} · ${esc(metricLine(original))}</small>`:''}
    ${bars(Object.values(m.layerAreas||{}).map(n=>n/4),'实际分布')}${changes}<small>非塔层 ${fmt(original?.layers)} → ${fmt(m.layers)} · 换型 ${fmt(m.convertedTiles)} 张</small>
    <div class="actions"><button class="inline-action" data-edit="${esc(c.id)}">阵型对比</button>
    <button class="inline-action" data-restore="${esc(c.jobId)}" data-source-plan="${esc(c.sourceId)}">修改参数并重建</button>
    <button class="inline-action" data-download="${esc(c.id)}" ${canExport(c)?'':'disabled'}>单文件下载</button></div>
    </details>`;
  const summary=c.sourceId?`<small>轮廓差异 ${esc(fmt(m.outlineDelta))}% · 高亮差异 ${esc(fmt(m.highlightDelta))} 张 · 揭露差异 ${esc(fmt(m.revealDelta))}%</small>`:'';
  return `<article class="candidate" data-board-mode="${esc(c.mode)}"><div class="candidate-top"><strong>${esc(round)}候选 ${String(seq||1).padStart(2,'0')}</strong>${validationTag(c)}</div><button class="thumb" data-detail="1" data-edit="${esc(c.id)}" aria-label="查看 ${esc(c.name)}"><canvas data-thumb="${esc(c.id)}"></canvas></button><div class="details"><button data-detail="1" data-edit="${esc(c.id)}">${esc(c.name)}</button><small>${esc(metricLine(m))}</small>${summary}<div class="parts" data-assess="${esc(c.id)}"></div><div class="card-actions"><button class="secondary" data-sim="${esc(c.id)}">通关模拟</button><button class="secondary" data-configure="${esc(c.id)}">配置参数</button><button class="secondary" data-detail="1" data-edit="${esc(c.id)}">查看详情</button><button class="secondary" data-compare-pick="${esc(c.id)}">${compared.has(c.id)?'移出对比':'加入对比'}</button><button class="${picked.has(c.id)?'secondary':'primary'}" data-export-pick="${esc(c.id)}" ${canExport(c)?'':'disabled'}>${picked.has(c.id)?'移出导出':'加入导出'}</button></div>${extra}</div></article>`;
}
function canExport(c){return cropCanExport(c.metrics);}
function canSelect(c){return c.canCenter===true||canExport(c)||
  c.mode==='D'&&(c.metrics?.crop?.manualReview?.pending||c.metrics?.structureWarnings?.some(issue=>issue.startsWith('全遮盖：')));}
function replaceCandidateSelection(oldId,candidate){
  for(const set of [picked,exportChecked,compared,autoCropIds]){
    if(!set.has(oldId))continue;
    const newId=set===compared||canSelect(candidate)?candidate.id:null;
    if(oldId===newId)continue;
    const updated=[...set].map(id=>id===oldId?newId:id).filter(Boolean);
    set.clear();for(const id of updated)set.add(id);
  }
}
function cropTargets(job,kind){
  const selection=cropDeliveryId===job.id?exportChecked:picked;
  return (job.candidates||[]).filter(c=>selection.has(c.id)&&(kind==='repair'||c.canCenter===true));
}
function waitingForCrop(ids){
  return [...cropOperations.values()].some(op=>(op.busy||op.refreshError)&&ids.some(id=>op.ids.has(id)));
}
const cropActions={center:'批量居中新模板',repair:'一键修复全遮盖'};
function cropControls(job){
  if(job?.mode!=='D')return '';
  return Object.keys(cropActions).map(kind=>`<button class="secondary" data-${kind}-job="${esc(job.id)}" disabled>${cropActions[kind]}</button>`).join('');
}
function cropProgress(jobId){
  const op=cropOperations.get(jobId);
  if(!op)return '';
  const percent=op.refreshed?100:Math.min(99,Math.floor(100*op.done/op.total));
  const repairing=op.kind==='repair',operation=repairing?'全遮盖修复':'批量居中';
  const title=op.refreshError?'等待刷新结果':op.refreshed?operation+'处理完成':op.done===op.total?'正在刷新结果':'正在'+operation;
  const outcome=repairing?`已修复 ${op.moved} 个模板，${op.skipped} 个无需修复。`:`已移动 ${op.moved} 个模板，${op.skipped} 个原本已居中。`;
  return `<details class="panel center-progress" data-crop-progress="${esc(jobId)}" data-${op.kind}-progress ${op.expanded?'open':''}>
    <summary>${title} · ${percent}% · 已处理 ${op.done}/${op.total}</summary>
    <progress class="big-progress" value="${percent}" max="100" aria-label="${cropActions[op.kind]}进度"></progress>
    <p role="status">${op.current?'当前模板 '+esc(op.current)+' · ':''}${outcome}${op.errors.length?'有 '+op.errors.length+' 个未能'+(repairing?'修复':'居中')+'。':''}${op.errors.map(esc).join('；')}</p>
    ${op.refreshError?`<button class="secondary" data-crop-refresh="${esc(jobId)}">重新读取结果</button>`:''}</details>`;
}
function paintCropProgress(jobId){
  const host=$(`[data-crop-host="${CSS.escape(jobId)}"]`);
  if(!host)return;
  host.innerHTML=cropProgress(jobId);
  const job=jobById(jobId),op=cropOperations.get(jobId);
  for(const [kind,label] of Object.entries(cropActions)){
    const btn=$(`[data-${kind}-job="${CSS.escape(jobId)}"]`);
    if(!btn||!job)continue;
    const count=cropTargets(job,kind).length;
    btn.disabled=!count||op?.busy||op?.refreshError;
    btn.textContent=`${label}（${count}）`;
  }
}
async function finishCrop(jobId,op){
  op.busy=true;op.current='';op.refreshError=false;paintCropProgress(jobId);
  const refreshed=await sync(true);
  op.refreshed=refreshed===true;op.refreshError=!op.refreshed;op.busy=false;
  if(op.refreshed)op.ids.clear();
  paintCropProgress(jobId);
  if(view==='export'){saveExportEntry();render();scheduleExportPreview(0);}
  rememberSession();
}
async function updateCropBatch(jobId,kind){
  const job=jobById(jobId);
  const previous=cropOperations.get(jobId);
  if((view!=='review'&&cropDeliveryId!==jobId)||job?.mode!=='D'||previous?.busy||previous?.refreshError)return;
  const targets=cropTargets(job,kind);
  if(!targets.length)return;
  await requireCurrentService();
  if(cropOperations.get(jobId)!==previous||cropDeliveryId!==jobId)return;
  const op={kind,busy:true,expanded:true,ids:new Set(targets.map(c=>c.id)),total:targets.length,done:0,moved:0,skipped:0,errors:[],refreshed:false};
  cropOperations.set(jobId,op);invalidateExport();paintExportPreview();
  for(const c of targets){
    op.current=c.name;paintCropProgress(jobId);
    try{
      const saved=await api(`crop-${kind}`,{jobId,id:c.id});
      if(!saved.id||saved.status==='unrepairable')throw new Error(saved.reason||'服务未返回处理结果。');
      if(saved.status==='unchanged'||saved.skipped){op.skipped++;}
      else{
        op.ids.add(saved.id);
        replaceCandidateSelection(c.id,{...saved,mode:'D'});
        op.moved++;
        invalidateExport();
      }
    }catch(err){op.errors.push(op.current+' · '+err.message);}
    op.done++;
  }
  await finishCrop(jobId,op);
}
const groupKey=c=>(view==='review'&&filters.job?filters.job:c.jobId)+'/'+(c.sourceId||'new');
function groupInfo(list=filtered()){
  const groups=new Map();for(const c of list){const key=groupKey(c);if(!groups.has(key))groups.set(key,[]);groups.get(key).push(c);}
  const keys=[...groups.keys()];if(stateCursor&&!groups.has(reviewGroup))reviewGroup=keys[0]||'';return {groups,keys,rows:groups.get(reviewGroup)||[]};
}
function outcomeTable(list,cropReview=false){
  const delta=(m,k,n=0)=>m?.[k]==null?'—':Number(m[k]).toFixed(n).replace(/\.0$/,'');
  const diff=(a,b,k)=>`${delta(a,k)} → ${delta(b,k)}`;
  const byId=new Map(list.map(row=>[row.id,row]));
  const selectAll=cropReview?'<th>选择</th>':'<th><label class="check"><input type="checkbox" id="export-check-all" aria-label="全选可导出模板">全选</label></th>';
  return `<div class="table-wrap outcomes${cropReview?' crop-results':''}"><table><thead><tr>${selectAll}<th>原模板 / 新模板</th><th>总牌与塔占比</th><th>A / B 变化</th><th>实际改动 / 验收</th><th>阵型</th><th>操作</th></tr></thead><tbody>${list.map(c=>{
    const s=sourceById(c.sourceId),m=c.metrics||{},o=s?.metrics;
    const duplicate=byId.get(c.batchDeliveryGroup);
    const duplicateLabel=!duplicate?'':duplicate.id===c.id?(canExport(c)?'默认保留此项':'本组暂无可导出成品'):`与 ${duplicate.sourceId===c.sourceId?duplicate.name:srcName(duplicate.sourceId)} 的成品相同`;
    const plan=m.cropPlan;
    const labels=plan?.manual?['方案一 · 手动选择','方案二 · 手动选择']:
      plan?.kind==='grouping'?['方案一 · 保牌草稿','方案二 · 成组修补']:['方案一 · 保牌','方案二 · 塔对齐'];
    const planLabel=plan?`<small class="crop-plan" data-crop-plan="${plan.number}">${labels[plan.number-1]}${plan.recommended?' · 推荐':''}</small>`:'';
    const check=`<td><input type="checkbox" data-export-check="${esc(c.id)}" aria-label="选择 ${esc(c.name)}" ${exportChecked.has(c.id)?'checked':''} ${!canSelect(c)?'disabled':''}></td>`;
    const compareAction=cropReview?`<button class="table-action" data-compare-pick="${esc(c.id)}">${compared.has(c.id)?'移出对比':'加入对比'}</button>`:'';
    return `<tr data-board-mode="${esc(c.mode)}" ${cropReview?`data-crop-slot="${esc(c.sourceId)}/${c.cropSlot??0}"`:''}>${check}<td class="wrap-cell"><strong>${esc(s?.name||'从零构造')}</strong><small ${view==='export'?`data-export-name="${esc(c.id)}" data-candidate-name="${esc(c.name)}"`:''}>${esc(c.name)}</small>${planLabel}<div class="parts" data-assess="${esc(c.id)}"></div>${plan?.manual&&m.crop?.edited?'<small>推荐已失效，请核对勾选。</small>':''}${duplicateLabel?`<small data-batch-duplicate>本批重复 · ${esc(duplicateLabel)}</small>`:''}</td><td>总牌 ${diff(o,m,'count')} 张<small>塔内 ${diff(o,m,'towerTiles')} 张 · ${delta(o,m,'towerRatio',1)}%</small></td><td>普通 A ${diff(o,m,'ordinaryA')} / B ${diff(o,m,'ordinaryB')}<small>塔内 A ${diff(o,m,'towerA')} / B ${diff(o,m,'towerB')}</small></td>
    <td class="outcome-changes">${c.mode==='D'?validationTag(c):''}${m.crop?`<small data-crop-summary>${esc(cropSummary(m.crop))}</small>`:s?`新增 ${delta(m,'addedTiles')} · 删除 ${delta(m,'removedTiles')} · 移动 ${delta(m,'movedTiles')} 张`:'从零构造'}<small>非塔层 ${diff(o,m,'layers')} · 换型 ${delta(m,'convertedTiles')} 张</small>${c.mode==='D'?'':validationTag(c)}</td>
    <td><div class="tiny-pair">${s?`<button data-preview="${esc(s.id)}"><small>原模板</small><canvas data-thumb="${esc(s.id)}"></canvas></button>`:''}<button data-edit="${esc(c.id)}"><small>新模板</small><canvas data-thumb="${esc(c.id)}"></canvas></button></div></td><td><button class="table-action" data-edit="${esc(c.id)}" data-edit-now>去编辑</button><button class="table-action" data-sim="${esc(c.id)}">通关模拟</button><button class="table-action" data-configure="${esc(c.id)}">配置参数</button>${compareAction}${c.mode==='D'?'':`<button class="table-action" data-restore="${esc(c.jobId)}" data-source-plan="${esc(c.sourceId)}">修改参数并重建</button>`}<button class="table-action" data-download="${esc(c.id)}" ${canExport(c)?'':'disabled'}>单文件下载</button>${cropReview&&s?`<button class="table-action" data-edit="${esc(c.id)}" data-edit-source>在原模板基础上编辑</button>`:''}</td></tr>`;
  }).join('')}</tbody></table></div>`;
}
function expandedCandidates(){
  return $$('.candidate-notes[open]').map(n=>n.closest('.candidate').querySelector('[data-edit]').dataset.edit);
}
function updateReview(expanded=expandedCandidates()){
  const dest=$('#review-content');if(!dest)return;
  const restoreFocus=keepControls(dest);
  const list=filtered();
  const {groups,keys,rows}=groupInfo(list),idx=keys.indexOf(reviewGroup),pages=Math.max(1,Math.ceil(rows.length/pageSize));currentPage=Math.min(currentPage,pages);
  const chunk=rows.slice((currentPage-1)*pageSize,currentPage*pageSize);
  const head=jobById(filters.job),sourceId=rows[0]?.sourceId;
  const planJob=head&&(head.mode==='C'||head.sources?.includes(sourceId))?head.id:rows[0]?.jobId;
  const selected=scopedRows(pickedItems(),reviewScope()).filter(canExport);
  const exportStep=$('.step-rail [data-step="export"]');
  if(exportStep)exportStep.disabled=!selected.length;
  dest.innerHTML=`<div class="review-toolbar"><strong>${keys.length} 个成品项 · 已选 ${selected.length} 个候选</strong>${rows.length?`<button class="secondary" data-plan-for="${esc(planJob)}" data-source-plan="${esc(rows[0].sourceId)}">查看生成参数</button><button class="secondary" data-restore="${esc(planJob)}" data-source-plan="${esc(rows[0].sourceId)}">修改参数</button>`:''}${compareButton()}<button class="primary" data-action="export-preview" ${!selected.length?'disabled':''}>进入验证导出</button></div>
  ${rows.length?`<div class="group-tabs"></div>`:''}`;
  if(rows.length){
    $('.group-tabs',dest).innerHTML=keys.map(k=>{const g=groups.get(k);return `<button data-group="${esc(k)}" class="${k===reviewGroup?'selected':''}">${esc(srcName(g[0].sourceId))} · ${g.length} 个候选</button>`;}).join('');
    dest.insertAdjacentHTML('beforeend',`<div class="candidate-grid">${chunk.map(candidate).join('')}</div><div class="pager"><button class="secondary" data-page="-1" ${currentPage===1?'disabled':''}>上一组</button><small>第 ${currentPage} / ${pages} 组</small><button class="secondary" data-page="1" ${currentPage===pages?'disabled':''}>下一组</button></div>
    <div class="split-line panel group-pager"><button class="secondary" data-group-shift="-1" ${idx===0?'disabled':''}>上一成品项</button><strong>当前成品项 ${idx+1} / ${keys.length}</strong><button class="secondary" data-group-shift="1" ${idx===keys.length-1?'disabled':''}>下一成品项</button></div>`);
  }else if(!list.length)dest.insertAdjacentHTML('beforeend',`<section class="panel">${empty('没有匹配的候选','可调整筛选条件，或前往任务队列查看失败原因。','grid')}<div class="centered actions"><button class="secondary" data-nav="jobs">查看任务队列</button></div></section>`);
  for(const id of expanded){
    const details=$('[data-edit="'+CSS.escape(id)+'"]',dest)?.closest('.candidate')?.querySelector('.candidate-notes');
    if(details)details.open=true;
  }
  watchThumbs();
  restoreFocus?.();
  restoreListOrigin();
}
let thumbObserver;
function watchThumbs(){
  assess(data.settings.repo);
  thumbObserver?.disconnect();
  const paint=async canvas=>{
    const size=canvas.closest('tr')?.querySelector('[data-template-size]');
    try{
      const board=await loadBoard(canvas.dataset.thumb);
      if(!canvas.isConnected)return;
      if(size)size.textContent=templateSize(board);
      drawBoard(canvas,board,{mode:canvas.closest('[data-board-mode]')?.dataset.boardMode||mode});
    }catch(err){
      canvas.setAttribute('aria-label','缩略图读取失败 · '+err.message);
      if(size)size.textContent='读取失败';
    }
  };
  if(!('IntersectionObserver' in window)){ $$('[data-thumb]').forEach(paint);return; }
  thumbObserver=new IntersectionObserver(entries=>{for(const entry of entries) if(entry.isIntersecting){thumbObserver.unobserve(entry.target);paint(entry.target);}}, {rootMargin:'120px'});
  $$('[data-thumb]').forEach(c=>cache.has(c.dataset.thumb)?paint(c):thumbObserver.observe(c));
}

// Capture each scrollable region separately. A job update must not reset its
// siblings, and closed or removed sections must not exchange scroll positions.
function keepRegions(selectors){
  const regions=[];
  for(const selector of selectors){
    const node=$(selector);
    if(node)regions.push({selector,top:node.scrollTop,left:node.scrollLeft,open:node.open});
  }
  return ()=>{
    for(const {selector,top,left,open} of regions){
      const node=$(selector);
      if(!node)continue;
      if(open!==undefined)node.open=open;
      node.scrollLeft=left;
      node.scrollTop=top;
    }
  };
}
function keepControls(root){
  const focus=document.activeElement;
  if(!root?.contains(focus))return;
  const attributes=[...focus.attributes].filter(a=>a.name==='id'||a.name.startsWith('data-'));
  const selector=attributes.map(a=>'['+a.name+'="'+CSS.escape(a.value)+'"]').join('');
  if(!selector)return;
  const start=focus.selectionStart,end=focus.selectionEnd;
  const index=$$(selector,$('#workspace')).indexOf(focus);
  return ()=>{
    const target=$$(selector,$('#workspace'))[index];
    if(!target||document.querySelector('dialog[open]'))return;
    target.focus({preventScroll:true});
    if(start!=null)target.setSelectionRange(start,end);
  };
}
const viewRegions={
  jobs:['.queue-filters','.job-layout','#lab-jobs .table-wrap'],
  progress:['.progress-grid .log-list'],
  export:['.outcomes','.view-export .advanced','#export-files'],
  config:['.view-config .import-summary details:first-of-type','.view-config .import-summary details:nth-of-type(2)',
    '.view-config .import-summary details:first-of-type ul','.view-config .import-summary details:nth-of-type(2) ul'],
  review:['[data-review-filters]']
};
let renderedHash;
function render() {
  const same=renderedHash===location.hash?$('.view-'+view):null;
  const restoreRegions=same&&viewRegions[view]?keepRegions(viewRegions[view]):null;
  const restoreFocus=same&&viewRegions[view]?keepControls(same):null;
  const expanded=same&&view==='review'?expandedCandidates():[];
  const structures=same&&view==='config'?$$('[data-structure][open]'):[];
  renderedHash=location.hash;
  const pendingFallback=submissionFallback().pendingSubmission;
  if(view==='config'&&pendingFallback&&pendingFallback.id!==draft().pendingSubmission?.id){
    clearSubmissionFallback();
  }
  hideWarnings();
  const sameConfig=view==='config'&&same?.dataset.configMode===mode;
  if(sameConfig)captureConfigView();
  const exportLists=same&&view==='export'?$$('#crop-receipt,#export-files'):[];
  if(view==='progress'||view==='review'&&filters.job){
    const activeJob=jobById(view==='review'?filters.job:currentJob);
    if(activeJob)switchMode(activeJob.mode);
  }
  const builders={simulation:lab.shell,rule:lab.shell,import:importPage,config,progress:progressPage,jobs:jobsPage,review:reviewShell,export:exportPage,settings:settingsPage};
  $('#workspace').innerHTML=`<div class="view view-${view}"${view==='config'&&stateCursor?` data-config-mode="${mode}"`:''}>${builders[view]()}</div>`;
  if(view==="simulation"||view==="rule")lab.mount(view);
  if(view==="jobs")refreshTasks();
  if(mode==='A'||mode==='B')sourceMode=mode==='B'&&(view==='import'||draft().remodel)?'B':'A';
  $('#source-entry').dataset.mode=mode==='B'?'B':sourceMode;
  for(const n of $$('.sidebar button')){
    const active=n.dataset.mode?['import','config','progress','review','export'].includes(view)&&n.dataset.mode===mode:n.dataset.nav===view;
    n.classList.toggle('active',active);n.setAttribute('aria-label',n.textContent.trim());
    if(active)n.setAttribute('aria-current','page');else n.removeAttribute('aria-current');
  }
  $('#reset-task').hidden=!['config','progress','review','export'].includes(view)&&!(view==='import'&&draft().sourceIds.size);
  if(view==='export'){
    for(const node of exportLists)$('#'+node.id)?.replaceWith(node);
    paintExportPreview();
  }
  if(view==='import')paintImportButton();
  if(view==='review')updateReview(expanded);else if(view==='config'){updateSummary();if(mode==='D')watchThumbs();else{if(preflight)paintPreflight();else if($('#plan-summary'))requestEstimates();paintSource();}}else if(['import','export'].includes(view))watchThumbs();else thumbObserver?.disconnect();

  if(view==='config'){
    const saved=configViews[mode], nextPanel=$('#params-panel'), list=configList(), presets=$('.preset-list');
    for(const details of structures){
      $('[data-structure="'+CSS.escape(details.dataset.structure)+'"]')?.replaceWith(details);
    }
    if(nextPanel)nextPanel.scrollTop=saved?.paramsTop||0;
    if(list){list.scrollTop=saved?.listTop||0;list.scrollLeft=saved?.listLeft||0;}
    if(presets)presets.scrollTop=saved?.presetTop||0;
    if(saved||!sameConfig)window.scrollTo(0,saved?.pageTop||0);
  }
  restoreRegions?.();
  restoreFocus?.();
  if(view==='export')restoreListOrigin();
}
function openCompletedResults(){
  if(view!=='progress'||history.state?.inspectCompleted||pendingRecreates.has(currentJob)||document.querySelector('dialog[open]'))return false;
  const job=jobById(currentJob);
  if(job?.status!=='completed'||!job.candidates?.length)return false;
  for(const key of Object.keys(filters))filters[key]='';
  currentPage=1;reviewGroup='';filters.job=job.id;
  history.replaceState(null,'','#review/'+encodeURIComponent(job.id));
  route();
  return true;
}
function navigate(next,k,inspectCompleted=false,resumeState=null) {
  rememberReviewPage();
  if(next==='home'){next=mode==='C'?'config':'import';k=mode;}
  const hash=k?next+'/'+encodeURIComponent(k):next;
  if(location.hash==='#'+hash&&((view==='config'&&submittingDrafts.has(draft()))||
    (view==='progress'&&recreatingJobs.has(currentJob))))return;
  const state=resumeState||(inspectCompleted?{inspectCompleted:true}:null);
  if(location.hash.slice(1)!==hash){
    clearTimeout(notificationTimer);$('#feedback').textContent='';
    history.pushState(state,'','#'+hash);
  }
  else if(Boolean(history.state?.inspectCompleted)!==inspectCompleted)history.replaceState(state,'','#'+hash);
  route();
}
function route(restored=null,initialExportChecks=null) {
  routeRevision++;
  if($('#board-host [data-preset-detail]'))closeBoard();
  if(view==='config')captureConfigView();
  const [v,encoded]=location.hash.slice(1).split('/');
  let k=decodeURIComponent(encoded||'');
  const saved=history.state?.exportDraft;
  if(v==='review'&&!k&&stateCursor){
    const direct=jobById(saved?.scope?.jobId)||jobById(currentJob);
    const latest=direct||data.jobs.find(job=>job.mode===mode&&job.candidates?.length);
    if(!latest){
      history.replaceState(null,'',`#${mode==='C'||draft().sourceIds.size?'config':'import'}/${mode}`);
      route();return;
    }
    k=latest.id;
    history.replaceState(history.state,'','#review/'+encodeURIComponent(k));
  }
  const reviewJob=v==='review'?jobById(k):null;
  const scopedJob=v==='export'?jobById(k||saved?.scope?.jobId):reviewJob;
  const nextScope=scopedJob?{mode:scopedJob.mode,jobId:scopedJob.id}:
    v==='export'&&Object.hasOwn(modes,k)&&k!=='D'?{mode:k}:
    v==='export'&&!k?legacyExportScope(saved?.scope):null;
  const nextCrop=nextScope?.mode==='D'?nextScope.jobId:'';
  if(nextCrop&&(v==='export'||!k))history.replaceState(history.state,'','#review/'+encodeURIComponent(nextCrop));
  const delivery=v==='export'||Boolean(nextCrop);
  const enteringExport=delivery&&(view!=='export'||JSON.stringify(nextScope)!==JSON.stringify(deliveryScope)||saved?.entryKey!==exportEntryKey);
  if(view==='export'&&(!delivery||enteringExport)){
    clearTimeout(exportInputTimer);
    invalidateExport();
  }
  cropDeliveryId=nextCrop;
  deliveryScope=delivery?nextScope:null;
  if(deliveryScope){
    switchMode(deliveryScope.mode);
    currentJob=deliveryScope.jobId||'';
  }
  if(enteringExport){
    exportEntryKey=saved?.entryKey||'batch-export-input-'+crypto.getRandomValues(new Uint32Array(2)).join('-');
    repositorySync.setTargets(saved?.syncTargets??null);
    if(saved){
      let fields=saved;
      try{fields=JSON.parse(sessionStorage.getItem(exportEntryKey))||saved;}catch(error){warnSession('读取导出设置失败',error);}
      exportRule=fields.rule;exportOutput=fields.output;useDefaultExportRule=fields.useDefaultRule;
    }else if(!restored){
      exportRule='';exportOutput=modeOutput();useDefaultExportRule=true;
    }
    const eligible=deliveryScope&&stateCursor?new Set(deliveryRows().filter(canSelect).map(c=>c.id)):null;
    exportChecked.clear();
    for(const id of restored?.checked??saved?.checked??initialExportChecks??picked)
      if(!eligible||eligible.has(id))exportChecked.add(id);
    const automatic=restored?.exportDraft?.automatic??saved?.automatic;
    if(cropDeliveryId&&automatic){
      for(const id of exportChecked)autoCropIds.delete(id);
      for(const id of automatic)if(exportChecked.has(id))autoCropIds.add(id);
    }
    if(cropDeliveryId)refreshAutomaticPlans(jobById(cropDeliveryId));
    saveExportEntry(true);
  }
  view=delivery?'export':['simulation','rule','import','config','progress','jobs','review','settings'].includes(v)?v:'import';
  if(['import','config'].includes(view)){switchMode(Object.hasOwn(modes,k)?k:'A');if(view==='import'&&mode==='C')view='config';}
  if(sessionOnly&&view==='jobs'){
    sessionOnly=false;
    sync(true);
  }
  if(view==='progress'){currentJob=k||currentJob;switchMode(jobById(currentJob)?.mode||mode);}
  const position=restored??(view==='review'?reviewPages[k]:null);
  if(view==='review'){
    for(const field of Object.keys(filters))filters[field]=position?.filters?.[field]??'';
    filters.job=k;currentJob=k;
    if(reviewJob)switchMode(reviewJob.mode);
  }else if(restored){
    currentJob=restored.currentJob;
    Object.assign(filters,restored.filters);
  }
  if(view==='review'||restored){
    reviewGroup=position?.group||'';currentPage=position?.page||1;
  }
  if(openCompletedResults())return;
  render();
  rememberModePage();
  if(view==='review')$('[data-review-filters]').open=Boolean(position?.expanded);
  if(view!=='config')window.scrollTo(0,position?.scroll||0);
  if(view==='export'&&!exportPlan)scheduleExportPreview(0);
}
async function readImportFiles(pendingFiles,ids){
  if(pendingFiles.length+ids.length>500)throw new Error('请选择或输入 1–500 个模板。');
  // Base64 is ASCII. Include UTF-8 filenames, JSON escapes and padding in the request budget.
  const envelope={files:pendingFiles.map(file=>({name:file.name,data:''})),ids};
  const bytes=new TextEncoder().encode(JSON.stringify(envelope)).length+
    pendingFiles.reduce((sum,file)=>sum+4*Math.ceil(file.size/3),0);
  if(bytes>32*1024*1024)throw new Error('请求超过 32 MiB 或为空。请分批导入。');
  const files=[];
  for(let i=0;i<pendingFiles.length;i+=8){
    files.push(...await Promise.all(pendingFiles.slice(i,i+8).map(decodeFile)));
  }
  return files;
}
function decodeFile(file) {
  return new Promise((resolve,reject)=>{
    const reader=new FileReader();
    reader.onerror=reader.onabort=()=>reject(new Error('文件读取失败 · '+file.name));
    reader.onload=()=>resolve({name:file.name,data:String(reader.result).split(',')[1]});
    reader.readAsDataURL(file);
  });
}
function paintImportButton(){
  const button=$('#import-button');
  if(!button)return;
  const busy=importingDrafts.has(draft());
  for(const el of $$('[data-method],[data-action=reuse]'))el.disabled=busy;
  button.disabled=busy||(importTab==='files'?!uploadFiles.length:!idInput.trim());
  button.innerHTML=busy?'正在解析模板…':importUI.caption;
}
async function importSources(){
  const entry=selectedEntry();
  const targetMode=mode==='D'?'D':entry==='global'?'B':'A';
  if(mode!==targetMode){
    const pending={idInput,uploadFiles,importTab,importIssue};
    idInput='';uploadFiles=[];importIssue='';
    switchMode(targetMode);
    ({idInput,uploadFiles,importTab,importIssue}=pending);
    history.replaceState(null,'','#import/'+targetMode);
    rememberModePage();render();
  }
  const targetDraft=draft();
  if(importingDrafts.has(targetDraft))return;
  const ids=importTab==='ids'?idInput.trim().split(/[\s,，;；]+/).filter(Boolean):[];
  const pendingFiles=importTab==='files'?uploadFiles:[];
  if(!pendingFiles.length&&!ids.length)return;
  importingDrafts.add(targetDraft);
  paintImportButton();
  const active=()=>mode===targetMode&&targetDraft===draft();
  try{
    const files=await readImportFiles(pendingFiles,ids);
    const {sources,errors,duplicates}=await api('import',{files,ids});
    if(targetDraft!==drafts[targetMode])return;
    if(targetMode!=='D'&&entryOf(targetDraft.remodel)!==entry){
      Object.assign(targetDraft,newPlan(),{remodel:{kind:entry}});
    }
    targetDraft.sourceIds=new Set(sources.map(source=>source.id));
    targetDraft.importReceipt={success:sources.length,merges:duplicates,errors};
    targetDraft.plans={};targetDraft.locks={};
    delete targetDraft.planFilter;
    if(targetMode!=='D')importChoice='';
    delete targetDraft.excludedSourceIds;
    delete targetDraft.reviewOrigin;
    delete targetDraft.pendingSubmission;
    if(active()){
      idInput='';uploadFiles=[];importIssue='';
    }else{
      Object.assign(importDrafts[targetMode]||={},{idInput:'',uploadFiles:[],importIssue:''});
      delete configViews[targetMode];
    }
    // A user returning before the state update is ready still sees a single pending import.
    const refreshed=await sync();
    if(targetDraft!==drafts[targetMode])return;
    if(!refreshed){
      const imported=new Set(sources.map(source=>source.id));
      data.sources=[...sources,...data.sources.filter(source=>!imported.has(source.id))];
    }
    if(active()&&view==='import'){
      if(targetMode==='D'){
        resetConfigPreview(sources[0].id);
        returnContext=null;clearPreflight();navigate('config',targetMode);
      }else configureSources(targetDraft,entry,false);
      const skipped=duplicates.length?`，已合并 ${duplicates.length} 份重复模板`:'';
      const warning=refreshed?'':' 本地状态刷新失败，已按本次导入回执恢复清单。';
      note(`已导入 ${sources.length} 个模板${skipped}${errors.length?`，${errors.length} 项失败，详见本次导入。`:''}${warning}`,Boolean(errors.length)||!refreshed);
    }else if(!active()&&modePages[targetMode]?.hash==='#import/'+targetMode){
      modePages[targetMode]={hash:'#config/'+targetMode,state:null};
    }
  }catch(err){
    if(targetDraft===drafts[targetMode]){
      if(active()&&view==='import'){importIssue=err.message;render();}
      else if(!active())(importDrafts[targetMode]||={}).importIssue=err.message;
    }
  }finally{
    importingDrafts.delete(targetDraft);
    if(active()&&view==='import')paintImportButton();
  }
}

function payload(cropStrategy){
  if(!canGenerate())throw new Error('请选择来源，并检查目标候选数量。');
  if(mode==='D')return {mode,sourceIds:cropSourceIds(),count:1,params:cropStrategy==='pure'?{cropStrategy}:{}};
  const d=draft(),body={mode,workers:d.workers==='auto'?'auto':Number(d.workers),count:Number(d.count),sourceIds:mode==='C'?[]:[...d.sourceIds],params:pack(d),overrides:{}};
  if(d.seed!=='')body.seed=String(d.seed);
  for(const id of body.sourceIds){
    const custom=d.plans[id],locked=d.locks[id]||[];
    if(custom||locked.length){const params=pack(custom||d);if(locked.length)params.lockedIndices=[...locked];body.overrides[id]={params,count:Number((custom||d).count)};}
  }
  return body;
}
async function choosePreviousCandidates(head){
  if(!head)return 'new';
  const count=reviewCandidates(head).length;
  const active=[...reviewBatchIds(head)].some(id=>['running','queued','paused'].includes(jobById(id)?.status));
  if(!count&&!active)return 'new';
  const {host}=openHost();host.classList.add('plan-dialog');
  host.innerHTML=`<div class="dialog-heading"><h2>保留原来的候选吗？</h2></div>
    <p>原清单有 ${count} 个候选。保留后，所有旧候选和本轮结果可一起勾选、对比和导出。${active?'原批次后续生成的候选也会加入。':''}</p>
    <p>选择只看本轮后，仍可从原批次查看旧候选。</p>
    <div class="return-choices"><button class="primary" data-generate-choice="keep">保留旧候选并生成</button>
    <button class="secondary" data-generate-choice="new">只看本轮并生成</button>
    <button class="secondary" data-action="close-board">取消生成</button></div>`;
  return new Promise(resolve=>{
    boardDispose=()=>resolve('cancel');
    for(const button of $$('[data-generate-choice]',host))button.onclick=()=>{
      resolve(button.dataset.generateChoice);closeBoard();
    };
  });
}
function clearPreviousChoices(head){
  for(const candidate of reviewCandidates(head)){
    picked.delete(candidate.id);compared.delete(candidate.id);exportChecked.delete(candidate.id);autoCropIds.delete(candidate.id);
  }
}
const submissionId=()=>Array.from(crypto.getRandomValues(new Uint8Array(16)),b=>b.toString(16).padStart(2,'0')).join('');
async function submitOrRecover(path,pending,retry,canReplay){
  if(retry){
    await requireCurrentService();
    const {receipt}=await api('job-receipt?id='+encodeURIComponent(pending.id));
    if(receipt!==null){
      if(!receipt?.id)throw new Error('无法读取批次回执，请重试。');
      return receipt;
    }
    if(!canReplay())return null;
  }
  if(!rememberSession())throw new Error('浏览器无法保存本批次提交记录，请检查浏览器的站点存储后重试。');
  const body={...pending.body,submissionId:pending.id};
  if(pending.choice==='keep')body.retainedFrom=pending.head;
  return api(path,body);
}
async function recreateJob(job){
  if(recreatingJobs.has(job))return;
  recreatingJobs.add(job);
  const origin=routeRevision,onOrigin=()=>view==='progress'&&currentJob===job&&routeRevision===origin;
  try{
    let pending=pendingRecreates.get(job);
    const retry=Boolean(pending);
    if(!pending){
      const choice=await choosePreviousCandidates(job);
      if(choice==='cancel'||!onOrigin())return;
      pending={id:submissionId(),body:{id:job,action:'recreate'},head:job,choice};
      pendingRecreates.set(job,pending);
    }
    const result=await submitOrRecover('control',pending,retry,onOrigin);
    if(!result)return;
    if(pending.choice==='new')clearPreviousChoices(job);
    await sync();
    pendingRecreates.delete(job);
    if(submissionFallback().pendingSubmission?.id===pending.id)clearSubmissionFallback();
    if(onOrigin())navigate('progress',result.id);
    rememberSession();
  }finally{
    recreatingJobs.delete(job);
    if(view==='progress'&&currentJob===job)render();
  }
}
async function generate(checkOnly=false,resume=false,cropStrategy){
  if(submittingDrafts.has(draft()))return;
  if(!checkOnly&&generatingRoute===routeRevision)return;
  const request=++preflightSequence,originRoute=routeRevision,originHash=location.hash,originDraft=draft();
  const onOrigin=()=>request===preflightSequence&&view==='config'&&routeRevision===originRoute&&location.hash===originHash&&draft()===originDraft;
  const effectiveStrategy=resume?originDraft.pendingSubmission?.body.params?.cropStrategy:cropStrategy;
  if(!checkOnly)generatingRoute=originRoute;
  let submitted=false;
  async function sendSubmission(pending,retry=false){
    submitted=true;submittingDrafts.add(originDraft);updateSummary();
    const result=await submitOrRecover('jobs',pending,retry,()=>{
      if(!onOrigin())return false;
      try{return JSON.stringify(payload(effectiveStrategy))===JSON.stringify(pending.body);}catch{return false;}
    });
    if(result){
      if(pending.head&&pending.choice==='new')clearPreviousChoices(pending.head);
      originDraft.reviewOrigin=result.id;
      await sync();
    }else if(!onOrigin())return;
    delete originDraft.pendingSubmission;
    if(submissionFallback().pendingSubmission?.id===pending.id)clearSubmissionFallback();
    if(onOrigin()){
      if(result){returnContext=null;navigate('progress',result.id);}
      else note('上次提交尚无批次回执，已保留修改后的参数。');
    }
    rememberSession();
  }
  try{
    const pending=originDraft.pendingSubmission;
    if(!checkOnly&&pending&&(resume||JSON.stringify(payload(effectiveStrategy))===JSON.stringify(pending.body))){
      await sendSubmission(pending,true);return;
    }
    if(mode==='D'){
      originDraft.pendingSubmission={id:submissionId(),body:payload(effectiveStrategy)};
      await sendSubmission(originDraft.pendingSubmission);return;
    }
    while(onOrigin()){
      const invalid=$('#params-panel input:invalid');
      if(invalid){invalid.reportValidity();return;}
      const body=payload(),signature=JSON.stringify(body);
      const unchanged=()=>!$('#params-panel input:invalid')&&JSON.stringify(payload())===signature;
      let check;
      try{check=await api('preflight',body);}
      catch(err){
        if(!onOrigin())return;
        if(!unchanged())continue;
        throw err;
      }
      if(!onOrigin())return;
      if(!unchanged())continue;
      preflight=check;paintPreflight();
      const errors=check.rows.filter(r=>r.errors?.length);
      if(checkOnly||check.canStart===false||check.rows.every(row=>row.skip||row.errors?.length)){
        if(!errors.length&&check.rows.every(row=>row.skip)){note('所有模板均已满足，无需生成。');return;}
        note(errors.length?errors.map(r=>r.name+' · '+r.errors.join('；')).join(' / '):'参数检查通过。',!!errors.length,'preflight');return;
      }
      if(errors.length&&!confirm('以下模板存在参数冲突，将仅生成其他模板。\n'+errors.map(r=>r.name+' · '+r.errors.join('；')).join('\n')+'\n继续生成？'))return;
      const head=originDraft.reviewOrigin||returnContext?.jobId;
      const choice=await choosePreviousCandidates(head);
      if(choice==='cancel'||!onOrigin())return;
      if(!unchanged())continue;
      originDraft.pendingSubmission={id:submissionId(),body,head,choice};
      await sendSubmission(originDraft.pendingSubmission);
      return;
    }
  }catch(err){
    if(submitted)throw err;
    if(onOrigin())note(err.message,true,'preflight');
  }finally{
    if(submitted)submittingDrafts.delete(originDraft);
    if(!checkOnly&&generatingRoute===originRoute)generatingRoute=null;
    if(view==='config'&&draft()===originDraft){
      if(submitted&&mode!=='D')$('[data-action="preflight"]').disabled=false;
      updateSummary();
    }
  }
}
function planFrom(values,count){
  const p=newPlan();p.count=count||12;
  for(const k of Object.keys(p))if(!['count','rules','layerTargets'].includes(k)&&values[k]!=null)p[k]=structuredClone(values[k]);
  if(values.towerRegions?.includes('center') && !Object.hasOwn(values,'centerTowerDirection'))p.centerTowerDirection='inherit';
  if(!Array.isArray(values.towerRegions))p.legacyTowerRegion=values.towerRegion||'auto';
  if(values.groupTiles?.length)p.groupBudget='fixed';
  if(Number(p.towerRatioMax)>100)p.towerRatioMax=''; // Old ranges used 100.000001 to include 100%.
  if(values.towerRatioRange&&!hasRatioBounds(p)){
    const [min,max]=values.towerRatioRange;
    p.towerRatioMin=min??'';p.towerRatioMax=max!=null&&max<=100?max:'';
  }
  p.layerCounts=[...(values.layerCounts||[])];
  p.layerTargets=structuredClone(values.layerTargets||[]);
  for(const k of Object.keys(params)){
    const info=params[k],r=values.rules?.[k];
    if(values[k]!=null)p.rules[k]={mode:'fixed',value:String(values[k]),min:String(values[k]),max:String(values[k])};
    else if(r)p.rules[k]={mode:r.mode,value:String(r.value??r.min??info.default),min:String(r.min??r.value??info.default),max:String(r.max??r.value??info.default)};
  }
  return p;
}
function applyPresetDraft(body){
  const previous=draft(),next={...planFrom(body.params,body.count),sourceIds:new Set(previous.sourceIds),
    reviewOrigin:previous.reviewOrigin,importReceipt:previous.importReceipt,plans:{},locks:{},workers:body.workers??'auto',seed:body.seed??''};
  for(const [id,value] of Object.entries(body.overrides||{})){
    if(!next.sourceIds.has(id))continue;
    next.plans[id]=planFrom(value.params||body.params,value.count||body.count);
    next.locks[id]=[...(value.params?.lockedIndices||[])];
  }
  drafts[mode]=next;scope='';clearPreflight();render();
}
function planSignature(){
  // Scope selection creates a local copy. Identical copies describe the same request.
  try{
    const body=payload(),common=JSON.stringify(body.params);
    for(const [id,override] of Object.entries(body.overrides||{})){
      if(override.count===body.count&&JSON.stringify(override.params)===common)delete body.overrides[id];
    }
    return JSON.stringify(body);
  }catch{
    const d=draft();
    return JSON.stringify({...d,sourceIds:[...d.sourceIds]},(key,value)=>
      key==='expanded'||value?.mode==='auto'?undefined:value);
  }
}
function returnToCandidates(){
  const context=returnContext;if(!context)return;
  function finish(clear){
    closeBoard();
    if(clear){
      const ids=new Set(jobById(context.jobId)?.candidates.map(c=>c.id));
      context.checked=context.checked.filter(id=>!ids.has(id));
      if(context.view==='review'||jobById(context.jobId)?.mode==='D'){
        for(const set of [picked,compared])for(const id of ids)set.delete(id);
      }
    }
    returnContext=null;
    const entry=context.exportDraft?{exportDraft:{...context.exportDraft,checked:context.checked}}:null;
    history.replaceState(entry,'',context.url);route(context);
  }
  if(context.signature!==null&&context.signature===planSignature()){finish(false);return;}
  const {host}=openHost();host.classList.add('plan-dialog');
  host.innerHTML=`<div class="dialog-heading"><h2>保留本批次的候选选择？</h2></div>
    <p>生成参数已修改。原批次的候选保存在任务记录中，返回后仍可查看。</p>
    <div class="return-choices"><button class="primary" data-return-choice="keep">保留选择并返回</button>
    <button class="secondary" data-return-choice="clear">清除本批次勾选并返回</button>
    <button class="secondary" data-action="close-board">继续修改</button></div>`;
  for(const button of $$('[data-return-choice]',host))button.onclick=()=>finish(button.dataset.returnChoice==='clear');
}
function restore(job,sourceId=''){
  if(!job)return;
  const context=['review','export'].includes(view)?{view,url:location.href,jobId:job.id,currentJob,filters:{...filters},
    page:currentPage,group:reviewGroup,expanded:$('[data-review-filters]')?.open,scroll:window.scrollY,checked:[...exportChecked],
    exportDraft:view==='export'?{...currentExportDraft(),entryKey:exportEntryKey}:null}:null;
  switchMode(job.mode);returnContext=context;
  const ids=job.sources||[],count=(job.progress||[]).find(r=>!job.overrides?.[r.source])?.target||job.progress?.[0]?.target||12;
  const d={...planFrom(job.params||{},count),sourceIds:new Set(ids.filter(Boolean)),plans:{},locks:{},workers:job.workers??'auto',seed:job.seedText??job.seed??''};
  const previous=drafts[job.mode];
  if(previous?.reviewOrigin===job.id)d.importReceipt=previous.importReceipt;
  for(const [id,value] of Object.entries(job.overrides||{})){d.plans[id]=planFrom(value.params||job.params,value.count||count);d.locks[id]=[...(value.params?.lockedIndices||[])];}
  const reviewHead=view==='export'?deliveryScope?.jobId:view==='review'?filters.job:null;
  d.reviewOrigin=reviewHead&&reviewBatchIds(reviewHead).has(job.id)?reviewHead:job.id;
  drafts[mode]=d;resetConfigPreview(ids.includes(sourceId)?sourceId:ids[0]||'');scope=d.plans[shownSource]?shownSource:'';
  clearPreflight();currentJob=job.id;
  if(returnContext)returnContext.signature=planSignature();
  navigate('config',mode);
}
function describeSource(node,id,board){
  if(!compositions.has(board)){
    const towerAnchors=new Set(board.towers.map(t=>t.x+','+t.y));const counts={ordinaryA:0,ordinaryB:0,towerA:0,towerB:0,protectedTiles:0};
    for(const t of board.tiles){if(t.protected||![-10,-11].includes(t.tile_id))counts.protectedTiles++;if(t.tile_id===-10||t.tile_id===-11)counts[(towerAnchors.has(t.x+','+t.y)?'tower':'ordinary')+(t.tile_id===-10?'A':'B')]++;}
    compositions.set(board,counts);
  }
  const numbers=compositions.get(board),metrics=sourceById(id)?.metrics||{};
  const protectedTiles=metrics.protectedTiles??numbers.protectedTiles;
  node.textContent=`普通 A ${numbers.ordinaryA} / B ${numbers.ordinaryB} 张 · 塔内 A ${numbers.towerA} / B ${numbers.towerB} 张 · 自动保护 ${protectedTiles} / ${board.tiles.length} 张 · 可调整 ${metrics.movableTiles??(board.tiles.length-protectedTiles)} 张`;
  if($('#plan-summary')){
    const towers=new Set(board.towers.map(t=>t.x+','+t.y));
    const normal=board.tiles.filter(t=>!towers.has(t.x+','+t.y));
    if(normal.length){
      const xy=new Set(normal.map(t=>[t.x,t.y,t.z].join(',')));
      const axis=k=>Math.min(...normal.map(t=>t[k]))+Math.max(...normal.map(t=>t[k]));
      const x=axis('x'),y=axis('y');
      const mirror=(a,b)=>normal.every(t=>xy.has([a?x-t.x:t.x,b?y-t.y:t.y,t.z].join(',')));
      const sym=mirror(true,false)?(mirror(false,true)?'双轴对称':'左右对称'):mirror(false,true)?'上下对称':mirror(true,true)?'中心对称':'非对称';
      node.textContent+=' · 非塔'+sym;
    }
    if(towers.size){
      const heights=new Map([...towers].map(k=>[k,0]));
      for(const t of board.tiles){const k=t.x+','+t.y;if(towers.has(k))heights.set(k,heights.get(k)+1);}
      node.textContent+=' · 原塔顺序 '+[...heights].map(([k,h])=>'('+k+') '+h+' 张').join(' / ');
    }
  }
}
document.addEventListener('toggle',async event=>{
  const details=event.target;
  if(!details.open||!details.matches('[data-structure]'))return;
  const id=details.dataset.structure,node=details.querySelector('p');
  try{
    const board=await loadBoard(id);
    if(details.isConnected)describeSource(node,id,board);
  }catch(error){node.textContent=error.message;}
},true);
function sourcePreview(src){
  const m=src.metrics,locks=draft().locks[src.id]||[];
  return `<div class="source-preview"><h3>原模板 <span class="break">${esc(src.name)}</span></h3><p class="hint">${esc(metricLine(m))}</p>
  <p class="hint" id="source-composition"></p><div class="board-controls"><label>显示方式<select id="source-display">${opts([['all','显示至当前层'],['only','仅看当前层']],sourceOnly?'only':'all')}</select></label><div><span class="hint">当前层</span><div class="actions"><button class="secondary" data-source-shift="-1">上一层</button><input id="source-z" type="range" min="0" max="${Math.max((m.layers||1)-1,0)}" value="${sourceLayer<0?Math.max((m.layers||1)-1,0):sourceLayer}" aria-label="源模板显示层"><small id="source-z-label"></small><button class="secondary" data-source-shift="1">下一层</button></div></div></div>
  ${mode==='B'?`<p class="hint">点击棋盘上的普通牌锁定位置，再次点击解锁。 <b id="lock-count">已锁 ${locks.length} 张</b> <button class="inline-action" data-action="clear-locks">清除锁定</button></p>`:''}
  <div class="config-canvas"><canvas id="source-canvas" data-source-id="${esc(src.id)}" tabindex="0" aria-label="原模板 ${esc(src.name)}，可按层查看"></canvas></div></div>`;
}
async function paintSource(){
  const canvas=$('#source-canvas');if(!canvas)return;
  const id=canvas.dataset.sourceId,board=await loadBoard(id).catch(err=>{if(canvas.isConnected)note(err.message,true);return null;});
  if(!board||!canvas.isConnected)return;
  const max=Math.max(0,...board.tiles.map(t=>t.z)),slider=$('#source-z');
  if(sourceLayer<0||sourceLayer>max)sourceLayer=max;
  slider.max=max;slider.value=sourceLayer;$('#source-z-label').textContent=`第 ${sourceLayer+1} / ${max+1} 层`;
  describeSource($('#source-composition'),id,board);
  const opt={layer:sourceLayer,onlyLayer:sourceOnly,lockedIndices:draft().locks[id]||[]};
  drawBoard(canvas,board,opt);
  canvas.onclick=ev=>{if(mode!=='B')return;const tile=hitTile(canvas,board,ev,opt);
    if(!tile||tile.index==null||board.towers.some(t=>t.x===tile.x&&t.y===tile.y)){note('请选择普通牌。');return;}
    if(tile.protected||![-10,-11].includes(tile.tile_id)){note('这张牌已自动保护。');return;}
    const set=new Set(draft().locks[id]||[]);if(set.has(tile.index))set.delete(tile.index);else set.add(tile.index);draft().locks[id]=[...set];clearPreflight();
    $('#lock-count').textContent='已锁 '+set.size+' 张';paintSource();};
}
// Preserve the entry point even when an edit replaces the row's version.
let listOrigin=null;
function rememberListOrigin(id){
  const button=$('#workspace [data-edit="'+CSS.escape(id)+'"]');
  const row=button?.closest('tr,.candidate');
  if(!row)return;
  const table=row.closest('.outcomes');
  listOrigin={hash:location.hash,id,slot:row.dataset.cropSlot,top:row.getBoundingClientRect().top,
    left:table?.scrollLeft,scroll:window.scrollY};
}
function restoreListOrigin(){
  if(!listOrigin||listOrigin.hash!==location.hash)return;
  const {slot,id,top,left,scroll}=listOrigin;
  const row=slot?$('.outcomes [data-crop-slot="'+CSS.escape(slot)+'"]'):
    $('#workspace [data-edit="'+CSS.escape(id)+'"]')?.closest('tr,.candidate');
  const table=$('.outcomes');
  if(table&&left!=null)table.scrollLeft=left;
  window.scrollTo(0,row?window.scrollY+row.getBoundingClientRect().top-top:scroll);
}
let boardDispose=null;
function closeBoard() {
  hideWarnings();
  boardToken++;boardDispose?.();boardDispose=null;
  const dialog=$('#board-dialog');if(dialog.open)dialog.close();
  $('#board-host').replaceChildren(); $('#board-host').className='';
}
function openHost(label="棋盘详情") {
  closeBoard();const token=boardToken;const host=$('#board-host');host.innerHTML='<p class="hint">正在读取棋盘…</p>';
  $('#board-dialog').setAttribute('aria-label',label);$('#board-dialog').showModal();return {host,token};
}
async function openEditor(id,detailView=false,startEditing=false,fromSource=false) {
  const c=items().find(row=>row.id===id);if(!c)return;
  if(waitingForCrop([id]))throw new Error('此结果正在批量处理，请等待刷新。');
  if(fromSource)await requireCurrentService();
  if(!$('#board-dialog').open)rememberListOrigin(id);
  const {host,token}=openHost();let parentId=id;
  try {
    const [candidate,source]=await Promise.all([fromSource?null:loadBoard(id),c.sourceId?loadBoard(c.sourceId):null]);
    const board=fromSource?source:candidate;
    if(token!==boardToken)return;
    function neighbors(activeId){
      let list=view==='export'?deliveryRows():filtered();
      if(!list.some(item=>item.id===activeId))list=items();
      const active=list.find(item=>item.id===activeId);
      if(!active)return {};
      const group=cropDeliveryId?list:list.filter(item=>groupKey(item)===groupKey(active)),index=group.indexOf(active);
      const go=item=>item?()=>openEditor(item.id,detailView,startEditing).catch(err=>note(err.message,true)):null;
      return {prev:go(group[index-1]),next:go(group[index+1])};
    }
    boardDispose=mountBoard(host,{onAssess:()=>assess(data.settings.repo),board,source,draftId:id,mode:c.mode,detailView,startEditing,fromSource,preferredSymmetry:paramsFor(jobById(c.jobId),c.sourceId).symmetry,lockedIndices:paramsFor(jobById(c.jobId),c.sourceId).lockedIndices||[],neighbors,candidateName:fromSource?'':editorResultName(c),sourceName:srcName(c.sourceId),metrics:fromSource?null:c.metrics,sourceMetrics:sourceById(c.sourceId)?.metrics,onExport:()=>toggleExport(parentId),exportSelected:canExport(c)&&(view==='export'?exportChecked:picked).has(parentId),onClose:closeBoard,onSave:async (edited,sourceSave)=>{
      const priorPlan=deliveryRows().find(row=>row.id===parentId)?.metrics.cropPlan;
      const scope=view==='export'&&c.mode!=='D'?deliveryScope:undefined;
      const saved=await api('edit',{id:parentId,board:edited,sourceSave,scope});
      // A crop revision is reconciled by slot from state, which includes canCenter and both plans.
      if(c.mode!=='D')replaceCandidateSelection(parentId,{...saved,mode:c.mode});
      if(view!=='export'&&canExport(saved))picked.add(saved.id);
      if(view==='export'&&listOrigin?.id===parentId&&!listOrigin.slot)listOrigin.id=saved.id;
      const previousTable=$('.outcomes');
      parentId=saved.id;
      invalidateExport();
      const refreshed=await sync();
      if(view==='export')saveExportEntry();
      if(view==='export'){
        // A state update may already have redrawn the delivery table.
        if(previousTable?.isConnected)render();
        if(cropDeliveryId)await refreshExport();else scheduleExportPreview(0);
      }
      if(cropDeliveryId)saved.name=editorResultName(saved);
      const outcome=sourceSave==='copy'?'已另存新模板':sourceSave==='replace'?'已替换当前候选':saved.reused?'已复用已有版本':'已保存新版本';
      const currentMetrics=deliveryRows().find(row=>row.id===saved.id)?.metrics??saved.metrics;
      const currentPlan=currentMetrics?.cropPlan;
      let selectionNotice='';
      if(!refreshed)selectionNotice='已保存，列表刷新失败，正在等待服务恢复。请在恢复后核对导出清单。';
      else if(priorPlan&&!priorPlan.manual&&currentPlan?.manual)
        selectionNotice='本组推荐已失效，自动勾选已取消，手动勾选保留。请核对导出清单。';
      else if(priorPlan&&currentPlan&&!currentPlan.manual&&priorPlan.recommended!==currentPlan.recommended)
        selectionNotice='本组推荐已更新，手动勾选保留。请核对导出清单。';
      note(selectionNotice||outcome+' · '+(saved.name||saved.id));
      return {...saved,metrics:currentMetrics,selectionNotice,lockedIndices:paramsFor(jobById(saved.jobId),saved.sourceId).lockedIndices||[],
        exportSelected:canExport(saved)&&(view==='export'?exportChecked:picked).has(saved.id)};
    }});
  } catch(err){if(token===boardToken){closeBoard();throw err;}}
}
async function comparisons(ids,sourceOnly=false,sourceMode=mode) {
  const {host,token}=openHost();
  try {
    const rows=sourceOnly?data.sources.filter(s=>ids.includes(s.id)):items().filter(c=>ids.includes(c.id));
    if(!sourceOnly&&cropDeliveryId)for(const row of rows)row.name=editorResultName(row);
    const sameSource=!sourceOnly&&rows[0]?.sourceId&&rows.every(c=>c.sourceId===rows[0].sourceId);
    if(sameSource){const s=sourceById(rows[0].sourceId);if(s)rows.unshift({...s,original:true,mode:rows[0].mode});}
    const boards=await Promise.all(rows.map(row=>loadBoard(row.id)));if(token!==boardToken)return;
    const maxLayer=Math.max(0,...boards.flatMap(b=>b.tiles.map(t=>t.z)));
    const warnings=sourceOnly&&sourceMode!=='D'?(await api('validate',{id:rows[0].id,board:boards[0]})).errors||[]:[];
    if(token!==boardToken)return;
    if(sourceOnly)host.classList.add('source-preview-dialog');
    const widths=sourceOnly?[['310','紧凑'],['490','标准'],['600','放大']]:[['200','紧凑'],['310','标准'],['430','放大']];
    const defaultWidth=widths[1][0];
    const levels=sourceOnly?`<div class="preview-level" role="group" aria-label="预览层级">
      <span>层级</span><button type="button" class="secondary" id="preview-unlimited">无限制</button>
      <button type="button" class="secondary" id="preview-less" aria-label="上一层">−</button>
      <input id="compare-layer" aria-label="显示层" type="range" min="-1" max="${maxLayer}" step="1" value="-1">
      <button type="button" class="secondary" id="preview-more" aria-label="下一层">＋</button>
      <strong id="preview-level-label">全部层</strong><label class="check"><input type="checkbox" id="preview-single">仅看当前层</label></div>`:'';
    host.innerHTML=`<header class="dialog-heading"><div><h2>${sourceOnly?'源模板预览':'棋盘对比'}</h2><p>${sourceOnly?esc(rows[0]?.name):'使用同一坐标与层数观察阵型。'}</p></div><button class="icon-button" data-action="close-board" aria-label="关闭">${icon('close')}</button></header>
    ${warnings.length?`<details class="error-note"><summary>源模板有 ${warnings.length} 项结构提示</summary>${warnings.slice(0,30).map(w=>`<p>${esc(w)}</p>`).join('')}</details>`:''}
    ${levels}<div class="review-toolbar">${sourceOnly?'':`<label class="check">显示至层<select id="compare-layer" style="width:auto">${opts([['-1','全部'],...Array.from({length:maxLayer+1},(_,i)=>[i,'第 '+(i+1)+' 层'])],'-1')}</select></label>`}<label class="check"><input type="checkbox" id="compare-open">强调高亮牌</label><label class="check">视图缩放<select id="compare-width" style="width:auto">${opts(widths,defaultWidth)}</select></label></div>
    <div class="comparison-issues"></div><div class="compare-grid">${rows.map((r,i)=>`<article>${sourceOnly?'':`<h3 class="break">${esc(r.name)}</h3>`}<small>${r.original||sourceOnly?'源模板':'候选'} · ${esc(metricLine(r.metrics))}${(sourceOnly?sourceMode:r.mode)==='D'?' · 整副牌 '+templateSize(boards[i])+' 个间隔':''}</small><canvas data-compare="${i}" aria-label="${esc(r.name)}棋盘"></canvas><details class="layer-table"><summary>逐层面积</summary><table><thead><tr><th>层</th><th>铺牌面积</th><th>可见面积</th></tr></thead><tbody>${Object.entries(r.metrics?.layerAreas||{}).map(([z,area])=>`<tr><td>第 ${Number(z)+1} 层</td><td>${esc(area)}</td><td>${esc(r.metrics?.visibleAreas?.[z]??'—')}</td></tr>`).join('')}</tbody></table></details></article>`).join('')}</div>`;
    const sides=rows.map((r,i)=>{
      const board=boards[i],boardMode=sourceOnly?sourceMode:r.mode;
      const canvas=host.querySelector(`[data-compare="${i}"]`);
      const view={canvas,label:sourceOnly?'源模板':(r.original?'原模板 ':'候选 ')+r.name};
      return {view,board,mode:boardMode,state:boardState(board,{mode:boardMode}).state};
    });
    let selected=null;
    const layer=$('#compare-layer',host);
    const single=$('#preview-single',host);
    function paint(){
      const z=Number(layer.value);
      if(sourceOnly){
        const label=z<0?'全部层':(z+1)+' 层';
        $('#preview-level-label',host).textContent=label;
        layer.setAttribute('aria-valuetext',label);
        $('#preview-unlimited',host).setAttribute('aria-pressed',String(z<0));
        $('#preview-less',host).disabled=z<0;
        $('#preview-more',host).disabled=z>=maxLayer;
        single.disabled=z<0;
        if(z<0)single.checked=false;
      }
      for(const side of sides){
        const target=selected?.targets.find(t=>t.view===side.view);
        drawBoard(side.view.canvas,side.board,{mode:side.mode,layer:z,onlyLayer:single?.checked||false,onlyOpen:$('#compare-open',host).checked,
          selected:target?.index,issueKind:target?selected.kind:undefined});
      }
    }
    const showSelection=renderIssueControls($('.comparison-issues',host),boardIssueGroups(sides),issue=>{
      selected=issue;layer.value=String(issue.t.z);showSelection(issue);paint();
    });
    const grid=$('.compare-grid',host);
    grid.style.setProperty('--board-width',defaultWidth+'px');
    $('#compare-width').onchange=e=>{grid.style.setProperty('--board-width',e.target.value+'px');paint();};
    const resetFocus=()=>{selected=null;showSelection(null);paint();};
    if(sourceOnly){
      const stepTo=value=>{layer.value=String(value);resetFocus();};
      $('#preview-unlimited',host).onclick=()=>stepTo(-1);
      $('#preview-less',host).onclick=()=>stepTo(Number(layer.value)-1);
      $('#preview-more',host).onclick=()=>stepTo(Number(layer.value)+1);
      layer.oninput=resetFocus;single.onchange=resetFocus;
    }else layer.onchange=resetFocus;
    $('#compare-open').onchange=paint;
    const observer=new ResizeObserver(paint);$$('[data-compare]',host).forEach(c=>observer.observe(c,{box:'device-pixel-content-box'}));boardDispose=()=>observer.disconnect();paint();
  } catch(err){if(token===boardToken){closeBoard();throw err;}}
}
function dialogError(err) {
  const host=$('#board-host'),el=host.querySelector('.dialog-error')||document.createElement('p');el.className='error-note dialog-error';el.textContent=err.message;host.prepend(el);
}
function toggleExport(id,includeCenter=false){
  const c=items().find(row=>row.id===id);
  if(!c||!(includeCenter?canSelect(c):canExport(c)))return false;
  const selection=view==='export'?exportChecked:picked;
  const checked=!selection.has(id);
  if(view==='export')setIndividualCheck(id,checked);else if(checked)picked.add(id);else picked.delete(id);
  invalidateExport();
  if(view==='review')updateReview();
  if(view==='export'){saveExportEntry();render();scheduleExportPreview(0);}
  return selection.has(id);
}
function setExportCheck(id,checked,automatic=false){
  if(checked&&automatic)autoCropIds.add(id);else autoCropIds.delete(id);
  if(checked){exportChecked.add(id);if(cropDeliveryId)picked.add(id);}
  else{exportChecked.delete(id);if(cropDeliveryId)picked.delete(id);}
}
function distinctDeliveryRows(rows){
  const groups=new Map();
  for(const row of rows){
    const group=row.batchDeliveryGroup||row.id;
    const selected=groups.get(group);
    if(!selected||!canExport(selected)&&canExport(row))groups.set(group,row);
  }
  return [...groups.values()];
}
function refreshAutomaticPlans(job){
  if(!job||!autoCropIds.size)return false;
  const rows=job.candidates.map(c=>({...c,mode:'D'}));
  const affected=new Set(),previous=new Set(),active=job.id===cropDeliveryId;
  const checks=active?exportChecked:picked;
  for(const row of rows){
    const plan=row.metrics.cropPlan;
    if(!plan||!autoCropIds.has(row.id)||!checks.has(row.id))continue;
    if(plan.manual||!plan.recommended||!canExport(row)){
      affected.add(row.sourceId);
      previous.add(row.id);
    }
  }
  if(!affected.size)return false;
  // Include checked rows as reservations, but never fill an unrelated source.
  const reserved=new Set(rows.filter(c=>checks.has(c.id)&&!previous.has(c.id)).map(c=>c.id));
  const options=rows.filter(c=>reserved.has(c.id)||affected.has(c.sourceId)&&c.metrics.cropPlan&&canSelect(c));
  const next=recommendedDeliveryRows(options,reserved);
  if(next.length===previous.size&&next.every(c=>previous.has(c.id)))return false;
  for(const id of previous){
    autoCropIds.delete(id);picked.delete(id);
    if(active)exportChecked.delete(id);
  }
  for(const row of next){
    picked.add(row.id);autoCropIds.add(row.id);
    if(active)exportChecked.add(row.id);
  }
  return true;
}
function recommendedDeliveryRows(rows,checks=new Set()){
  // During automatic revision updates reserve explicit choices for their source.
  const selected=rows.filter(row=>checks.has(row.id));
  const sources=new Set(selected.filter(row=>row.metrics.cropPlan).map(row=>row.sourceId));
  const taken=new Set(selected.map(row=>row.batchDeliveryGroup||row.id));
  return distinctDeliveryRows(rows.filter(row=>{
    const plan=row.metrics.cropPlan;
    return canExport(row)&&!taken.has(row.batchDeliveryGroup||row.id)&&
      (!plan||plan.recommended&&!plan.manual&&!sources.has(row.sourceId));
  }));
}
function setIndividualCheck(id,checked){
  setExportCheck(id,checked);
  if(!cropDeliveryId||!checked)return;
  // A manual pick swaps only its own duplicate group. Bulk edits keep every row.
  const rows=deliveryRows(),first=rows.find(row=>row.id===id);
  if(!first?.batchDeliveryGroup)return;
  const others=rows.filter(row=>row!==first&&row.batchDeliveryGroup===first.batchDeliveryGroup&&exportChecked.has(row.id));
  const group=[first,...others], [kept]=distinctDeliveryRows(group);
  for(const row of group)if(row!==kept)setExportCheck(row.id,false);
}
function invalidateExport({refreshNamesOnly=false,syncTargets=true}={}){
  exportRevision++;clearTimeout(exportTimer);exportPlan=null;exportError='';
  if(!refreshNamesOnly)exported=null;
  if(syncTargets)repositorySync.invalidate(refreshNamesOnly);
}
function deliveryRows(){
  if(!deliveryScope)return [];
  if(!cropDeliveryId)return scopedRows(pickedItems(),deliveryScope).filter(canExport);
  const job=jobById(cropDeliveryId);
  return (job?.candidates||[]).map(c=>({...c,jobId:job.id,mode:'D'}));
}
const checkedExportIds=()=>distinctDeliveryRows(deliveryRows().filter(c=>exportChecked.has(c.id)&&canExport(c))).map(c=>c.id);
const filename=path=>path?.split(/[\\/]/).pop();
const filenameId=path=>filename(path)?.replace(/_m\.bytes$/,'');
function editorResultName(candidate){
  return exportPlan?.cropNames?.[candidate.id]||candidate.name;
}
function deliveryQuery(){
  const query={ids:checkedExportIds(),scope:deliveryScope};
  if(!useDefaultExportRule)query.namingRule=exportRule;
  return query;
}
function modeOutput(){
  return data.settings.modeOutputs?.[deliveryScope?.mode]||data.settings.output||'';
}
function exportQuery(){
  return {...deliveryQuery(),output:exportOutput||modeOutput()};
}
function scheduleExportPreview(delay=250){
  clearTimeout(exportTimer);
  const customNames=cropDeliveryId&&(!useDefaultExportRule||exportOutput&&exportOutput!==modeOutput());
  if(checkedExportIds().length||customNames)exportTimer=setTimeout(refreshExport,delay);
}
async function refreshExport(){
  clearTimeout(exportTimer);
  const ids=checkedExportIds();
  if(view!=='export'||(!ids.length&&!cropDeliveryId))return;
  if(waitingForCrop(ids)){paintExportPreview();return;}
  const revision=++exportRevision;
  try{
    const plan=await api('export-preview',exportQuery());
    if(revision!==exportRevision||view!=='export')return;
    exportPlan=plan;exportError='';
  }catch(err){
    if(revision!==exportRevision||view!=='export')return;
    exportPlan=null;exportError=err.message;
  }
  paintExportPreview();
}
function pickedItems(){
  const lookup=new Map(items().map(c=>[c.id,c]));
  return [...picked].map(id=>lookup.get(id)).filter(Boolean);
}
function reviewScope(){
  const job=jobById(filters.job);
  return job?{mode:job.mode,jobId:job.id}:{mode};
}
function scopedRows(rows,scope){
  if(!scope)return rows;
  const batches=scope.jobId?reviewBatchIds(scope.jobId):null;
  return rows.filter(c=>c.mode===scope.mode&&(!batches||batches.has(c.jobId)));
}
function comparisonIds(){
  return scopedRows(items(),view==='export'?deliveryScope:reviewScope()).filter(c=>compared.has(c.id)).map(c=>c.id);
}
function compareButton(){
  const count=comparisonIds().length;
  return `<button class="secondary" data-action="compare" ${!count?'disabled':''}>对比候选 ${count}/3</button>`;
}
function legacyExportScope(saved){
  if(saved&&Object.hasOwn(modes,saved.mode)&&(!saved.jobId||jobById(saved.jobId)))return saved;
  const job=jobById(currentJob)||jobById(scopedRows(pickedItems(),{mode})[0]?.jobId);
  return job?{mode:job.mode,jobId:job.id}:null;
}
function exportPreview(){
  if(view==='export')return;
  const job=view==='progress'?jobById(currentJob):view==='config'||view==='import'?jobById(draft().reviewOrigin):jobById(filters.job);
  if(!job||!scopedRows(pickedItems(),{mode:job.mode,jobId:job.id}).some(canExport)){
    note('先将本批候选加入导出。');return;
  }
  invalidateExport();
  navigate(job.mode==='D'?'review':'export',job.id);
}
function exportPage(){
  const list=deliveryRows(),crop=Boolean(cropDeliveryId);
  const job=crop&&jobById(cropDeliveryId);
  const defaults=new Set(list.map(c=>data.settings.namingRules?.[c.mode]||''));
  const visibleRule=useDefaultExportRule?(defaults.size===1?[...defaults][0]:''):exportRule;
  const title=crop?'处理结果与导出':'验证导出';
  const subtitle=crop?`${job?.params?.cropStrategy==='pure'?'纯削批次 · ':''}核对、精修处理结果，勾选后可批量居中、修复全遮盖或导出。`:deliveryScope?`${jobTitle(jobById(deliveryScope.jobId))} · 核对牌量、阵型与最终模板 ID。`:'核对牌量、阵型与最终模板 ID。';
  const back=crop?'<button class="secondary" data-action="back-progress">返回任务</button>':'<button class="secondary" data-action="back-review">返回候选</button>';
  return rail('export')+heading(title,subtitle,`<div class="actions">${back}${list.length?'<button class="secondary" data-sim="batch">模拟所选</button><button class="secondary" data-configure="batch">配置模板参数</button>':''}</div>`)+
    `<section class="panel${crop?' crop-review':''}"><div class="split-line panel-title"><h3>${crop?'模板处理结果':'生成与验收明细'} <small id="export-selection-count"></small></h3>${crop?`<div class="actions"><button class="secondary" data-action="all-crop">全选</button><button class="secondary" data-action="recommend-crop">仅全选推荐方案</button><button class="secondary" data-action="clear-crop">清空选择</button>${compareButton()}${cropControls(job)}</div>`:''}</div>
    ${crop?`<div data-crop-host="${esc(job.id)}">${cropProgress(job.id)}</div>`:''}
    ${list.length?outcomeTable(list,crop):empty(crop?'本批次暂无处理结果':'本次导出清单为空',crop?'可返回任务查看处理进度。':'返回候选列表，将需要的版本加入本次导出。','download')}</section>
    ${!list.length?'':`<section class="panel"><div class="panel-title export-tools"><h3>导出模板</h3></div><div class="fields"><label class="field">命名规则<input id="export-rule" value="${esc(visibleRule)}" placeholder="${useDefaultExportRule?'使用各模式默认命名':'留空保留候选名'}"><small>${namingHint}</small></label><div class="field">导出目录<div class="path-control"><input id="export-dir" aria-label="本次导出目录" value="${esc(exportOutput)}" placeholder="${esc(modeOutput())}"><button class="secondary" data-action="export-directory">选择目录</button></div><small>仅用于本次下载和导出。</small></div></div>
    <details class="advanced" open><summary>文件名预览</summary><div id="export-files" class="export-list" role="status"></div></details>
    <div class="end-actions"><button class="secondary" data-action="refresh-export">更新预览</button><button class="secondary" data-action="zip" ${crop?'aria-describedby="export-eligibility-hint"':''}>下载所选 ZIP</button><button class="primary" data-action="confirm-export" ${crop?'aria-describedby="export-eligibility-hint"':''}>导出所选${crop?'模板':'候选'}</button><button class="secondary" disabled aria-describedby="write-hint" data-action="write-levels">写入关卡配置</button></div>
    <p class="hint action-hint" id="write-hint">请先将所选候选导出到目录，再写入关卡配置。</p>
    ${crop?'<p class="hint action-hint" id="export-eligibility-hint">只导出已勾选且标有「可导出」的新模板。</p>':''}
    ${crop?'<div id="crop-receipt" aria-live="polite"></div>':exported?`<p class="inline-result">已导出 ${exported.files.length} 个模板至 ${esc(exported.output)}</p>`:''}</section>${repositorySync.panel()}`}`;
}
function cropDeliverySummary(ids){
  if(!cropDeliveryId)return null;
  const rows=deliveryRows().filter(row=>exportChecked.has(row.id));
  const included=new Set(ids),skipped=[],sources=new Map(),groups=new Map();
  const names=new Map(data.sources.map(source=>[source.id,source.name]));
  for(const row of rows)if(included.has(row.id)){
    sources.set(row.id,{source:names.get(row.sourceId),name:editorResultName(row)});
    if(row.batchDeliveryGroup)groups.set(row.batchDeliveryGroup,editorResultName(row));
  }
  for(const row of rows)if(!included.has(row.id)){
    const m=row.metrics,manual=m.crop?.manualReview;
    const reason=manual?.pending?'待人工处理 · '+manual.reason:
      m.deliveryEligibilityError|| (m.deliveredDuplicate?'已有相同成品 '+m.deliveredDuplicate:
      m.deliveryErrors?.join(' / ')||'本批重复 · 与 '+groups.get(row.batchDeliveryGroup)+' 内容相同');
    skipped.push(`${names.get(row.sourceId)} → ${editorResultName(row)} · ${reason}`);
  }
  return {sources:ids.map(id=>sources.get(id)),skipped};
}
function receiptList(title,lines,open=false){
  if(!lines.length)return '';
  return `<details class="delivery-items" data-section="${esc(title)}" ${open?'open':''}><summary>${title}（${lines.length}）</summary>
    <ul>${lines.map(line=>`<li>${esc(line)}</li>`).join('')}</ul></details>`;
}
function cropReceipt(result){
  if(!result.summary)return '';
  const {sources,skipped}=result.summary;
  const completed=result.files.map((file,i)=>sources[i].source+' → '+filename(file));
  const interrupted=sources.slice(completed.length).map(({source,name},i)=>source+' → '+name+(i?' · 未执行':' · 导出中断'));
  return receiptList(result.zip?'已打包':'已导出',completed,true)+
    receiptList(result.zip?'未打包':'未导出',[...interrupted,...skipped],true);
}
function paintExportPreview(){
  const output=$('#export-files');
  if(!output)return;
  const ids=checkedExportIds(),all=$('#export-check-all');
  const eligible=deliveryRows().filter(canSelect),selected=eligible.filter(c=>exportChecked.has(c.id));
  if(all){
    all.disabled=!eligible.length;
    all.checked=eligible.length>0&&selected.length===eligible.length;
    all.indeterminate=selected.length>0&&!all.checked;
  }else{
    $('[data-action="clear-crop"]').disabled=!selected.length;
    $('[data-action="all-crop"]').disabled=!eligible.length;
    $('[data-action="recommend-crop"]').disabled=!recommendedDeliveryRows(eligible).length;
  }
  for(const input of $$('[data-export-check]'))input.checked=exportChecked.has(input.dataset.exportCheck);
  $('#export-selection-count').textContent=cropDeliveryId?
    `已选 ${selected.length} 个 · 可居中 ${selected.filter(c=>c.canCenter).length} 个 · 可导出 ${ids.length} 个`:
    `已选 ${ids.length} / ${eligible.length} 个候选`;
  if(cropDeliveryId)paintCropProgress(cropDeliveryId);
  repositorySync.paint();
  const files=exportPlan?.files||[];
  const updating=waitingForCrop(ids);
  const pending=ids.length&&!exportError&&(updating||!exportPlan);
  // Keep the list's footprint during preview refresh without exposing stale file actions.
  if(pending&&output.pendingTop==null){
    output.pendingTop=output.scrollTop;
    if(output.offsetHeight)output.style.minHeight=output.offsetHeight+'px';
  }
  const previousTop=output.pendingTop??output.scrollTop;
  if(!pending){
    output.style.minHeight='';
    delete output.pendingTop;
  }
  const preview=exportError?`<p class="error-text">${esc(exportError)}</p>`:!ids.length?(selected.length?'所选模板暂无可导出的结果，请查看各行提示。':'请勾选需要导出的候选。'):updating?'所选结果正在批量处理，完成后会更新预览。':files.length?files.map((f,i)=>`<div class="version-row"><div class="break">${esc(f)}</div><button class="table-action" data-version-for="${esc(ids[i])}">版本管理</button></div>`).join(''):'正在更新预览…';
  if(output.preview!==preview){
    output.preview=preview;
    output.innerHTML=preview;
    output.scrollTop=previousTop;
  }
  const included=new Set(ids);
  if(cropDeliveryId){
    const receipt=$('#crop-receipt');
    const sections=$$('details',receipt).map(n=>({open:n.open,top:$('ul',n).scrollTop,key:n.dataset.section}));
    const markup=exported?cropReceipt(exported):receiptList('不参与导出',cropDeliverySummary(ids).skipped,!ids.length);
    if(receipt.markup!==markup){
      receipt.markup=markup;
      receipt.innerHTML=markup;
    }
    for(const section of $$('details',receipt)){
      const saved=sections.find(s=>s.key===section.dataset.section);
      if(saved){section.open=saved.open;$('ul',section).scrollTop=saved.top;}
    }
  }
  const write=$('[data-action="write-levels"]');
  if(write){
    write.disabled=updating||!ids.length||!exportPlan?.previewToken||!exportPlan.exported;
    write.title=write.disabled?'请先导出所选候选':'';
    $('#write-hint').hidden=!write.disabled;
  }
  for(const btn of $$('.view-export [data-action="zip"],.view-export [data-download],.view-export [data-action="confirm-export"]'))btn.disabled=updating||!ids.length||!exportPlan?.previewToken||Boolean(btn.dataset.download&&!included.has(btn.dataset.download));
  const lookup=new Map(ids.map((id,i)=>[id,files[i]]));
  for(const el of $$('[data-export-name]')){
    const id=el.dataset.exportName;
    el.textContent=exportPlan?.cropNames?.[id]||filenameId(lookup.get(id))||el.dataset.candidateName;
    if(cropDeliveryId)el.closest('tr').querySelector('[data-export-check]').setAttribute('aria-label','选择 '+el.textContent);
  }
}
function saveExportEntry(entering=false){
  clearTimeout(exportInputTimer);
  if(!entering&&history.state?.exportDraft?.entryKey!==exportEntryKey)return;
  history.replaceState({...history.state,exportDraft:{...currentExportDraft(),entryKey:exportEntryKey}},'');
  if(!entering)rememberModePage();
  try{sessionStorage.removeItem(exportEntryKey);}catch(error){warnSession('清理导出暂存失败',error);}
}
function exportInputChanged(typing=false,syncTargets=true){
  if(typing){
    // Keep an unfinished edit if Back is pressed before the idle write or blur.
    // Only the two text fields are staged. Candidate lists live on the history entry.
    try{
      sessionStorage.setItem(exportEntryKey,JSON.stringify({rule:exportRule,output:exportOutput,useDefaultRule:useDefaultExportRule}));
      clearTimeout(exportInputTimer);exportInputTimer=setTimeout(saveExportEntry,500);
    }catch(error){warnSession('暂存导出设置失败',error);saveExportEntry();}
  }else saveExportEntry();
  invalidateExport({syncTargets});
  $('.inline-result')?.remove();
  paintExportPreview();scheduleExportPreview();
}
function confirmedExport(){
  if(waitingForCrop(checkedExportIds()))throw new Error('所选结果正在批量处理，请等待结果刷新。');
  if(!exportPlan?.previewToken||!checkedExportIds().length)throw new Error('请先核对更新后的文件名预览。');
  return {...exportQuery(),previewToken:exportPlan.previewToken};
}
async function downloadFile(endpoint,id){
  await requireCurrentService();
  if(id&&waitingForCrop([id]))throw new Error('此结果正在批量处理，请等待结果刷新。');
  let query;
  const itemId=endpoint==='download'?id:null;
  if(view==='export'){
    if(itemId&&!checkedExportIds().includes(itemId))throw new Error('请先勾选可导出的候选。');
    query=confirmedExport();
  }
  else{
    query={ids:[id]};
    const plan=await api('export-preview',query);
    query.previewToken=plan.previewToken;
  }
  if(itemId)query.itemId=itemId;
  const zipReceipt=cropDeliveryId&&!itemId?{zip:true,files:exportPlan.files,summary:cropDeliverySummary(query.ids)}:null;
  const revision=exportRevision;
  const response=await fetch('/api/'+endpoint,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(query)});
  if(!response.ok){const err=await response.json();throw new Error(err.error||'下载失败。');}
  const dispo=response.headers.get('Content-Disposition')||'',name=dispo.match(/filename="([^"]+)"/i)?.[1]||dispo.match(/filename=([^;]+)/i)?.[1]||(endpoint==='download'?'template_m.bytes':'templates.zip');
  const url=URL.createObjectURL(await response.blob()),link=document.createElement('a');link.download=name;link.href=url;link.click();setTimeout(()=>URL.revokeObjectURL(url),2000);
  if(zipReceipt&&revision===exportRevision){
    exported=zipReceipt;
    note(`ZIP 已打包 ${exported.files.length} 份，跳过 ${exported.summary.skipped.length} 份。详情见导出模板。`);
  }
}
function openVersion(itemId){
  const query={...confirmedExport(),itemId};
  const {host,token}=openHost('版本管理');
  host.classList.add('version-dialog');
  host.innerHTML=`<div class="dialog-heading"><h2>版本管理</h2><button class="icon-button" aria-label="关闭" data-action="close-board">${icon('close')}</button></div>
    <p class="hint">仅导出当前这一份到本地目录，不同步模板仓或 Tile 仓。</p>
    <div class="version-controls"><select aria-label="导出方式"><option value="auto">自动递增版本</option><option value="replace">替换已有版本</option><option value="custom">自定义名称</option></select>
    <input hidden aria-label="自定义名称" placeholder="英文字母或数字" maxlength="180"><button class="secondary">更新预览</button></div>
    <div class="version-preview" aria-live="polite"></div><div class="end-actions"><button class="primary" disabled>导出此版本</button></div>`;
  const method=$('select',host),custom=$('input',host),preview=$('.version-preview',host);
  const refresh=$('.secondary',host),submit=$('.primary',host);
  let generation=0,request=null;
  function reset(){
    generation++;request=null;submit.disabled=true;
    preview.textContent='请输入名称并更新预览。';
  }
  async function update(){
    reset();
    const revision=generation,replace=method.value==='replace';
    custom.hidden=method.value!=='custom';
    submit.textContent=replace?'备份并确认替换':'导出此版本';
    if(!custom.hidden&&!custom.value)return;
    preview.textContent='正在核对版本…';
    const body={...query,method:method.value,customName:custom.value};
    try{
      const plan=await api('version-preview',body);
      if(token!==boardToken||generation!==revision)return;
      const boards=replace?[plan.previous,plan.current]:[plan.current];
      preview.innerHTML=`<p class="break">${esc(plan.path)}</p>
        ${replace?`<p class="hint break">将 ${esc(plan.automatic)} 另存为 ${esc(plan.name)}。${plan.missing?'原文件已移除，旧版由交付记录还原。':''}旧版将自动备份，已有的其他版本文件会保留。</p>`:''}
        <div class="compare-grid">${boards.map((board,i)=>`<article><strong class="break">${replace&&!i?'旧版':'新版'} · ${esc(board.template_id)} · ${board.tiles.length} 张</strong><canvas></canvas></article>`).join('')}</div>`;
      $$('canvas',preview).forEach((canvas,i)=>drawBoard(canvas,boards[i],{mode:plan.mode,minPixelRatio:2}));
      request={...body,versionToken:plan.versionToken};submit.disabled=false;
    }catch(error){
      if(token===boardToken&&generation===revision)preview.textContent=error.message;
    }
  }
  method.onchange=refresh.onclick=update;
  custom.oninput=reset;
  custom.onkeydown=e=>{if(e.key==='Enter')update();};
  submit.onclick=async()=>{
    if(!request)return;
    submit.disabled=method.disabled=refresh.disabled=custom.disabled=true;
    try{
      const result=await api('version-export',request);
      if(view==='export'){invalidateExport();paintExportPreview();scheduleExportPreview(0);}
      if(token===boardToken)showExportReceipt({...result,singleVersion:true});
      else note('已导出 '+result.files[0]);
    }catch(error){
      if(token!==boardToken)return;
      reset();preview.textContent=error.message;
      method.disabled=refresh.disabled=custom.disabled=false;
    }
  };
  return update();
}
function showExportReceipt(result){
  const title=result.error?'导出中断':result.summary?.skipped.length?'导出结果':'导出成功';
  const {host}=openHost(title);
  host.classList.add('compact-dialog');
  host.innerHTML=`<div class="dialog-heading"><h2 id="export-done-heading">${title}</h2><button class="icon-button" aria-label="关闭" data-action="close-board">${icon('close')}</button></div>
    <p class="receipt-summary">已导出 ${result.files.length} 个模板。</p><div class="export-list break">${esc(result.output)}</div>
    ${result.singleVersion?`<p class="break">${esc(filename(result.files[0]))}</p>`:''}
    ${result.backup?`<p class="break">旧版备份保存在 ${esc(result.backup)}</p>`:''}
    ${(result.warnings||[]).map(w=>`<p class="error-note">${esc(w)}</p>`).join('')}
    ${result.error?`<p class="error-note">${esc(result.error)}</p>`:''}${cropReceipt(result)}
    <div class="end-actions"><button class="secondary" data-action="close-board">关闭</button><button class="primary" data-action="open-output">打开输出模板目录</button></div>`;
  host.querySelector('[data-action="open-output"]').dataset.output=result.output;
  host.querySelector('[data-action="open-output"]').focus();
}
function bulkSelect(){
  const allRows=filtered(),rows=allRows.filter(canExport),firstByGroup=new Map();
  for(const c of rows)if(!firstByGroup.has(groupKey(c)))firstByGroup.set(groupKey(c),c);
  const first=[...firstByGroup.values()],{host}=openHost('一键勾选');host.classList.add('compact-dialog');host.innerHTML=`<div class="dialog-heading"><div><h2>一键勾选</h2><p>对当前筛选结果设置导出选择。</p></div><button class="icon-button" data-action="close-board" aria-label="关闭">${icon('close')}</button></div>
  <div class="bulk-choices"><button class="secondary" id="pick-first">每个成品项选首个 · ${first.length} 个</button><button class="secondary" id="pick-all">选中全部 · ${rows.length} 个</button><button class="secondary" id="pick-clear">清除当前筛选项</button></div>`;
  $('#pick-first').onclick=()=>{first.forEach(c=>picked.add(c.id));closeBoard();};$('#pick-all').onclick=()=>{rows.forEach(c=>picked.add(c.id));closeBoard();};$('#pick-clear').onclick=()=>{allRows.forEach(c=>picked.delete(c.id));closeBoard();};
}
function newFiles(collection) {
  const files=Array.from(collection),valid=files.filter(f=>f.name.toLowerCase().endsWith('.bytes'));
  uploadFiles=valid;importIssue=valid.length===files.length?'':'请选择 .bytes 模板文件。';render();
}
function planRows(p){
  const values={...p},names={targetColumns:'关卡目标列数',widthDelta:'整体宽度增减',heightDelta:'整体高度增减',aMinOutline:'最低轮廓变化（%）',aMinHighlight:'最少高亮变化（张）',aMinReveal:'后续揭露变化（%）',normalStyle:'非塔区域风格',groupCount:'组数',groupLayout:'摆放方式',groupTiles:'各组牌量',symmetry:Object.hasOwn(p,'towerRegions')?'非塔对称方式':'对称方式',shape:'外轮廓风格',quantityMode:'数量模式',layerTrend:'逐层铺牌面积',towerRegion:'代表塔区域',towerDirection:'代表塔方向',lockTowers:'锁定源塔',towerRatioRange:'塔牌占比区间（含下限、不含上限）',towerRatioMin:'塔占比下限（含）',towerRatioMax:'塔占比上限（不含）'};
  const words={auto:'自动',x:'左右对称',y:'上下对称',center:'中心对称',both:'双轴对称',wide:'宽底',waist:'收腰',step:'阶梯',wings:'分翼',combined:'塔与普通牌同时调',ordinaryOnly:'只增删普通 A/B',preserveTotal:'总量守恒改塔',decrease:'从底向顶递减',increase:'从底向顶递增',top:'上半区',bottom:'下半区',left:'左半区',right:'右半区'};
  const rows=[];for(const [k,rule] of Object.entries(values.rules||{})){const desc=rule.mode==='keep'?'保持':(policyNames[rule.mode]||rule.mode)+' '+(rule.min??rule.value??'')+(rule.max!=null&&rule.max!==rule.min?'–'+rule.max:'');rows.push([params[k]?.name||k,desc]);}
  for(const [k,v] of Object.entries(values)){
    if(k==='rules')continue;
    if(k==='remodel'){rows.push(...readout(v));continue;}
    if(k==='towerRegions'){
      rows.push(['塔生成区域',regionText(v)]);
      if(v.includes('center')){
        const center=Object.hasOwn(p,'centerTowerDirection')?p.centerTowerDirection:p.towerDirection;
        rows.push(['中心塔展开方向',directionNames[center]??'自动选择']);
      }
      if(!centerOnly(v)){
        rows.push(['外围塔展开方向',directionNames[p.towerDirection]??'自动镜像']);
        rows.push(['沿非塔外圈摆塔',p.towerOutsideNormal?'开启':'关闭']);
      }
      continue;
    }
    if(k==='centerTowerDirection'||k==='towerOutsideNormal'||(k==='towerDirection'&&Array.isArray(p.towerRegions)))continue;
    if(k==='layerCounts'){rows.push(['逐层张数',v.map(x=>x??'自动').join(' / ')]);continue;}
    if(k==='layerTrend'){rows.push(['逐层牌量分布',profiles[v]]);continue;}
    if(k==='groupTiles'){rows.push(['各组牌量',v.join(' / ')+' 张']);continue;}
    if(k==='lockedIndices'){rows.push(['锁定普通牌',v.length+' 张']);continue;}
    if(k==='layerTargets'){for(const t of v)rows.push(['第 '+t.layer+' 层的目标',[['visibleDelta','可见面积'],['widthDelta','宽度'],['heightDelta','高度']].filter(([key])=>t[key]!=null).map(([key,title])=>title+' '+(t[key]>0?'+':'')+t[key]).join(' · ')||'不限']);continue;}
    rows.push([params[k]?.name||names[k]||k,k==='towerDirection'?directionNames[v]:typeof v==='boolean'?(v?'是':'否'):(words[v]??layoutWords[v]??v)]);
  }return rows.map(([k,v])=>`<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`).join('');
}
function editScope(id){
  scope=id;
  if(!draft().remodel)ensureOverride();
  render();
}
function ensureOverride(){
  if(!scope||draft().plans[scope])return;
  const d=draft(),p=newPlan();
  for(const k of Object.keys(p))p[k]=structuredClone(d[k]);
  d.plans[scope]=p;
  if(d.remodel){
    $('[data-action=inherit]').hidden=false;
    $('.chosen-row [data-plan-owner]').textContent='单独方案';
  }
}
function beginEditing(event){
  const el=event.target;
  if(!scope||!el.closest('#params-panel')||el.matches('#batch-workers,[data-option=seed]'))return;
  if(event.type==='click'?!el.closest('[data-region],[data-remove-target],[data-action=add-target]'):!el.matches('select,input'))return;
  ensureOverride();
}
for(const type of ['input','change','click'])document.addEventListener(type,beginEditing,true);
async function action(button) {
  const ds=button.dataset;
  if(ds.towerKind){
    if(ds.towerKind===activePlan().remodel.kind)return;
    if(scope)ensureOverride();
    activePlan().remodel={kind:ds.towerKind};
    clearPreflight();render();
    $('.tower-actions .selected').focus({preventScroll:true});return;
  }
  if(ds.versionFor)return openVersion(ds.versionFor);
  if(['all-crop','recommend-crop','clear-crop'].includes(ds.action)){
    const rows=deliveryRows();
    const automatic=ds.action==='recommend-crop';
    const targets=automatic?recommendedDeliveryRows(rows):ds.action==='all-crop'?rows.filter(canSelect):[];
    const ids=new Set(targets.map(row=>row.id));
    for(const row of rows)setExportCheck(row.id,ids.has(row.id),automatic);
    exportInputChanged();
    return;
  }
  if(ds.centerJob||ds.repairJob){await updateCropBatch(ds.centerJob||ds.repairJob,ds.centerJob?'center':'repair');return;}
  if(ds.cropRefresh){
    const op=cropOperations.get(ds.cropRefresh);
    if(op?.refreshError&&!op.busy)await finishCrop(ds.cropRefresh,op);
    return;
  }
  if(ds.action==='return-candidates'){returnToCandidates();return;}
  if(ds.nav){navigate(ds.nav);return;}
  if(ds.method){
    importChoice=ds.method;
    for(const el of $$('[data-method]'))el.setAttribute('aria-pressed',String(el===button));
    return;
  }
  if(ds.action==='reuse'){configureSources(draft(),selectedEntry(),true);return;}
  if(ds.mode){
    const saved=modePages[ds.mode];
    if(saved?.hash===location.hash)return;
    const fallback=(ds.mode==='C'||drafts[ds.mode]?.sourceIds.size?'config/':'import/')+ds.mode;
    const [target,key]=(saved?saved.hash.slice(1):fallback).split('/');
    navigate(target,decodeURIComponent(key),Boolean(saved?.state?.inspectCompleted),saved?.state);
    return;
  }
  if(ds.importTab){importIssue='';importTab=ds.importTab;render();return;}
  if(ds.presetAction){await presetPanel.click(button);return;}
  if(ds.region){
    const p=activePlan(),regions=new Set(p.towerRegions);
    if(ds.region==='auto')regions.clear();else if(regions.has(ds.region))regions.delete(ds.region);else regions.add(ds.region);
    if(centerOnly(p.towerRegions) && p.centerTowerDirection==='inherit' && p.towerDirection!==''){
      p.centerTowerDirection=p.towerDirection;
      p.towerDirection='';
    }
    p.towerRegions=[...regions];p.legacyTowerRegion=null;
    if(centerOnly(p.towerRegions))p.towerOutsideNormal=false;
    clearPreflight();render();return;
  }
  if(ds.progress){navigate('progress',ds.progress,jobById(ds.progress)?.status==='completed');return;}
  if(ds.restore){restore(jobById(ds.restore),ds.sourcePlan);return;}
  if(ds.planFor){const job=jobById(ds.planFor),p=paramsFor(job,ds.sourcePlan),{host}=openHost();host.classList.add('plan-dialog');host.innerHTML=`<div class="dialog-heading"><div><h2>生成参数</h2><p>${esc(jobTitle(job))} · ${job.presetName?esc(job.presetName)+' · ':''}批次 ${esc(shortId(job.id))} · ${esc(srcName(ds.sourcePlan))}</p></div><button class="icon-button" data-action="close-board" aria-label="关闭">${icon('close')}</button></div><dl class="plan-readout"><dt>并行工作进程</dt><dd>${esc(!job.workers||job.workers==='auto'?'自动':job.workers+' 个')}</dd><dt>批次种子</dt><dd>${esc(job.seedText??job.seed)}</dd>${planRows(p)}</dl><button class="secondary" id="edit-plan">修改参数</button>`;$('#edit-plan').onclick=()=>{closeBoard();restore(job,ds.sourcePlan);};return;}
  if(ds.control){
    if(ds.control==='recreate'){await recreateJob(ds.job);return;}
    await api('control',{id:ds.job,action:ds.control});
    await sync(true);
    return;
  }
  if(ds.jobResults){navigate('review',ds.jobResults);return;}
  if(ds.sourceShift){sourceLayer=Math.max(0,Math.min(+$('#source-z').max,sourceLayer+Number(ds.sourceShift)));paintSource();return;}
  if(ds.removeTarget!=null){activePlan().layerTargets.splice(Number(ds.removeTarget),1);clearPreflight();render();return;}
  if(ds.exportPick){toggleExport(ds.exportPick);return;}
  if(ds.comparePick){
    const id=ds.comparePick;
    if(compared.has(id))compared.delete(id);
    else if(comparisonIds().length<3)compared.add(id);
    else throw new Error('最多可并排对比 3 个候选。');
    button.textContent=compared.has(id)?'移出对比':'加入对比';
    $('[data-action="compare"]').outerHTML=compareButton();
    return;
  }
  if(ds.group){reviewGroup=ds.group;currentPage=1;updateReview();return;}
  if(ds.groupShift){const {keys}=groupInfo();reviewGroup=keys[keys.indexOf(reviewGroup)+Number(ds.groupShift)]||reviewGroup;currentPage=1;updateReview();return;}
  if(ds.download){await downloadFile('download',ds.download);return;}
  if(ds.pickDir){const input=button.closest('.path-control').querySelector('input');const r=await api('pick-directory',{kind:ds.pickDir,current:input.value});if(r.path)input.value=r.path;return;}
  if(ds.preview){await comparisons([ds.preview],true,button.closest('[data-board-mode]')?.dataset.boardMode||mode);return;}
  if(ds.queueFilter!=null){taskFilter=ds.queueFilter;render();return;}
  if(ds.labJob){
    if(ds.op==='view'){
      const history=await api('lab-tasks',{id:ds.labJob,detail:true});
      return lab.show(history.request.items,history.summary.kind,history);
    }
    await api('lab-tasks',{id:ds.labJob,action:ds.op});
    return refreshTasks();
  }
  if(ds.sim||ds.configure){
    const id=ds.sim||ds.configure;
    const rows=id!=='batch'?items().filter(c=>c.id===id):view==='export'?deliveryRows().filter(c=>ds.configure||checkedExportIds().includes(c.id)):filtered();
    return lab.show(rows,ds.configure?'rule':'simulation');
  }
  if(ds.edit){await openEditor(ds.edit,ds.detail==='1',ds.editNow!=null||ds.editSource!=null,ds.editSource!=null);return;}
  if(ds.page){currentPage+=Number(ds.page);updateReview();return;}
  if(ds.step){
    if(ds.step==='config'&&view==='import'&&mode!=='D')configureSources(draft(),selectedEntry(),true);
    else if(ds.step==='export')await exportPreview();
    else if(ds.step==='progress'){
      const job=jobById(['import','config'].includes(view)?draft().reviewOrigin:currentJob);
      if(mode==='D'&&job?.candidates.length)navigate('review',job.id);
      else if(job)navigate('progress',job.id,job.status==='completed');
    }
    else if(ds.step==='config'&&['progress','review','export'].includes(view)&&jobById(currentJob))restore(jobById(currentJob));
    else navigate(ds.step,mode);
    return;
  }
  switch(ds.action){
    case 'help':showGuide($('#lab-page .lab')?.dataset.chapter||(cropDeliveryId||mode==='D'&&['import','config','progress','review'].includes(view)?'crop':view==='jobs'?'progress':view==='rule'?'expand':view==='simulation'?'predict':view));break;
    case 'reset':{
      returnContext=null;delete drafts[mode];resetConfigPreview();clearPreflight();currentJob='';uploadFiles=[];idInput='';importIssue='';navigate(mode==='C'?'config':'import',mode);break;
    }
    case 'back-entry':if(mode==='C'){delete drafts.C;resetConfigPreview();clearPreflight();route();}else navigate('import',mode);break;
    case 'single-scope':
    case 'batch-scope':
      editScope(ds.action==='single-scope'?shownSource:'');
      $('.scope-heading button')?.focus({preventScroll:true});break;
    case 'inherit':
      delete draft().plans[scope];scope='';clearPreflight();render();
      $('.scope-heading button')?.focus();break;
    case 'clear-locks':draft().locks[$('#source-canvas').dataset.sourceId]=[];clearPreflight();$('#lock-count').textContent='已锁 0 张';await paintSource();break;
    case 'add-target':activePlan().layerTargets.push({layer:(activePlan().layerTargets.at(-1)?.layer?Number(activePlan().layerTargets.at(-1).layer):0)+1,visibleDelta:'',widthDelta:'',heightDelta:''});clearPreflight();render();break;
    case 'preflight':await generate(true);break;
    case 'logs':await allLogs();break;
    case 'back-review':navigate('review',deliveryScope?.jobId);break;
    case 'back-progress':navigate(currentJob?'progress':'jobs',currentJob,jobById(currentJob)?.status==='completed');break;
    case 'bulk-select':bulkSelect();break;
    case 'refresh-export':invalidateExport();paintExportPreview();await refreshExport();break;
    case 'cancel-sync':repositorySync.invalidate();repositorySync.paint();break;
    case 'sync-preview':
    case 'sync-confirm':await repositorySync.submit(ds.action);break;
    case 'open-sync-directory':await api('open-sync-directory',{target:ds.target,token:ds.token});break;
    case 'show-history':showHistory();break;
    case 'download-history':{
      const report=new Blob([JSON.stringify(historyReport,null,2)],{type:'application/json'});
      const url=URL.createObjectURL(report),link=document.createElement('a');
      link.href=url;link.download='历史模板扫描结果.json';link.click();setTimeout(()=>URL.revokeObjectURL(url),2000);break;
    }
    case 'pick-history':{
      const input=$('#history-paths');
      const chosen=await api('pick-directory',{kind:'history',current:selectedHistoryPaths().at(-1)||''});
      if(!input.isConnected)break;
      const paths=chosen.paths||(chosen.path?[chosen.path]:[]);
      if(paths.length){historyDraft=[...new Set([...selectedHistoryPaths(),...paths])].join('\n');input.value=historyDraft;}
      break;
    }
    case 'export-directory':{
      const field=$('#export-dir'),out=await api('pick-directory',{kind:'output',current:exportOutput});
      if(out.path&&field?.isConnected){exportOutput=out.path;field.value=out.path;exportInputChanged(false,false);}break;
    }
    case 'write-levels':return lab.write(confirmedExport(),exportPlan.files.map(filenameId));
    case 'confirm-export':{
      const revision=exportRevision,query=confirmedExport(),summary=cropDeliverySummary(query.ids);
      let result;
      try{result=await api('export',query);}
      catch(error){
        if(!error.partialExport)throw error;
        result={...error.partialExport,error:error.message};
      }
      result.summary=summary;
      if(view==='export'&&revision===exportRevision){
        if(exportPlan)exportPlan.exported=!result.error;
        exported=result;render();
        if(result.error)await refreshExport();
      }
      showExportReceipt(result);break;
    }
    case 'open-output':await api('open-output',{output:button.dataset.output});break;
    case 'zip':await downloadFile('export-zip');break;
    case 'close-board':closeBoard();break;
    case 'compare':await comparisons(comparisonIds());break;
    case 'export-preview':await exportPreview();break;
    case 'import':await importSources();break;
    case 'generate':await generate();break;
    case 'pure-crop':await generate(false,false,'pure');break;
  }
}
document.addEventListener('click',async e=>{
  const row=e.target.closest('[data-source-row]');
  if(row){
    if(e.target.closest('details'))return;
    if(e.target.closest('[data-preview]')){
      if(mode==='B'){
        sourceLayer=-1;
        const {host}=openHost('原模板与位置锁定');
        host.innerHTML=`<div class="dialog-heading"><h2>原模板与位置锁定</h2><button class="icon-button" data-action="close-board" aria-label="关闭">${icon('close')}</button></div>${sourcePreview(sourceById(row.dataset.sourceRow))}`;
        await paintSource();return;
      }
      try{await comparisons([row.dataset.sourceRow],true,mode);}catch(error){note(error.message,true);}
      return;
    }
    if(e.target.closest('[data-individual]')){
      shownSource=row.dataset.sourceRow;sourceLayer=-1;editScope(shownSource);
      $('#params-panel').scrollTop=0;
      if(matchMedia('(max-width:750px)').matches)$('#params-panel').scrollIntoView();
      return;
    }
    if(shownSource!==row.dataset.sourceRow){
      shownSource=row.dataset.sourceRow;scope=draft().plans[shownSource]?shownSource:'';sourceLayer=-1;render();
      if(e.target.closest('[data-config-source]'))$('.chosen-row [data-config-source]')?.focus({preventScroll:true});
    }
    return;
  }
  const button=e.target.closest('button');
  if(!button || !Object.keys(button.dataset).length || button.disabled)return;
  const request=button.dataset.control||button.dataset.pickDir||button.dataset.download||['generate','pure-crop','preflight','reset','export-preview','confirm-export','open-output','zip','refresh-export','export-directory','pick-history'].includes(button.dataset.action);
  if(request)button.disabled=true;
  try{await action(button);}catch(err){
    if($('#board-dialog').open)dialogError(err);else note(err.message,true);
    if(view==='export'&&(button.dataset.download||['zip','confirm-export'].includes(button.dataset.action)))await refreshExport();
  }
  finally{if(request&&button.isConnected){button.disabled=false;if(view==='export')paintExportPreview();else if(view==='config')updateSummary();}}
});
document.addEventListener('input',e=>{
  const el=e.target,ds=el.dataset;
  if(ds.remodel&&el.tagName==='INPUT'){
    activePlan().remodel[ds.remodel]=el.value;clearPreflight();return;
  }
  if(el.id==='source-search'){
    (configViews.D??={}).sourceSearch=el.value;
    updateSourceSearch(submittingDrafts.has(draft()));return;
  }
  if(el.id==='history-paths'){historyDraft=el.value;return;}
  if(el.id==='export-dir'){exportOutput=el.value.trim();exportInputChanged(true,false);return;}
  if(el.id==='export-rule'){exportRule=el.value.trim();useDefaultExportRule=false;el.placeholder='留空保留候选名';exportInputChanged(true);return;}
  if(el.id==='source-ids'){idInput=el.value;paintImportButton();$('#ids-count').textContent='已输入 '+(idInput.trim()?idInput.trim().split(/[\s,，;；]+/).length:0)+' 项';return;}
  if(el.id==='source-z'){sourceLayer=+el.value;paintSource();return;}
  if(ds.layerCount!=null){activePlan().layerCounts[+ds.layerCount]=el.value===''?null:Number(el.value);clearPreflight();updateSummary();return;}
  if(ds.targetKey){activePlan().layerTargets[+ds.targetRow][ds.targetKey]=el.value;clearPreflight();return;}
  if(ds.groupTiles){for(const i of ds.groupTiles.split(','))activePlan().groupTiles[Number(i)]=el.value;clearPreflight();return;}
  if(ds.ruleVal){getRule(ds.ruleVal)[ds.side]=el.value;clearPreflight();updateSummary();return;}
  if(ds.option){(ds.option==='seed'?draft():activePlan())[ds.option]=el.value;clearPreflight();updateSummary();return;}
  if(ds.filter){
    if(ds.filter==='job'){
      rememberReviewPage();
      currentJob=el.value;
      history.replaceState(null,'',el.value?'#review/'+encodeURIComponent(el.value):'#review');
      route();return;
    }
    filters[ds.filter]=el.value;
    currentPage=1;updateReview();return;
  }
});
document.addEventListener('change',e=>{
  const el=e.target,ds=el.dataset;
  if(ds.syncTarget){repositorySync.changeTarget(ds.syncTarget,el.checked);saveExportEntry();return;}
  if(el.id==='sync-replace'){repositorySync.setReplace(el.checked);return;}
  if(el.id==='export-dir'||el.id==='export-rule'){saveExportEntry();return;}
  if(ds.presetChoice){presetPanel.choose(el);return;}
  if(el.id==='export-check-all'){
    for(const row of deliveryRows())setExportCheck(row.id,el.checked&&canSelect(row));
    exportInputChanged();
  }
  else if(ds.exportCheck){
    setIndividualCheck(ds.exportCheck,el.checked);
    exportInputChanged();
  }
  else if(el.id==='lock-towers'){activePlan().lockTowers=el.checked;clearPreflight();}
  else if(el.id==='tower-outside-normal'){activePlan().towerOutsideNormal=el.checked;clearPreflight();}
  else if(el.id==='plan-filter'){draft().planFilter=el.value;filterSources();updateSummary();}
  else if(ds.remodel&&el.tagName==='SELECT'){
    const r=activePlan().remodel,key=ds.remodel;
    if(key==='quantity'||key==='tileType'){delete r.addA;delete r.addB;delete r.totalMode;}
    if(key==='layerMode'){delete r.minLayers;delete r.maxLayers;}
    if(key==='retention')delete r.heights;
    if(key==='fill')delete r.value;
    r[key]=el.value;
    clearPreflight();render();
  }
  else if(el.id==='batch-workers'){draft().workers=el.value;clearPreflight();updateSummary();}
  else if(el.id==='source-display'){sourceOnly=el.value==='only';paintSource();}
  else if(el.id==='scope-select'){
    // Commit the previous field's pending change while its original plan is active.
    el.focus({preventScroll:true});
    editScope(el.value);
  }
  else if(el.id==='source-files')newFiles(el.files);
  else if(el.id==='queue-status'){queueStatus=el.value;render();}
  else if(ds.option){
    const p=ds.option==='seed'?draft():activePlan();
    p[ds.option]=el.value;clearPreflight();
    if(ds.option==='structureMode')$('[data-structure-groups]').hidden=el.value!=='custom';
    if(['groupCount','groupLayout','normalStyle','groupBudget','symmetry'].includes(ds.option)){
      if(['corners','sides'].includes(p.groupLayout))p.groupCount=4;
      if(ds.option==='normalStyle'&&p.normalStyle!=='auto'&&p.legacyTowerRegion){
        p.towerRegions=p.legacyTowerRegion==='auto'?[]:[p.legacyTowerRegion];p.legacyTowerRegion=null;
      }
      if(ds.option==='groupCount')p.groupTiles=(p.groupTiles||[]).slice(0,Math.max(0,Number(p.groupCount)));
      if(ds.option==='groupLayout')p.groupTiles=[];
      render();
    }else if(ds.option==='towerDirection' && p.centerTowerDirection==='inherit')render();
    else updateSummary();
  }
  else if(ds.policy){
    clearPreflight();const plan=activePlan(),key=ds.policy,r=getRule(key);
    if(key==='towerRatio'&&el.value!=='bounds')plan.towerRatioMin=plan.towerRatioMax='';
    r.mode=el.value;
    if(['increase','decrease'].includes(r.mode))r.min=r.max=String(params[key].step);
    const row=document.createElement('template');row.innerHTML=ruleRow(key,params[key]);
    el.nextElementSibling.replaceWith(row.content.querySelector('.rule-values'));
    updateSummary();
  }
  else if(ds.processSource||el.id==='process-all'){
    const d=draft(),excluded=new Set(d.excludedSourceIds);
    const checks=ds.processSource?[el]:$$('.crop-source-table tr:not([hidden]) [data-process-source]');
    for(const check of checks){
      check.checked=el.checked;
      if(el.checked)excluded.delete(check.dataset.processSource);
      else excluded.add(check.dataset.processSource);
    }
    d.excludedSourceIds=[...excluded];clearPreflight();updateSummary();rememberSession();
  }
});
document.addEventListener('dragover',e=>{const zone=e.target.closest('#drop-zone');if(zone){e.preventDefault();zone.classList.add('dragging');}});
document.addEventListener('dragleave',e=>{e.target.closest('#drop-zone')?.classList.remove('dragging');});
document.addEventListener('drop',e=>{if(e.target.closest('#drop-zone')){e.preventDefault();newFiles(e.dataTransfer.files);}});
document.addEventListener('submit',async e=>{
  if(e.target.id==='history-form'){
    e.preventDefault();if(historyBusy)return;
    const paths=selectedHistoryPaths();
    if(!paths.length){note('请至少选择一个历史目录。',true);return;}
    historyDraft=paths.join('\n');historyBusy=true;
    $('#history-form .history-actions').innerHTML=historyActions();
    try{historyReport=await api('history',{paths});await sync();}
    catch(err){historyReport={error:err.message};}
    finally{
      historyBusy=false;
      if(view==='settings'){
        $('#history-form .history-actions').innerHTML=historyActions();
        $('#history-count').textContent=String(data.historyCount??0);
        showHistory();
      }
    }return;
  }
  if(e.target.id!=='settings-form')return;e.preventDefault();
  const f=e.target.elements,button=e.submitter;button.disabled=true;
  try{
    await api('settings',{repo:f.repo.value.trim(),tileRepo:f.tileRepo.value.trim(),csv:f.csv.value.trim(),
      defaultSyncTargets:new FormData(e.target).getAll('defaultSyncTargets'),
      output:f.output.value.trim(),historyPaths:selectedHistoryPaths(),namingRules:Object.fromEntries(Object.keys(modes).map(k=>[k,f['naming'+k].value.trim()]))});
    historyDraft=null;await sync(true);note('设置已保存。');
  }
  catch(err){note(err.message,true);}finally{if(button.isConnected)button.disabled=false;}
});
$('#board-dialog').addEventListener('cancel',e=>{
  if(e.defaultPrevented)return;
  e.preventDefault();
  const back=$('#board-host .be-close');if(back)back.click();else closeBoard();
});
$('#board-dialog').addEventListener('close',()=>{
  if($('#board-dialog').open)return;
  if(view==='review')updateReview();
  else restoreListOrigin();
  listOrigin=null;
});
document.addEventListener('toggle',e=>{
  if(e.target.isConnected&&e.target.id==='sync-panel')repositorySync.setExpanded(e.target.open);
  if(e.target.isConnected&&e.target.matches('[data-crop-progress]')){
    const op=cropOperations.get(e.target.dataset.cropProgress);if(op)op.expanded=e.target.open;
  }
},true);
function currentExportDraft(){
  return {scope:deliveryScope,checked:[...exportChecked],automatic:[...exportChecked].filter(id=>autoCropIds.has(id)),rule:exportRule,output:exportOutput,useDefaultRule:useDefaultExportRule,syncTargets:repositorySync.selection()};
}
function clearSubmissionFallback(){
  try{writeSubmissionFallback({});}catch(error){warnSession('清理任务回执失败',error);}
}
function submissionFallback(){
  return window.navigation?.currentEntry?.getState()?.batchRecovery??history.state??{};
}
function writeSubmissionFallback(record){
  // updateCurrentEntry can persist typing without issuing a navigation for every key.
  const nav=window.navigation;
  if(nav?.currentEntry){
    nav.updateCurrentEntry({state:{...nav.currentEntry.getState(),batchRecovery:record}});return;
  }
  const state={...history.state};delete state.pendingSubmission;delete state.submissionDraft;
  history.replaceState({...state,...record},'');
}
function saveSubmissionFallback(){
  let record;
  if(view==='config'){
    const d=draft();
    record={pendingSubmission:d.pendingSubmission,submissionDraft:{mode,plan:{...d,sourceIds:[...d.sourceIds]}}};
  }else if(view==='progress'&&pendingRecreates.has(currentJob)){
    record={pendingSubmission:pendingRecreates.get(currentJob)};
  }else return false;
  try{writeSubmissionFallback(record);return true;}catch(error){warnSession('暂存任务回执失败',error);return false;}
}
function rememberSession(){
  captureConfigView();
  rememberReviewPage();
  rememberModePage();
  if(view==='config')Object.assign(configViews[mode]??={}, {shownSource,scope,sourceLayer,sourceOnly,returnContext});
  const plans=Object.fromEntries(Object.entries(drafts).map(([k,d])=>[k,{...d,sourceIds:[...d.sourceIds]}]));
  const exportDraft=view==='export'?currentExportDraft():view==='config'?returnContext?.exportDraft:null;
  try{
    sessionStorage.setItem('batch-ui-v2',JSON.stringify({version:11,serviceId,sessionOnly,activeLab:document.querySelector('dialog[open] [data-live-lab],#lab-page [data-live-lab]')?.dataset.liveLab,plans,modePages,configViews,reviewPages,mode,sourceMode,importChoice,currentJob,picked:[...picked],autoCropIds:[...autoCropIds],compared:[...compared],filters,reviewGroup,exportDraft,pendingRecreates:[...pendingRecreates],returnContext:view==='config'?returnContext:null}));
    const fallback=submissionFallback();
    if(fallback.pendingSubmission||fallback.submissionDraft)clearSubmissionFallback();
  }catch(error){warnSession('暂存页面状态失败',error);return saveSubmissionFallback();}
  return true;
}
let initialExportChecks=null,activeLab;
try{
  const memo=JSON.parse(sessionStorage.getItem('batch-ui-v2')||'null');
  if(memo&&(!serviceId||memo.serviceId===serviceId)){
    if(serviceId){
      sessionOnly=sessionOnly&&memo.sessionOnly;
      activeLab=memo.activeLab;
    }
    if(location.hash==='#review'&&history.state?.exportDraft&&memo.mode==='D'&&memo.currentJob){
      history.replaceState(history.state,'','#review/'+encodeURIComponent(memo.currentJob));
    }
    for(const [k,d] of Object.entries(memo.plans||{})){
      if(!Object.hasOwn(modes,k))continue;
      const restorePlan=p=>{
        const plan={...newPlan(),...p,legacyTowerRegion:p.legacyTowerRegion??(!Array.isArray(p.towerRegions)?p.towerRegion||'auto':null)};
        if((memo.version||0)<11 && plan.towerRegions.includes('center') && plan.centerTowerDirection==='')plan.centerTowerDirection='inherit';
        return plan;
      };
      const plans=Object.fromEntries(Object.entries(d.plans||{}).map(([id,p])=>[id,restorePlan(p)]));
      drafts[k]={...draft(k),...restorePlan(d),plans,sourceIds:new Set(d.sourceIds)};
    }
    for(const [id,pending] of memo.pendingRecreates||[])pendingRecreates.set(id,pending);
    if(location.hash==='#config/'+memo.mode&&['review','export'].includes(memo.returnContext?.view))returnContext=memo.returnContext;
    if(memo.exportDraft&&(/^#export(?:\/|$)/.test(location.hash)||returnContext?.view==='export')){
      initialExportChecks=memo.exportDraft.checked;
      exportRule=memo.exportDraft.rule;exportOutput=memo.exportDraft.output;useDefaultExportRule=memo.exportDraft.useDefaultRule;
    }
    for(const [key,entry] of Object.entries(memo.entryPages||{}))modePages[key]={hash:'#'+entry+'/'+key,state:null};
    Object.assign(modePages,memo.modePages||{});Object.assign(configViews,memo.configViews||{});
    Object.assign(reviewPages,memo.reviewPages||{});
    if(Object.hasOwn(modes,memo.mode))mode=memo.mode;
    if(memo.sourceMode==='B')sourceMode='B';
    if(Object.hasOwn(entries,memo.importChoice))importChoice=memo.importChoice;
    const savedConfig=configViews[mode]||{};
    ({shownSource='',scope='',sourceLayer=-1,sourceOnly=false}=savedConfig);
    if(!returnContext&&['review','export'].includes(savedConfig.returnContext?.view))returnContext=savedConfig.returnContext;
    currentJob=memo.currentJob||'';Object.assign(filters,memo.filters||{});reviewGroup=memo.reviewGroup||'';for(const id of memo.picked||[])picked.add(id);for(const id of memo.autoCropIds||[])autoCropIds.add(id);for(const id of memo.compared||[])compared.add(id);}
}catch(error){warnSession('恢复页面状态失败',error);}
window.addEventListener('pagehide',rememberSession);
window.addEventListener('popstate',()=>{
  rememberReviewPage();
  if(view==='config'&&returnContext&&location.href===returnContext.url){
    history.pushState(null,'','#config/'+mode);returnToCandidates();
  }else route();
});
const {pendingSubmission:fallbackSubmission,submissionDraft:fallbackDraft}=submissionFallback();
if(fallbackDraft&&location.hash==='#config/'+fallbackDraft.mode){
  drafts[fallbackDraft.mode]={...draft(fallbackDraft.mode),...fallbackDraft.plan,sourceIds:new Set(fallbackDraft.plan.sourceIds)};
}
if(fallbackSubmission&&location.hash==='#config/'+fallbackSubmission.body.mode){
  draft(fallbackSubmission.body.mode).pendingSubmission=fallbackSubmission;
}
if(fallbackSubmission?.body.action==='recreate'&&location.hash==='#progress/'+fallbackSubmission.head){
  pendingRecreates.set(fallbackSubmission.head,fallbackSubmission);
}
route(null,initialExportChecks);
const startupSync=sync(true);
if(view==='config'&&draft().pendingSubmission)generate(false,true).catch(err=>note(err.message,true));
if(view==='progress'&&pendingRecreates.has(currentJob))recreateJob(currentJob).catch(err=>note(err.message,true));
await startupSync;
if(activeLab){
  try{
    const task=await api('lab-tasks',{id:activeLab,detail:true});
    await lab.show(task.request.items,task.summary.kind,task);
  }catch(error){note('未能接续模拟，可从任务队列查看。'+error.message,true);}
}
setInterval(()=>{const n=$('[data-elapsed]');if(n&&+n.dataset.tick)n.textContent=duration(+n.dataset.elapsed+(Date.now()-Number(n.dataset.tick))/1000);},1000);setInterval(()=>{if(!document.hidden&&!pendingSync)sync();},1800);
