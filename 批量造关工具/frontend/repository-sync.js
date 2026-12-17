export const syncDestinations = [
  {id:'template', label:'模板仓', setting:'repo'},
  {id:'tile', label:'Tile 仓（关卡编辑器）', setting:'tileRepo'}
];

const previewLabels = {create:'将新增', same:'内容相同，跳过', conflict:'同名冲突'};
const resultLabels = {created:'已新增', same:'相同已跳过', replaced:'已备份并替换', skipped:'冲突已跳过'};

export function createRepositorySync({api, esc, settings, selectionQuery, isUpdating, note}){
  let selection=null, revision=0, plan=null, receipt=null, error='', busy='', replace=false, expanded=true;
  const targets=()=>syncDestinations.filter(t=>settings()[t.setting]&&
    (selection??settings().defaultSyncTargets??[]).includes(t.id)).map(t=>t.id);
  const invalidate=(refreshNamesOnly=false)=>{
    if(refreshNamesOnly&&(receipt||busy==='sync-confirm'))return;
    revision++;
    plan=null;receipt=null;error='';replace=false;
  };
  function panel(){
    return `<details class="panel" id="sync-panel" ${expanded?'open':''}>
      <summary><h3 id="sync-title">同步到模板库</h3></summary>
      <div class="split-line sync-intro"><p class="hint">沿用上方勾选的模板和命名规则。同步到 Tile 仓后，可在关卡编辑器内验证模板。</p><button class="inline-action" data-nav="settings">配置目录</button></div>
      <div class="fields sync-targets">${syncDestinations.map(t=>`<label class="check"><input type="checkbox" data-sync-target="${t.id}" ${targets().includes(t.id)?'checked':''} ${!settings()[t.setting]?'disabled':''}>
        <span><strong>${t.label}</strong><small>${esc(settings()[t.setting]||'请在设置中选择目录')}</small></span></label>`).join('')}</div>
      <div id="sync-detail" aria-live="polite"></div>
      <div class="end-actions"><button class="primary" data-action="sync-preview" aria-haspopup="dialog" disabled>确认同步</button></div>
      <dialog id="sync-dialog" aria-label="同步预览"><div class="sync-content"></div>
        <div class="end-actions"><button class="secondary" data-action="cancel-sync">取消</button><button class="primary" data-action="sync-confirm">确认写入</button></div>
      </dialog>
    </details>`;
  }
  function details(){
    if(busy)return `<p class="hint">${busy==='sync-preview'?'正在比对目标文件…':'正在同步文件…'}</p>`;
    if(error)return `<p class="error-note">${esc(error)}</p>`;
    const rows=(receipt||plan)?.rows;
    if(!rows)return '';
    const labels=receipt?resultLabels:previewLabels;
    const counts=Object.entries(labels).map(([key,label])=>[label,rows.filter(r=>r.status===key).length])
      .filter(([,n])=>n).map(([label,n])=>`${label} ${n} 项`).join(' · ');
    const conflicts=!receipt&&rows.filter(r=>r.status==='conflict').length;
    return `<p class="sync-summary"><strong>${receipt?'同步结果':'同步预览'}</strong> · ${counts}</p>
      <div class="table-wrap sync-files"><table><thead><tr><th>模板文件</th><th>目标目录与路径</th><th>处理方式</th></tr></thead><tbody>
      ${rows.map(r=>`<tr data-sync-status="${esc(r.status)}"><td>${esc(r.name)}</td><td>${esc(syncDestinations.find(t=>t.id===r.target)?.label)}<small>${esc(r.path)}</small>
        ${r.backup?`<small>备份文件 · ${esc(r.backup)}</small>`:''}</td><td>${esc(labels[r.status])}</td></tr>`).join('')}</tbody></table></div>
      ${conflicts?`<label class="check sync-replace"><input type="checkbox" id="sync-replace" ${replace?'checked':''}><span>备份并替换这 ${conflicts} 个同名冲突文件<small>取消勾选会跳过冲突文件。</small></span></label>`:''}
      ${receipt?.warnings?.length?`<div class="error-note">${receipt.warnings.map(message=>`<p>${esc(message)}</p>`).join('')}</div>`:''}
      ${receipt?.folders?.length?`<div class="sync-folders">${receipt.folders.map(f=>`<button class="inline-action" data-action="open-sync-directory" data-target="${esc(f.target)}" data-token="${esc(f.token)}">打开${esc(syncDestinations.find(t=>t.id===f.target)?.label)}目录</button>`).join('')}</div>`:''}`;
  }
  function paint(){
    const host=document.getElementById('sync-panel');
    if(!host)return;
    const detail=host.querySelector('#sync-detail'),detailState=busy||error||receipt||plan;
    if(detail.renderedState!==detailState){
      const dialog=host.querySelector('#sync-dialog');
      if(plan&&!busy){
        detail.replaceChildren();
        dialog.querySelector('.sync-content').innerHTML=details();
        dialog.oncancel=()=>{plan=null;replace=false;};
        if(!dialog.open)dialog.showModal();
      }else{
        if(dialog.open)dialog.close();
        dialog.querySelector('.sync-content').replaceChildren();
        detail.innerHTML=details();
      }
      detail.renderedState=detailState;
    }
    const canPreview=Boolean(!busy&&targets().length&&selectionQuery().ids.length&&!isUpdating());
    host.querySelector('[data-action="sync-preview"]').disabled=!canPreview;
    host.querySelector('[data-action="sync-confirm"]').disabled=!canPreview||!plan;
  }
  function setTargets(values){
    selection=values;invalidate();
  }
  async function submit(action){
    const confirm=action==='sync-confirm';
    const query=selectionQuery(),selected=targets();
    if(busy||!query.ids.length||!selected.length||isUpdating()||(confirm&&!plan))return;
    const body={...query,targets:selected};
    if(confirm)Object.assign(body,{token:plan.token,replace});
    invalidate();
    const start=revision;
    busy=action;paint();
    try{
      const result=await api(action,body);
      if(start===revision){
        if(confirm)receipt=result;
        else plan=result;
      }else if(confirm)note(`同步已完成，新增 ${result.created} 项，替换 ${result.replaced} 项，跳过 ${result.same+result.skipped} 项。`);
    }catch(err){
      if(start===revision)error=err.message;
      else if(confirm)note(err.message,true);
    }finally{busy='';paint();}
  }
  return {panel,paint,invalidate,setTargets,submit,
    selection:()=>selection,
    setExpanded:value=>{expanded=value;},
    setReplace:value=>{replace=value;},
    changeTarget(id,checked){
      const selected=new Set(targets());
      if(checked)selected.add(id);else selected.delete(id);
      setTargets([...selected]);paint();
    }
  };
}
