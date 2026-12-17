export function writeLevels({api,esc,openHost,query,names,plans,levels}){
  const {host}=openHost('写入关卡配置');
  host.classList.add('workshop');
  const box=document.createElement('section');host.replaceChildren(box);
  const $=s=>box.querySelector(s);
  box.innerHTML=`<div class="dialog-heading"><h2>写入关卡配置</h2><div class="actions"><button class="secondary" data-action="close-board">关闭</button></div></div>
    <div class="run-row write-options"><label>写入方式<select><option value="add">批量新增</option><option value="replace">替换已有配置</option><option value="params">仅修改副本参数</option></select></label>
    <label>批量描述<input id="des" value="{生成方式}-{原模板ID}"></label><button class="secondary" id="fill">填充描述</button></div>
    <div class="table-wrap"><table><thead><tr><th>模板</th><th>LevelId</th><th>描述</th><th title="十档参数中已有模拟结果的副本数">已模拟副本数</th></tr></thead><tbody>${query.ids.map((id,i)=>`<tr>
      <td>${esc(names[i])}</td><td><input aria-label="LevelId ${i+1}" value="${esc(query.library&&levels[i]||names[i])}"></td>
      <td><input aria-label="描述 ${i+1}" value="{生成方式}-{原模板ID}"></td>
      <td>${plans[i].invalid?esc(plans[i].invalid):plans[i].rows.filter(r=>r.result).length+' / 10'}</td></tr>`).join('')}</tbody></table></div>
    <div class="end-actions"><button class="secondary" id="preview-level">预览修改</button></div>
    <p role="status">仅写入本地 config_level.csv，写入前自动备份。</p><div id="diff"></div>`;
  const rows=[...box.querySelectorAll('tbody tr')].map(tr=>tr.querySelectorAll('input'));
  const invalidate=()=>{$('#diff').replaceChildren();};
  box.oninput=invalidate;
  $('select').onchange=()=>{
    invalidate();const params=$('select').value==='params';
    $('#des').disabled=$('#fill').disabled=params;
    rows.forEach(([,des])=>des.disabled=params);
  };
  if(query.library&&levels.every(Boolean)){$('select').value='params';$('select').onchange();}
  $('#fill').onclick=()=>{invalidate();rows.forEach(([,des])=>des.value=$('#des').value);};
  async function run(fn){
    const status=$('[role=status]');
    status.classList.remove('problem');status.textContent='核对本地配置…';
    const controls=[...box.querySelectorAll('input:enabled,select:enabled,button:enabled:not([data-action])')];
    controls.forEach(el=>el.disabled=true);
    try{status.textContent=await fn();}catch(e){invalidate();status.textContent=e.message;status.classList.add('problem');}
    finally{controls.forEach(el=>el.disabled=false);}
  }
  $('#preview-level').onclick=()=>run(async()=>{
    invalidate();
    const body={query,action:$('select').value,rows:rows.map(([level,des],i)=>({
      id:query.ids[i],level:level.value.trim(),des:des.value,invalid:plans[i].invalid,codes:plans[i].rows?.map(row=>row.code)}))};
    const result=await api('level-preview',body);
    const skipped=result.errors.map(({index,reason})=>`<p class="problem">跳过 ${esc(names[index])} · ${esc(reason)}</p>`).join('');
    $('#diff').innerHTML=skipped;
    if(result.unchanged)return '其余有效配置与当前表格一致。';
    $('#diff').innerHTML+=result.changes.map(({old,new:value},i)=>`<details ${!i?'open':''}><summary>${esc(value.LevelId)} · ${esc(value.TemplateId)}</summary>
      <div class="table-wrap"><table><thead><tr><th>字段</th><th>原值</th><th>新值</th></tr></thead><tbody>
      ${Object.keys(value).map(k=>`<tr class="${value[k]!==old[k]?'changed':''}"><td>${esc(k)}</td><td>${esc(old[k]||'—')}</td><td>${esc(value[k]||'—')}</td></tr>`).join('')}</tbody></table></div></details>`).join('')+
      '<div class="end-actions"><button class="primary" id="apply-level">确认写入 '+result.changes.length+' 关</button></div>';
    $('#apply-level').onclick=()=>run(async()=>{
      const done=await api('level-apply',{...body,token:result.token});
      invalidate();return '已写入并回读校验 · 备份 '+done.backup+' '+done.warnings.join(' ');
    });
    return result.path;
  });
}
