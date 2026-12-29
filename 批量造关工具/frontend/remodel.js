// The same fields drive editing, request serialization and the saved-plan readout.
export const entries={
  reduce:['塔占比修改','降低或提高塔占比，可保持总牌量'],
  append:['增加 A/B Tile','在原阵型上追加普通牌'],
  global:['全局重排','重新设计非塔区域和塔']
};
export const operations={reduce:'降低塔占比',increase:'提高塔占比',transfer:'固定总量增塔占比'};
export const entryOf=r=>operations[r?.kind]?'reduce':r?.kind;
export const titleOf=r=>operations[r?.kind]||entries[r?.kind]?.[0];

function fields(r){
  const basic=[],advanced=[];
  let list=basic;
  const field=(key,label,value,values=null,step=1)=>list.push({key,label,value:r[key]??value,values,step});
  const ratio=()=>{
    field('low','塔占比下限',0,null,'any');
    field('high','塔占比上限',25,null,'any');
  };
  const total=global=>{
    const values=global?{keep:'保持原总量',fixed:'指定总量',range:'总量区间',plus:'增加张数',minus:'减少张数',ab:'按 A/B 分别调整'}:{fixed:'指定总量',range:'总量区间'};
    field('totalMode','Tile 总量',global?'keep':'range',values);
    if((r.totalMode??(global?'keep':'range'))==='fixed')field('total','最终总量（张）',120,null,3);
    if(['range','plus','minus'].includes(r.totalMode)||!global&&!r.totalMode){
      field('lowTotal','下限（张）',!global||r.totalMode==='range'?90:6);
      field('highTotal','上限（张）',!global?99:r.totalMode==='range'?120:18);
    }
  };
  function mix(reduce){
    field('mix',reduce?'非塔补牌类型':'新增类型','auto',{
      auto:'自动（按三张成组）',A:'全部 A',B:'全部 B',mainA:'以 A 为主',mainB:'以 B 为主',
      ...(reduce?{original:'保持原类型'}:{}),ratio:'按 A 占比混合',exact:'指定 A 张数'});
    if(r.mix==='ratio')field('shareA','期望 A 占比（%）',50,null,'any');
    if(r.mix==='exact')field('fillA','A 张数（其余为 B）',6);
  }
  function position(append){
    field('side',append?'新增位置':'补牌位置',append?'bottom':'top',{
      top:'顶层优先',bottom:'底层优先',both:append?'上下分配':'上下均衡',...(!append||r.side==='random'?{random:'随机'}:{})});
  }
  function bounds(max){
    field('maxLayers','最多新增层数',max);
    field('minLayers','最少新增层数',0);
  }
  const {kind}=r;
  if(kind==='global'){
    total(true);
    field('towers','塔处理','free',{free:'自由重排，可增减塔',locked:'锁定原塔，只重排普通牌',count:'保留塔数，重排塔位',remove:'去除全部塔'});
  }else if(kind==='append'){
    const type=r.tileType??(r.addA>0?r.addB>0?'both':'A':'B');
    if(r.quantity!=='target'&&r.quantity!=='total'){
      field('tileType','新增 Tile 类型',type,{B:'新增 B',A:'新增 A',both:'同时新增 A/B'});
    }
    field('quantity','数量目标','add',{add:'新增张数',total:'目标总 Tile 数',target:'最终 A/B 张数'});
    if(r.quantity==='total'){
      total(false);
      mix(false);
    }else{
      const target=r.quantity==='target',name=target?'最终':'新增';
      if(target||type!=='B')field('addA',name+' A（张）',target?90:type==='both'?6:18,null,3);
      if(target||type!=='A')field('addB',name+' B（张）',target||type==='both'?12:18,null,3);
    }
    position(true);
    const layerMode=r.layerMode??(r.minLayers===r.maxLayers&&r.maxLayers!=null?'exact':r.minLayers>0||r.maxLayers!=null&&r.maxLayers!==3?'range':'auto');
    field('layerMode','新增层数',layerMode,{auto:'自动（0–3 层）',range:'指定范围',exact:'指定层数'});
    if(layerMode==='range')bounds(3);
    if(layerMode==='exact')field('maxLayers','指定新增层数',0);
    if(r.side==='both'){
      const split=r.split??(r.bottom!=null?'custom':'auto');
      field('split','上下分配方式',split,{auto:'自动分配',custom:'指定张数'});
      if(split==='custom'){
        field('top','顶部张数',9);
        field('bottom','底部张数',9);
      }
    }
  }else{
    if(kind==='reduce'){
      ratio();
      field('fill','移出塔牌后','all',{all:'全部补回',none:'不补牌',count:'指定补回张数',percent:'按比例补回',total:'指定最终总量'});
      const manual=(r.retention??(r.heights?'manual':'auto'))==='manual';
      field('retention','塔保留方式',manual?'manual':'auto',{auto:'按占比自动分配',manual:'逐塔指定张数'});
      const refill=r.fill!=='none';
      if(refill){mix(true);position(false);}
      if(refill){bounds(2);field('perLayer','单层非塔 Tile 上限',20);}
      if(manual)field('heights','逐塔保留张数','');
      if(['count','percent','total'].includes(r.fill)){
        field('value',{count:'补回张数',percent:'补回比例（%）',total:'最终总量（张）'}[r.fill],{count:6,percent:50,total:90}[r.fill]);
      }

    }else{
      field('quantity','增塔目标','count',{count:'增加塔牌张数',ratio:'最终塔占比',...(kind==='increase'?{multiplier:'最终总量倍数'}:{}),manual:'逐塔指定高度'});
      if(r.quantity==='ratio')ratio();
      else if(r.quantity==='multiplier')field('multiple','总量倍数',1.2,null,'any');
      else if(r.quantity==='manual')field('heights','各塔最终张数','');
      else field('amount','增加塔牌（张）',12,null,kind==='transfer'?1:3);
      if(kind==='increase')mix(false);
      if(r.quantity!=='manual'){
        field('placement','增加塔的位置','auto',{auto:'自动选择',existing:'原塔加层',new:'新建塔',mixed:'加层和新建'});
        list=advanced;
        if(['new','mixed'].includes(r.placement)){
          field('newCount','新增塔数',null);
          field('region','新塔区域','auto',{auto:'自动选择',top:'上',bottom:'下',left:'左',right:'右',center:'中心'});
          field('direction','新塔展开方向','',{ '':'自动镜像',0:'上',1:'左',2:'下',3:'右'});
        }
      }
    }
  }
  if(kind==='global')basic.splice(1,0,basic.pop());
  if(kind==='reduce'||kind==='increase')basic.sort((a,b)=>Number(['fillA','shareA'].includes(a.key))-Number(['fillA','shareA'].includes(b.key)));
  return {basic,advanced};
}

