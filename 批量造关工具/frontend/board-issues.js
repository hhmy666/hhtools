import {xyz} from './board-view.js';

// A shared coordinate is one stop. Each board keeps its own tile index for drawing.
export function boardIssueGroups(sides){
  const groups={fullyCovered:new Map(),floating:new Map()};
  for(const {view,board,state} of sides){
    for(const [index,t] of board.tiles.entries()){
      for(const [kind,points] of Object.entries(groups)){
        if(!state[index][kind])continue;
        const key=xyz(t);
        if(!points.has(key))points.set(key,{t,targets:[]});
        points.get(key).targets.push({view,b:board,index});
      }
    }
  }
  const byPosition=(a,b)=>a.t.z-b.t.z||a.t.y-b.t.y||a.t.x-b.t.x;
  return Object.fromEntries(Object.entries(groups).map(([kind,points])=>[kind,[...points.values()].sort(byPosition)]));
}

/** Build the shared location controls for the currently visible boards. */
export function renderIssueControls(host,groups,onLocate){
  host.classList.add('be-issues');
  host.replaceChildren();
  const status=document.createElement('span'),entries=[];
  status.className='be-located';
  status.setAttribute('role','status');

  for(const [kind,label] of [['fullyCovered','全遮盖'],['floating','悬空']]){
    const points=groups[kind],group=document.createElement('div'),cycle=document.createElement('button');
    group.className='be-issue-group';
    group.dataset.kind=kind;
    cycle.type='button';
    cycle.textContent='定位'+label+'（'+points.length+'）';
    cycle.disabled=!points.length;
    group.append(cycle);
    host.append(group);
    if(!points.length)continue;

    let next=0;
    const locations=document.createElement('details'),summary=document.createElement('summary'),list=document.createElement('div');
    summary.textContent='坐标';
    summary.setAttribute('aria-label',label+'坐标');
    list.className='be-issue-list';
    locations.append(summary,list);
    group.append(locations);
    for(const [position,{t,targets}] of points.entries()){
      const labels=[...new Set(targets.map(target=>target.view.label))].join(' / ');
      const entry=document.createElement('button');
      entry.type='button';
      entry.textContent=labels+' · ('+t.x+','+t.y+') · 第 '+(t.z+1)+' 层';
      entry.onclick=()=>{
        next=(position+1)%points.length;
        onLocate({kind,targets,t,status:label+' · '+labels+' · 第 '+(t.z+1)+' 层 ('+t.x+', '+t.y+') · '+(position+1)+' / '+points.length});
      };
      entries.push({entry,kind,targets});
      list.append(entry);
    }
    cycle.onclick=()=>list.children[next].click();
  }
  host.append(status);
  return selected=>{
    status.textContent=selected?.status||'';
    for(const {entry,kind,targets} of entries){
      entry.setAttribute('aria-pressed',String(selected?.kind===kind&&selected.targets===targets));
    }
  };
}
