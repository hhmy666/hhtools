import {seq,parts,cap,recommend,validatePlan,expand,parsePaste,targets} from './calibrate.js';
import {parseCode,effectiveCode} from './parameters.js';
import {openPlay} from './play.js';
import {writeLevels} from './write-levels.js';

const fmt=(n,d=0)=>Number.isFinite(n)?n.toFixed(d):'—';
const pct=n=>Number.isFinite(n)?fmt(n*100,1)+'%':'—';
const share=(n,b)=>b?pct(n/b):'—';

function pressure(r){
  return `<div class="parts"><small>首次满包 ${pct(r.first_full)}</small><small>高压 ${fmt(r.high_pressure_count,1)} 次</small>
    <small>道具 ${fmt(r.mean_prop_uses,2)} 次</small><small>复活 ${fmt(r.mean_revives,2)} 次</small>
    <small>扩容消耗 ${fmt(r.mean_unlimited_space_cost)}</small><small>首次无解进度 ${pct(r.firstDead==null?null:r.firstDead/100)}</small></div>
    <div class="table-wrap"><table><thead><tr><th>进度</th><th>到达局数</th><th>平均占格</th><th>剩一格</th><th>满包</th><th>8 格占比</th><th>道具次数</th></tr></thead>
    <tbody>${r.bins.map((b,i)=>`<tr><td>${i*20}–${i*20+20}%</td><td>${b.reached||0}</td>
    <td><span class="meter" style="--v:${b.clicks?b.occupied/b.clicks*12.5:0}%">${fmt(b.occupied/b.clicks,2)}</span></td>
    <td>${share(b.high,b.clicks)}</td><td>${share(b.full,b.clicks)}</td><td>${share(b.expanded,b.clicks)}</td><td>${b.props||0}</td></tr>`).join('')}</tbody></table></div>
    <small>按点击后状态统计，容量随扩容变化。失败无解样本 ${r.failure_fuuu_samples} 局 · ${r.model}</small>`;
}

const metrics=[
  ['人均消耗','mean_cost'],['裸胜率','naked_win_rate',pct],['时长 · 分钟','mean_duration_seconds',v=>fmt(v/60,2)],
  ['失败无解进度','failure_dead_end_progress_percent',v=>pct(v==null?null:v/100)],['失败 FUUU','failure_fuuu',pct],
  ['道具后胜率','assisted_win_rate',pct],['首次满包','first_full',pct],['高压次数','high_pressure_count',v=>fmt(v,2)],
  ['胜利 FUUU','win_fuuu',pct],['道具次数','mean_prop_uses',v=>fmt(v,2)],['复活次数','mean_revives',v=>fmt(v,2)],
  ['扩容消耗','mean_unlimited_space_cost'],['生命消耗','mean_life_cost'],['道具消耗','mean_tool_cost'],
  ['复活消耗','mean_revive_cost'],['平均点击次数','mean_clicks',v=>fmt(v,1)],['失败无解样本','failure_fuuu_samples']
];
const names={simulation:'通关模拟',rule:'按规则配置',target:'按目标消耗配置'};
const title=mode=>mode==='simulation'?names.simulation:'一键配置新参数';
const identity=x=>JSON.stringify([x.id,x.levelId||'']);
const active=m=>['queued','running','paused'].includes(m.status);
const count=x=>x.saved.filter(Boolean).length;
const label=x=>x.levelId&&x.levelId!==x.name?`关卡 ${x.levelId} · ${x.name}`:x.name;
const ruleKey='batch-copy-rules-v1';
const resultStatus=r=>r.goal?(r.matched?'达标':'未达标')+(r.rise?' · 消耗回升':''):'已模拟';
function reviewSkipped(action,summary,issues,canContinue,esc){
  if(!issues.length)return true;
  const dialog=document.createElement('dialog');
  dialog.className='lab-review';
  dialog.innerHTML=`<h2>${action}</h2><p>${esc(summary)}</p>
    <div class="table-wrap"><table><thead><tr><th>本次跳过</th><th>原因</th></tr></thead><tbody>${issues.map(([item,reason])=>`<tr><td>${esc(item)}</td><td>${esc(reason)}</td></tr>`).join('')}</tbody></table></div>
    <form method="dialog" class="end-actions"><button class="secondary" value="cancel">${canContinue?'取消':'关闭'}</button>
    ${canContinue?`<button class="primary" value="ok">继续${action}</button>`:''}</form>`;
  document.body.append(dialog);
  return new Promise(resolve=>{
    dialog.onclose=()=>{dialog.remove();resolve(dialog.returnValue==='ok');};
    dialog.showModal();
  });
}

function downloadResults(rows,request){
  const cell=value=>{
    let text=String(value??'');
    if(typeof value==='string'&&/^\s*[=+\-@]/.test(text))text="'"+text;
    return '"'+text.replaceAll('"','""')+'"';
  };
  const matrix=[['模板','关卡 ID','副本','副本参数','A 种类','随机种子','幸运值','B 种类','关位','幸运值策略','每组模拟局数',
    ...metrics.map(([name])=>name),'目标消耗','结果']];
  for(const r of rows){
    const values=metrics.map(([,key,fn])=>{
      const v=r[key];
      if(!Number.isFinite(v))return '';
      if(key==='mean_duration_seconds')return v/60;
      if(key==='failure_dead_end_progress_percent')return v+'%';
      return fn===pct?Number((v*100).toFixed(8))+'%':v;
    });
    matrix.push([r.name,r.levelId||r.origin,r.slot,r.code,...parts(r.code),request.level,request.strategy,request.trials,
      ...values,r.goal,resultStatus(r)]);
  }
  const csv=matrix.map(row=>row.map(cell).join(',')).join('\r\n');
  const a=document.createElement('a');
  a.href=URL.createObjectURL(new Blob(['\ufeff',csv,'\r\n'],{type:'text/csv;charset=utf-8'}));
  a.download=`${names[request.kind]}-${new Date().toISOString().replace(/[:.]/g,'-')}.csv`;
  a.click();
  setTimeout(()=>URL.revokeObjectURL(a.href),30000);
}

