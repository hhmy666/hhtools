const positions = [
  ['topLeft','左上'],['top','上'],['topRight','右上'],
  ['left','左'],['center','中'],['right','右'],
  ['bottomLeft','左下'],['bottom','下'],['bottomRight','右下']
];
const layouts = {row:'横向并排',column:'纵向并排',corners:'四角',sides:'上下左右'};
export const layoutWords = {...Object.fromEntries(positions),...layouts,ring:'外围一圈',groups:'分散成 N 组'};
const halfNames = {top:'上半区',bottom:'下半区',left:'左半区',right:'右半区'};
export const directionNames = ['向上','向左','向下','向右'];
export const centerOnly = regions=>regions?.length===1 && regions[0]==='center';
export function regionText(regions){
  if(!regions?.length || (regions.length===1 && regions[0]==='auto'))return '自动选择';
  if(regions.length===1)return halfNames[regions[0]]||layoutWords[regions[0]];
  return regions.map(k=>layoutWords[k]).join('、');
}
export function countFields(p){
  const n=Number(p.groupCount);
  if(!Number.isInteger(n)||n<2||n>7)return [];
  let points;
  if(p.groupLayout==='corners')points=[[-1,-1],[1,-1],[-1,1],[1,1]];
  else if(p.groupLayout==='sides')points=[[0,-1],[-1,0],[1,0],[0,1]];
  else points=Array.from({length:n},(_,i)=>p.groupLayout==='column'?[0,i*2-n+1]:[i*2-n+1,0]);
  const labels=p.groupLayout==='corners'?['左上','右上','左下','右下']:p.groupLayout==='sides'?['上','左','右','下']:points.map((_,i)=>'第 '+(i+1)+' 组');
  const used=new Set(),fields=[];
  points.forEach(([x,y],i)=>{
    if(used.has(i))return;
    const rx=['x','center'].includes(p.symmetry)?-x:x, ry=['y','center'].includes(p.symmetry)?-y:y;
    const partner=points.findIndex(([a,b])=>a===rx&&b===ry);
    const indices=p.symmetry==='both'?points.flatMap(([u,v],j)=>Math.abs(u)===Math.abs(x)&&Math.abs(v)===Math.abs(y)?[j]:[]):partner===i||partner<0?[i]:[i,partner];
    indices.forEach(j=>used.add(j));
    fields.push({indices,label:indices.map(j=>labels[j]).join('、')+(indices.length>1?' 各':'')});
  });
  return fields;
}
const shapes = [['auto','自动'],['wide','宽底'],['waist','收腰'],['step','阶梯'],['wings','分翼']];
const outlines = {
  wide:['..#####..','#########','#########','#########','..#####..'],
  waist:['.#######.','..#####..','...###...','..#####..','.#######.'],
  step:['...###...','..#####..','.#######.','..#####..','...###...'],
  wings:['.##...##.','####.####','#########','####.####','.##...##.']
};
function shapeIcon(id){
  if(id==='auto')return '<svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M2 5h3c6 0 7 14 13 14h4m-3-3 3 3-3 3M2 19h3q3 0 5-4m4-6q2-4 4-4h4m-3-3 3 3-3 3"/></svg>';
  const cells=outlines[id].flatMap((row,y)=>[...row].map((cell,x)=>cell==='#'?`<rect x="${x*6}" y="${y*6}" width="5" height="5" rx="1"/>`:''));
  return `<svg viewBox="0 0 53 29" aria-hidden="true" fill="currentColor">${cells.join('')}</svg>`;
}
export function shapePicker(value){
  return `<div class="shape-picker" role="radiogroup" aria-labelledby="shape-label"><span id="shape-label">外轮廓风格</span><div>${shapes.map(([id,label])=>
    `<label><input type="radio" name="shape" data-option="shape" value="${id}" ${id===value?'checked':''}>${shapeIcon(id)}${label}</label>`).join('')}</div></div>`;
}
export function layoutFields(p,sel,num,esc,baseArea,lockTowers,fixedTowers=false){
  const groups=p.normalStyle==='groups',fixed=['corners','sides'].includes(p.groupLayout);
  const regions=p.towerRegions||[],legacy=p.legacyTowerRegion;
  const center=regions.includes('center'),onlyCenter=centerOnly(regions);
  const inherit=p.centerTowerDirection==='inherit';
  const directions=directionNames.map((name,i)=>[String(i),name]);
  const directionSelect=(key,label,initial='自动选择')=>sel(key,label,[['',initial],...directions]);
  const centerChoices=[['','自动选择'],...directions];
  if(inherit)centerChoices.push(['inherit','沿用原配置（'+(directionNames[p.towerDirection]??'自动选择')+'）']);
  const regionGrid=`<div class="region-grid">${positions.map(([k,label])=>`<button type="button" data-region="${k}" aria-pressed="${regions.includes(k)}">${label}</button>`).join('')}</div>`;
  const reset=`<button class="inline-action" type="button" data-region="auto">自动选择</button>`;
  const regionsField=fixedTowers?'':
    `<div class="region-row" role="group" aria-labelledby="region-label"><div><span id="region-label">塔生成区域</span>${reset}</div>
      <div>${regionGrid}${legacy?`<small>历史方案 · 代表塔区域 ${regionText([legacy])}</small>`:''}</div></div>`;
  const towerFields=`<div class="fields">
    ${fixedTowers?'':onlyCenter&&!legacy?sel('centerTowerDirection','中心塔展开方向',centerChoices):
      center&&!legacy?directionSelect('towerDirection','外围塔展开方向','自动镜像'):
      directionSelect('towerDirection','塔展开方向')}
    ${sel('normalStyle','非塔区域风格',[['auto','自动选择'],['ring','外围一圈'],['groups','分散成 N 组']])}
    </div>
    ${!fixedTowers && !legacy && center && !onlyCenter?sel('centerTowerDirection','中心塔展开方向',centerChoices):''}
    ${baseArea}
    ${!fixedTowers&&(!legacy&&!onlyCenter||lockTowers)?`<div class="tower-options">
      <div class="tower-checks">
      ${!legacy&&!onlyCenter?`<label class="check"><input type="checkbox" id="tower-outside-normal" ${p.towerOutsideNormal?'checked':''}>沿非塔外圈摆塔</label>`:''}
      ${lockTowers}</div>
    </div>`:''}`;
  return `${regionsField}${towerFields}
    ${groups?sel('groupLayout','摆放方式',Object.entries(layouts)):''}
    ${groups?`<div class="fields">${fixed?'<div class="field">组数<strong>4 组</strong></div>':num('groupCount','组数','3','min="2" max="7" step="1" required')}
    ${sel('groupBudget','各组牌量',[['auto','自动分配'],['fixed','指定每组张数']])}</div>
    ${p.groupBudget==='fixed'?`<div class="fields group-counts">${countFields(p).map(({indices,label})=>`<label class="field">${label}（张）<input type="number" min="2" required step="1" data-group-tiles="${indices.join(',')}" value="${esc(p.groupTiles?.[indices[0]]??'')}"></label>`).join('')}</div>`:''}`:''}`;
}
