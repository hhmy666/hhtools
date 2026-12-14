/** Manage reusable named generation settings on the configuration page. */
export function createPresetPanel({api,esc,render,note,readDraft,context,applyDraft,onCreated,refresh,openHost,closeBoard,planRows,sourceName}) {
  const selected=new Map();
  let preview=null,busy=false;

  function state(){
    const {mode,sourceIds,presets}=context();
    const available=presets.filter(p=>p.mode===mode);
    if(!selected.has(mode))selected.set(mode,new Set());
    const choices=selected.get(mode),presetIds=available.filter(p=>choices.has(p.id)).map(p=>p.id);
    const selection={mode,sourceIds:mode==='C'?[]:sourceIds,presetIds};
    // A rename in another window invalidates the displayed preview as well.
    const key=JSON.stringify([selection,available.filter(p=>choices.has(p.id)).map(p=>p.name)]);
    return {mode,available,choices,selection,key};
  }
  const action=(code,label,id='',kind='secondary',disabled=false)=>
    `<button type="button" class="${kind}" data-preset-action="${code}" ${id?`data-preset-id="${esc(id)}"`:''} ${disabled||busy?'disabled':''}>${esc(label)}</button>`;

  function reportMarkup(check){
    if(!check)return '';
    return `<div class="preset-report" aria-live="polite"><strong>${check.valid?`预检通过 · ${check.jobs.length} 份配置 · ${state().mode==='C'?'从零构造':state().selection.sourceIds.length+' 个模板'} · ${check.jobs.length} 个批次，共 ${check.target} 个候选`:'请调整以下配置或来源后重新检查'}</strong>
      <ul>${check.jobs.map(job=>{
        const errors=job.error?[job.error]:job.rows.filter(r=>r.errors.length).map(r=>r.name+' · '+r.errors.join('；'));
        return `<li><b>${esc(job.presetName)}</b> · ${job.target} 个候选${errors.length?`<ul>${errors.map(s=>`<li>${esc(s)}</li>`).join('')}</ul>`:''}</li>`;
      }).join('')}</ul>${check.valid?action('submit',`确认创建 ${check.jobs.length} 个任务`,'','primary'):''}</div>`;
  }
  function html(){
    const {mode,available,choices,selection,key}=state();
    if(preview?.key!==key)preview=null;
    const old=document.querySelector('[data-preset-panel]');
    const oldValue=(id,initial='')=>old?.dataset.presetPanel===mode?(old.querySelector(id)?.value??initial):initial;
    const chips=available.map(p=>`<div class="preset-chip">
      <input type="checkbox" aria-label="勾选配置 ${esc(p.name)}" data-preset-choice="${esc(p.id)}" ${choices.has(p.id)?'checked':''} ${busy?'disabled':''}>
      <button type="button" data-preset-action="open" data-preset-id="${esc(p.id)}" aria-haspopup="dialog" title="${esc(p.name)}" ${busy?'disabled':''}>${esc(p.name)}</button></div>`).join('');
    return `<section class="panel preset-panel" data-preset-panel="${esc(mode)}"><h3>自定义配置</h3>
      <label class="preset-name-label" for="preset-name">配置名称</label><div class="preset-toolbar">
      <div class="preset-save"><input id="preset-name" maxlength="80" placeholder="例如：宽底低塔" value="${esc(oldValue('#preset-name'))}">${action('save','保存当前配置')}</div>
      ${chips?`<div class="preset-list" role="group" aria-label="已保存配置">${chips}</div>`:''}</div>
      ${chips?`<div class="preset-batch"><p class="hint">${mode==='C'?'每份勾选的配置将单独生成一个批次。':'每份将使用当前来源单独生成一个批次。单模板设置和锁牌只在相同来源模板生效。'}</p>
        ${action('check',`检查所选配置（${selection.presetIds.length}）`,'','secondary',!selection.presetIds.length)}</div>${reportMarkup(preview?.report)}`:
        '<p class="hint">当前模式暂无已保存的配置。</p>'}</section>`;
  }

  function choose(el){
    const choices=state().choices,id=el.dataset.presetChoice;
    if(el.checked)choices.add(id);else choices.delete(id);
    preview=null;render();
    document.querySelector(`[data-preset-choice="${CSS.escape(id)}"]`)?.focus({preventScroll:true});
  }
  function visible(key){
    return document.querySelector('[data-preset-panel]')&&state().key===key;
  }
  function nameInput(field){
    const name=field.value.trim();
    if(!name){field.focus();throw new Error('请填写配置名称。');}
    return name;
  }
  function detailControls(controls,id,name=null){
    controls.innerHTML=name===null?action('rename','重命名',id)+action('delete','删除',id)+action('load','载入',id,'primary'):
      `<input id="preset-rename" aria-label="新的配置名称" maxlength="80" value="${esc(name)}">${action('confirm-rename','保存名称',id,'primary')}${action('cancel-rename','取消',id)}`;
  }
  async function showDetail(preset,selection){
    const {host}=openHost('自定义配置');
    host.classList.add('plan-dialog','preset-dialog');
    host.innerHTML=`<div class="dialog-heading" data-preset-detail><h2>${esc(preset.name)}</h2><button class="icon-button" type="button" data-action="close-board" aria-label="关闭">×</button></div>
      <div class="preset-detail-values" aria-busy="true"><p class="hint">正在读取配置…</p></div><fieldset class="preset-detail-controls"></fieldset>`;
    const values=host.querySelector('.preset-detail-values'),controls=host.querySelector('.preset-detail-controls');
    host.querySelector('[data-action=close-board]').focus();
    try{
      const {count,params,workers,seed,overrides}=await api('presets/load',selection);
      if(!values.isConnected)return;
      const countLabel=preset.mode==='C'?'候选数量':'每模板候选数量';
      values.innerHTML=`<dl class="plan-readout"><dt>${countLabel}</dt><dd>${esc(count)} 个</dd><dt>并行工作进程</dt><dd>${esc(workers==='auto'||!workers?'自动':workers+' 个')}</dd><dt>批次种子</dt><dd>${esc(seed||'自动')}</dd>${planRows(params)}</dl>
        ${Object.entries(overrides).map(([id,override])=>`<details class="preset-override"><summary>${esc(sourceName(id))} · 单模板设置</summary><dl class="plan-readout">${override.count!=null?`<dt>候选数量</dt><dd>${esc(override.count)} 个</dd>`:''}${planRows(override.params||{})}</dl></details>`).join('')}`;
      detailControls(controls,preset.id);
    }catch(err){
      if(values.isConnected){values.replaceChildren();throw err;}
    }finally{values.removeAttribute('aria-busy');}
  }
  async function clickDetail(button,preset,key,selection){
    const controls=button.closest('fieldset'),host=controls.parentElement;
    host.querySelector('.dialog-error')?.remove();
    if(!preset)throw new Error('找不到所选配置，请刷新列表。');
    const {id}=preset,code=button.dataset.presetAction;
    if(code==='rename'||code==='cancel-rename'){
      detailControls(controls,id,code==='rename'?preset.name:null);
      const field=controls.querySelector('#preset-rename');
      if(field){field.focus();field.select();}else controls.querySelector('[data-preset-action=rename]').focus();
      return;
    }
    if(code==='delete'&&!window.confirm('删除配置「'+preset.name+'」？已生成的任务会保留。'))return;
    const name=code==='confirm-rename'?nameInput(controls.querySelector('#preset-rename')):null;
    controls.disabled=true;
    try{
      if(code==='confirm-rename'){
        await api('presets/rename',{id,name});
        await refresh();
        if(controls.isConnected){
          host.querySelector('h2').textContent=name;
          detailControls(controls,id);
        }
        note('名称已改为「'+name+'」。');
      }else if(code==='delete'){
        await api('presets/delete',{id});
        selected.get(preset.mode).delete(id);
        if(controls.isConnected)closeBoard();
        await refresh();note('已删除配置。');
      }else if(code==='load'){
        const body=await api('presets/load',selection);
        if(controls.isConnected&&visible(key)){
          preview=null;closeBoard();applyDraft(body);
          document.querySelector(`[data-preset-action=open][data-preset-id="${CSS.escape(id)}"]`)?.focus({preventScroll:true});
          note('已载入「'+preset.name+'」。');
        }
      }
    }finally{
      controls.disabled=false;
      if(code==='confirm-rename'&&controls.isConnected&&!controls.contains(document.activeElement))
        controls.querySelector('#preset-rename,[data-preset-action=rename]').focus();
    }
  }
  async function click(button){
    if(busy)return;
    const {key,selection,available,choices}=state();
    const id=button.dataset.presetId,code=button.dataset.presetAction;
    const preset=available.find(p=>p.id===id),loadSelection={id,mode:selection.mode,sourceIds:selection.sourceIds};
    if(button.closest('.preset-detail-controls'))return clickDetail(button,preset,key,loadSelection);
    if(code==='open'){
      if(preset)return showDetail(preset,loadSelection);
      return;
    }
    busy=true;
    const panel=button.closest('[data-preset-panel]');
    for(const control of panel.querySelectorAll('button,input[type=checkbox]'))control.disabled=true;
    try{
      if(code==='save'){
        const config=readDraft(),name=nameInput(panel.querySelector('#preset-name'));
        await api('presets/save',{name,config});
        if(visible(key))document.querySelector('#preset-name').value='';
        await refresh();note('配置「'+name+'」已保存。');
      }else if(code==='check'){
        const report=await api('presets/preflight',selection);
        if(visible(key)){preview={key,report};render();}
      }else if(code==='submit'){
        if(!preview?.report.valid||preview.key!==key)throw new Error('请先检查所选配置。');
        const result=await api('presets/jobs',{...selection,token:preview.report.token});
        preview=null;choices.clear();
        await onCreated(result.jobs);
        note('已创建 '+result.jobs.length+' 个独立任务。');
      }
    }finally{
      busy=false;
      if(document.querySelector('[data-preset-panel]'))render();
    }
  }
  return {html,choose,click};
}
