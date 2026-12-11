/** Manage reusable named generation settings on the configuration page. */
export function createPresetPanel({api,esc,render,note,readDraft,context,applyDraft,onCreated,refresh}) {
  const selected=new Map();
  let preview=null,busy=false,editing=null;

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
    const rows=available.map(p=>{
      const rename=editing===p.id;
      return `<div class="preset-row"><label class="check"><input type="checkbox" data-preset-choice="${esc(p.id)}" ${choices.has(p.id)?'checked':''} ${busy?'disabled':''}><span>${esc(p.name)}</span></label>
        <div class="actions${rename?' preset-rename-actions':''}">${rename?`<input id="preset-rename" data-rename-id="${esc(p.id)}" aria-label="新的配置名称" maxlength="80" value="${esc(old?.querySelector('#preset-rename')?.dataset.renameId===p.id?oldValue('#preset-rename',p.name):p.name)}">${action('confirm-rename','保存名称',p.id)}${action('cancel-rename','取消',p.id,'inline-action')}`:
          action('load','载入',p.id,'inline-action')+action('rename','重命名',p.id,'inline-action')+action('delete','删除',p.id,'inline-action')}</div></div>`;
    }).join('');
    return `<section class="panel preset-panel" data-preset-panel="${esc(mode)}"><h3>自定义配置</h3>
      <div class="preset-toolbar"><label class="field">配置名称<input id="preset-name" maxlength="80" placeholder="例如：宽底低塔" value="${esc(oldValue('#preset-name'))}"></label>
      ${action('save','保存当前配置')}</div>
      ${rows?`<p class="hint">${mode==='C'?'每份勾选的配置将单独生成一个批次。':'每份勾选的配置将使用当前来源单独生成一个批次。单模板设置和锁牌只在相同来源模板生效。'}</p><div class="preset-list">${rows}</div>
        <div class="actions">${action('check',`检查所选配置（${selection.presetIds.length}）`,'','secondary',!selection.presetIds.length)}</div>${reportMarkup(preview?.report)}`:
        '<p class="hint">当前模式暂无已保存的配置。</p>'}</section>`;
  }

  function choose(el){
    const choices=state().choices;
    if(el.checked)choices.add(el.dataset.presetChoice);else choices.delete(el.dataset.presetChoice);
    preview=null;render();
  }
  function visible(key){
    return document.querySelector('[data-preset-panel]')&&state().key===key;
  }
  function nameInput(id){
    const field=document.querySelector(id),name=field.value.trim();
    if(!name){field.focus();throw new Error('请填写配置名称。');}
    return name;
  }
  async function click(button){
    if(busy)return;
    const {key,selection,available,choices}=state();
    const id=button.dataset.presetId,code=button.dataset.presetAction;
    if(code==='rename'||code==='cancel-rename'){
      editing=code==='rename'?id:null;
      render();
      if(editing)document.querySelector('#preset-rename')?.select();
      return;
    }
    if(code==='delete'&&!window.confirm('删除配置「'+available.find(p=>p.id===id).name+'」？已生成的任务会保留。'))return;
    busy=true;
    const panel=button.closest('[data-preset-panel]');
    for(const control of panel.querySelectorAll('button,input[type=checkbox]'))control.disabled=true;
    try{
      if(code==='save'){
        const config=readDraft(),name=nameInput('#preset-name');
        await api('presets/save',{name,config});
        if(visible(key))document.querySelector('#preset-name').value='';
        await refresh();note('配置「'+name+'」已保存。');
      }else if(code==='confirm-rename'){
        const name=nameInput('#preset-rename');
        await api('presets/rename',{id,name});
        editing=null;preview=null;await refresh();note('名称已改为「'+name+'」。');
      }else if(code==='delete'){
        await api('presets/delete',{id});
        choices.delete(id);
        if(preview?.key===key)preview=null;
        if(editing===id)editing=null;
        await refresh();note('已删除配置。');
      }else if(code==='load'){
        const body=await api('presets/load',{id,mode:selection.mode,sourceIds:selection.sourceIds});
        if(visible(key)){
          preview=null;applyDraft(body);
          note('已载入「'+available.find(p=>p.id===id).name+'」。');
        }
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