const isRatioBound=key=>key==='low'||key==='high';

export function controls(r,esc,opts){
  const modes=operations[r.kind]?`<div class="segments tower-actions" role="group" aria-label="调整方式">${Object.entries(operations).map(([k,name])=>
    `<button data-tower-kind="${k}" aria-pressed="${r.kind===k}" class="${r.kind===k?'selected':''}">${name}</button>`).join('')}</div>`:'';
  const render=list=>{
    const byKey=new Map(list.map(f=>[f.key,f]));
    const number=({key,label,value,step})=>`<input type="number" min="0" step="${step}" data-remodel="${key}" aria-label="${label}${isRatioBound(key)?'（%）':''}" value="${esc(value??'')}" placeholder="自动">`;
    return '<div class="remodel-fields">'+list.map(f=>{
      const {key,label,value,values}=f;
      if(r.kind==='reduce'&&key==='maxLayers')return `<div class="field">新增层数<div class="layer-range">${number(byKey.get('minLayers'))}–${number(f)}</div></div>`;
      if(r.kind==='reduce'&&key==='minLayers')return '';
      const attr='data-remodel="'+key+'"';
      let html;
      if(values)html='<select '+attr+'>'+opts(Object.entries(values),value)+'</select>';
      else if(key==='heights')html='<input '+attr+' type="text" value="'+esc(value??'')+'" placeholder="按原塔顺序，如 6, 9, 9, 6">';
      else if(isRatioBound(key))html=`<span class="ratio-input">${number(f)}<span aria-hidden="true">%</span></span>`;
      else html=number(f);
      return '<label class="field remodel-'+key+'">'+label+html+'</label>';
    }).join('')+'</div>';
  };
  const {basic,advanced}=fields(r);
  return {basic:modes+render(basic),advanced:advanced.length?render(advanced):''};
}

export function packRemodel(r){
  const {basic,advanced}=fields(r),out={kind:r.kind};
  for(const {key,value,label,values} of [...basic,...advanced]){
    if(key==='layerMode'){
      if(value==='auto'){out.minLayers=0;out.maxLayers=3;}
      if(value==='exact')out.minLayers=Number(r.maxLayers??0);
      continue;
    }
    if(['tileType','split','retention'].includes(key))continue;
    if(value==null||value===''&&['direction','newCount'].includes(key))continue;
    if(key==='heights'){
      if(!String(value).trim())throw Error('请填写逐塔保留张数');
      if(!/^\d+(?:[ ,，、]+\d+)*$/.test(String(value).trim()))throw Error('请按原塔顺序填写各塔张数');
      out[key]=String(value).trim().split(/[ ,，、]+/).map(Number);
    }else if(values&&key!=='direction')out[key]=value;
    else{
      if(value===''||!Number.isFinite(Number(value)))throw Error('请填写'+label);
      out[key]=Number(value);
    }
  }
  return out;
}

export function readout(r){
  const {basic,advanced}=fields(r);
  return [['生成方式',titleOf(r)],...[...basic,...advanced].filter(f=>f.value!=null&&f.value!=='').map(
    ({key,label,value,values})=>[label,isRatioBound(key)?value+'%':values?.[value]??String(value)])];
}
