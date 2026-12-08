/* One workspace owns the overview; each batch retains its complete workbench. */
(function(root,factory){const api=factory();if(typeof module==='object'&&module.exports)module.exports=api;else root.TowerBatchWorkspaces=api;})(typeof window==='object'?window:globalThis,function(){
  'use strict';
  const JOB=/^job-[0-9a-f]{32}$/,WORKSPACE=/^workspace-[0-9a-f]{32}$/;
  const terminal=new Set(['succeeded','partial_failed','failed','interrupted','cancelled']);
  const text=value=>String(value??'');
  const escape=value=>text(value).replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;').replaceAll("'",'&#039;');
  function splitCounts(total,count){
    if(!Number.isInteger(total)||!Number.isInteger(count)||total<1||count<1||count>total)throw new Error('子批次数须为1至模板数量之间的整数。');
    return Array.from({length:count},(_,i)=>Math.floor(total/count)+(i<total%count?1:0));
  }
  function resolveBatchCount(total,value,parallel){
    const count=value===''||value==='auto'?Math.min(total,Number(parallel)||1):Number(value);
    splitCounts(total,count);return count;
  }
  function embeddingContext(search){
    const query=new URLSearchParams(search),jobId=query.get('job_id')||'',workspaceId=query.get('workspace_id')||'';
    return {embedded:query.get('embedded')==='1'&&JOB.test(jobId)&&WORKSPACE.test(workspaceId),jobId,workspaceId,label:query.get('batch_label')||'当前批次'};
  }
  function frameUrl(jobId,workspaceId,label){
    if(!JOB.test(jobId)||!WORKSPACE.test(workspaceId))throw new Error('批次编号不合法。');
    return '/?'+new URLSearchParams({embedded:'1',job_id:jobId,workspace_id:workspaceId,batch_label:label}).toString();
  }
  function storageKey(context,key){return context.embedded?`tower-batch:${context.jobId}:${key}`:key;}
  function progressView(workspace){
    const completed=Math.max(0,Number(workspace.progress?.completed)||0),total=Math.max(0,Number(workspace.progress?.total)||0);
    const computing=workspace.preparation_status==='preparing'||['preparing','queued','running'].includes(workspace.status);
    const percent=total?Math.min(computing?99:100,Math.floor(completed/total*100)):0;
    return {completed,total,percent};
  }
  function acceptFrameEvent(event,origin,frames){
    if(event.origin!==origin||!event.data||!['tower-batch-state','tower-batch-created','tower-batch-settings','tower-batch-modal','tower-batch-layout'].includes(event.data.type))return null;
    for(const [jobId,frame] of frames)if(event.source===frame.contentWindow&&event.data.job_id===jobId)return jobId;
    return null;
  }
  function exportTaskResult(task){
    if(task.status==='running')return null;
    if(task.result)return task.result;
    throw Object.assign(new Error(task.error?.message||'导出未完成，请重新预览。'),{terminalExportFailure:true});
  }
  function mountEmbeddedLayout({document,window,context}){
    const root=document.querySelector('.app-shell');let pending=false,last=0;
    function measure(){
      if(pending)return;pending=true;
      window.requestAnimationFrame(()=>{
        pending=false;const height=Math.ceil(root.getBoundingClientRect().height);
        if(height>0&&height!==last){last=height;window.parent.postMessage({type:'tower-batch-layout',job_id:context.jobId,height},window.location.origin);}
      });
    }
    new window.ResizeObserver(measure).observe(root);
    window.addEventListener('message',event=>{
      if(event.origin===window.location.origin&&event.source===window.parent&&event.data?.type==='tower-batch-visibility'&&event.data.active)measure();
    });
    measure();return {measure};
  }
  function createController({document,window,request,onOpen=()=>{},notify=()=>{},openDialog,closeDialog,setDialogPending}){
    const node=id=>document.getElementById(id),frames=new Map(),modalOffsets=new Map(),scrollOffsets=new Map();
    const deliveryHelp=['export-directory-help','export-naming-help'].map(id=>[id,node(id).textContent]);
    let workspace=null,active='',timer=null,polling=null,epoch=0,execution={},operation=null,plan=null,stopping=false,zipBusy=false,exportBusy=false;
    const remember=(key,value)=>{try{value===null?window.localStorage.removeItem(key):window.localStorage.setItem(key,value);}catch(_){}};
    const remembered=key=>{try{return window.localStorage.getItem(key)||'';}catch(_){return '';}};
    function renderExecution(value){
      execution={...execution,...value};
      for(const select of document.querySelectorAll('[data-generation-concurrency]'))select.value=text(execution.generation_concurrency??'auto');
      for(const label of document.querySelectorAll('[data-execution-summary]'))label.textContent=`全工具共用 · 同时运行${execution.effective_concurrency||3}批，超出自动排队`;
      updateSplit(Number(node('workspace-batch-count-input').dataset.total)||0);
    }
    async function updateExecution(select){
      select.disabled=true;
      try{renderExecution(await request('/api/execution',{method:'PUT',json:{generation_concurrency:select.value==='auto'?'auto':Number(select.value)}}));notify('并行设置已更新；已运行批次继续完成。');}
      catch(error){renderExecution(execution);notify(`并行设置未保存：${error.message}`,'error');}
      finally{select.disabled=false;}
    }
    function setVisible(visible){
      const alreadyVisible=!node('batch-workspace').hidden;
      if(alreadyVisible===visible)return;
      node('batch-workspace').hidden=!visible;
      document.body.classList.toggle('has-batch-workspace',visible);
      for(const child of node('batch-workspace').parentElement.children){
        if(child===node('batch-workspace')||child===node('export-form')||child.classList.contains('flow-heading'))continue;
        if(visible){child.dataset.workspaceHidden=String(child.hidden);child.hidden=true;}
        else if(child.dataset.workspaceHidden!==undefined){child.hidden=child.dataset.workspaceHidden==='true';delete child.dataset.workspaceHidden;}
      }
      const actions=node('batch-workspace').parentElement.querySelector('.flow-heading .heading-actions');if(actions)actions.hidden=visible;
    }
    function activate(jobId,focus=false){
      if(!workspace?.jobs.some(row=>row.job_id===jobId))return;
      const switching=Boolean(active&&active!==jobId);
      if(switching)scrollOffsets.set(active,window.scrollY);
      active=jobId;remember(`tower-workspace-active:${workspace.workspace_id}`,jobId);
      for(const [id,frame] of frames){frame.hidden=id!==jobId;frame.contentWindow?.postMessage({type:'tower-batch-visibility',active:id===jobId},window.location.origin);}
      for(const button of node('batch-tabs').querySelectorAll('[data-batch-job]')){
        const selected=button.dataset.batchJob===jobId;button.setAttribute('aria-selected',String(selected));button.tabIndex=selected?0:-1;
        if(selected&&focus){button.focus({preventScroll:true});button.scrollIntoView({block:'nearest',inline:'nearest'});}
      }
      const row=workspace.jobs.find(row=>row.job_id===jobId);node('batch-frame-label').textContent=`当前查看：${row?.label||'本批'} · 勾选、置顶、居中、重跑、编辑和本批导出仅作用于此批`;
      if(switching)window.requestAnimationFrame(()=>window.scrollTo({top:scrollOffsets.get(jobId)||0,behavior:'instant'}));
      publishViewport();
    }
    function publishViewport(){
      const frame=frames.get(active);if(!frame||frame.hidden)return;
      const top=frame.getBoundingClientRect().top;
      frame.contentWindow?.postMessage({type:'tower-batch-viewport',top:Math.max(0,68-top),center:Math.max(0,window.innerHeight/2-top),bottom:Math.max(0,window.innerHeight-top)},window.location.origin);
    }
    function render(){
      if(!workspace)return;
      const progress=progressView(workspace),jobs=workspace.jobs||[];
      node('workspace-total-progress').value=progress.percent;
      node('workspace-total-percent').textContent=`${progress.percent}%`;
      node('workspace-total-count').textContent=`${progress.completed} / ${progress.total} 个模板已处理`;
      node('workspace-batch-count').textContent=`共${jobs.length}批`;
      node('workspace-total-status').textContent=workspace.preparation_status==='preparing'?'正在准备各批次…':workspace.preparation_error?.message||`${workspace.running_count||0}批运行中 · ${workspace.queued_count||0}批排队 · ${jobs.filter(row=>terminal.has(row.status)).length}批结束`;
      renderDeliveryControls();
      node('workspace-stop-all').disabled=stopping||!(workspace.preparation_status==='preparing'||jobs.some(row=>row.job_id&&!terminal.has(row.status)));
      node('workspace-stop-all').textContent=stopping?'正在终止全部批次…':'终止全部批次';
      const tabList=node('batch-tabs'),savedFocus=document.activeElement?.dataset?.batchJob;
      tabList.innerHTML=jobs.map((row,index)=>{
        const key=row.job_id||`preparing-${index}`,p=progressView(row),label=row.label||`第${index+1}批`;
        const status={queued:'排队中',running:'生成中',succeeded:'已完成',partial_failed:'部分成功',failed:'失败',interrupted:'已终止'}[row.status]||'准备中';
        return `<button type="button" class="batch-tab" role="tab" id="batch-tab-${escape(key)}" aria-controls="batch-frame-${escape(key)}" aria-selected="${row.job_id===active}" tabindex="${row.job_id===active?0:-1}" data-batch-job="${escape(row.job_id||'')}" ${row.job_id?'':'disabled'}><span class="batch-tab-heading"><strong>${escape(label)}</strong><span>${p.completed}/${p.total||row.input_count||0} · ${status}</span></span><progress max="100" value="${p.percent}" aria-label="${escape(label)}进度"></progress></button>`;
      }).join('');
      for(const row of jobs){
        if(!row.job_id||frames.has(row.job_id))continue;
        const frame=document.createElement('iframe');frame.id=`batch-frame-${row.job_id}`;frame.title=`${row.label}模板工作台`;frame.loading='lazy';
        frame.setAttribute('role','tabpanel');frame.setAttribute('aria-labelledby',`batch-tab-${row.job_id}`);frame.src=frameUrl(row.job_id,workspace.workspace_id,row.label);frame.hidden=true;frame.className='batch-frame';
        frame.addEventListener('load',()=>frame.contentWindow?.postMessage({type:'tower-batch-visibility',active:row.job_id===active},window.location.origin));
        node('batch-frames').append(frame);frames.set(row.job_id,frame);
      }
      node('workspace-preparing').hidden=jobs.some(row=>row.job_id);
      node('workspace-preparing').textContent=workspace.preparation_status==='failed'?`批次准备未完成：${workspace.preparation_error?.message||'请重新检查配置'}`:'正在准备批次，各批就绪后会自动显示。';
      if(!jobs.some(row=>row.job_id===active))active=jobs.find(row=>row.job_id)?.job_id||'';
      activate(active);
      if(savedFocus)tabList.querySelector(`[data-batch-job="${savedFocus}"]`)?.focus({preventScroll:true});
    }
    const pollDelay=()=>workspace?.preparation_status==='preparing'||workspace?.jobs.some(row=>!terminal.has(row.status))?2000:15000;
    async function refresh(){
      if(!workspace||polling===epoch)return;const id=workspace.workspace_id,version=epoch;polling=version;
      try{const [data,config]=await Promise.all([request(`/api/workspaces/${id}`),request('/api/execution')]);if(version!==epoch||workspace?.workspace_id!==id)return;workspace=data;renderExecution(config);render();}
      catch(error){if(version===epoch)node('workspace-total-status').textContent=`进度暂未更新：${error.message}，正在重试。`;}
      finally{if(polling===version)polling=null;if(version===epoch&&workspace)timer=window.setTimeout(refresh,pollDelay());}
    }
    async function load(id,data=null){
      if(!WORKSPACE.test(id))throw new Error('批次组编号不合法。');
      const version=++epoch;window.clearTimeout(timer);
      const loaded=data||await request(`/api/workspaces/${id}`);if(version!==epoch)return;
      if(workspace?.workspace_id!==id){for(const frame of frames.values())frame.remove();frames.clear();modalOffsets.clear();scrollOffsets.clear();active=remembered(`tower-workspace-active:${id}`);}
      workspace=loaded;
      remember('tower-current-workspace',id);onOpen(workspace);setVisible(true);render();timer=window.setTimeout(refresh,pollDelay());return workspace;
    }
    function leave(){epoch++;window.clearTimeout(timer);setVisible(false);remember('tower-current-workspace',null);workspace=null;active='';for(const frame of frames.values())frame.remove();frames.clear();modalOffsets.clear();scrollOffsets.clear();for(const [id,value] of deliveryHelp)node(id).textContent=value;for(const id of ['export-naming-rule','export-directory'])node(id).disabled=false;}
    async function stopAll(){
      if(!workspace||stopping)return;
      const id=workspace.workspace_id,version=epoch;stopping=true;render();
      try{
        const result=await request(`/api/workspaces/${id}/stop`,{method:'POST',json:{}});
        if(version!==epoch||workspace?.workspace_id!==id)return;
        workspace=result;
        notify(result.stop_errors?.length?`${result.stop_errors.length}批尚未确认停止，请重试；其他批次已收到终止请求。`:'已请求终止全部批次，已完成的模板保留。',result.stop_errors?.length?'error':undefined);
        for(const [jobId,frame] of frames)frame.contentWindow?.postMessage({type:'tower-batch-stopped',job_id:jobId},window.location.origin);
      }catch(error){notify(`终止全部批次未完成：${error.message}`,'error');}
      finally{stopping=false;if(version===epoch)render();}
    }
    async function create(options){
      const total=Number(node('workspace-batch-count-input').dataset.total)||1;
      const value=node('workspace-batch-count-input').value.trim();
      const count=resolveBatchCount(total,value,execution.effective_concurrency);
      const data=await request('/api/workspaces',{method:'POST',json:{...options,batch_count:value?count:'auto'}});
      return load(data.workspace_id,data);
    }
    function updateSplit(total){
      const input=node('workspace-batch-count-input');if(!input)return;input.dataset.total=String(total);input.max=String(Math.max(1,total));
      if(total&&input.value.trim()&&Number(input.value)>total)input.value=String(total);
      try{const counts=splitCounts(total,resolveBatchCount(total,input.value.trim(),execution.effective_concurrency));node('workspace-split-summary').textContent=`${total}个模板${input.value.trim()?'分为':'自动分为'}${counts.length}批 · 每批${Math.min(...counts)}${Math.min(...counts)===Math.max(...counts)?'':`–${Math.max(...counts)}`}个`;}
      catch(_){node('workspace-split-summary').textContent=total?'请填写有效的子批次数。':'导入模板后自动分批。';}
    }
    function writeProgress(data){
      const p=data.progress||data,total=Number(p.total??p.verification_total)||0,done=Number(p.completed??p.verified)||0;
      node('workspace-export-progress').hidden=false;node('workspace-export-progress').value=total?Math.min(data.status==='running'?99:100,Math.floor(done/total*100)):0;
      node('workspace-export-feedback').textContent=`${data.kind==='write'?'正在写入全部批次':'正在复核全部批次'}${total?` · ${done}/${total}`:'…'}`;
    }
    async function waitExport(op,payload){
      let data=payload,failures=0;
      while(data.task_id){
        op.task_id=data.task_id;op.snapshot=data;writeProgress(data);
        if(data.status!=='running')return exportTaskResult(data);
        await new Promise(resolve=>window.setTimeout(resolve,300));
        try{data=await request(`/api/workspaces/${op.workspaceId}/export`,{method:'POST',json:{action:'status',task_id:op.task_id}});failures=0;}
        catch(error){if(++failures>=3)throw error;}
      }
      return data;
    }
    function renderPlan(data){
      plan=data;node('workspace-export-progress').hidden=true;
      const rows=data.items||data.rows||[];
      node('workspace-export-list').innerHTML=rows.map(row=>`<div class="workspace-export-row"><div><strong>${escape(row.batch_label||row.job_label||'批次模板')} · ${escape(row.filename||row.template_id||row.source_template_id||row.original_filename||'模板')}</strong><p>${escape(row.reason||row.error?.message||row.message||(row.classification==='create'?'可写入新文件':'不导出此项'))}</p></div><span class="status-pill ${row.classification==='create'?'success':'neutral'}">${row.classification==='create'?'待写入':'已跳过'}</span></div>`).join('')||'<p class="empty-copy">暂无可导出的已验收模板。</p>';
      node('workspace-export-feedback').textContent=`已复核${rows.length}项。只导出各批已保存并通过验收的模板，不受单批勾选影响；未保存草稿不在此范围。${(data.warnings||[]).join('；')}`;
      const count=rows.filter(row=>row.classification==='create').length;
      node('workspace-export-confirm').disabled=!data.plan_id||!count;node('workspace-export-confirm').textContent=`确认写入 ${count} 个文件`;
    }
    function namingOptions(){
      const input=node('export-naming-rule');
      return input.dataset.edited==='true'?{naming_rule:input.value.trim()}:{};
    }
    function renderDeliveryControls(){
      if(!workspace)return;
      const unavailable=!(workspace.jobs||[]).some(row=>row.job_id);
      node('workspace-export-all').disabled=unavailable||exportBusy;
      node('preview-export-bottom-button').disabled=unavailable||exportBusy;
      node('preview-export-bottom-button').textContent='导出全部批次';
      for(const id of ['export-naming-rule','export-directory'])node(id).disabled=Boolean(operation);
      for(const id of ['workspace-download-all','download-zip-button']){
        node(id).disabled=unavailable||zipBusy;
        node(id).textContent=zipBusy?'正在打包全部批次…':'下载全部批次 ZIP';
      }
      node('export-directory-help').textContent='全部批次共用此导出目录。';
      node('export-naming-help').textContent='全部批次共用此命名规则。未修改时保留各模板名称；修改后同步改变导出和 ZIP 的文件名及内部 ID，保留阵型与微调。同名自动加 v2、v3，不覆盖已有文件。';
    }
    function invalidateDeliverySettings(){
      if(!workspace)return;
      if(!operation){plan=null;node('workspace-export-confirm').disabled=false;node('workspace-export-confirm').textContent='重新预览';node('workspace-export-list').innerHTML='';node('workspace-export-feedback').textContent='导出配置已修改，请重新预览后确认。';}
      node('export-status').textContent='配置已更新，待全批预览';
      renderDeliveryControls();
    }
    function previewAll(){
      if(!operation){plan=null;node('workspace-export-list').innerHTML='';node('workspace-export-directory').value=node('export-directory').value;}
      return exportAll();
    }
    async function exportAll(kind='preview'){
      if(!workspace||exportBusy)return;
      exportBusy=true;
      const dialog=node('workspace-export-dialog');openDialog(dialog);setDialogPending(dialog,true);node('workspace-export-directory').disabled=true;
      try{
        const id=workspace.workspace_id;
        if(!operation){
          const exportRoot=node('workspace-export-directory').value.trim();if(!exportRoot)throw new Error('请填写导出目录。');
          operation={workspaceId:id,request:kind==='write'?{action:'start',plan_id:plan.plan_id,confirmation_token:plan.confirmation_token,conflict_decisions:{}}:{action:'preview_start',request_id:window.crypto.randomUUID(),export_root:exportRoot,...namingOptions()}};
        }
        const op=operation;node('workspace-export-confirm').disabled=true;renderDeliveryControls();
        const start=op.task_id?op.snapshot:await request(`/api/workspaces/${op.workspaceId}/export`,{method:'POST',json:op.request});
        const result=await waitExport(op,start);operation=null;
        if(workspace?.workspace_id!==op.workspaceId){plan=null;return;}
        if(op.request.action==='start'){
          plan=null;node('workspace-export-progress').value=100;node('workspace-export-feedback').textContent=`全部批次导出已处理：${(result.items||[]).filter(row=>row.status==='exported').length}个文件写入，其他结果请查看下方明细。`;
          node('workspace-export-list').innerHTML=(result.items||[]).map(row=>`<div class="workspace-export-row"><div><strong>${escape(row.job_label||'批次模板')} · ${escape(row.filename||row.source_template_id||row.original_filename||'模板')}</strong><p>${escape(row.reason||row.error?.message||'')}</p></div><span>${escape({exported:'已写入',skipped:'已跳过',failed:'失败',blocked:'未导出'}[row.status]||'未导出')}</span></div>`).join('');
          node('workspace-export-confirm').disabled=true;refresh();
          for(const [jobId,frame] of frames)frame.contentWindow?.postMessage({type:'tower-batch-output-changed',job_id:jobId},window.location.origin);
        }else renderPlan(result);
      }catch(error){
        if(error.terminalExportFailure){operation=null;plan=null;}
        if(!operation?.task_id&&[400,403,404,409,429,503].includes(error.status))operation=null;
        node('workspace-export-feedback').textContent=`${operation?'操作结果尚未确认，请重查进度':'导出未完成'}：${error.message}`;
        node('workspace-export-confirm').disabled=false;node('workspace-export-confirm').textContent=operation?'重查导出进度':'重新预览';
      }finally{
        const confirmDisabled=node('workspace-export-confirm').disabled;
        setDialogPending(dialog,false);node('workspace-export-confirm').disabled=confirmDisabled;
        node('workspace-export-directory').disabled=Boolean(operation);
        exportBusy=false;
        renderDeliveryControls();
      }
    }
    async function downloadAll(){
      if(!workspace||zipBusy)return;zipBusy=true;renderDeliveryControls();
      try{const blob=await request(`/api/workspaces/${workspace.workspace_id}/download`,{method:'POST',json:namingOptions(),binary:true});const url=window.URL.createObjectURL(blob),link=document.createElement('a');link.href=url;link.download='全部批次新模板.zip';link.click();window.setTimeout(()=>window.URL.revokeObjectURL(url),1000);}
      catch(error){notify(`下载未完成：${error.message}`,'error');}finally{zipBusy=false;renderDeliveryControls();}
    }
    async function childMessage(event){
      const owner=acceptFrameEvent(event,window.location.origin,frames);if(!owner||!workspace)return;
      if(event.data.type==='tower-batch-created'){
        const created=event.data.new_job_id;if(!JOB.test(created))return;
        const id=workspace.workspace_id,version=epoch;
        try{const updated=await request(`/api/workspaces/${id}/jobs`,{method:'POST',json:{job_id:created}});if(version!==epoch||workspace?.workspace_id!==id)return;workspace=updated;render();activate(created,true);frames.get(owner)?.contentWindow.postMessage({type:'tower-batch-attached',new_job_id:created},window.location.origin);}
        catch(error){notify(`新批次已创建，加入标签页失败：${error.message}，可在运行记录中查看。`,'error');}
      }else if(event.data.type==='tower-batch-state'){
        if(event.data.revision!==workspace.jobs.find(row=>row.job_id===owner)?.revision)await refresh();
      }else if(event.data.type==='tower-batch-modal'){
        const frame=frames.get(owner);if(owner!==active||!frame)return;
        if(event.data.open){if(!modalOffsets.has(owner))modalOffsets.set(owner,{x:frame.contentWindow.scrollX,y:frame.contentWindow.scrollY,outerY:window.scrollY});frame.classList.add('is-modal');}
        else{frame.classList.remove('is-modal');const offset=modalOffsets.get(owner);modalOffsets.delete(owner);if(offset)window.requestAnimationFrame(()=>window.requestAnimationFrame(()=>{frame.contentWindow?.scrollTo(offset.x,offset.y);window.scrollTo({top:offset.outerY,behavior:'instant'});publishViewport();}));}
      }else if(event.data.type==='tower-batch-layout'){
        const height=event.data.height;
        if(Number.isFinite(height)&&height>0)frames.get(owner).style.setProperty('--batch-content-height',`${Math.ceil(height)}px`);
        publishViewport();
      }else if(event.data.type==='tower-batch-settings'){refresh();}
    }
    node('batch-tabs').addEventListener('click',event=>{const target=event.target.closest('[data-batch-job]');if(target?.dataset.batchJob)activate(target.dataset.batchJob,true);});
    node('batch-tabs').addEventListener('keydown',event=>{
      const tabs=[...node('batch-tabs').querySelectorAll('[data-batch-job]:not([disabled])')];let index=tabs.findIndex(tab=>tab.dataset.batchJob===active);
      if(!['ArrowLeft','ArrowRight','Home','End'].includes(event.key))return;event.preventDefault();index=event.key==='Home'?0:event.key==='End'?tabs.length-1:(index+(event.key==='ArrowRight'?1:-1)+tabs.length)%tabs.length;if(tabs[index])activate(tabs[index].dataset.batchJob,true);
    });
    for(const select of document.querySelectorAll('[data-generation-concurrency]'))select.addEventListener('change',()=>updateExecution(select));
    node('workspace-batch-count-input').addEventListener('input',()=>updateSplit(Number(node('workspace-batch-count-input').dataset.total)||0));
    node('workspace-export-all').addEventListener('click',previewAll);
    node('workspace-export-confirm').addEventListener('click',()=>exportAll(plan?'write':'preview'));
    node('workspace-export-directory').addEventListener('input',()=>{if(operation)return;node('export-directory').value=node('workspace-export-directory').value;invalidateDeliverySettings();});
    node('workspace-download-all').addEventListener('click',downloadAll);
    node('workspace-stop-all').addEventListener('click',stopAll);
    let viewportPending=false;
    window.addEventListener('scroll',()=>{if(viewportPending)return;viewportPending=true;window.requestAnimationFrame(()=>{viewportPending=false;publishViewport();});},{passive:true});
    window.addEventListener('resize',publishViewport);
    window.addEventListener('message',childMessage);
    return {create,load,leave,activate,updateSplit,renderExecution,renderDeliveryControls,invalidateDeliverySettings,previewAll,downloadAll,isOpen:()=>Boolean(workspace),
      async initialize(bootstrap,settings){renderExecution(bootstrap.execution);node('workspace-export-directory').value=settings.exportRoot||'';const id=remembered('tower-current-workspace');if(WORKSPACE.test(id))await load(id);},
      refresh,workspace:()=>workspace,
      async refreshHistory(){try{const data=await request('/api/workspaces');this.renderHistory(data.workspaces||[]);}catch(error){notify(`分批记录暂未更新：${error.message}`,'error');}},
      renderHistory(rows){const history=rows||[];node('workspace-history').hidden=!history.length;node('workspace-history-list').innerHTML=history.map(row=>`<button class="workspace-history-item" type="button" data-open-workspace="${escape(row.workspace_id)}"><strong>${escape(row.label||'批次组')} · ${row.jobs?.length||row.batch_count||0}批</strong><span>${progressView(row).completed}/${progressView(row).total} · 查看全部批次</span></button>`).join('');},
    };
  }
  return {splitCounts,resolveBatchCount,embeddingContext,frameUrl,storageKey,progressView,acceptFrameEvent,exportTaskResult,mountEmbeddedLayout,createController};
});