function resultRow(r,i,esc){
  const what=esc(label(r))+(r.slot?' · 副本'+r.slot:'');
  if(r.error)return `<tr><td>${what}</td><td colspan="20" class="problem">${esc(r.error)}</td></tr>`;
  return `<tr><td><button class="inline-action" data-pressure="${i}">${what}</button></td><td>${esc(r.code)}</td>${metrics.map(([,key,fn])=>`<td>${fn?fn(r[key]):fmt(r[key])}</td>`).join('')}<td>${r.goal||'—'}</td><td>${resultStatus(r)}</td></tr>`;
}
function resultsTable(state,esc){
  return `<div class="section-heading"><h3>本次结果 <small>第 ${esc(state.level)} 关 · 策略 ${esc(state.strategy)} · 每组 ${esc(state.trials)} 局</small></h3>
    <button class="secondary" data-lab="csv">导出 CSV</button></div>
    <div class="table-wrap"><table><thead><tr><th>模板 · 副本</th><th>副本参数</th>${metrics.map(([k])=>`<th>${k}</th>`).join('')}<th>目标消耗</th><th>结果</th></tr></thead><tbody></tbody></table></div><div class="pressure"></div>`;
}
function createItem(item){
  const codes=recommend(item);
  const rows=codes.map((code,i)=>({code:effectiveCode(item.saved[i]||code,item.counts),locked:!!item.saved[i],goal:'',ready:!!item.saved[i]}));
  return {...item,rows,selected:count(item)<10,source:count(item)?'saved':'recommended'};
}
function workshop({api,esc,openHost,loadBoard,readImportFiles,importUI}){
  const roots=new Map(), memory=new Map();
  const opts=(list,value)=>list.map(([id,text])=>`<option value="${esc(id)}" ${String(id)===String(value)?'selected':''}>${esc(text)}</option>`).join('');
  const button=(act,text,cls='secondary',attr='')=>`<button class="${cls}" data-lab="${act}" ${attr}>${text}</button>`;
  const close='<button class="secondary" data-action="close-board">关闭</button>';
  const field=(label,attr,value,type='text')=>`<label>${label}<input type="${type}" ${attr} value="${esc(value)}"></label>`;
  const select=(label,attr,options,value)=>`<label>${label}<select ${attr}>${opts(options,value)}</select></label>`;
  function shell(){
    return '<div id="lab-page"></div>';
  }
  function mount(entry){
    const dest=document.querySelector('#lab-page');
    if(roots.has(entry)){
      const {page,root}=roots.get(entry);
      root.querySelector('.source-path').outerHTML=importUI.path();
      dest.append(page);return;
    }
    const page=document.createElement('div');
    dest.append(page);
    page.innerHTML=`<nav class="step-rail" aria-label="${title(entry)}流程">
      ${['import','setup','result'].map(key=>`<button data-lab-step="${key}"><span></span></button>`).join('')}
      </nav><header class="page-heading"><h1></h1></header><div class="lab-body"></div>`;
    const body=page.querySelector('.lab-body'),steps=[...page.querySelectorAll('[data-lab-step]')];
    const root=document.createElement('div');
    roots.set(entry,{page,root});
    let form,kind=entry,ready=false,loading=false,stepIndex=0;
    function stage(index){
      stepIndex=index;
      const simulation=(form?kind:entry)==='simulation';
      const labels=['导入模板',simulation?'设置参数':'配置参数',simulation?'模拟结果':'配置结果'];
      page.classList.toggle('lab-start',index===0);
      page.querySelector('h1').textContent=title(index?kind:entry);
      steps.forEach((step,i)=>{
        step.className=i===index?'current':i<index?'done':'';
        if(i===index)step.setAttribute('aria-current','step');
        else step.removeAttribute('aria-current');
        step.disabled=loading||(i===1&&!form)||(i===2&&!ready);
        step.innerHTML=`<span>${i<index?'✓':i+1}</span>${labels[i]}`;
      });
    }
    function visit(index){
      const next=index?form:root;
      if(next!==body.firstChild)body.replaceChildren(next);
      stage(index);
      if(!page.isConnected)return;
      if(index===2){
        const result=form.querySelector(kind==='rule'?'.copy-table':'.sim-output');
        (result||form.querySelector('.lab-actions')).scrollIntoView({block:'start'});
      }else window.scrollTo(0,0);
    }
    steps.forEach((step,i)=>step.onclick=()=>visit(i));
    function start(){
      root.className='import-shell';
      root.innerHTML=`<section class="panel lab-import"><div class="segments">${['输入模板 ID','输入关卡 ID','上传模板文件'].map((t,i)=>`<button data-import-type="${i}">${t}</button>`).join('')}</div>
        <label class="field"><span></span><textarea rows="6" spellcheck="false"></textarea></label>
        <div class="split-line hint"><span></span><span></span></div>
        ${importUI.upload('hidden')}<p class="hint break" hidden></p>
        ${importUI.parse('data-lab="load"',true)}
        ${importUI.path()}<p class="error-note" role="status" hidden></p></section>`;
      const text=root.querySelector('textarea'),drop=root.querySelector('.upload'),file=drop.querySelector('input'),status=root.querySelector('[role=status]');
      const tabs=root.querySelectorAll('[data-import-type]'),parse=root.querySelector('[data-lab=load]');
      const hint=root.querySelector('.split-line'),names=root.querySelector('p.hint');
      let choice=0;
      const drafts=['',''];
      const ids=()=>text.value.split(/[,，、\s]+/).filter(Boolean);
      function refresh(){
        const count=choice===2?file.files.length:ids().length;
        parse.disabled=loading||!count;
        hint.firstElementChild.textContent='已输入 '+count+' 项';
        names.hidden=choice!==2||!count;
        names.textContent=[...file.files].map(f=>f.name).join('、');
        status.hidden=true;
      }
      tabs.forEach((tab,i)=>tab.onclick=()=>{
        if(choice<2)drafts[choice]=text.value;
        choice=i;tabs.forEach(t=>{
          t.setAttribute('aria-pressed',String(t===tab));
          t.classList.toggle('selected',t===tab);
        });
        text.parentElement.hidden=hint.hidden=i===2;drop.hidden=i!==2;
        text.parentElement.firstElementChild.textContent=i===1?'关卡 ID':'模板 ID';
        text.value=drafts[i]||'';
        text.placeholder=i===1?'输入关卡 ID，可用空格、逗号或换行分隔':'输入模板 ID，可用空格、逗号或换行分隔';
        text.setAttribute('aria-label',tab.textContent);
        hint.lastElementChild.textContent=i===1?'按关卡 ID 查找模板':'精确查找 模板ID_m.bytes';
        refresh();
      });
      tabs[0].onclick();
      text.oninput=file.onchange=refresh;
      drop.ondragover=e=>{e.preventDefault();drop.classList.add('dragging');};
      drop.ondragleave=()=>drop.classList.remove('dragging');
      drop.ondrop=e=>{
        e.preventDefault();drop.classList.remove('dragging');
        if(!loading&&e.dataTransfer.files.length){file.files=e.dataTransfer.files;refresh();}
      };
      function setLoading(value){
        loading=value;
        for(const el of [...tabs,text,file,parse])el.disabled=value;
        parse.innerHTML=value?'正在解析模板…':importUI.caption;
        stage(0);
      }
      parse.onclick=async()=>{
        status.hidden=true;setLoading(true);
        try{
          const input=choice===2?{files:await readImportFiles([...file.files],[])}:choice?{levels:ids()}:{ids:ids()};
          const info=await api('lab-inputs',input);
          if(!info.items.length)throw Error(info.errors.map(v=>v.name+' · '+v.error).join('，')||'没有可用模板');
          const next=document.createElement('div');
          await editor(next,info,entry,{
            back:()=>visit(0),
            current:()=>form===next,
            update(mode,hasResults){
              if(form!==next||(mode===kind&&hasResults===ready))return;
              kind=mode;ready=hasResults;
              stage(stepIndex===0?0:ready?2:1);
            }
          });
          form=next;kind=entry;ready=false;
        }catch(error){status.textContent=error.message;status.hidden=false;return;}
        finally{setLoading(false);}
        visit(1);
      };
    }
    start();body.append(root);stage(0);
  }

  async function show(list,mode='simulation',history=null){
    if(!list.length)throw Error('请先选择模板。');
    const info=await api('lab-inputs',{candidates:list.map(x=>({id:x.id,levelId:x.levelId}))});
    if(!info.items.length)throw Error(info.errors[0]?.error||'没有可用模板。');
    const {host}=openHost(title(mode));
    const root=document.createElement('div');host.replaceChildren(root);
    await editor(root,info,mode,null,history);
  }
  async function editor(root,info,mode,flow,history){
    const strategy=await api('strategies',{}).catch(e=>({strategies:{},error:e.message}));
    const items=info.items.map(createItem);
    const independent=!!flow;
    const simulation=mode==='simulation';
    const find=s=>root.querySelector(s);
    const state={level:300,strategy:1,trials:1000,workers:0,rule:'2',tolerance:10,direction:'both',adjust:'1',seeds:'0-31',time:'',win:'',
      first:'',last:'',gaps:'',curve:'linear',pasteType:'params',custom:[[3,2,1,4],[4,2,1,3]],ruleName:'',...history?.request?.settings};
    let request=history?.request;
    let selected=new Set([0]),current=items[0],job=null,results=[],message='',problem=false;
    for(const x of items){
      if(mode==='simulation'||items.length===1)x.selected=true;
      if(!independent&&!history&&memory.has(identity(x))&&JSON.stringify(memory.get(identity(x)).saved)===JSON.stringify(x.saved)){
        const saved=memory.get(identity(x));
        x.rows=structuredClone(saved.rows);x.source=saved.source;x.original=saved.original;x.origin=saved.origin;
      }
    }
    current=items.find(x=>x.selected)||current;
    if(simulation&&!independent&&!history&&memory.has(identity(current))){
      const ready=seq.filter(j=>current.rows[j].ready);
      if(ready.length)selected=new Set(ready);
    }
    const checked=()=>items.filter(x=>x.selected);
    const indices=()=>seq.filter(i=>selected.has(i));
    const isSim=()=>mode==='simulation',isRule=()=>mode==='rule';
    const remember=()=>{if(!independent&&!history)for(const x of items)memory.set(identity(x),x);};
    const settings=(k,t,attr='',type='number')=>field(t,`data-state="${k}" ${attr}`,state[k],type);
    const choice=(k,t,list)=>select(t,`data-state="${k}"`,list,state[k]);
    const range=v=>{
      if(!v)return null;
      if(!/^\d+(?:\.\d+)?(?:-\d+(?:\.\d+)?)?$/.test(v.trim()))throw Error('请输入数值或范围，例如 7-9。');
      const p=v.trim().split('-').map(Number);
      return [p[0],p.at(-1)];
    };
    function feedback(text,bad=false){
      message=text;problem=bad;
      const el=find('[role=status]');
      if(el){el.textContent=text;el.classList.toggle('problem',bad);}
    }
    function setCode(x,i,code,ready=true){
      code=effectiveCode(code,x.counts);
      const r=x.rows[i];
      if(r.code!==code){delete r.result;delete r.suggestion;}
      delete r.failure;
      r.code=code;r.ready=ready;
    }
    const sourceOptions=x=>[['recommended','按牌量推荐'],...(x.levels.length?[['original','原副本参数']]:[]),...(count(x)?[['saved','已保存方案']]:[]),['manual','自定义参数']];
    function loadSource(x,source){
      if(source==='original'&&!x.original)throw Error('请先选择原关卡 ID。');
      const recommended=recommend(x);
      if(source!=='manual')x.rows.forEach((r,i)=>{
        if(isRule()&&r.locked)return;
        const code=source==='original'?x.original[i]:source==='saved'?x.saved[i]||recommended[i]:recommended[i];
        setCode(x,i,code,source==='original'||source==='saved'&&!!x.saved[i]);
      });
      x.source=source;
    }
    function fromLevel(){
      if(!current.levels.length)return '';
      return `<div class="lab-pair original-picker"><label>原关卡参数
        <input type="search" id="original-search" list="original-levels" autocomplete="off" placeholder="搜索关卡 ID" aria-label="搜索原关卡 ID"></label>
        <datalist id="original-levels">${current.levels.map(id=>`<option value="${esc(id)}"></option>`).join('')}</datalist>
        ${button('inherit','载入参数','inline-action','id="inherit"')}</div>`;
    }
    function matchLevel(){
      const q=find('#original-search').value.trim().toLowerCase();
      const matches=current.levels.filter(id=>id.toLowerCase().includes(q));
      return matches.find(id=>id.toLowerCase()===q)||(matches.length===1?matches[0]:'');
    }
    function bindLevel(query){
      const input=find('#original-search');
      if(!input)return;
      input.value=query??(current.origin|| (current.levels.length===1?current.levels[0]:''));
      const update=()=>{
        const level=matchLevel();
        find('#inherit').disabled=!level;
        find('#inherit').title=level?'载入 '+level:'请选择原关卡';
      };
      input.oninput=update;
      input.onchange=()=>{const level=matchLevel();if(level)input.value=level;};
      update();
    }

    const savedRules=()=>JSON.parse(localStorage.getItem(ruleKey)||'{}');
    const customRule=()=>state.custom.map(values=>{
      const [first,step,delta,floor]=values.map(Number);
      if(![first,step,delta,floor].every(Number.isInteger)||first<2||first>10||step<1||delta<0||floor<1||floor>19)throw Error('请核对递减起点、间隔、递减量和最低值。');
      return {first,step,delta,floor};
    });
    function toolbar(x){
      const active=select('当前模板','id="sim-board"',items.map((v,i)=>[i,label(v)+(v.selected?'':'（未勾选）')]),items.indexOf(x));
      const source=select('参数来源','id="lab-source"',sourceOptions(x),x.source);
      const rule=isRule()?`<div class="lab-pair lab-rule">${choice('rule','推演规则',[['2','每两档递减'],['1','每档递减'],['3','每三档递减'],['early','从副本2开始递减'],['same','保持不变'],['original','沿用原副本梯度'],['custom','自定义'],...Object.keys(savedRules()).map(k=>['user:'+k,k])])}
        ${button('unlock','重配全部副本','inline-action')}</div>`:'';
      const m=x.counts;
      const structures=Object.entries(m.structures||{});
      const other=m.other-structures.reduce((sum,[,n])=>sum+n,0);
      const adjusted=x.source==='original'&&x.original?.some(c=>effectiveCode(c,m)!==c);
      const summary=`<small class="lab-summary"><span>A ${m.a} 张 / B ${m.b} 张 · ${m.towers} 座塔</span>
        ${structures.length?'结构块 '+structures.map(([k,n])=>esc(k)+' '+n).join(' / ')+' · ':''}其他 ${other} 张 · 已保存 ${count(x)}/10${adjusted?' · 已按实际牌量调整种类数':''}</small>`;
      const original=fromLevel();
      const separate=rule&&original;
      return `<div class="lab-toolbar">${active}
        <div class="lab-pair">${source}${items.length>1?button('sourceAll','应用到已选','inline-action'):''}</div>
        ${original}${separate?'':summary}${rule}</div>${separate?summary:''}`;
    }
    function controls(){
      if(isRule())return state.rule==='custom'?`<div class="lab-advanced">${state.custom.map((v,k)=>`<div class="lab-grid">${v.map((n,j)=>field((k?'B ':'A ')+['开始递减副本','递减间隔','每次递减','最低值'][j],`data-rule="${k},${j}" min="${[2,1,0,1][j]}"`,n,'number')).join('')}</div>`).join('')}
        <div class="run-row">${settings('ruleName','规则名称','maxlength="40"','text')}${button('store','保存规则')}</div></div>`:'';
      const rules=Object.keys(strategy.strategies);
      const s=strategy.strategies[state.strategy];
      const auto=isSim()?Math.min(info.auto,Math.max(1,checked().length*indices().length)):info.auto;
      return `<div class="lab-grid">
        ${settings('level','关位','min="200" max="10000"')}${choice('strategy','幸运值策略',rules.map(n=>[n,'策略 '+n]))}
        ${settings('trials','每组模拟局数','id="trials" min="1" max="10000"')}${choice('workers','并行工作进程',[[0,`自动 · 最多 ${auto} 个`],...Array.from({length:info.limit},(_,i)=>[i+1,`${i+1} 个`])])}</div>
        ${s?`<div class="strategy-detail"><strong>策略详情 · ${strategy.builtin?'内置示例，仅供体验':'本地 CSV'} · ${strategy.enabled?'已启用':'未启用'}</strong>进度 ${esc(s.progress.join(' / '))} · 背包占格 ${esc(s.bag.join(' / '))}</div>`:esc(strategy.error||'')}
        ${isSim()?'':`<div class="lab-grid">${settings('tolerance','允许偏差（%）','min="0" max="100" step="any"')}${choice('direction','偏差方向',[['both','双向'],['up','仅偏高'],['down','仅偏低']])}${choice('adjust','允许调整 A/B',[['0','不允许调整'],['1','±1'],['2','±2'],['custom','自定义范围']])}${settings('seeds','随机种子','placeholder="0-31"','text')}</div>
        <details data-section-key="advanced" class="lab-advanced"><summary>批量填写目标与附加条件</summary><div class="lab-grid">
          ${settings('first','副本1目标','min="1"')}${settings('last','副本10目标','min="1"')}${choice('curve','目标曲线',[['linear','均匀递减'],['slow','先慢后快'],['fast','先快后慢']])}${settings('gaps','相邻消耗差值','placeholder="100 或 200,100"','text')}
          ${settings('win','裸胜率（%）','placeholder="如 5-10"','text')}${settings('time','时长（分钟）','placeholder="如 3-5"','text')}${button('curve','填充目标')}${button('copyGoals','目标应用到勾选模板')}</div></details>`}`;
    }
    function openPaste(){
      const dest=isSim()?indices():seq;
      if(!dest.length)throw Error('请先选择副本。');
      const dialog=document.createElement('dialog');
      dialog.className='lab-paste';
      dialog.setAttribute('aria-label','批量粘贴');
      dialog.innerHTML=`<h2>批量粘贴</h2><p>${esc(label(current))} · ${dest.length===10?'全部副本':'副本'+dest.map(i=>i+1).join('、')}</p>
        ${mode==='target'?choice('pasteType','填入内容',[['params','副本参数'],['goal','目标消耗']]):''}
        <label><span></span><textarea rows="5" autofocus data-state="paste"></textarea></label>
        <div role="status"></div>
        <div class="end-actions"><button class="secondary">取消</button>${button('paste','填入表格','primary')}</div>`;
      const input=dialog.querySelector('textarea'),type=dialog.querySelector('select');
      const status=dialog.querySelector('[role=status]'),apply=dialog.querySelector('.primary');
      const isGoal=()=>type?.value==='goal';
      function preview(){
        status.classList.remove('problem');
        apply.disabled=true;
        if(!input.value.trim()){status.textContent='多组内容可用空格、逗号或换行分隔。';return;}
        try{
          const {values,uncertain}=parsePaste(input.value,isGoal(),dest.length,current.counts);
          const n=Math.min(dest.length,values.length);
          const rows=dest.slice(0,n).map((i,j)=>[i,isGoal()?values[j]:effectiveCode(values[j],current.counts)]);
          const hint=uncertain?'请核对连续数字的拆分。':'';
          status.innerHTML=`识别 ${values.length} 组，将填入 ${n} 个副本。${hint}<div class="paste-preview">${rows.map(([i,v])=>`<span>副本${i+1}　${esc(v)}</span>`).join('')}</div>`;
          apply.disabled=false;
          return rows;
        }catch(e){status.classList.add('problem');status.textContent=e.message;}
      }
      function changeType(){
        dialog.querySelector('label span').textContent=isGoal()?'目标消耗':'副本参数（A | 随机种子 | 幸运值 | B）';
        input.placeholder=isGoal()?'2000 1800 1600':'8|0|100|4 7|0|100|4';
        input.value='';preview();input.focus();
      }
      if(type)type.onchange=changeType;
      input.oninput=preview;
      dialog.querySelector('.secondary').onclick=()=>dialog.close();
      dialog.onclose=()=>dialog.remove();
      apply.onclick=()=>{
        const rows=preview();
        if(!rows)return;
        for(const [i,v] of rows){
          if(isGoal()){
            current.rows[i].goal=v;
            delete current.rows[i].suggestion;
          }else{
            setCode(current,i,v);
            if(isRule())current.rows[i].locked=true;
          }
        }
        if(type)state.pasteType=type.value;
        if(!isGoal())current.source='manual';
        dialog.close();
        feedback(`已填入 ${rows.length} 个副本。`);draw();
        find('[data-lab=openPaste]').focus({preventScroll:true});
      };
      document.body.append(dialog);
      dialog.showModal();
      changeType();
    }
    const anchorCount=()=>`基准 ${current.rows.filter(row=>row.locked).length} 个`;
    function table(){
      const target=mode==='target',custom=target&&state.adjust==='custom';
      const summary=isSim()?`已选 ${selected.size} / 10`:isRule()?anchorCount():'仅搜索已填目标';
      const paste=button('openPaste','批量粘贴','inline-action','aria-haspopup="dialog"');
      return `<div class="split-line"><h3>副本参数 <span class="lab-badge" data-copy-summary>${summary}</span></h3>
        <div class="actions">${isSim()?[['all','全选'],['invert','反选'],['none','清除选择']].map(([k,t])=>button(k,t,'inline-action')).join(''):''}${paste}</div></div>
        <div class="table-wrap"><table class="copy-table"><thead><tr>${target?'':`<th>${isRule()?'基准':'选择'}</th>`}<th>副本</th>${target?'<th>目标消耗</th>':''}<th>副本参数</th>${['A 种类','B 种类','随机种子','幸运值'].map(t=>`<th>${t}</th>`).join('')}${custom?'<th>A 范围</th><th>B 范围</th>':''}${target?'<th>搜索种子</th>':''}<th>人均消耗</th><th>操作</th></tr></thead><tbody>${seq.map(i=>{
        const r=current.rows[i],values=r.code.split('|');
        const cell=(key,v,attr='')=>`<td><input aria-label="副本${i+1} ${esc(({code:'副本参数',0:'A 种类',1:'随机种子',2:'幸运值',3:'B 种类',a:'A 范围',b:'B 范围',goal:'目标消耗',seeds:'搜索种子'})[key])}" data-index="${i}" data-cell="${key}" ${isSim()&&!selected.has(i)?'disabled':''} value="${esc(v??'')}" ${attr}></td>`;
        const check=isRule()?`aria-label="副本${i+1} 基准" data-anchor="${i}" ${r.locked?'checked':''}`:
          `aria-label="模拟副本${i+1}" data-slot="${i}" ${selected.has(i)?'checked':''}`;
        return `<tr>${target?'':`<td><input type="checkbox" ${check}></td>`}<td>副本${i+1}</td>
          ${target?cell('goal',r.goal,'type="number" min="1"'):''}${cell('code',r.code)}
          ${[0,3,1,2].map(j=>cell(j,values[j],'inputmode="numeric"')).join('')}
          ${custom?cell('a',r.a,'placeholder="固定"')+cell('b',r.b,'placeholder="固定"'):''}
          ${target?cell('seeds',r.seeds,`placeholder="${esc(state.seeds)}"`):''}
          <td data-cost="${i}">${fmt(r.result?.mean_cost)}${r.result?.rise?' · 回升':''}</td><td>${button('play','试玩','inline-action',`data-row="${i}"`)}
          ${target&&r.goal?button('retry','单独重算','inline-action',`data-row="${i}"`):''}
          ${r.suggestion?button('accept',`采用最接近值 ${fmt(r.suggestion.mean_cost)}`,'inline-action',`title="采用最接近目标消耗的参数" data-row="${i}"`):''}</td></tr>`;
      }).join('')}</tbody></table></div>`;
    }
    function updateActions(){
      const busy=job&&active(job);
      if(busy)root.dataset.liveLab=job.id;
      else delete root.dataset.liveLab;
      for(const field of root.querySelectorAll('fieldset,.lab-tab'))field.disabled=!!busy;
      flow?.update(mode,!!job&&results.length>0&&(!isRule()||!busy));
      const buttons=find('.lab-actions .actions');
      if(!busy||!find('[data-lab=pause]')){
        buttons.innerHTML=busy?button('pause',job.status==='paused'?'继续':'暂停')+button('stop','停止'):`${independent?button('write','写入关卡配置'):''}${button('save','保存参数方案')}${button('start',isRule()?'生成参数':isSim()?'开始模拟':'开始搜索','primary','id="run-sim"')}`;
      }else{
        find('[data-lab=pause]').textContent=job.status==='paused'?'继续':'暂停';
      }
      const progress=job?`${job.message} · ${job.done}/${job.target}${job.kind==='rule'?'':` · 新计算 ${job.computed} 组，复用 ${job.reused} 组`}`:'';
      const status=find('.lab-actions [role=status]');
      status.classList.toggle('problem',problem);
      status.innerHTML=`${busy?`<progress value="${job.done}" max="${job.target}"></progress> `:""}${esc(message||progress)}`;
    }
    function templateList(){
      if(items.length===1)return '';
      const actions=[['selectAll','全选'],['invertItems','反选'],['incomplete','选未完成'],['selectNone','清空']];
      return `<fieldset class="lab-items panel" aria-label="模板清单">
        <h3>模板 <span class="lab-badge">已选 ${checked().length} / ${items.length}</span></h3>
        <input type="search" id="lab-filter" placeholder="搜索模板或关卡" aria-label="搜索模板或关卡">
        <div class="actions">${actions.map(([key,text])=>button(key,text,'inline-action')).join('')}</div>
        <div class="lab-list-head"><span>模板 ID</span><span>已保存</span></div>
        <div class="lab-list">${items.map((x,i)=>{
          const name=esc(label(x)),saved=count(x);
          return `<div class="lab-entry"><input data-item="${i}" type="checkbox" aria-label="勾选 ${name}" ${x.selected?'checked':''}>
            <button data-lab="choose" data-row="${i}" aria-current="${x===current}" title="${name} · ${saved===10?'已配置':saved?'部分配置':'未配置'}">
            <span>${name}</span><small>${saved}/10</small></button></div>`;
        }).join('')}<p hidden>无匹配模板</p></div></fieldset>`;
    }
    function bindTemplates(query,changed){
      const filter=find('#lab-filter');
      if(!filter)return;
      const rows=root.querySelectorAll('.lab-entry');
      filter.value=query;
      filter.oninput=()=>{
        const q=filter.value.trim().toLowerCase();
        let hits=0;
        rows.forEach((row,i)=>{
          row.hidden=!label(items[i]).toLowerCase().includes(q);
          if(!row.hidden)hits++;
        });
        find('.lab-list p').hidden=!!hits;
      };
      filter.oninput();
      if(changed){
        const row=rows[items.indexOf(current)];
        if(row.hidden){filter.value='';filter.oninput();}
        const list=find('.lab-list');
        const offset=row.getBoundingClientRect().top-list.getBoundingClientRect().top;
        if(offset<0||offset+row.offsetHeight>list.clientHeight)list.scrollTop+=offset-(list.clientHeight-row.offsetHeight)/2;
      }
    }
    let shown;
    function focusedControl(){
      const el=document.activeElement;
      if(!root.contains(el))return '';
      if(el.id)return '#'+CSS.escape(el.id);
      if(el.matches('summary'))return 'details[data-section-key="'+el.parentElement.dataset.sectionKey+'"]>summary';
      return [...el.attributes].filter(a=>a.name.startsWith('data-'))
        .map(a=>'['+a.name+'="'+CSS.escape(a.value)+'"]').join('');
    }
    function draw(){
      const x=current;
      const sameTemplate=shown===x;
      shown=x;
      const openSections=[...root.querySelectorAll('details')].map(el=>[el.dataset.sectionKey,el.open]);
      const listTop=find('.lab-list')?.scrollTop,query=find('#lab-filter')?.value||'';
      const focus=focusedControl();
      const scroll=root.closest('dialog')||document.scrollingElement;
      const top=scroll.scrollTop;
      const tableWrap=find('.lab-fields>.table-wrap');
      const tableTop=tableWrap?.scrollTop,tableLeft=tableWrap?.scrollLeft;
      const search=sameTemplate?find('#original-search')?.value:null;
      root.className='workshop lab'+(independent?' lab-page-form':'');
      const tabs=simulation?'':['rule','target'].map(k=>button(k,names[k],'lab-tab',`aria-pressed="${k===mode}"`)).join('');
      const fields=document.createElement("template");
      fields.innerHTML=`<div class="lab-heading">${independent?'':`<h2>${title(mode)}</h2>`}
        ${tabs?`<div class="lab-tabs">${tabs}</div>`:''}
        ${independent?button('back','返回导入'):close}</div>
        ${info.errors.length||info.merged.length||info.warning?`<details data-section-key="imports"><summary>合并重复 ${info.merged.length} 份 · 失败 ${info.errors.length} 份${info.warning?' · 关卡配置读取提示':''}</summary>${esc([...info.merged,...info.errors.map(v=>v.name+' · '+v.error),info.warning].join('，'))}</details>`:''}
        <div class="lab-layout">${templateList()}
        <section class="lab-editor panel"><fieldset class="lab-fields">
        ${toolbar(x)}
        ${controls()}${table()}</fieldset>
        <div class="lab-actions"><div role="status"></div><div class="actions"></div></div>
        </section></div>`;
      // Replace the form only. The results keep their own scroll position.
      for(const node of [...root.childNodes])if(node!==output)node.remove();
      if(output.parentNode!==root)root.append(output);
      root.insertBefore(fields.content,output);
      updateActions();
      for(const [key,open] of openSections){
        const section=find('[data-section-key="'+key+'"]');
        if(section)section.open=open;
      }
      bindLevel(search);
      if(listTop)find('.lab-list').scrollTop=listTop;
      bindTemplates(query,!sameTemplate);
      const nextTable=find('.lab-fields>.table-wrap');
      if(tableWrap&&nextTable){
        nextTable.scrollTop=tableTop;
        nextTable.scrollLeft=tableLeft;
      }
      if(focus)find(focus)?.focus({preventScroll:true});
      if(root.isConnected&&scroll.scrollTop!==top)scroll.scrollTop=top;
      const source=find('#lab-source');
      root.dataset.chapter=isSim()?"predict":isRule()?"expand":"search";
      source.onchange=()=>{
        if(source.value==='original'&&!current.original){source.value=current.source;find('#original-search').focus();return;}
        loadSource(current,source.value);draw();
      };
      find('#sim-board').onchange=e=>{current=items[+e.target.value];draw();};
      remember();
    }

    function payload(x,only){
      const fixed=x.rows.map(r=>r.locked||r.ready?r.code:null);
      let codes=x.rows.map(r=>r.code);
      if(isRule()){
        const index=Math.max(0,x.rows.findIndex(r=>r.locked));
        const rule=state.rule==='custom'?customRule():state.rule;
        codes=expand(x.rows,index,codes[index],rule,[x.counts.a,x.counts.b].map(n=>[Number(n>0),cap(n)]),0,9,x.original);
        validatePlan(codes,x.counts,x.original);
      }
      const slots=isSim()?indices():isRule()?seq:seq.filter(i=>x.rows[i].goal&&(only==null||only===i));
      return {id:x.id,name:x.name,origin:x.origin,levelId:x.levelId,fixed,rows:slots.map(i=>{
        const row={slot:i+1,code:codes[i]},r=x.rows[i];
        if(mode==='target'){
          const span=k=>!x.counts[k]?0:state.adjust==='custom'?range(r[k])||0:+state.adjust;
          Object.assign(row,{goal:+r.goal,tolerance:+state.tolerance,direction:state.direction,seeds:r.seeds||state.seeds,
            a:span('a'),b:span('b'),win:range(state.win),time:range(state.time)});
          if(only!=null){row.avoidRise=true;row.previous=x.rows.slice(0,i).reverse().find(p=>p.result)?.result.mean_cost;}
        }
        return row;
      })};
    }
    const output=document.createElement('div');
    output.className='sim-output';
    const byId=new Map(items.map(x=>[identity(x),x]));
    function applyResults(data){
      let html='';
      for(const row of data.results){
        const index=results.push(row)-1;
        if(row.error||row.bins)html+=resultRow(row,index,esc);
        const x=byId.get(identity(row));
        if(!x)continue;
        if(row.error){
          if(row.slot){
            const r=x.rows[row.slot-1];
            r.failure=row.error;
            delete r.result;
            const cost=x===current&&find(`[data-cost="${row.slot-1}"]`);
            if(cost)cost.textContent='—';
          }
          continue;
        }
        const i=row.slot-1,r=x.rows[i];
        if(row.matched===false){r.suggestion=row;continue;}
        setCode(x,i,row.code,!isSim()||r.ready);
        delete r.suggestion;
        if(row.bins)r.result=row;
        if(x===current&&isSim()){
          const cost=find(`[data-cost="${i}"]`);
          if(cost)cost.textContent=fmt(row.mean_cost);
        }
      }
      if(!html||job.kind==='rule')return;
      if(!output.firstChild)output.innerHTML=resultsTable(request,esc);
      output.querySelector('tbody').insertAdjacentHTML('beforeend',html);
      if(job.target===1&&results[0].bins)output.querySelector('.pressure').innerHTML=pressure(results[0]);
    }
    let timer,revision=0;
    async function poll(action){
      clearTimeout(timer);
      const id=job.id,stamp=++revision,data=await api('lab-tasks',{id,action,after:results.length});
      if(stamp!==revision||job?.id!==id)return;
      job=data.summary;
      applyResults(data);
      if(!active(job)){
        const errors=results.filter(v=>v.error);
        feedback(`${job.message} · ${isRule()?'参数可继续编辑':`新计算 ${job.computed} 组，复用 ${job.reused} 组`}`+
          (errors.length&&isRule()?' · '+errors.map(r=>r.name+' '+r.error).join('，'):'')+
          (results.some(r=>r.matched===false)?' · 未达标的参数未自动采用，请核对最接近的结果。':''),!!errors.length);
        if(isSim())updateActions();
        else draw();
      }else{
        message='';problem=false;updateActions();
        if(root.isConnected||flow?.current())timer=setTimeout(()=>poll().catch(e=>feedback(e.message,true)),750);
      }
    }
    async function run(only){
      const work=only==null?checked():[current];
      if(!work.length)throw Error('请先勾选模板。');
      const tasks=[],skipped=[];
      for(const x of work){
        try{
          const task=payload(x,only);
          if(task.rows.length)tasks.push(task);
        }catch(e){skipped.push([label(x),e.message]);}
      }
      if(!await reviewSkipped('生成任务',`可处理 ${tasks.length} 个模板。`,skipped,tasks.length,esc))return;
      if(!tasks.length)throw Error(isSim()?'请先选择副本。':'请给勾选的模板填写目标消耗。');
      if(!isRule()&&(!state.trials||!state.level||state.tolerance===''))throw Error('请核对模拟局数、关位和偏差。');
      const next={kind:mode,items:tasks,workers:+state.workers,level:+state.level,strategy:+state.strategy,trials:+state.trials,settings:{...state}};
      job=await api('lab-start',next);
      request=next;
      for(const task of tasks)for(const {slot} of task.rows)delete byId.get(identity(task)).rows[slot-1].failure;
      results=[];output.replaceChildren();feedback('');updateActions();await poll();
    }
    async function exportCsv(){
      // Freeze the export while later rows keep arriving.
      const rows=[],issues=[];
      const groups=new Map();
      for(const row of results){
        const id=identity(row);
        if(!groups.has(id))groups.set(id,new Map());
        groups.get(id).set(row.slot,row);
      }
      for(const x of request.items){
        const done=groups.get(identity(x));
        const name=label(x);
        if(done?.get(undefined)?.error){
          issues.push([name,done.get(undefined).error]);continue;
        }
        const pending=[];
        for(const {slot} of x.rows){
          const row=done?.get(slot);
          if(!row)pending.push(slot);
          else if(row.error)issues.push([`${name} · 副本${slot}`,row.error]);
          else if(row.bins)rows.push({...row,origin:x.origin});
        }
        if(pending.length)issues.push([`${name} · 副本${pending.join('、')}`,'尚未完成']);
      }
      if(await reviewSkipped('导出 CSV',`将导出已完成的 ${rows.length} 条结果。`,issues,rows.length,esc)){
        downloadResults(rows,request);
      }
    }
    async function save(){
      const work=checked();
      if(!work.length)throw Error('请先勾选模板。');
      const issues=[];
      if(isSim()&&!selected.size)throw Error('请先选择副本。');
      const changes=work.map(x=>{
        const codes=x.rows.map((r,i)=>{
          const include=isSim()?selected.has(i):r.ready||r.locked;
          if(!include)return x.saved[i];
          if(r.failure){
            issues.push([`${label(x)} · 副本${i+1}`,r.failure]);
            return x.saved[i];
          }
          return r.code;
        });
        return {id:x.id,levelId:x.levelId,origin:x.origin,expected:x.saved,codes};
      });
      const {accepted,errors}=await api('lab-save',{items:changes,preview:true});
      for(const {index,reason} of errors)issues.push([label(work[index]),reason]);
      if(!await reviewSkipped('保存',`将保存 ${accepted.length} 个模板的有效副本参数。跳过的副本保留原方案。`,issues,accepted.length,esc))return;
      const items=accepted.map(({index,codes})=>({...changes[index],codes}));
      await api('lab-save',{items});
      for(const {index,codes} of accepted){
        const x=work[index];
        x.saved=codes;
        x.rows.forEach((r,i)=>{if(x.saved[i]===r.code)r.ready=r.locked=true;});
      }
      feedback(`已保存 ${accepted.length} 个模板的参数方案。`);draw();
    }
    root.oninput=e=>{
      const el=e.target,d=el.dataset;
      if(d.state){
        state[d.state]=el.value;
        if(['level','strategy','trials'].includes(d.state)){
          for(const x of items)for(const r of x.rows){delete r.result;delete r.suggestion;delete r.failure;}
          root.querySelectorAll('[data-cost]').forEach(v=>v.textContent='—');
          results=[];find('.sim-output').replaceChildren();feedback('');flow?.update(mode,false);
        }
      }
      if(d.rule){const [k,j]=d.rule.split(',');state.custom[k][j]=el.value;}
      if(d.cell){
        const i=+d.index,r=current.rows[i],tr=el.closest('tr');
        if(['goal','seeds','a','b'].includes(d.cell)){
          r[d.cell]=el.value;delete r.suggestion;
        }else{
          const values=[0,1,2,3].map(n=>tr.querySelector(`[data-cell="${n}"]`));
          const code=tr.querySelector('[data-cell=code]');
          if(d.cell==='code')values.forEach((v,j)=>v.value=code.value.split('|')[j]??'');
          else code.value=values.map(v=>v.value).join('|');
          setCode(current,i,code.value);
          if(r.code!==code.value){
            code.value=r.code;
            values.forEach((v,j)=>v.value=r.code.split('|')[j]);
          }
          current.source="manual";find("#lab-source").value="manual";
          if(isRule()){
            r.locked=true;tr.querySelector('[data-anchor]').checked=true;
            find('[data-copy-summary]').textContent=anchorCount();
          }
          tr.querySelector('[data-cost]').textContent='—';
        }
        remember();
      }
    };
    root.onchange=e=>{
      const d=e.target.dataset;
      if(d.slot!=null){const i=+d.slot;if(e.target.checked)selected.add(i);else selected.delete(i);}
      else if(d.item!=null){items[+d.item].selected=e.target.checked;}
      else if(d.anchor!=null)current.rows[+d.anchor].locked=e.target.checked;
      else if(['rule','strategy','adjust'].includes(d.state)){
        if(state.rule.startsWith('user:')){
          state.ruleName=state.rule.slice(5);state.custom=savedRules()[state.ruleName];state.rule='custom';
        }
      }else return;
      draw();
    };

    async function act(key,i){
      switch(key){
        case 'back':return flow.back();
        case 'choose':current=items[i];break;
        case 'rule':case 'target':
          if(simulation||key===mode)return;
          mode=key;job=null;feedback('');break;
        case 'invertItems':items.forEach(x=>x.selected=!x.selected);break;
        case 'selectAll':case 'incomplete':case 'selectNone':
          items.forEach(x=>x.selected=key==='selectAll'||key==='incomplete'&&count(x)<10);break;
        case 'all':selected=new Set(seq);break;
        case 'invert':selected=new Set(seq.filter(j=>!selected.has(j)));break;
        case 'none':selected.clear();break;
        case 'inherit':{
          const level=matchLevel(),item=current;
          if(!level)throw Error('请选择原关卡 ID。');
          const {codes,template}=await api('level-read',{level});
          if(item!==current)return;
          if(template.trim()!==current.sourceName)throw Error("原关卡关联的模板已更改，请重新载入。");
          current.original=codes;current.origin=level;find('#original-search').value=level;loadSource(current,'original');break;
        }
        case 'sourceAll':
          for(const x of checked()){
            if(!sourceOptions(x).some(([s])=>s===current.source)||current.source==='original'&&!x.original)throw Error(label(x)+' 没有可用来源，请先选择原关卡或方案。');
          }
          for(const x of checked()){
            if(current.source==='manual')current.rows.forEach((r,j)=>{if(!isRule()||!x.rows[j].locked)setCode(x,j,r.code);});
            loadSource(x,current.source);
          }
          break;
        case 'unlock':for(const v of checked())v.rows.forEach(r=>r.locked=false);break;
        case 'store':
          customRule();
          if(!state.ruleName.trim())throw Error('请填写规则名称。');
          localStorage.setItem(ruleKey,JSON.stringify({...savedRules(),[state.ruleName.trim()]:state.custom}));
          feedback('规则已保存到本机浏览器。');break;
        case 'curve':{
          const goals=targets(current.rows.map(r=>r.goal),state.first,state.last,state.gaps,state.curve);
          current.rows.forEach((r,j)=>r.goal=goals[j]);break;
        }
        case 'copyGoals':for(const v of checked())v.rows.forEach((r,j)=>r.goal=current.rows[j].goal);break;
        case 'openPaste':return openPaste();
        case 'start':return run();
        case 'save':return save();
        case 'csv':return exportCsv();
        case 'write':return write({ids:checked().map(x=>x.id),library:true},checked().map(x=>x.name),checked());
        case 'pause':return poll(job.status==='paused'?'resume':'pause');
        case 'stop':return poll('stop');
        case 'retry':return run(i);
        case 'accept':{
          const r=current.rows[i],row=r.suggestion;
          if(!row)throw Error('目标已改变，请重新搜索。');
          setCode(current,i,row.code);r.result=row;delete r.suggestion;break;
        }
        case 'play':{
          const board=await loadBoard(current.id),code=current.rows[i].code,level=+state.level;
          const pool=strategy.pools.filter(p=>p.start<=level).at(-1);
          return openPlay(board,current.name,null,'A',current.id,{code,level,strategy:+state.strategy,dup:parseCode(board,code),pool,rule:strategy.enabled?strategy.strategies[state.strategy]:null,hidden:strategy.hidden});
        }
      }
      draw();
    }
    root.onclick=async e=>{
      const el=e.target.closest('button');
      if(!el)return;
      const d=el.dataset;
      if(d.pressure!=null){
        const row=results[+d.pressure];
        find('.pressure').innerHTML=pressure(row);return;
      }
      if(!d.lab)return;
      el.disabled=true;
      try{await act(d.lab,+d.row);}
      catch(error){feedback(error.message,true);}
      finally{el.disabled=false;}
    };
    if(history){
      job=history.summary;
      for(const x of items){
        const req=history.request.items.find(v=>identity(v)===identity(x));
        if(!req)continue;
        x.selected=true;
        x.origin=req.origin||'';
        if(x.origin&&x.origin!==x.levelId&&x.levels.includes(x.origin))x.original=(await api('level-read',{level:x.origin})).codes;
        req.fixed.forEach((code,j)=>{if(code){setCode(x,j,code);x.rows[j].locked=true;}});
        req.rows.forEach(v=>{setCode(x,v.slot-1,v.code);Object.assign(x.rows[v.slot-1],{goal:v.goal||'',seeds:v.seeds||'',a:Array.isArray(v.a)?v.a.join('-'):'',b:Array.isArray(v.b)?v.b.join('-'):''});});
      }
      selected=new Set(history.request.items.flatMap(v=>v.rows.map(r=>r.slot-1)));
      applyResults(history);draw();
      if(active(job))await poll();
    }else draw();

  }
  async function write(query,names,work){
    if(!query.ids.length)throw Error('请先勾选模板。');
    if(!work){
      const info=await api('lab-inputs',{candidates:query.ids.map(id=>({id}))});
      work=query.ids.map(id=>info.items.find(x=>x.id===id)).map(x=>x&&(memory.get(identity(x))||createItem(x)));
    }
    const plans=work.map(x=>{
      if(!x)return {invalid:'找不到对应模板。'};
      if(x.rows.some(r=>!r.ready))return {invalid:'请先在一键配置新参数中补齐十个副本。'};
      try{validatePlan(x.rows.map(r=>r.code),x.counts,x.original);}
      catch(error){return {invalid:error.message};}
      return {rows:x.rows};
    });
    writeLevels({api,esc,openHost,query,names,plans,levels:work.map(x=>x?.levelId||x?.origin)});
  }
  return {shell,mount,show,write};
}
export {workshop};
