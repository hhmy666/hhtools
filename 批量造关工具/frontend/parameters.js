import {CustomRandom} from './level-gen.js';

export const sessions=new Map();
export const cap=n=>Math.min(19,Math.floor(n/3));
const amountsFor=board=>[-10,-11].map(id=>board.tiles.filter(t=>t.tile_id===id).length);
export function limits(board){
  return amountsFor(board).map(cap);
}
export function defaults(board){
  const [a,b]=limits(board);
  return [Math.min(8,a),0,100,Math.min(4,b)].join('|');
}
export function effectiveCode(code,counts){
  if(!/^\d+\|\d+\|\d+\|\d+$/.test(code))return code;
  const fields=code.split('|');
  if(fields.some(v=>Number(v)>2147483647))return code;
  fields[0]=Math.min(+fields[0],cap(counts.a));
  fields[3]=Math.min(+fields[3],cap(counts.b));
  return fields.join('|');
}
export function parseCode(board,text){
  if(!/^\d+\|\d+\|\d+\|\d+$/.test(text))throw Error('请按 A|Seed|幸运值|B 输入四个整数。');
  const amounts=amountsFor(board);
  const [a,seed,lucky,b]=effectiveCode(text,{a:amounts[0],b:amounts[1]}).split('|').map(Number);
  amounts.forEach((n,i)=>{
    const label=i?'B':'A',limit=cap(n),v=i?b:a;
    if(n%3)throw Error(label+' 有 '+n+' 张，无法三张成组，请检查模板。');
    if(n&&(v<1||v>limit))throw Error(label+' 有 '+n+' 张，图案种类应为 1–'+limit+'。');
  });
  if(seed>2147483647||lucky>2147483647)throw Error('种子和幸运值不能超过 2147483647。');
  return {a,seed,lucky,b};
}
export function parameters(host,board,id,options){
  const [ma,mb]=limits(board),old=sessions.get(id);
  const fields=['A 种类','种子','幸运值','B 种类'];
  host.innerHTML=`<div class="param-grid"><label>副本参数<input data-code></label>
    ${fields.map((f,i)=>`<label>${f}<input data-field type="number" min="${+(i===0?!!ma:i===3?!!mb:false)}" max="${[ma,2147483647,2147483647,mb][i]}"></label>`).join('')}
    <label>关位<input data-level type="number" min="1" max="10000"></label>
    <label>幸运值策略<select>${Object.keys(options.strategies).map(n=>`<option value="${n}">策略 ${n}</option>`).join('')}</select></label>
    <button type="button" class="secondary">恢复默认</button></div><details><summary>策略详情 · ${options.builtin?'内置示例':'本地 CSV'} · A 上限 ${ma} / B 上限 ${mb}</summary><small></small></details>`;
  const code=host.querySelector('[data-code]'),fieldsUI=[...host.querySelectorAll('[data-field]')];
  const level=host.querySelector('[data-level]'),strategy=host.querySelector('select');
  const describe=()=>{
    const s=options.strategies[strategy.value];
    host.querySelector('small').textContent=s?'进度 '+s.progress.join(' / ')+' · 背包已占格数 '+s.bag.join(' / ')+(options.enabled?'':' · 已关闭塔帮助'):'未找到该策略';
  };
  strategy.onchange=describe;
  code.oninput=()=>{const parts=code.value.split('|');fieldsUI.forEach((f,i)=>f.value=parts[i]??'');};
  fieldsUI.forEach(f=>f.oninput=()=>code.value=fieldsUI.map(f=>f.value).join('|'));
  function set(text=defaults(board),position=300,rule=1){
    code.value=text;code.oninput();level.value=position;strategy.value=rule;describe();
  }
  set(old?.code,old?.level,old?.strategy);
  host.querySelector('button').onclick=()=>set();
  return {set,read(){
    const dup=parseCode(board,code.value);
    code.value=[dup.a,dup.seed,dup.lucky,dup.b].join('|');code.oninput();
    if(!level.value||!Number.isInteger(+level.value)||+level.value<1||+level.value>10000||!strategy.value)throw Error('请选择有效策略并填写关位 1–10000。');
    const config={code:code.value,level:+level.value,strategy:+strategy.value};
    if(id)sessions.set(id,config);
    const pool=options.pools.filter(p=>p.start<=config.level).at(-1);
    return {...config,dup,pool,rule:options.enabled?options.strategies[strategy.value]:null,hidden:options.hidden};
  }};
}

export function towerLuck({dup,rule,hidden}){
  const rng=new CustomRandom();
  rng.setSeed(1611232022+dup.seed);
  return (tiles,state,index,bag,stage,total)=>{
    const tower=state[index].tower;
    if(!tower||!rule)return;
    const covered=tiles.filter((_,i)=>!state[i].open&&state[i].tower).reverse();
    const next=covered.find(t=>t.x===tower.x&&t.y===tower.y);
    if(!next)return;
    if(hidden===2)covered.push(...tiles.filter((_,i)=>!state[i].tower&&state[i].covered===4).reverse());
    const pct=Math.floor((total-tiles.length-bag.length-stage.length)*100/total);
    const progress=rule.progress[Math.min(rule.progress.length-1,Math.floor(pct/Math.floor(100/rule.progress.length)))];
    const help=rng.getRandom(100)<=Math.floor(progress*(rule.bag[bag.length]??100)*dup.lucky/10000);
    const visible=tiles.filter((_,i)=>state[i].open&&state[i].tower!==tower).concat(stage);
    const count=t=>bag.filter(b=>b.face===t.face).length;
    const held=t=>count(t)+Number(help&&count(t)>0&&tiles[index].face===t.face);
    const seen=t=>visible.filter(v=>v.face===t.face).length;
    const target=help?(covered.find(t=>held(t)===2)||covered.find(t=>held(t)+seen(t)>=2)):
      (covered.find(t=>!count(t)&&!seen(t))||covered.find(t=>!count(t)));
    if(target)[next.face,target.face]=[target.face,next.face];
  };
}
