export const profiles={auto:'自动分配',decrease:'金字塔型',increase:'倒金字塔型',hourglass:'沙漏型',column:'圆柱型',middle:'中厚型',wave:'波浪型',custom:'自定义'};
export function bars(values,title,show=true){
  if(!values.length)return '';
  const max=Math.max(...values,1);
  return `<div class="layer-chart"><small>${title} · 底层至顶层</small><div class="bars">${values.map((n,i)=>`<span>${show?n:''}<i style="height:${Math.max(1,42*n/max)}px"></i>${i+1}</span>`).join('')}</div></div>`;
}
export function chart(p){
  const fixed=k=>p.rules[k]?.mode==='fixed'?Number(p.rules[k].value):null;
  const count=fixed('layers'),n=Math.min(50,Math.max(1,count||4));
  const custom=p.layerTrend==='custom';
  const base=fixed('baseArea');
  const tower=fixed('towerCount')===0?0:fixed('towerTiles');
  const known=Number.isInteger(count)&&count>0&&count<=50&&fixed('a')!=null&&fixed('b')!=null&&tower!=null;
  const total=known?fixed('a')+fixed('b')-tower:n*12;
  const sizes=Array.from({length:n},(_,i)=>custom&&p.layerCounts?.[i]!=null?Number(p.layerCounts[i]):i===0&&base?base/4:null);
  const weights=sizes.map((v,i)=>{
    const x=i/Math.max(1,n-1);
    return v!=null?0:({hourglass:1+2*Math.abs(2*x-1),middle:3-2*Math.abs(2*x-1),wave:2+Math.sin(4*Math.PI*x),column:1,custom:1,increase:1+2*x}[p.layerTrend]??3-2*x);
  });
  const sum=weights.reduce((a,b)=>a+b,0),left=total-sizes.reduce((a,b)=>a+(b??1),0);
  if(known&&(left<0||(!sum&&left)))return '<small class="error-text">请核对非塔总张数和各层张数。</small>';
  const raw=weights.map(w=>Math.max(0,left)*w/(sum||1));
  const values=sizes.map((v,i)=>v??1+Math.floor(raw[i]));
  const order=raw.map((_,i)=>i).filter(i=>weights[i]).sort((a,b)=>raw[b]%1-raw[a]%1);
  order.slice(0,Math.max(0,total-values.reduce((a,b)=>a+b,0))).forEach(i=>values[i]++);
  const max=Math.max(...values,1);
  const title=known?'预计 '+total+' 张非塔牌':'分布示意';
  const levels=values.map((v,i)=>{
    const label='第 '+(i+1)+' 层'+(known?' · 预计 '+v+' 张':'');
    return `<span title="${label}" style="width:${Math.max(1,100*v/max)}%">${known&&n<=5&&v/max>=.2?v:''}</span>`;
  });
  return `<div class="layer-section" role="img" aria-label="${title}，底层至顶层${known?' '+values.join('、')+' 张':profiles[p.layerTrend]||profiles.auto}">
    <div class="section-axis">${n>1?'<span>顶层</span>':''}<span>底层</span></div>
    <div class="layer-stack" style="grid-template-rows:repeat(${n},1fr)">${levels.reverse().join('')}</div>
    <span class="section-total">${title}</span></div>`;
}
