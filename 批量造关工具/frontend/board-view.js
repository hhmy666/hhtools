const dirs = [[0,-1],[-1,0],[0,1],[1,0]];
export const cropFrame=Object.freeze({width:12,height:14,downLimit:16});
const fonts = '"Inter Local","Source Han Sans SC Local",sans-serif';
const cache = new WeakMap();
export const xy = t => t.x+','+t.y;
export const xyz = t => xy(t)+','+t.z;
export const letters='ABCDEFGHIJKLMN';
export const labelOf = t => letters[-10-t.tile_id] ?? String(t.tile_id);
export const isStructure = t => t.tile_id<=-12 && t.tile_id>=-23;
export function outsideFrame(tile,state){
  const {x,y}=projection(tile,state.tower,'D',state.depth);
  return isStructure(tile)&&(x<3||x>13||y<3||y>15);
}
export const projection = (t,tower,mode,depth=t.z) => {
  const [dx,dy]=dirs[tower?.direction]||[0,0];
  const offset=mode==='D'?depth/5:t.z*16/85;
  return {x:t.x+dx*offset,y:t.y+dy*offset};
};
export function cropDimensions(board){
  if(!board.tiles.length)return null;
  const stacks=new Map(board.towers.map(head=>[xy(head),{head,count:0}]));
  let left=Infinity,top=Infinity,right=-Infinity,bottom=-Infinity,downEnd=0;
  // Work in fifths of a grid interval. For each straight tower, its first
  // and last 2×2 faces give the exact extrema even when source Z has gaps.
  function face(x,y){
    left=Math.min(left,x);right=Math.max(right,x+10);
    top=Math.min(top,y);bottom=Math.max(bottom,y+10);
  }
  for(const tile of board.tiles){
    face(tile.x*5,tile.y*5);
    const stack=stacks.get(xy(tile));
    if(stack)stack.count++;
  }
  for(const {head,count} of stacks.values()){
    if(count<2)continue;
    const [dx,dy]=dirs[head.direction];
    const tipY=head.y*5+dy*(count-1);
    face(head.x*5+dx*(count-1),tipY);
    if(dy===1)downEnd=Math.max(downEnd,tipY+5);
  }
  const width=(right-left)/5,height=(bottom-top)/5;
  const size={width,height,fits:width<=cropFrame.width&&height<=cropFrame.height};
  if(downEnd>cropFrame.downLimit*5)size.downOverflow=downEnd/5;
  return size;
}
export function invalidate(board){cache.delete(board);}
// Use the scorer's integer coordinate system. One tile spans two anchor steps.
const scale=85,side=2*scale;
function geometry(board,mode){
  const towers=new Map(board.towers.map(t=>[xy(t),t]));
  const groups=new Map();
  for(const [i,t] of board.tiles.entries()){
    if(!groups.has(xy(t)))groups.set(xy(t),[]);
    groups.get(xy(t)).push(i);
  }
  const state=new Array(board.tiles.length);
  for(const [key,indices] of groups){
    indices.sort((a,b)=>board.tiles[a].z-board.tiles[b].z||a-b);
    const tower=towers.get(key),towerErrors=[];
    if(tower){
      const minHeight=mode==='D'?2:towers.size===1?4:towers.size===2?3:2;
      if(indices.length<minHeight)towerErrors.push(towers.size+' 座塔时每座至少 '+minHeight+' 层，此塔仅 '+indices.length+' 层');
      if(indices.some((i,depth)=>board.tiles[i].z!==depth))towerErrors.push('塔层需从第 1 层起连续排列');
    }
    for(const [rank,i] of indices.entries()){
      const t=board.tiles[i],depth=mode==='D'&&tower?rank:t.z,p=projection(t,tower,mode,depth);
      state[i]={tower,depth,x:Math.round(p.x*scale),y:Math.round(p.y*scale),upper:[],supports:[],
        errors:[...towerErrors],fullyCovered:false,floating:false};
    }
  }
  const sweep=board.tiles.map((_,i)=>i).sort((a,b)=>state[a].x-state[b].x);
  for(let n=0;n<sweep.length;n++){
    const i=sweep[n],a=state[i];
    for(let k=n+1;k<sweep.length;k++){
      const j=sweep[k],b=state[j],width=side-(b.x-a.x);
      if(width<=0)break;
      const height=side-Math.abs(a.y-b.y);
      if(height<=0)continue;
      if(board.tiles[i].z===board.tiles[j].z){
        a.errors.push('与同层 Tile '+j+' 相交');b.errors.push('与同层 Tile '+i+' 相交');continue;
      }
      const [lo,hi]=board.tiles[i].z<board.tiles[j].z?[i,j]:[j,i];
      state[lo].upper.push(hi);
      if(board.tiles[hi].z===board.tiles[lo].z+1)state[hi].supports.push({ordinal:lo,area:width*height/(scale*scale)});
    }
  }
  const coverPairs=[];
  for(const [key,indices] of groups){
    if(towers.has(key))continue;
    const levels=new Map();
    for(const i of indices){
      const z=board.tiles[i].z;
      if(!levels.has(z))levels.set(z,[]);
      levels.get(z).push(i);
    }
    const ordered=Array.from(levels.values());
    for(let layer=1;layer<ordered.length;layer++){
      const lower=ordered[layer-1],upper=ordered[layer],highZ=board.tiles[upper[0]].z;
      if(state[lower[0]].upper.some(i=>board.tiles[i].z<highZ))continue;
      for(const lo of lower)for(const hi of upper){
        coverPairs.push({lower:lo,upper:hi});
        state[lo].fullyCovered=state[hi].fullyCovered=true;
      }
    }
  }
  state.forEach((f,i)=>{
    const t=board.tiles[i];
    f.supports.sort((a,b)=>a.ordinal-b.ordinal);
    f.floating=t.z>0&&!f.supports.length;
    if(f.fullyCovered)f.errors.push('全遮盖，同一非塔坐标存在上下层完全重合牌');
    if(f.floating)f.errors.push('悬空，紧邻下层无牌承接');
    if(!f.tower&&!t.z&&[-10,-11].includes(t.tile_id)&&!f.upper.some(j=>!state[j].tower))
      f.errors.push('底层孤立牌，上方无非塔牌堆叠');
  });
  return {state,coverPairs};
}
// Union of the clipped upper footprints, in units of one quarter tile.
function coveredArea(tile,upper){
  if(!upper.length)return 0;
  const clips=upper.map(b=>[Math.max(tile.x,b.x),Math.max(tile.y,b.y),Math.min(tile.x,b.x)+side,Math.min(tile.y,b.y)+side]);
  if(clips.some(([x,y,r,d])=>r-x===side&&d-y===side))return 4;
  const cuts=[...new Set(clips.flatMap(([l,,r])=>[l,r]))].sort((a,b)=>a-b);
  let area=0;
  for(let i=1;i<cuts.length;i++){
    const left=cuts[i-1],right=cuts[i];
    const spans=clips.filter(([l,,r])=>l<=left&&r>=right).map(([,t,,b])=>[t,b]);
    for(const [top,bottom] of merged(spans))area+=(right-left)*(bottom-top);
  }
  return area/(scale*scale);
}
export function boardState(board,{layer=-1,onlyLayer=false,mode=''}={}){
  if(!cache.has(board))cache.set(board,new Map());
  const views=cache.get(board),key=layer+':'+onlyLayer+':'+mode;
  if(views.has(key))return views.get(key);
  if(!views.has(mode))views.set(mode,geometry(board,mode));
  const model=views.get(mode);
  const shown=i=>layer<0||(onlyLayer?board.tiles[i].z===layer:board.tiles[i].z<=layer);
  const state=model.state.map(f=>{
    const upper=f.upper.filter(shown),covered=coveredArea(f,upper.map(i=>model.state[i]));
    return {...f,covered,open:upper.length===0};
  });
  const result={state,coverPairs:model.coverPairs,order:board.tiles.map((_,i)=>i).filter(shown)
    .sort((i,j)=>board.tiles[i].z-board.tiles[j].z||i-j)};
  views.set(key,result);
  return result;
}
function frame(canvas){
  const bounds=canvas.getBoundingClientRect();
  const w=Math.max(1,bounds.width||canvas.clientWidth),h=Math.max(1,bounds.height||canvas.clientHeight||w*20/18);
  const unit=Math.min(w/18,h/20);
  return {w,h,unit,left:(w-unit*18)/2,top:(h-unit*20)/2};
}
export function eventPoint(canvas,event){
  const f=frame(canvas),r=canvas.getBoundingClientRect();
  return {x:(event.clientX-r.left-f.left)/f.unit,y:(event.clientY-r.top-f.top)/f.unit};
}
export function tileAt(board,point,options){
  const {order,state}=boardState(board,options);
  for(let n=order.length-1;n>=0;n--){
    const i=order[n],p=projection(board.tiles[i],state[i].tower,options?.mode,state[i].depth);
    if(point.x>=p.x&&point.y>=p.y&&point.x<p.x+2&&point.y<p.y+2)return i;
  }
  return null;
}
export function hitTile(canvas,board,event,options={}){
  return board.tiles[tileAt(board,eventPoint(canvas,event),options)]||null;
}
function merged(spans){
  const out=[];
  for(const [a,b] of spans.sort((u,v)=>u[0]-v[0])){
    const last=out.at(-1);
    if(last&&a<=last[1])last[1]=Math.max(last[1],b);
    else out.push([a,b]);
  }
  return out;
}
// Exact boundary of the union, computed on the same integer 1/85 grid as the scorer.
export function outlineSegments(board,options={}){
  const {order,state}=boardState(board,options);
  const rectangles=order.map(i=>{
    const p=projection(board.tiles[i],state[i].tower,options.mode,state[i].depth),x=Math.round(p.x*85),y=Math.round(p.y*85);
    return [x,y,x+170,y+170];
  });
  const segments=[];
  for(const axis of [0,1]){
    const ortho=1-axis;
    const boundaries=[...new Set(rectangles.flatMap(r=>[r[axis],r[axis+2]]))].sort((a,b)=>a-b);
    for(let i=1;i<boundaries.length;i++){
      const a=boundaries[i-1],b=boundaries[i];
      const spans=merged(rectangles.filter(r=>r[axis]<=a&&r[axis+2]>=b).map(r=>[r[ortho],r[ortho+2]]));
      for(const span of spans)for(const edge of span)
        segments.push((axis===0?[a,edge,b,edge]:[edge,a,edge,b]).map(v=>v/85));
    }
  }
  return segments;
}
const colors={field:'#e0f8e2',open:'#fffbed',covered:'#77786d',border:'#937c47',ink:'#765217',
  fullyCovered:'#b42338',floating:'#245edb'};
