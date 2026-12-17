import {cap,effectiveCode} from './parameters.js';

const seq=Array.from({length:10},(_,i)=>i);
const parts=code=>code.split('|').map(Number);
const clamp=(v,lo,hi)=>Math.max(lo,Math.min(v,hi));
const validCode=c=>/^\d+\|\d+\|\d+\|\d+$/.test(c);
const bounded=(n,v,min)=>clamp(v,Math.min(min,cap(n)),cap(n));
const pair=c=>[parts(c)[0],parts(c)[3]];

// First-copy medians in 12-tile bands. Rows split by towers and non-A/B tiles.
const bands=[
  [[8,8,8,8,9,10,11,13,15,14,15,14,13,13,13,15,13,13],[4,4,4,4,5,10,10]],
  [[8,8,8,8,8,9,9,9,11,11,11],[4,4,6,6,6,6,6,4]],
  [[5,5,5,8,11,11,10,11,12,12,13],[3,4,6,6,7]],
  [[8,8,8,8,9,8,8,9,10,9,10,9],[4,4,6,6,6]]
];
function recommend({counts:m,sourceCounts:s,original}){
  const group=bands[2*Number(m.towers>0)+Number(m.other>0)];
  const typical=(n,k)=>group[k][Math.min(group[k].length-1,Math.floor((n+5)/12))];
  const known=s&&original?.length===10&&original.every(validCode);
  const old=known?original.map(parts):null;
  const scale=(key,index,base,min)=>{
    const n=m[key];
    return bounded(n,known&&s[key]&&old[0][index]?Math.round(old[0][index]*n/s[key]):base,min);
  };
  const a=scale('a',0,typical(m.a,0),4);
  const b=scale('b',3,known&&!s.b&&m.a?Math.ceil(m.b*a/m.a)-1:typical(m.b,1),3);
  const shift=(i,j,start)=>start+old[i][j]-old[0][j];
  return seq.map(i=>{
    let x,y;
    if(known){
      x=shift(i,0,a);
      y=shift(i,3,b);
      if(m.b!==s.b&&i>=3)y=Math.min(y,shift(2,3,b)-Math.floor((i-1)/2));
    }else{
      x=a-Math.floor(i/2);
      y=b-Math.max(0,Math.floor((i-1)/2));
    }
    return [bounded(m.a,x,4),old?.[i][1]??0,old?.[i][2]??100,bounded(m.b,y,3)].join('|');
  });
}
function validatePlan(codes,m,original){
  codes=codes.map(c=>effectiveCode(c,m));
  original=original?.map(c=>effectiveCode(c,m));
  let last;
  codes.forEach((code,i)=>{
    if(code==null)return;
    const fail=reason=>{throw Error(`副本${i+1} · ${reason}`);};
    if(!validCode(code)||parts(code).some(v=>v>2147483647))fail('请按 A|种子|幸运值|B 填写非负整数');
    pair(code).forEach((v,k)=>{
      const label=k?'B':'A',n=k?m.b:m.a,max=cap(n);
      if(n%3)fail(`${label} 有 ${n} 张，无法三张成组，请检查模板`);
      if(n&&v<1)fail(`${label} 有 ${n} 张，请填写 1–${max} 种`);
      if(last!=null&&v>pair(codes[last])[k]&&!(original&&original[i]&&original[last]&&
        v===pair(original[i])[k]&&pair(codes[last])[k]===pair(original[last])[k]))
        fail(`${label} 高于副本${last+1}，请修改参数或解除基准`);
    });
    last=i;
  });
}
function expand(plan,index,code,rule,bounds,from,to,original=null){
  const anchors=seq.filter(i=>plan[i].locked||i===index);
  const anchor=i=>i===index?code:plan[i].code;
  if(plan[index].locked&&code!==plan[index].code)throw Error('请先解锁基准副本。');
  if(rule==='original'&&!original?.every(validCode))throw Error('请先载入有效的原关卡参数。');
  return plan.map((row,i)=>{
    if(row.locked||i<from||i>to)return row.code;
    if(i===index)return code;
    const left=anchors.filter(n=>n<i).at(-1),right=anchors.find(n=>n>i);
    const start=left??right,dir=left==null?-1:1;
    const values=parts(anchor(start));
    for(const [j,key] of [0,3].entries()){
      const [min,max]=bounds[j];
      let value=values[key];
      const custom=Array.isArray(rule)?rule[j]:null;
      if(left!=null&&right!=null){
        const end=pair(anchor(right))[j];
        if(end>value&&!(original&&pair(original[right])[j]===end&&pair(original[left])[j]===value))
          throw Error(`副本${right+1} 的 ${j?'B':'A'} 高于副本${left+1}，请检查锁定值。`);
        value=Math.round(value+(end-value)*(i-left)/(right-left));
      }else if(rule==='original'){
        value+=parts(original[i])[key]-parts(original[start])[key];
      }else if(custom){
        const {first,step,delta}=custom;
        const decrements=n=>Math.max(0,Math.floor((n+1-first)/step)+1);
        value-=(decrements(i)-decrements(start))*delta;
      }else if(rule!=='same'){
        const step=rule==='early'?2:+rule;
        const first=dir<0?1:rule==='early'?1:Math.max(1,2-start);
        value-=dir*Math.max(0,1+Math.floor((Math.abs(i-start)-first-j)/step));
      }
      values[key]=clamp(value,Math.max(min,Math.min(max,custom?.floor??(j?3:4),dir>0?pair(anchor(start))[j]:max)),max);
    }
    return values.join('|');
  });
}
function parsePaste(input,goals,slots,m){
  const tokens=input.trim().normalize('NFKC').split(/[\s,、;；]+/).filter(Boolean);
  if(!tokens.length||tokens.length>500)throw Error('请粘贴参数或消耗。');
  let uncertain=false;
  function splitGoals(s){
    if(!/^\d{6,50}$/.test(s)||slots<2)return [s];
    let paths=[{v:[],at:0,score:0}];
    const candidates=[];
    for(let i=0;i<slots;i++){
      const next=[];
      for(const path of paths){
        for(let n=1;n<=6;n++){
          const chunk=s.slice(path.at,path.at+n);
          if(chunk.length!==n||chunk[0]==='0')continue;
          const prev=path.v.at(-1),diff=prev?Math.abs(Math.log(+chunk/prev)):0;
          next.push({v:[...path.v,chunk],at:path.at+n,score:path.score+diff+(prev&&+chunk>prev?4:0)+Math.max(0,3-n)});
        }
      }
      paths=next.sort((a,b)=>a.score-b.score).slice(0,400);
      candidates.push(...paths.filter(p=>p.at===s.length&&p.v.length>1).map(p=>({...p,score:p.score+p.v.reduce((n,k)=>n+Math.max(0,k.length-4)*2,0)})));
    }
    const found=candidates.sort((a,b)=>a.score-b.score)[0];
    if(!found)return [s];
    uncertain=true;
    return found.v;
  }
  function splitCodes(s){
    const p=s.split('|');
    if(p.length===4)return [s];
    if(p.length%3!==1||p.length<7)throw Error('参数格式应为 A|种子|幸运值|B');
    const values=[];
    for(let i=3;i<p.length-1;i+=3){
      const cuts=[];
      for(let j=1;j<p[i].length;j++){
        const b=p[i].slice(0,j),a=p[i].slice(j);
        if(+a>=Number(m.a>0)&&+b>=Number(m.b>0)&&+a<=2147483647&&+b<=2147483647)cuts.push([b,a]);
      }
      if(!cuts.length)throw Error('无法分开相邻参数，请在两组之间加空格。');
      const excess=([b,a])=>Math.max(0,+b-cap(m.b))+Math.max(0,+a-cap(m.a));
      cuts.sort((x,y)=>excess(x)-excess(y));
      uncertain=true;
      values.push(p[i-3],p[i-2],p[i-1],cuts[0][0]);
      p[i]=cuts[0][1];
    }
    values.push(...p.slice(-4));
    return Array.from({length:values.length/4},(_,i)=>values.slice(i*4,i*4+4).join('|'));
  }
  const values=goals?(tokens.length===1?splitGoals(tokens[0]):tokens):tokens.flatMap(splitCodes);
  if(values.some(v=>goals?!/^[1-9]\d*$/.test(v):!validCode(v)))throw Error('请核对粘贴的数字和分隔符。');
  return {values,uncertain};
}
function targets(current,first,last,gaps,shape='linear'){
  const output=current.slice();
  if(first)output[0]=+first;
  if(last)output[9]=+last;
  const steps=gaps.trim()?gaps.trim().split(/[\s,，、]+/).map(Number):[];
  if(steps.length>9||steps.some(n=>!Number.isInteger(n)||n<0))throw Error('请填 1–9 个非负整数间隔。');
  if(steps.length){
    if(!output[0])throw Error('请填写副本1目标。');
    for(let i=1;i<10;i++){
      const value=+output[i-1]-steps[Math.min(i-1,steps.length-1)];
      if(value<=0)throw Error(`副本${i+1} 目标小于 1，请缩小间隔。`);
      if(output[i]&&+output[i]!==value)throw Error(`副本${i+1} 已填 ${output[i]}，按间隔算得 ${value}，请先修改。`);
      output[i]=value;
    }
  }else{
    const anchors=seq.filter(i=>output[i]);
    if(anchors.length<2)throw Error('请至少填两个目标，或指定起点和间隔。');
    for(let j=1;j<anchors.length;j++){
      const lo=anchors[j-1],hi=anchors[j];
      for(let i=lo+1;i<hi;i++){
        const x=(i-lo)/(hi-lo),t=shape==='slow'?x*x:shape==='fast'?1-(1-x)**2:x;
        output[i]=Math.round(+output[lo]+(output[hi]-output[lo])*t);
      }
    }
  }
  return output;
}

export {seq,parts,cap,recommend,validatePlan,expand,parsePaste,targets};
