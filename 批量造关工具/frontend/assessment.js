import {drawBoard} from './board-view.js';
const labels=['整体外轮廓','初始可见','塔布局','各层占位','揭牌结构'];
const quality=['美观','塔布局','层间结构','揭牌节奏','空间利用'];
export function assessor({api,esc,openHost,loadBoard}){
  const cache=new Map();
  let timer;
  function show(node,item){
    const first=item.matches[0];
    const parts=item.quality.parts.map((v,i)=>quality[i]+' '+(v??'无塔')).join(' · ');
    node.innerHTML=`<small title="${parts}">阵型质量 ${item.quality.total} 分</small>${first?`<button class="similar ${first.percent>=90?'high':''}">与 ${esc(first.name)} 相似 ${first.percent}%</button>`:''}${item.status?`<small>历史${esc(item.status)}</small>`:''}`;
    if(node.classList.contains('quality-detail')){
      const breakdown=document.createElement('div');
      breakdown.className='quality-parts';
      breakdown.innerHTML=item.quality.parts.map((v,i)=>`<span>${quality[i]} <strong>${v==null?'无塔':v+' 分'}</strong></span>`).join('');
      if(!first&&!item.status)node.insertAdjacentHTML('beforeend','<small>未找到相似度 ≥ 80% 的历史模板</small>');
      node.append(breakdown);
    }else{
      node.querySelector('small').textContent+=' · 美观 '+item.quality.parts[0]+' 分';
    }
    if(first)node.querySelector('button').onclick=()=>compare(node.dataset.assess,item.matches);
  }
  function paint(repo){
    clearTimeout(timer);
    timer=setTimeout(async()=>{
      const nodes=Array.from(document.querySelectorAll('[data-assess]'));
      const pending=[];
      for(const node of nodes){
        const cached=cache.get(node.dataset.assess);
        if(cached&&cached.repo===repo&&Date.now()-cached.time<60000)show(node,cached.item);
        else pending.push(node);
      }
      while(pending.length){
        const group=pending.splice(0,20).filter(n=>n.isConnected);
        if(!group.length)continue;
        try{
          const result=await api('assess',{ids:[...new Set(group.map(n=>n.dataset.assess))]});
          for(const node of group){
            const id=node.dataset.assess,item=result[id];
            if(!item)continue;
            if(cache.size>=100)cache.delete(cache.keys().next().value);
            cache.set(id,{repo,item,time:Date.now()});show(node,item);
          }
        }catch(e){for(const node of group){node.textContent='评估未完成';node.title=e.message;}}
      }
    },180);
  }
  async function compare(id,matches){
    const {host}=openHost('历史阵型对比');
    host.classList.add('version-dialog');
    const box=document.createElement('section');host.replaceChildren(box);
    let current;
    try{current=await loadBoard(id);}catch(e){box.textContent=e.message;return;}
    let i=0,layer=-1,diff=true;
    function render(){
      const m=matches[i],boards=[m.board,current];
      const max=Math.max(...boards.flatMap(b=>b.tiles.map(t=>t.z)));
      layer=Math.min(layer,max);
      box.innerHTML=`<div class="dialog-heading"><h2>历史阵型对比 · ${m.percent}%</h2><button data-action="close-board">关闭</button></div>
        <div class="version-controls"><select aria-label="历史模板">${matches.map((v,j)=>`<option value="${j}" ${i===j?'selected':''}>${esc(v.name)} · ${v.percent}%</option>`).join('')}</select>
        <select aria-label="同步切层"><option value="-1">全部层</option>${Array.from({length:max+1},(_,z)=>`<option value="${z}" ${layer===z?'selected':''}>第 ${z+1} 层</option>`).join('')}</select>
        <label class="check"><input type="checkbox" ${diff?'checked':''}>标出差异</label></div>
        <div class="compare-grid"><article>历史 · ${esc(m.name)}<canvas></canvas></article><article>当前 · ${esc(current.template_id)}<canvas></canvas></article></div>
        <div class="parts">${labels.map((label,j)=>`<small>${label} ${j===2&&m.noTowers?'无塔':m.parts[j]+'%'}</small>`).join('')}</div>`;
      const sets=boards.map(b=>b.tiles.map(t=>[t.x,t.y,t.z,b.towers.find(k=>k.x===t.x&&k.y===t.y)?.direction].join('/')));
      box.querySelectorAll('canvas').forEach((canvas,j)=>{
        const other=new Set(sets[1-j]);
        drawBoard(canvas,boards[j],{layer:layer<0?undefined:layer,onlyLayer:layer>=0,minPixelRatio:2,
          brushIndices:diff?new Set(sets[j].flatMap((key,k)=>other.has(key)?[]:[k])):null});
      });
      const [version,z]=box.querySelectorAll('select');
      version.onchange=()=>{i=+version.value;render();};
      z.onchange=()=>{layer=+z.value;render();};
      box.querySelector('input').onchange=()=>{diff=!diff;render();};
    }
    render();
  }
  return paint;
}