export function drawBackdrop(canvas,mode,minPixelRatio=1){
  const {w,h,unit,left,top}=frame(canvas),dpr=Math.max(minPixelRatio,window.devicePixelRatio||1);
  const width=Math.round(w*dpr),height=Math.round(h*dpr);
  if(canvas.width!==width)canvas.width=width;
  if(canvas.height!==height)canvas.height=height;
  const g=canvas.getContext('2d');
  g.setTransform(width/w,0,0,height/h,0,0);
  g.fillStyle=colors.field;g.fillRect(0,0,w,h);g.translate(left,top);
  g.strokeStyle='#68856d';g.lineWidth=Math.max(.65,unit*.0375);g.setLineDash([unit*.16,unit*.12]);
  const box=mode==='D'?cropFrame:{width:13,height:15};
  g.strokeRect((18-box.width)*unit/2,(20-box.height)*unit/2,box.width*unit,box.height*unit);
  g.strokeStyle='#7d9580';g.lineWidth=Math.max(.35,unit*.025);g.setLineDash([unit*.05,unit*.08]);g.beginPath();
  g.moveTo(9*unit,0);g.lineTo(9*unit,20*unit);
  g.moveTo(0,10*unit);g.lineTo(18*unit,10*unit);g.stroke();g.setLineDash([]);
  for(const parity of [0,1]){
    g.fillStyle=parity?'#314cd6':'#c73434';g.beginPath();
    const radius=Math.max(.22,unit*.035);
    for(let x=1;x<18;x++)for(let y=1;y<20;y++)if((x+y)%2===parity){
      g.moveTo(x*unit+radius,y*unit);g.arc(x*unit,y*unit,radius,0,Math.PI*2);
    }
    g.fill();
  }
  return {g,unit};
}
function tileBorder(g,x,y,side,inset,width,color){
  g.strokeStyle=color;g.lineWidth=width;g.beginPath();
  g.roundRect(x+inset,y+inset,side-2*inset,side-2*inset,Math.min(5,side*.1));g.stroke();
}
export function drawBoard(canvas,board,opt={}){
  if(!canvas||!board)return;
  const {g,unit}=drawBackdrop(canvas,opt.mode,opt.minPixelRatio);
  const {order,state}=boardState(board,opt),locked=new Set(opt.lockedIndices||[]),side=2*unit;
  for(const i of order){
    const t=board.tiles[i],f=state[i],x=f.x/scale*unit,y=f.y/scale*unit;
    const edge=Math.min(1,unit*.1),pad=edge/2,radius=Math.min(6,side*.12);
    g.globalAlpha=opt.onlyOpen&&!f.open?.4:1;
    g.fillStyle='rgba(68,57,34,.4)';g.beginPath();
    g.roundRect(x+pad,y+pad+Math.min(3,unit*.12),side-2*pad,side-2*pad,radius);g.fill();
    g.beginPath();g.roundRect(x+pad,y+pad,side-2*pad,side-2*pad,radius);
    g.fillStyle=f.open?colors.open:colors.covered;g.fill();
    g.strokeStyle=colors.border;g.lineWidth=edge;g.stroke();
    if(unit>=4){
      g.textAlign='center';g.textBaseline='middle';g.fillStyle=f.open?colors.ink:'#080908';
      g.font='700 '+Math.min(18,unit*.85)+'px '+fonts;g.fillText(labelOf(t),x+unit,y+unit*1.04,side*.82);
      g.textAlign='right';g.textBaseline='top';g.fillStyle=f.open?'#27302b':'#080908';
      g.font='600 '+Math.min(12,unit*.49)+'px '+fonts;g.fillText(String(t.z+1),x+side-unit*.15,y+unit*.07);
    }
    const problemWidth=Math.max(.6,Math.min(3,Math.round(unit*.22)));
    if(f.fullyCovered||f.floating){
      tileBorder(g,x,y,side,problemWidth*.5,problemWidth,colors[f.fullyCovered?'fullyCovered':'floating']);
      if(f.fullyCovered&&f.floating)tileBorder(g,x,y,side,problemWidth*1.5,problemWidth,colors.floating);
      if(f.fullyCovered&&unit>=9){
        const badge=Math.min(16,unit*.65);
        g.fillStyle=colors.fullyCovered;g.fillRect(x+pad,y+pad,badge,badge);
        g.fillStyle='white';g.font='700 '+badge*.84+'px '+fonts;g.textAlign='center';g.textBaseline='middle';
        g.fillText('!',x+pad+badge/2,y+pad+badge*.55);
      }
    }
    const lock=(t.protected&&!(opt.mode==='D'&&t.cropRemovable))||locked.has(t.index);
    if(opt.changed?.has(i)||lock){
      const inset=(f.fullyCovered&&f.floating?2:f.fullyCovered||f.floating?1:0)*problemWidth+edge*2;
      if(!lock)g.setLineDash([4,3]);
      tileBorder(g,x,y,side,inset,Math.min(2,unit*.13),lock?'#612d53':'#a45a0a');g.setLineDash([]);
      if(lock){g.fillStyle='#612d53';g.fillRect(x+inset,y+side-inset-Math.min(7,side/4),Math.min(7,side/4),Math.min(7,side/4));}
    }
    if(isStructure(t)){
      const outside=opt.mode==='D'&&outsideFrame(t,f);
      tileBorder(g,x,y,side,edge,Math.min(2,unit*.15),outside?'#cc2828':'#612d53');
    }
    if(opt.brushIndices?.has(i)||opt.highlightType===t.tile_id){
      g.fillStyle='rgba(78,36,95,.18)';g.fillRect(x+pad,y+pad,side-2*pad,side-2*pad);
      tileBorder(g,x,y,side,Math.max(1,unit*.1),Math.max(1,unit*.11),'#54275e');
    }
    g.globalAlpha=1;
  }
  if(opt.outline){
    g.strokeStyle='#64304f';g.lineWidth=1.5;g.setLineDash([4,3]);g.beginPath();
    for(const [x,y,xx,yy] of outlineSegments(opt.outline,opt)){g.moveTo(x*unit,y*unit);g.lineTo(xx*unit,yy*unit);}
    g.stroke();g.setLineDash([]);
  }
  // Paint selection last so even a fully hidden target has an unambiguous footprint.
  if(opt.selected!=null&&order.includes(opt.selected)){
    const target=state[opt.selected],x=target.x/scale*unit,y=target.y/scale*unit;
    const width=Math.min(4,unit*.25),color=colors[opt.issueKind]||'#44213a';
    tileBorder(g,x,y,side,width*.55,width,color);
    g.setLineDash([Math.min(5,unit*.3),Math.min(4,unit*.24)]);
    tileBorder(g,x,y,side,width*1.1,width*.48,'#ffffff');g.setLineDash([]);
  }
  if(opt.cursor){
    const c=opt.cursor,x=c.x*unit,y=c.y*unit;
    g.strokeStyle=c.remove?'#a42731':'#53213e';g.lineWidth=2;g.strokeRect(x+1,y+1,2*unit-2,2*unit-2);
    if(c.label){
      g.font='600 12px '+fonts;g.textAlign='left';g.textBaseline='top';
      const width=g.measureText(c.label).width+8,tx=Math.max(0,Math.min(x,18*unit-width)),ty=y>=19?y-18:y+2*unit;
      g.fillStyle=g.strokeStyle;g.fillRect(tx,ty,width,18);g.fillStyle='white';g.fillText(c.label,tx+4,ty+2);
    }
  }
}
