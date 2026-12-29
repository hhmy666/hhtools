import {letters,isStructure,outsideFrame,boardState, cropDimensions, cropFrame, drawBoard, eventPoint, invalidate, labelOf, projection, tileAt, xy, xyz} from './board-view.js';
import { boardIssueGroups, renderIssueControls } from './board-issues.js';
import {createMagicBrush} from './magic-brush.js';
import {openPlay} from './play.js';
export {drawBoard, hitTile} from './board-view.js';

const copy=value=>structuredClone(value);
function element(tag,text,cls){
  const node=document.createElement(tag);if(text!=null)node.textContent=text;if(cls)node.className=cls;return node;
}
function button(text,callback,title){
  const node=element('button',text);node.type='button';node.onclick=callback;
  if(title){node.title=title;node.setAttribute('aria-label',title);}return node;
}
function toggle(label,checked,callback){
  const wrap=element('label',null,'be-check'),input=element('input');input.type='checkbox';input.checked=checked;
  input.onchange=callback;wrap.append(input,' '+label);return [wrap,input];
}
function transform(t,kind,axes=[16,18]){
  const r={...t};
  if(kind==='x'||kind==='center')r.x=axes[0]-t.x;
  if(kind==='y'||kind==='center')r.y=axes[1]-t.y;
  if(kind==='cw'){r.x=17-t.y;r.y=t.x+1;}
  if(kind==='ccw'){r.x=t.y-1;r.y=17-t.x;}
  const turns={x:[0,3,2,1],y:[2,1,0,3],center:[2,3,0,1],cw:[3,0,1,2],ccw:[1,2,3,0]};
  if(r.direction!=null&&turns[kind])r.direction=turns[kind][r.direction];return r;
}
function transformBoard(board,kind){
  return {...board,tiles:board.tiles.map(t=>transform(t,kind)),towers:board.towers.map(t=>transform(t,kind))};
}
function axesOf(board){
  const points=[...board.tiles,...board.towers],xs=points.map(t=>t.x),ys=points.map(t=>t.y);
  return xs.length?[Math.min(...xs)+Math.max(...xs),Math.min(...ys)+Math.max(...ys)]:[16,18];
}
function atCanvasCenter(t,board){
  return 2*t.x===(board.width??17)-1 && 2*t.y===(board.height??19)-1;
}
export function symmetry(board,preferred){
  const axes=axesOf(board);
  const byAnchor=new Map(board.towers.map(t=>[xy(t),new Set()]));
  const normal=board.tiles.filter(t=>{
    const levels=byAnchor.get(xy(t));
    if(levels)levels.add(t.z);
    return !levels;
  });
  const positions=new Set(normal.map(xyz));
  const towerKey=t=>[t.x,t.y,t.height,t.direction].join(',');
  const towers=board.towers.map(t=>({...t,height:byAnchor.get(xy(t)).size}));
  const arrangements=new Set(towers.map(towerKey));
  const valid=['x','y','center'].filter(k=>
    normal.every(t=>positions.has(xyz(transform(t,k,axes))))&&
    towers.every(t=>{
      const partner=transform(t,k,axes);
      return (atCanvasCenter(t,board)&&xy(t)===xy(partner)) || arrangements.has(towerKey(partner));
    }));
  return valid.includes(preferred)?preferred:valid[0]||'none';
}
const missingGroup=n=>(3-n%3)%3;
export function templateSize(board){
  const size=cropDimensions(board);
  return size?size.width+' × '+size.height:'—';
}
function cropRotation(crop){
  const normal=crop.normalRotation??crop.rotation??0,towers=crop.towerRotation??crop.rotation??0;
  const describe=angle=>angle===180||angle===-180?'旋转 180°':angle<0?'逆时针旋转 90°':'顺时针旋转 90°';
  if(['individual','towerLine','pairedFlanks'].includes(crop.rotationScope)){
    const turned=crop.towerMoves.filter(m=>m.fromDirection!==m.direction).length;
    return [normal&&'非塔区'+describe(normal),turned&&turned+' 座塔转向'].filter(Boolean).join('，');
  }
  if(!normal&&!towers)return '';
  if(normal===towers&&crop.rotationScope!=='regions')return '整板'+describe(normal);
  const towerAction=crop.towerDirectionOnly||crop.rotationScope==='towerDirections'?'塔头原位，塔朝向':'塔区';
  return [normal&&'非塔区'+describe(normal),towers&&towerAction+describe(towers)].filter(Boolean).join('，');
}
function boardTranslation(crop){
  if(!crop.boardShift)return '';
  const [dx,dy]=crop.boardShift;
  const steps=[dx&&(dx>0?'向右':'向左')+Math.abs(dx)+' 格',dy&&(dy>0?'向下':'向上')+Math.abs(dy)+' 格'];
  return steps.some(Boolean)?'整板'+steps.filter(Boolean).join('、'):'';
}
function towerTranslation(crop){
  const shifts=(crop.towerMoves||[]).map(m=>[m.anchor[0]-m.source[0],m.anchor[1]-m.source[1]]).filter(([x,y])=>x||y);
  if(!shifts.length)return '';
  const [dx,dy]=shifts[0];
  if((!dx||!dy)&&shifts.every(([x,y])=>x===dx&&y===dy)){
    const direction=dx?(dx>0?'右':'左'):(dy>0?'下':'上');
    return shifts.length+' 座塔向'+direction+'平移 '+Math.abs(dx||dy)+' 个间隔';
  }
  return '平移 '+shifts.length+' 座塔';
}
export function cropSummary(crop){
  if(!crop)return '';
  const size=pair=>pair?.join(' × ')||'—';
  if(crop.manualReview?.pending){
    const stage=crop.edited?'已保存人工草稿':'已保留原模板';
    return stage+' · 当前外沿 '+size(crop.after)+' 个间隔';
  }
  if(crop.fromSource)return '基于原模板编辑 · 外沿宽 × 高 '+size(crop.before)+' → '+size(crop.after)+' 个间隔';
  const towers=[];
  if(crop.rotationScope==='towerLine')towers.push('塔在非塔区一侧等距成排');
  if(crop.rotationScope==='towerCorners')towers.push('上下各一对塔，左右镜像');
  if(crop.rotationScope==='pairedFlanks'){
    const [left,right]=crop.towerBanks;
    towers.push(`左侧 ${left.count} 座 ${left.depth} 层塔，右侧 ${right.count} 座 ${right.depth} 层塔，上下对称`);
  }
  if(crop.shortenedTowers)towers.push(`削顶 ${crop.shortenedTowers} 座，共削 ${crop.trimmedTowerTiles} 张`);
  if(crop.removedTowers)towers.push(`整塔删除 ${crop.removedTowers} 座`);
  const columns=crop.targetColumns?`关卡目标列数 ${crop.targetColumns}`:'参考目标列数 14';
  const action=crop.strategy==='pure'?`越界裁剪 ${crop.clipRemoved??crop.removed} 张，修补削 ${crop.repairRemoved??0} 张，局部调整 ${crop.alignmentMoves??0} 处`:
    `${[cropRotation(crop),boardTranslation(crop),towerTranslation(crop)].filter(Boolean).join('，')||'原方向'} · 自动删除 ${crop.removed} 张`;
  const history=[action,...towers].join(' · ');
  const summary=crop.edited?`自动生成时（${history}） · 当前`:history+' · ';
  return `${summary}外沿宽 × 高 ${size(crop.before)} → ${size(crop.after)} 个间隔 · ${columns}`+
    (crop.scale?` · 标准棋盘 ${crop.scale.factor.toFixed(3)}×`:'');
}
export function cropTags(crop){
  if(!crop)return [];
  const tags=[];
  if(crop.strategy==='pure')tags.push(['pure','纯削']);
  if(crop.removed>0)tags.push(['trimmed','已削牌']);
  const rotation=cropRotation(crop);
  if(rotation)tags.push(['rotated','已旋转']);
  if(boardTranslation(crop))tags.push(['translated','已平移整板']);
  if(towerTranslation(crop))tags.push(['translated','已平移塔']);
  if(crop.coverRepaired)tags.push(['edited','已修复全遮盖']);
  if(!tags.length)tags.push(['unchanged','原样']);
  if(crop.centered)tags.push(['centered','已居中']);
  if(crop.edited)tags.push(['edited','已精修']);
  return tags;
}
export function cropCanExport(metrics){
  return !metrics?.crop?.manualReview?.pending&&!metrics?.deliveryErrors?.length&&
    !metrics?.deliveredDuplicate&&!metrics?.deliveryEligibilityError;
}
export function cropValidationIssues(metrics){
  const manual=metrics?.crop?.manualReview;
  const details=[];
  if(manual?.pending){
    const excess=manual.excess.map((n,i)=>n>0?(i?'高度':'宽度')+'超出 '+n+' 个间隔':'').filter(Boolean);
    details.push(manual.reason);
    if(excess.length)details.push(excess.join('，'));
    if(manual.protectedDimensions.length)details.push('仅受保护部分就占 '+manual.protectedDimensions.join(' × ')+' 个间隔');
    details.push(...manual.messages);
    for(const record of manual.protectedRecords){
      const location='('+record.x+', '+record.y+')';
      details.push(record.kind==='tower'?'受保护塔头 · '+location:
        (isStructure(record)?'结构块 '+labelOf(record):'受保护牌 · 牌型 ID '+record.tile_id)+' · 第 '+(record.z+1)+' 层 '+location);
    }
  }
  if(metrics?.deliveryEligibilityError)details.push(metrics.deliveryEligibilityError);
  if(metrics?.deliveredDuplicate)details.push(`与已交付成品 ${metrics.deliveredDuplicate} 的牌面内容相同。`);
  return [...new Set([...details,...(metrics?.deliveryErrors||[]),...(metrics?.structureWarnings||[])])];
}
export function cropStatusTags(id,metrics){
  const group=element('div',null,'crop-tags'),issues=cropValidationIssues(metrics);
  const manual=metrics?.crop?.manualReview?.pending;
  const blocked=!cropCanExport(metrics);
  const label=manual?'待人工处理':metrics?.deliveredDuplicate?'已有相同成品':blocked?'待编辑 · 暂不可导出':'可导出';
  const status=element(issues.length?'button':'span',label,'status '+(blocked?'crop-blocked':'completed'));
  if(issues.length){
    status.type='button';status.classList.add('warning-tag');status.dataset.warnings=id;
    status.setAttribute('aria-label',label+'，查看 '+issues.length+' 条提示');
  }
  group.append(status);
  for(const [key,text] of cropTags(metrics?.crop)){
    const tag=element('span',text,'status crop-neutral');tag.dataset.cropTag=key;group.append(tag);
  }
  return group;
}
function counts(board){
  return {total:board.tiles.length,A:board.tiles.filter(t=>t.tile_id===-10).length,B:board.tiles.filter(t=>t.tile_id===-11).length};
}
function protectedTile(t,mode){
  if(mode==='D'&&t.cropRemovable===true)return false;
  return t.protected||(!isStructure(t)&&![-10,-11].includes(t.tile_id));
}
// Tower membership is encoded by shared source anchors. Keep that identity
// throughout the rotation, even while checking a trial position for collisions.
function towerMembers(board){
  const stacks=new Map(board.towers.map((head,id)=>[xy(head),{id,indices:[]}]));
  const members=board.tiles.map((tile,i)=>{
    const stack=stacks.get(xy(tile));
    if(stack)stack.indices.push(i);
    return {tower:stack?.id,depth:0};
  });
  for(const {indices} of stacks.values()){
    indices.sort((a,b)=>board.tiles[a].z-board.tiles[b].z);
    indices.forEach((i,depth)=>{members[i].depth=depth;});
  }
  return members;
}
const cropFaces=[[1/5,2,.5]];
const faceGeometries=[...cropFaces,[1/5,2*1.8/1.48,.5],[16/85,2*203.81146/181.77777,.554]];
function facePoint(tile,direction,depth,step){
  const shift=depth*step;
  return {x:tile.x+(direction===3?shift:direction===1?-shift:0),
          y:tile.y+(direction===2?shift:direction===0?-shift:0)};
}
export function newTower(board,point,direction,brush,mode){
  if(![0,1,2,3].includes(direction)||!letters[-10-brush])throw Error('请选择塔底座方向和牌型笔刷。');
  const {x,y}=point;
  if(board.tiles.some(t=>t.x===x&&t.y===y))throw Error('这里已有牌，请把塔底座放在空位。');
  const [plan]=towerPlan(board,{x,y},direction,2,'none');
  const members=towerMembers(board);
  for(const [step,height,pivot] of (mode==='D'?cropFaces:faceGeometries)){
    for(const z of plan.missing){
      const p=facePoint(point,direction,z,step);
      if(p.x<0||p.x>(board.width??17)-1||p.y<height*(1-pivot)-1||p.y>(board.height??19)-height*pivot)
        throw Error('塔展开后会超出画布，请移动底座或更换方向。');
      if(board.tiles.some((tile,i)=>{
        const {tower,depth}=members[i],q=facePoint(tile,board.towers[tower]?.direction,depth,step);
        return Math.abs(p.x-q.x)<2-1e-8&&Math.abs(p.y-q.y)<height-1e-8;
      }))throw Error('塔展开后会碰到已有牌，请移动底座或更换方向。');
    }
  }
  return {head:plan.anchor,tiles:plan.missing.map(z=>({x,y,z,tile_id:brush}))};
}
function regionTransformError(before,after,members,mode,action){
  const anchors=new Set(after.towers.map(xy));
  if(anchors.size!==after.towers.length)return action+'后两座塔共用锚点。';
  for(const [i,tile] of after.tiles.entries()){
    const old=before.tiles[i],tower=members[i].tower;
    if(tower===undefined&&anchors.has(xy(tile)))return action+'后普通牌与塔头共用锚点。';
    const moved=old.x!==tile.x||old.y!==tile.y;
    if(moved&&(tile.x<0||tile.x>=(after.width??17)||tile.y<0||tile.y>=(after.height??19)))return action+'后有牌超出画布。';
    if(protectedTile(old,mode)&&(moved||before.towers[tower]?.direction!==after.towers[tower]?.direction))
      return '含特殊属性的来源牌需要保留原位和塔朝向。';
  }
  if(before.towers.some((h,i)=>h.protected&&(xy(h)!==xy(after.towers[i])||h.direction!==after.towers[i].direction)))
    return '含扩展字段的来源塔头需要保留原位和方向。';
  // Only non-crop modes also check the sprite bodies. Within one projection
  // every sprite has the same pivot, so it cancels in the overlap test.
  const geometries=mode==='D'?cropFaces:[...faceGeometries,[16/85,2,.5,true]];
  for(const [step,height,pivot,useSourceZ] of geometries){
    const faces=board=>board.tiles.map((tile,i)=>{
      const {tower,depth}=members[i];
      return facePoint(tile,board.towers[tower]?.direction,useSourceZ?tile.z:depth,step);
    });
    const old=faces(before),points=faces(after);
    const minY=height*(1-pivot)-1,maxY=(after.height??19)-height*pivot;
    for(const [i,p] of points.entries()){
      if(members[i].tower===undefined)continue;
      const previous=old[i];
      if(p.x<Math.min(0,previous.x)-1e-8||p.x>Math.max((after.width??17)-1,previous.x)+1e-8||
         p.y<Math.min(minY,previous.y)-1e-8||p.y>Math.max(maxY,previous.y)+1e-8)
        return action+'后展开的塔牌会超出画布。';
    }
    const order=points.map((_,i)=>i).sort((a,b)=>points[a].x-points[b].x);
    const hits=(a,b)=>Math.abs(a.x-b.x)<2-1e-8&&Math.abs(a.y-b.y)<height-1e-8;
    for(let n=0;n<order.length;n++){
      const i=order[n];
      for(let m=n+1;m<order.length;m++){
        const j=order[m];
        if(points[j].x-points[i].x>=2-1e-8)break;
        if(members[i].tower!==members[j].tower&&hits(points[i],points[j])&&!hits(old[i],old[j]))
          return action+'后展开的塔牌会与其他牌相交。';
      }
    }
  }
  return '';
}
function rotationOffsets(points,cw){
  const [sx,sy]=axesOf({tiles:points,towers:[]});
  // When the exact center would give fractional anchors, try the nearest
  // grid positions in the same order for brush and region rotations.
  const nearest=(offset,center2)=>{
    const lower=Math.floor(offset),upper=Math.ceil(offset);
    if(lower===upper)return [lower];
    return center2%2===0?[upper,lower]:[lower,upper];
  };
  const xs=nearest((sx+(cw?sy:-sy))/2,sx),ys=nearest((sy+(cw?-sx:sx))/2,sy);
  return xs.flatMap(dx=>ys.map(dy=>({dx,dy})));
}
function rotatedPosition(t,cw,{dx,dy}){
  return {...t,x:(cw?-t.y:t.y)+dx,y:(cw?t.x:-t.x)+dy};
}
export function rotateRegion(board,scope,kind,mode='D'){
  const members=towerMembers(board),ordinary=scope==='normal',directionsOnly=scope==='towerDirections';
  if(scope==='board'){
    const after=transformBoard(board,kind);
    const issue=regionTransformError(board,after,members,mode,'旋转');
    if(issue)throw Error(issue);
    return after;
  }
  const points=ordinary?board.tiles.filter((_,i)=>members[i].tower===undefined):board.towers;
  if(!points.length)throw Error(ordinary?'当前模板没有普通牌。':'当前模板没有塔。');
  const cw=kind==='cw';
  let issue='';
  for(const offset of rotationOffsets(points,cw)){
    const position=t=>directionsOnly?t:rotatedPosition(t,cw,offset);
    const tiles=board.tiles.map((t,i)=>ordinary===(members[i].tower===undefined)?position(t):t);
    const towers=ordinary?board.towers:board.towers.map(t=>({...position(t),direction:(t.direction+(cw?3:1))%4}));
    const after={...board,tiles,towers};
    issue=regionTransformError(board,after,members,mode,'旋转');
    if(!issue)return after;
    if(directionsOnly)throw Error(issue);
  }
  throw Error(issue);
}
export function brushHits(board,point,options={}){
  const {order,state}=boardState(board,options),hits=new Set(),towers=new Set();
  for(const i of order){
    const {tower,depth}=state[i],p=projection(board.tiles[i],tower,options.mode,depth);
    if(point.x>=p.x&&point.x<p.x+2&&point.y>=p.y&&point.y<p.y+2){
      hits.add(i);
      if(tower)towers.add(tower);
    }
  }
  if(towers.size)state.forEach(({tower},i)=>{if(towers.has(tower))hits.add(i);});
  return hits;
}
function sameLayerOverlap(before,after,members,selected){
  // The group moves rigidly. Only a selected ordinary tile and an unselected
  // ordinary tile can acquire a new same-layer intersection.
  const fixed=new Map();
  after.tiles.forEach((t,i)=>{
    if(selected.has(i)||members[i].tower!==undefined)return;
    fixed.set(xyz(t),t);
  });
  const overlap=(a,b)=>Math.max(0,2-Math.abs(a.x-b.x))*Math.max(0,2-Math.abs(a.y-b.y));
  for(const i of selected){
    if(members[i].tower!==undefined)continue;
    const t=after.tiles[i],old=before.tiles[i];
    for(let x=t.x-1;x<=t.x+1;x++)for(let y=t.y-1;y<=t.y+1;y++){
      const other=fixed.get(x+','+y+','+t.z);
      if(other&&overlap(t,other)>overlap(old,other))return true;
    }
  }
  return false;
}
export function brushTransform(board,indices,operation,mode){
  const selected=new Set(indices);
  if(!selected.size)throw Error('请先用画笔选中要操作的牌。');
  const members=towerMembers(board),selectedTowers=new Set();
  for(const i of selected){
    if(!Number.isInteger(i)||!members[i])throw Error('选区中的牌已不存在，请重新刷选。');
    if(members[i].tower!==undefined)selectedTowers.add(members[i].tower);
  }
  members.forEach(({tower},i)=>{if(selectedTowers.has(tower))selected.add(i);});
  if(operation?.towerDirection!==undefined){
    const direction=operation.towerDirection;
    if(!Number.isInteger(direction)||direction<0||direction>3)throw Error('请选择有效的塔朝向。');
    if(!selectedTowers.size)throw Error('请先用画笔选中要转向的塔。');
    const towers=board.towers.map((head,id)=>selectedTowers.has(id)?{...head,direction}:head);
    const after={...board,towers};
    const problem=regionTransformError(board,after,members,mode,'转向');
    if(problem)throw Error(problem);
    return after;
  }
  const cw=operation==='cw',turn=cw||operation==='ccw';
  if(!turn&&(!Number.isSafeInteger(operation?.dx)||!Number.isSafeInteger(operation?.dy)))
    throw Error('平移步长须为整数个半格。');
  const offsets=turn?rotationOffsets(Array.from(selected,i=>board.tiles[i]),cw):[operation];
  let issue='';
  for(const offset of offsets){
    const position=t=>turn?rotatedPosition(t,cw,offset):{...t,x:t.x+offset.dx,y:t.y+offset.dy};
    const tiles=board.tiles.map((t,i)=>selected.has(i)?position(t):t);
    const towers=board.towers.map((head,id)=>{
      if(!selectedTowers.has(id))return head;
      const moved=position(head);
      if(turn)moved.direction=(head.direction+(cw?3:1))%4;
      return moved;
    });
    const after={...board,tiles,towers};
    issue=regionTransformError(board,after,members,mode,turn?'旋转':'平移');
    if(!issue&&sameLayerOverlap(board,after,members,selected))issue='选区变换后会与同层普通牌重叠。';
    if(!issue)return after;
  }
  throw Error(issue);
}
function mirrored(t,sym,axes){
  const other=transform(t,sym,axes);
  return xy(other)===xy(t)?[t]:[t,other];
}
export function towerPlan(board,point,direction,height,sym){
  const axes=axesOf(board),first={...point,direction},anchors=mirrored(first,sym,axes);
  if(anchors.length===1&&!atCanvasCenter(first,board)&&sym!=='none'&&transform(first,sym,axes).direction!==direction)
    throw Error('塔位在对称轴上，所选方向无法保持对称。请选择沿对称轴的方向或关闭联动。');
  if(!Number.isInteger(height)||height<1)throw Error('塔高需要是正整数。');
  return anchors.map(anchor=>{
    const tiles=board.tiles.filter(t=>xy(t)===xy(anchor)),levels=new Set(tiles.map(t=>t.z));
    const previous=board.towers.find(t=>xy(t)===xy(anchor));
    if(previous?.protected&&previous.direction!==anchor.direction)
      throw Error('('+xy(anchor)+') 的来源塔头含扩展字段，需要保留原始方向。');
    if(tiles.some(protectedTile)&&(!previous||previous.direction!==anchor.direction))
      throw Error('('+xy(anchor)+') 有含特殊属性的来源牌，需要保留其塔归属和方向。');
    if(levels.size!==tiles.length||tiles.some(t=>t.z<0||t.z>=height))
      throw Error('('+xy(anchor)+') 已有层位超出目标高度或存在重复，请调整高度或先修正已有牌。');
    const missing=Array.from({length:height},(_,z)=>z).filter(z=>!levels.has(z));
    return {anchor,previous,existing:tiles.length,missing};
  });
}
function changes(board,source){
  const byIndex=new Map((source?.tiles||[]).map(t=>[t.index,t])),seen=new Set(),marked=new Set(),previous=new Set(),lines=[];
  let added=0,moved=0,converted=0,deleted=0;
  if(source){
    for(const [i,t] of board.tiles.entries()){
      const old=byIndex.get(t.index);
      if(!old){added++;marked.add(i);lines.push('新增 '+labelOf(t)+' ('+xyz(t)+')');continue;}
      seen.add(old.index);
      const oldTower=source.towers.find(k=>xy(k)===xy(old)),newTower=board.towers.find(k=>xy(k)===xy(t));
      const positionChanged=xyz(old)!==xyz(t)||oldTower?.direction!==newTower?.direction;
      if(positionChanged||old.tile_id!==t.tile_id){
        if(positionChanged)moved++;if(old.tile_id!==t.tile_id)converted++;
        marked.add(i);previous.add(source.tiles.indexOf(old));
        lines.push('Tile '+old.index+'　'+labelOf(old)+' ('+xyz(old)+') → '+labelOf(t)+' ('+xyz(t)+')'+(oldTower?.direction!==newTower?.direction?' · 塔布局改变':''));
      }
    }
    source.tiles.forEach((t,i)=>{if(!seen.has(t.index)){deleted++;previous.add(i);lines.push('删除 Tile '+t.index+'　'+labelOf(t)+' ('+xyz(t)+')');}});
  }
  return {marked,previous,lines,text:'新增 '+added+' 张，删除 '+deleted+' 张，挪动 '+moved+' 张，换型 '+converted+' 张'};
}
export function mountBoard(container,{onAssess,board,source,mode,onSave,onClose,draftId,neighbors,lockedIndices=[],candidateName,sourceName,metrics,sourceMetrics,onExport,exportSelected=false,detailView=false,startEditing=false,fromSource=false}){
  let draftKey=draftId?'level-maker-draft/'+draftId+(fromSource?'/source':''):null;
  let draft=copy(board),past=[],future=[],selected=null,dirty=false,editing=startEditing,disposed=false,saving=false,revision=0,cursor=null;
  let offset={x:0,y:0},brush=-10,towerDirection=null,savedStep=null;
  let checkpointFailed=false;
  const unsavedWarning='未能暂存到浏览器，最新修改仅在当前页面中。请保存后再刷新或离开。';
  function checkpoint(clear=false){
    if(!draftKey)return;
    try{
      if(clear)sessionStorage.removeItem(draftKey);
      else sessionStorage.setItem(draftKey,JSON.stringify({board:draft,offset}));
      checkpointFailed=false;
    }catch(error){
      if(clear||!checkpointFailed)console.warn(clear?'清理编辑草稿失败':'暂存编辑草稿失败',draftKey,error);
      checkpointFailed=!clear;
    }
  }
  try{
    const previous=draftKey&&JSON.parse(sessionStorage.getItem(draftKey));
    const recovered=previous?.board||previous;
    if(recovered&&Array.isArray(recovered.tiles)&&Array.isArray(recovered.towers)){
      if(mode==='D'&&source){
        const originals=new Map(source.tiles.map(t=>[t.index,t]));
        for(const t of recovered.tiles){
          const original=originals.get(t.index);
          if(original?.cropRemovable&&original.tile_id===t.tile_id)t.cropRemovable=true;
          else delete t.cropRemovable;
        }
      }
      for(const t of recovered.tiles){
        const original=source?.tiles[t.index];
        if(original&&isStructure(original))t.protected=original.protected;
      }
      draft=recovered;dirty=editing=true;
      if([previous.offset?.x,previous.offset?.y].every(Number.isInteger))offset=previous.offset;
    }
  }catch(error){console.warn('读取编辑草稿失败',draftKey,error);if(error instanceof SyntaxError)checkpoint(true);}
  let diff=changes(draft,source),closePlay=null,baseOffset={x:0,y:0};
  container.replaceChildren();container.classList.add('board-workbench');
  const top=element('div',null,'be-top'),heading=element('div');
  heading.append(element('h2',source?'原模板与新模板对比':'新模板详情'),element('p'));
  const close=button('×',()=>leave(onClose),'返回候选列表');close.className='be-close';
  const modal=container.closest('dialog'),fullscreen=button('全屏',toggleFullscreen),topButtons=element('div',null,'be-top-buttons');
  topButtons.append(fullscreen,close);top.append(heading,topButtons);container.append(top);
  let fullscreenFallback=false;
  const isExpanded=()=>document.fullscreenElement===container||fullscreenFallback;
  function paintFullscreen(){
    modal?.classList.toggle('be-expanded',isExpanded());
    fullscreen.textContent=isExpanded()?'退出全屏':'全屏';
    fullscreen.setAttribute('aria-pressed',String(isExpanded()));
  }
  async function exitFullscreen(){
    try{await document.exitFullscreen();}catch(error){console.warn('退出编辑全屏失败',error);}
  }
  async function toggleFullscreen(){
    if(isExpanded()){
      fullscreenFallback=false;
      if(document.fullscreenElement===container)await exitFullscreen();
    }else{
      try{await container.requestFullscreen();}catch(error){console.warn('浏览器全屏不可用，改用窗口内全屏',error);fullscreenFallback=true;}
    }
    if(!disposed)paintFullscreen();
  }
  function escapeFullscreen(event){
    if(event.target===modal&&isExpanded()){
      event.preventDefault();
      void toggleFullscreen();
    }
  }
  modal?.addEventListener('cancel',escapeFullscreen,true);
  document.addEventListener('fullscreenchange',paintFullscreen);
  paintFullscreen();
  function leave(next){
    if(saving)return;
    const finish=()=>{checkpoint(true);destroy();next?.();};
    if(!dirty){finish();return;}
    ask('保存本次编辑吗？',checkpointFailed?unsavedWarning:'当前修改已暂存在此浏览器中。',[
      ['继续编辑',()=>{}],['关闭不保存',finish],['保存后关闭',async()=>{if(await save())finish();}]
    ]);
  }
  function ask(title,description,actions,onClose){
    const dialog=element('dialog',null,'be-confirm');
    const heading=element('h3',title),body=element('p',description),buttons=element('div',null,'be-actions');
    dialog.setAttribute('aria-label',title);
    for(const [label,act] of actions)buttons.append(button(label,()=>{dialog.close();act();}));
    dialog.append(heading,body,buttons);container.append(dialog);
    dialog.onclose=()=>{dialog.remove();onClose?.();};dialog.showModal();
  }
  const panel=element('div',null,'be-fields');
  const slider=element('input');slider.type='range';slider.min=-1;slider.value=-1;slider.setAttribute('aria-label','显示层');
  const levelText=element('strong','全部层'),all=button('无限制',()=>setLevel(-1));
  const less=button('−',()=>setLevel(+slider.value-1),'上一层'),more=button('+',()=>setLevel(+slider.value+1),'下一层');
  const [singleWrap,single]=toggle('仅看当前层',false,()=>{magic.clear();refresh();});
  const [markWrap,mark]=toggle('标记挪动',false,paint),[outlineWrap,outline]=toggle('原模板轮廓',false,paint);
  panel.append(element('span','层级','be-label'),all,less,slider,more,levelText,singleWrap);
  container.append(panel);
  const delta=element('p',null,'be-summary'),bar=element('div',null,'be-actions'),editPanel=element('div',null,'be-edit'),
    msg=element('p',null,'be-msg');msg.setAttribute('role','status');
  const summaryLine=element('div',null,'be-summary-line');
  summaryLine.append(delta);container.append(summaryLine,bar,editPanel);
  let adjacent;
  const prev=button('上一候选',()=>leave(adjacent.prev)),next=button('下一候选',()=>leave(adjacent.next));
  function updateNeighbors(){
    adjacent=neighbors(draftId);
    prev.disabled=!adjacent.prev;next.disabled=!adjacent.next;
  }
  updateNeighbors();
  const editButton=button('去编辑',()=>{magic.off();editing=!editing;if(editing)detailView=false;selected=null;refresh();});editButton.className='be-accent';
  const feedback=element('div',null,'be-save-feedback');
  feedback.setAttribute('role','status');feedback.setAttribute('aria-live','polite');
  function report(message,kind='info',warnings=[]){
    if(checkpointFailed&&dirty){
      message=message.replace('草稿已保留。','')+' '+unsavedWarning;
      kind='error';
    }
    feedback.textContent=message;feedback.dataset.kind=kind;
    if(!warnings.length)return;
    const state=boardState(draft,{mode}).state,other=[];
    const categories=[['全遮盖','fullyCovered'],['悬空','floating']];
    const summary=[];
    for(const [label,key] of categories){
      if(warnings.some(w=>w.startsWith(label+'：')))summary.push(label+' '+state.filter(t=>t[key]).length+' 张');
    }
    for(const warning of warnings)if(!categories.some(([label])=>warning.startsWith(label+'：')))other.push(warning);
    summary.push(...other.slice(0,2));
    if(summary.length)feedback.append('　结构提示：'+summary.join(' · '));
    if(other.length>2){
      const details=element('details'),list=element('ul');
      for(const warning of other.slice(2))list.append(element('li',warning));
      details.append(element('summary','另有 '+(other.length-2)+' 项提示'),list);feedback.append(details);
    }
  }
  async function save(){
    if(saving||!dirty)return false;
    const c=counts(draft);
    const manualDraft=fromSource||draft.tiles.some(isStructure)||metrics?.crop?.manualReview?.pending;
    if(!c.total){report('未保存，草稿上没有牌。请至少放置一组三张牌。','error');return false;}
    if(mode!=='D'&&[c.A,c.B].some(n=>n%3)){
      report('未保存，草稿已保留。A '+c.A+' 张（还差 '+missingGroup(c.A)+' 张），B '+c.B+' 张（还差 '+missingGroup(c.B)+' 张）。A、B 各自需要三张成组。','error');
      return false;
    }
    if(mode==='D'&&!manualDraft&&c.total%3){
      report('未保存，草稿已保留。总牌数 '+c.total+' 张，还差 '+missingGroup(c.total)+' 张成组。','error');return false;
    }
    const sourceSave=fromSource?await new Promise(resolve=>ask('如何保存本次编辑？',
      '另存会在本批增加一行。替换会更新你打开编辑时的候选。',[
        ['继续编辑',()=>resolve(null)],['另存新模板',()=>resolve('copy')],['替换当前候选',()=>resolve('replace')]
      ],()=>resolve(null))):undefined;
    if(fromSource&&!sourceSave)return false;
    saving=true;report('正在校验并保存编辑…');refresh();
    try{
      const saved=await onSave(copy(draft),sourceSave);if(disposed)return false;
      if(!saved?.id)throw Error('服务未返回已保存的候选版本。');
      checkpoint(true);draftId=saved.id;draftKey='level-maker-draft/'+saved.id;
      updateNeighbors();
      candidateName=saved.name||candidateName;current.name.textContent=candidateName||current.name.textContent;
      metrics=saved.metrics||metrics;showEvidence();
      exportSelected=saved.exportSelected??exportSelected;pick.textContent=exportSelected?'移出本次导出':'加入本次导出';
      savedStep=fromSource?null:{board:copy(board),offset:{...baseOffset}};baseOffset={...offset};
      if(fromSource){fromSource=false;current.setLabel('新模板');}
      if(saved.board){draft=copy(saved.board);diff=changes(draft,source);}
      lockedIndices=saved.lockedIndices??lockedIndices;
      magic.off();dirty=editing=false;past=[];future=[];selected=null;revision++;board=copy(draft);
      const warnings=mode==='D'?[]:metrics?.structureWarnings||[];
      const outcome=sourceSave==='copy'?'已另存新模板':sourceSave==='replace'?'已替换当前候选':saved.reused?'已复用已有版本':'已保存候选版本';
      report([outcome,candidateName||draftId,saved.selectionNotice].filter(Boolean).join(' · '),'success',warnings);
      return true;
    }catch(err){
      checkpoint();report('未保存，草稿已保留。'+err.message,'error');
      return false;
    }finally{saving=false;if(!disposed)refresh();}
  }
  const saveButton=button('保存编辑',save);saveButton.className='be-accent';
  const pick=button(exportSelected?'移出本次导出':'加入本次导出',()=>{
    exportSelected=onExport();pick.textContent=exportSelected?'移出本次导出':'加入本次导出';
  });
  const issues=element('div');
  const slash=element('span',null,'be-spacer');bar.append(prev,next,issues,slash);
  const viewButton=button('阵型对比',()=>{detailView=!detailView;selected=null;refresh();});
  if(source&&metrics)bar.append(viewButton);
  const playButton=button('试玩当前候选',()=>{
    closePlay=openPlay(draft,candidateName,()=>{closePlay=null;playButton.focus({preventScroll:true});},mode,draftId);
  });

  if(onExport)bar.append(pick);bar.append(editButton,saveButton);
  summaryLine.append(feedback);
  const tools=element('div',null,'be-tools'),instructions=element('p',null,'be-msg be-brush-hint');
  editPanel.append(tools,instructions);
  function chooseBrush(id){magic.off();towerDirection=null;brush=id;erase.checked=false;cursor=null;selected=null;refresh();}
  const brushes=Array.from(letters,(_,i)=>button('',()=>chooseBrush(-10-i)));
  const structures=element('div',null,'be-structures');
  structures.append(...brushes.slice(2));
  const [eraseWrap,erase]=toggle('删除',false,()=>{magic.off();towerDirection=null;cursor=null;refresh();});
  const baseTools=element('div',null,'be-tower-bases');
  baseTools.setAttribute('role','group');baseTools.setAttribute('aria-label','塔底座');
  baseTools.append(element('span','塔底座','be-label'));
  const directions=['上','左','下','右'];
  const baseButtons=directions.map((name,direction)=>{
    const control=button(['↑','←','↓','→'][direction],()=>{
      if(magic.active){magic.apply({towerDirection:direction});return;}
      towerDirection=towerDirection===direction?null:direction;
      erase.checked=false;cursor=null;refresh();
    },'放置向'+name+'塔底座');
    baseTools.append(control);return control;
  });
  const undo=button('撤销',()=>undoRedo(false)),redo=button('重做',()=>undoRedo(true));
  function editOrSave(operation){
    if(saving||disposed)return;
    const auto=!editing;
    if(auto){editing=true;detailView=false;}
    operation();
    if(auto){if(dirty)save();else{editing=false;refresh();}}
  }
  function shift(dx,dy){
    if(!dx&&!dy)return;
    commit(()=>{for(const t of [...draft.tiles,...draft.towers]){t.x+=dx;t.y+=dy;}offset={x:offset.x+dx,y:offset.y+dy};});
  }
  const undoSaved=button('撤回已保存修改',()=>editOrSave(()=>{
    if(savedStep)commit(()=>{draft=copy(savedStep.board);offset={...savedStep.offset};});
  }));
  tools.append(element('span','平移','be-label'));
  const arrows=[];
  for(const [icon,dx,dy] of [['↑',0,-1],['↓',0,1],['←',-1,0],['→',1,0]]){
    const control=button(icon,()=>magic.active?magic.apply({dx,dy}):editOrSave(()=>shift(dx,dy)),'整体平移 '+icon);
    arrows.push(control);tools.append(control);
  }
  const resetShift=button('复位',()=>editOrSave(()=>shift(-offset.x,-offset.y)),'复位整体平移'),offsetLabel=element('span',null,'be-label');
  tools.append(resetShift,element('span','旋转','be-label'));
  const rotationScope=element('select');
  if(mode==='D'){
    rotationScope.setAttribute('aria-label','旋转范围');
    for(const [value,label] of [['board','整板'],['normal','仅非塔区'],['towers','仅塔区'],['towerDirections','仅塔朝向']]){
      const option=element('option',label);option.value=value;rotationScope.append(option);
    }
    tools.append(rotationScope);
  }
  function rotate(kind){
    if(magic.active){magic.apply(kind);return;}
    const scope=mode==='D'?rotationScope.value:'board';
    try{
      const rotated=mode==='D'?rotateRegion(draft,scope,kind):transformBoard(draft,kind);
      commit(()=>{
        draft=rotated;
        if(scope==='board')offset=kind==='cw'?{x:-offset.y,y:offset.x}:{x:offset.y,y:-offset.x};
      });
    }catch(error){report(error.message,'error');}
  }
  const rotateLeft=button('↶',()=>editOrSave(()=>rotate('ccw')),'逆时针 90°');
  const rotateRight=button('↷',()=>editOrSave(()=>rotate('cw')),'顺时针 90°');
  tools.append(rotateLeft,rotateRight,offsetLabel);
  const mirror=button('左右镜像',()=>commit(()=>{
    draft=transformBoard(draft,'x');
    offset={x:-offset.x,y:offset.y};
  })),center=button('居中',()=>{
    if(!draft.tiles.length)return;
    const {state}=boardState(draft,{mode}),view=draft.tiles.map((t,i)=>projection(t,state[i].tower,mode,state[i].depth));
    const xs=view.map(t=>t.x),ys=view.map(t=>t.y);
    shift(Math.round((draft.width-1-Math.min(...xs)-Math.max(...xs))/2),Math.round((draft.height-1-Math.min(...ys)-Math.max(...ys))/2));
  });
  tools.append(mirror,center,...brushes.slice(0,2),baseTools,eraseWrap,undo,redo,undoSaved);
  const magicToggle=button('神奇画笔',()=>{
    magic.toggle();selected=null;cursor=null;towerDirection=null;erase.checked=false;refresh();
  });
  const dragToggle=button('拖动选区',()=>{magic.toggleMove();refresh();});
  const clearSelection=button('清空选区',()=>{magic.clear();refresh();});
  const selectionSize=element('span',null,'be-label');
  const selectionTools=element('div',null,'be-magic-tools');
  selectionTools.append(magicToggle,selectionSize,dragToggle,clearSelection);tools.append(selectionTools,structures);
  let outside=[];
  const locate=button('定位越界',()=>{
    const i=outside.find(i=>i>(selected?.targets[0]?.index??-1))??outside[0];
    if(i===undefined)return;
    magic.clear();
    slider.value=draft.tiles[i].z;
    selected={targets:[{view:current,index:i}]};
    inspect(draft,i,current.label);
    refresh();
  });
  issues.after(locate);
  function clearLayer(above){
    const z=+slider.value;if(z<0)return;
    const remove=t=>above?t.z>z:t.z===z,n=draft.tiles.filter(remove).length;
    if(!n){report('此范围没有牌。');return;}
    ask(above?'删除第 '+(z+1)+' 层以上的牌？':'删除第 '+(z+1)+' 层？','将从草稿删除 '+n+' 张牌，可以撤销。',[
      ['取消',()=>{}],['删除 '+n+' 张',()=>commit(()=>{magic.clear();draft.tiles=draft.tiles.filter(t=>!remove(t));})]
    ]);
  }
  const clear=button('删除本层',()=>clearLayer(false)),clearAbove=button('删除本层以上',()=>clearLayer(true));
  panel.append(clear,clearAbove);
  const checkButton=button('检查阵型',async()=>{
    const checkedRevision=revision;
    try{
      const r=await fetch('/api/validate',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({id:draftId,board:draft,fromSource})});const j=await r.json();
      if(disposed||checkedRevision!==revision)return;
      const problem=j.error||j.errors?.join(' · ')||(!r.ok?'阵型检查失败（'+r.status+'）':'');
      const warnings=j.warnings||[];
      const result=problem&&j.canSaveDraft?'可保存人工草稿。导出前还需处理：'+problem:problem||(mode==='D'?'总牌数已成组，可保存。':draft.tiles.some(isStructure)?'各牌型均已成组，可保存。':'A、B 均已成组，可保存。');
      report(result,problem&&!j.canSaveDraft?'error':problem||warnings.length?'info':'success',warnings);
    }catch(e){if(!disposed&&checkedRevision===revision)report(e.message,'error');}
  });
  bar.insertBefore(checkButton,onExport?pick:editButton);checkButton.after(playButton);
  const compare=element('div',null,'be-compare');container.append(compare);
  function card(label,id){
    const wrap=element('figure',null,'be-card'),title=element('h3',label),canvas=element('canvas'),foot=element('figcaption');
    const name=element('small',id||'');title.append(name);canvas.setAttribute('aria-label',label+'棋盘');canvas.tabIndex=0;
    wrap.append(title,canvas,foot);compare.append(wrap);
    return {canvas,foot,name,label,setLabel(value){this.label=value;title.firstChild.textContent=value;canvas.setAttribute('aria-label',value+'棋盘');}};
  }
  const original=source?card('原模板',sourceName||source.template_id):null;
  const current=card(fromSource?'原模板副本':'新模板',candidateName||draft.template_id||draftId);
  const magic=createMagicBrush({
    canvas:current.canvas,pointOf:e=>eventPoint(current.canvas,e),hits:p=>brushHits(draft,p,options()),
    transform:(indices,op)=>brushTransform(draft,indices,op,mode),commit:b=>commit(()=>{draft=b;}),
    paint,status:brushStatus,error:text=>report(text,'error')
  });
  function brushStatus(){
    const n=magic.indices.size;
    const selectedTypes={};
    for(const i of magic.indices){
      const t=draft.tiles[i];
      if(t&&isStructure(t))selectedTypes[labelOf(t)]=(selectedTypes[labelOf(t)]||0)+1;
    }
    selectionSize.textContent='已选 '+n+' 张'+Object.entries(selectedTypes).map(([k,v])=>' · '+k+' '+v).join('');
    clearSelection.disabled=dragToggle.disabled=!n;
    for(const control of [...arrows,rotateLeft,rotateRight])control.disabled=magic.active&&!n;
    if(magic.active)instructions.textContent=magic.problem||(magic.moving?
      '拖动选中的牌，松开后放置。也可用方向键移动，或点 ↶ / ↷ 旋转选区。':
      '拖刷选牌，Shift 拖刷可移出选区。方向键平移，↶ / ↷ 旋转，点塔底座按钮可原位转向。');
  }
  const legend=element('div',null,'be-legend');
  for(const [cla,label] of [['open','完全无遮盖'],['covered','有遮盖'],['fullyCovered','红框全遮盖'],['floating','蓝框悬空'],['moved','挪动 / 新增'],['lock','原方案锁定 / 特殊属性']]){
    const item=element('span',label);item.prepend(element('i',null,'be-key '+cla));legend.append(item);
  }
  if(source)legend.append(markWrap,outlineWrap);
  const details=element('details',null,'be-coords'),rows=element('ol');details.append(element('summary','查看变化坐标'),rows);
  details.ontoggle=()=>{if(details.open){rows.replaceChildren(...diff.lines.map(s=>element('li',s)));}};
  container.append(legend,msg);if(source)container.append(details);
  let cropState=element('div',null,'crop-tags');
  if(mode==='D')panel.append(cropState);
  const summary=element('details',null,'be-evidence');
  function showEvidence(){
    summary.replaceChildren();if(!metrics)return;
    summary.append(element('summary','候选摘要与分层明细'));
    const facts=element('div',null,'be-facts');
    for(const [label,key,suffix] of [['Tile 总数','count',' 张'],['塔占比','towerRatio','%'],['非塔层数','layers',' 层'],['非塔 A','ordinaryA',' 张'],['非塔 B','ordinaryB',' 张'],['塔内 A','towerA',' 张'],['塔内 B','towerB',' 张'],['开局高亮','highlightCount',' 张']]){
      const cell=element('div');cell.append(element('small',label),element('strong',(sourceMetrics&&sourceMetrics[key]!=null?sourceMetrics[key]+' → ':'')+(metrics[key]??'—')+suffix));facts.append(cell);
    }
    if(onAssess&&!fromSource){
      const assessment=element('div','正在评估阵型…','parts quality-detail');
      assessment.dataset.assess=draftId;
      summary.append(assessment);
      onAssess();
    }
    summary.append(facts);
    if(mode==='D'){
      const tags=cropStatusTags(draftId,metrics);
      tags.setAttribute('role','group');tags.setAttribute('aria-label','当前版本');
      cropState.replaceWith(tags);cropState=tags;
      if(metrics.crop)summary.append(element('p',cropSummary(metrics.crop)));
    }
    if(mode!=='D'&&metrics.structureWarnings?.length){
      summary.append(element('p','手工精修结构提示'));
      const list=element('ul');for(const issue of metrics.structureWarnings)list.append(element('li',issue));summary.append(list);
    }
    if(source){const line=element('p','外轮廓差 '+(metrics.outlineDelta??'—')+'% · 高亮变化 '+(metrics.highlightDelta??'—')+' 个位置 · 后续揭露差 '+(metrics.revealDelta??'—')+'%');summary.append(line);}
    function evidenceTable(headers,body){
      if(!body.length)return;const table=element('table'),head=table.createTHead().insertRow(),tbody=table.createTBody();
      for(const text of headers)head.append(element('th',text));
      for(const values of body){const row=tbody.insertRow();for(const text of values)row.insertCell().textContent=text;}
      summary.append(table);
    }
    const before=sourceMetrics?.visibleAreas||{},after=metrics.visibleAreas||{};
    const layers=[...new Set([...Object.keys(before),...Object.keys(after)])].sort((a,b)=>a-b);
    evidenceTable(['非塔层','原可见面积','新可见面积'],layers.map(k=>[Number(k)+1,before[k]??'—',after[k]??'—']));
    const waves=metrics.revealWaves||[],oldWaves=metrics.sourceRevealWaves||[];
    evidenceTable(['揭露轮次','原模板张数','新模板张数'],Array.from({length:Math.max(waves.length,oldWaves.length)},(_,i)=>[i+1,source?(oldWaves[i]??0):'—',waves[i]??0]));
  }
  const geometry=element('div',null,'be-geometry');
  container.insertBefore(geometry,compare);geometry.append(compare,summary);
  showEvidence();
  let issueStates=[],updateIssueSelection;
  function options(){return {mode,minPixelRatio:2,layer:Number(slider.value),onlyLayer:single.checked};}
  function paint(){
    if(disposed)return;const opt=options();
    function draw(view,b,changed,extra){
      const {state,order}=boardState(b,opt);drawBoard(view.canvas,b,{...opt,...extra,changed:mark.checked?changed:null,lockedIndices});
      view.foot.textContent='显示 '+order.length+' 张 · 完全无遮盖 '+order.filter(i=>state[i].open).length+' 张'+(view.issueSummary||'');
      if(mode==='D'){
        const size=cropDimensions(b),label=view===current&&editing?'草稿外框':'模板外框';
        const fit=size?(size.fits?'符合':'超过')+` ${cropFrame.width} × ${cropFrame.height} 间隔`:'暂无牌';
        const measure=element('strong',label+' '+(size?size.width+' × '+size.height+' 格':'—')+' · '+fit);
        if(size?.downOverflow)measure.append(` · 向下塔末端 ${size.downOverflow} 行，超过 ${cropFrame.downLimit} 行`);
        measure.className='be-projected-size';measure.dataset.fits=String(size?size.fits&&!size.downOverflow:'');
        view.foot.prepend(measure,' · ');
      }
    }
    if(original&&!original.canvas.parentElement.hidden)draw(original,source,diff.previous,selectionFor(original));
    draw(current,magic.preview||draft,diff.marked,{...selectionFor(current),brushIndices:magic.indices,highlightType:editing&&!magic.active&&brush<=-12?brush:null,editing,cursor:editing?cursor:null,outline:outline.checked?source:null});
  }
  function selectionFor(view){
    const target=selected?.targets.find(t=>t.view===view);
    return target?{selected:target.index,issueKind:selected.kind}:{};
  }
  function showIssues(detail){
    const sides=original&&!detail?[[original,source],[current,draft]]:[[current,draft]];
    const states=sides.map(([,b])=>boardState(b,{mode}).state);
    if(states.length!==issueStates.length||states.some((state,i)=>state!==issueStates[i])){
      issueStates=states;
      const boards=sides.map(([view,b],i)=>{
        const state=states[i];
        view.issueSummary=' · 全遮盖 '+state.filter(t=>t.fullyCovered).length+' 张 · 悬空 '+state.filter(t=>t.floating).length+' 张';
        return {view,board:b,state};
      });
      updateIssueSelection=renderIssueControls(issues,boardIssueGroups(boards),location=>{
        magic.clear();selected=location;cursor=null;slider.value=location.t.z;
        const target=location.targets.at(-1),labels=[...new Set(location.targets.map(t=>t.view.label))];
        inspect(target.b,target.index,labels.join(' / '));
        refresh();
      });
    }
    updateIssueSelection(selected);
  }
  function setLevel(z){magic.clear();cursor=null;slider.value=Math.max(-1,Math.min(+slider.max,z));selected=null;refresh();}
  function refresh(){
    const c=counts(draft);
    structures.hidden=!editing;
    if(mode==='D'){
      const state=boardState(draft,{mode}).state;
      outside=draft.tiles.flatMap((t,i)=>outsideFrame(t,state[i])?[i]:[]);
      locate.textContent='定位越界（'+outside.length+'）';
    }
    locate.hidden=!outside.length;
    for(const [i,b] of brushes.entries()){
      const type=letters[i],n=c[type]??draft.tiles.filter(t=>t.tile_id===-10-i).length,left=missingGroup(n);
      b.textContent=type+' '+n+' ('+left+')';b.setAttribute('aria-label',type+' 笔刷，共 '+n+' 张，还差 '+left+' 张成组');
      b.title=left?`现有 ${n} 张 ${type} 牌，再加 ${left} 张即可三张成组。`:`${type} 牌共 ${n} 张，已成组。`;
      b.setAttribute('aria-pressed',String(!magic.active&&!erase.checked&&towerDirection===null&&brush===-10-i));
      b.classList.toggle('be-incomplete',Boolean(left));
    }
    slider.max=Math.max(0,...draft.tiles.map(t=>t.z),...(source?.tiles||[]).map(t=>t.z))+(editing?1:0);
    const z=+slider.value;levelText.textContent=z<0?'全部层':'第 '+(z+1)+' 层';single.disabled=z<0;
    if(single.disabled)single.checked=false;
    less.disabled=z<0;more.disabled=z>=+slider.max;
    const totals=[];
    if(source)totals.push('原模板 '+source.tiles.length+' 张');
    totals.push('候选 '+board.tiles.length+' 张');
    if(editing||dirty)totals.push('草稿 '+c.total+' 张');
    delta.textContent=totals.join(' → ')+(source?' · '+diff.text:'');
    editPanel.hidden=detailView&&!editing;
    for(const control of [instructions,mirror,center,...brushes,baseTools,eraseWrap,clear,clearAbove])control.hidden=!editing;
    selectionTools.hidden=!editing;
    magicToggle.setAttribute('aria-pressed',String(magic.active));
    dragToggle.setAttribute('aria-pressed',String(magic.moving));
    for(const control of [selectionSize,dragToggle,clearSelection])control.hidden=!magic.active;
    current.canvas.classList.toggle('be-brush-active',magic.active);
    current.canvas.classList.toggle('be-drag-active',magic.moving);
    for(const control of arrows){
      const label=(magic.active?'选区平移 ':'整体平移 ')+control.textContent;
      control.title=label;control.setAttribute('aria-label',label);
    }
    rotationScope.disabled=magic.active;
    for(const control of [mirror,center])control.disabled=magic.active;
    undo.hidden=redo.hidden=!editing;undoSaved.hidden=editing||!savedStep;
    editButton.hidden=editing&&dirty;saveButton.hidden=!editing||!dirty;
    saveButton.disabled=saving;saveButton.textContent=saving?'正在保存…':'保存编辑';editButton.textContent=editing?'退出编辑':'去编辑';
    pick.hidden=fromSource;pick.disabled=dirty||saving||(mode==='D'&&!cropCanExport(metrics));undo.disabled=!past.length;redo.disabled=!future.length;
    clear.disabled=z<0||!draft.tiles.some(t=>t.z===z);clearAbove.disabled=z<0||!draft.tiles.some(t=>t.z>z);
    resetShift.disabled=magic.active||(!offset.x&&!offset.y);offsetLabel.textContent='X '+offset.x+' / Y '+offset.y;
    baseButtons.forEach((b,d)=>{
      const label=magic.active?'选中塔转向'+directions[d]:'放置向'+directions[d]+'塔底座';
      b.title=label;b.setAttribute('aria-label',label);
      b.setAttribute('aria-pressed',String(towerDirection===d));
    });
    instructions.textContent=towerDirection!==null?'点击空位放置两张'+labelOf({tile_id:brush})+' 牌的塔，点牌型笔刷可继续叠牌。':erase.checked?'单击删除，Q / E 切换 A / B 笔刷。':(z<0?'左键向上叠牌':'左键放牌或改型')+'，Shift + 左键改型，右键删除，Q / E 切换 A / B。';
    brushStatus();
    editPanel.inert=saving;panel.inert=saving;
    const detail=detailView&&!editing;
    container.classList.toggle('be-detail-view',detail);
    viewButton.hidden=editing;viewButton.textContent=detail?'阵型对比':'查看候选摘要';
    heading.firstElementChild.textContent=fromSource?'在原模板基础上编辑':detail?'候选详情':source?'原模板与新模板对比':'新模板详情';
    heading.lastElementChild.hidden=!detail;heading.lastElementChild.textContent=detail?(candidateName||draftId||'新模板'):'';
    if(original)original.canvas.parentElement.hidden=detail;
    if(detail){summary.open=true;outlineWrap.hidden=true;}else{outlineWrap.hidden=false;}
    summary.hidden=dirty||editing||!metrics;
    if(!detail)summary.open=false;
    showIssues(detail);
    if(details.open)rows.replaceChildren(...diff.lines.map(s=>element('li',s)));
    paint();
  }
  function snapshot(){return {board:copy(draft),offset:{...offset}};}
  function afterChange(){
    dirty=true;revision++;selected=null;cursor=null;msg.textContent='';diff=changes(draft,source);checkpoint();
    report('草稿已修改，可撤销或保存编辑。','draft');refresh();
  }
  function commit(change){
    if(saving||disposed)return;
    const before=snapshot();change();
    const previousTiles=new Set(before.board.tiles.map(xy)),remainingTiles=new Set(draft.tiles.map(xy));
    draft.towers=draft.towers.filter(t=>remainingTiles.has(xy(t))||!previousTiles.has(xy(t)));
    if(JSON.stringify(draft)===JSON.stringify(before.board)){offset=before.offset;return;}
    const fixedHeads=(mode==='D'?board:source||before.board).towers.filter(t=>t.protected);
    if(fixedHeads.some(t=>!draft.towers.some(h=>h.index===t.index&&xy(h)===xy(t)&&h.direction===t.direction))){
      draft=before.board;offset=before.offset;report('这次操作会改变含扩展字段的来源塔头，已保留原位和方向。','error');refresh();return;
    }
    const guarded=before.board.tiles.filter(t=>protectedTile(t,mode));
    const key=(t,b)=>[xyz(t),t.tile_id,t.index??'',b.towers.find(k=>xy(k)===xy(t))?.direction??''].join('/');
    const after=guarded.length?new Set(draft.tiles.map(t=>key(t,draft))):null;
    if(guarded.some(t=>!after.has(key(t,before.board)))){
      draft=before.board;offset=before.offset;report('这次操作会改变含特殊属性的来源牌，已保留原位。','error');refresh();return;
    }
    invalidate(draft);past.push(before);if(past.length>80)past.shift();future=[];afterChange();
  }
  function undoRedo(forward){
    if(saving)return;
    const src=forward?future:past,dst=forward?past:future;if(!src.length)return;
    magic.clear();dst.push(snapshot());const restored=src.pop();draft=restored.board;offset=restored.offset;afterChange();
  }
  function inspect(b,i,label){
    if(i==null){msg.textContent='空位';return;}
    const t=b.tiles[i],f=boardState(b,options()).state[i];
    const parts=[label,'Tile '+i+' · '+labelOf(t)+' ('+xyz(t)+')','第 '+(t.z+1)+' 层',
      f.open?'完全无遮盖':'有遮盖'];
    if(f.tower)parts.push('塔内 · '+['上','左','下','右'][f.tower.direction]);
    else if(!t.z)parts.push('位于底层');
    else if(f.supports.length)parts.push('下层承接 '+f.supports.map(s=>'Tile '+s.ordinal+'（'+Number(s.area.toFixed(2))+'/4 压盖）').join('、'));
    parts.push(...f.errors);
    if(lockedIndices.includes(t.index))parts.push('原生成方案锁定，精修可调整');
    if(protectedTile(t,mode))parts.push('特殊属性牌，保留原位');
    else if(t.cropRemovable)parts.push('固定图案，可移动或裁去');
    if(f.tower?.protected)parts.push('来源塔头含扩展字段，保留原位和方向');
    msg.textContent=parts.join('　·　');
  }
  function target(point,action,convert=false){
    const z=+slider.value,i=tileAt(draft,point,options()),t=draft.tiles[i];
    let anchor={x:Math.round(point.x-1),y:Math.round(point.y-1),z:Math.max(0,z)};
    if(action==='base')anchor.z=0;
    if(action==='brush'){
      if(convert&&t&&(z<0||t.z===z))return {i,t,anchor:t,convert:true};
      if(z>=0&&t?.z===z)return {i,t,anchor:t,convert:true};
      if(z<0){
        if(t&&draft.towers.some(k=>xy(k)===xy(t)))anchor={x:t.x,y:t.y,z:0};
        for(const v of draft.tiles)if(Math.abs(v.x-anchor.x)<2&&Math.abs(v.y-anchor.y)<2)anchor.z=Math.max(anchor.z,v.z+1);
      }
    }
    return {i,t,anchor,convert:false};
  }
  function click(point,action,convert=false){
    if(saving||disposed)return;
    const z=+slider.value,hit=target(point,action,convert),{i,t,anchor}=hit;
    if(!editing){selected={targets:[{view:current,index:i}]};inspect(draft,i,current.label);refresh();return;}
    if(action==='base'){
      try{
        const tower=newTower(draft,anchor,towerDirection,brush,mode);
        commit(()=>{
          draft.towers.push(tower.head);draft.tiles.push(...tower.tiles);
          if(single.checked&&+slider.value>1)slider.value=1;
        });
      }catch(error){report(error.message,'error');}
      return;
    }
    if((action==='remove'||convert)&&(!t||(z>=0&&t.z!==z))){report('当前层的这个位置没有牌');return;}
    if(mode==='D'&&hit.convert&&t.cropRemovable){
      report('这张牌的图案已固定，可以移动或裁去。','error');return;
    }
    commit(()=>{
      if(action==='remove')draft.tiles.splice(i,1);
      else if(hit.convert)t.tile_id=brush;
      else draft.tiles.push({...anchor,tile_id:brush});
    });
  }
  const canvas=current.canvas;
  const actionFor=right=>(right||erase.checked)?'remove':towerDirection!==null?'base':'brush';
  function pointer(e){
    if(!editing||saving)return;
    const action=actionFor(e.buttons===2||e.button===2),point=eventPoint(canvas,e);
    const {t,anchor,convert}=target(point,action,e.shiftKey);
    const remove=action==='remove',at=remove?t:anchor;
    if(!at||(remove&&+slider.value>=0&&at.z!==+slider.value)){cursor=null;paint();return;}
    const tower=draft.towers.find(k=>xy(k)===xy(at));
    const depth=mode==='D'&&tower?draft.tiles.filter(v=>xy(v)===xy(at)&&v.z<at.z).length:at.z;
    cursor={...projection(at,tower,mode,depth),anchorX:at.x,anchorY:at.y,remove,label:action==='base'?'塔底座 '+['↑','←','↓','→'][towerDirection]:(remove?'删除':(convert?'改为 ':'')+labelOf({tile_id:brush}))+' · 第 '+(at.z+1)+' 层'};
    drawBoard(canvas,draft,{...options(),...selectionFor(current),editing,cursor,changed:mark.checked?diff.marked:null,lockedIndices,outline:outline.checked?source:null});
  }
  canvas.onpointermove=e=>{if(magic.active)magic.move(e);else pointer(e);};
  canvas.onpointerup=e=>{if(magic.active)magic.finish(e);};
  canvas.onlostpointercapture=canvas.onpointercancel=e=>magic.cancelPointer(e);
  canvas.onpointerleave=()=>{cursor=null;paint();};
  canvas.onpointerdown=e=>{
    if(![0,2].includes(e.button)||(!editing&&e.button===2))return;
    e.preventDefault();canvas.focus({preventScroll:true});
    if(magic.active){if(!saving)magic.start(e);return;}
    click(eventPoint(canvas,e),actionFor(e.button===2),e.shiftKey);pointer(e);
  };
  canvas.oncontextmenu=e=>{if(editing)e.preventDefault();};
  if(original)original.canvas.onclick=e=>{
    const i=tileAt(source,eventPoint(original.canvas,e),options());selected={targets:[{view:original,index:i}]};inspect(source,i,original.label);refresh();
  };
  container.onkeydown=e=>{
    if(!editing||saving||e.target.closest('dialog.be-confirm')||e.target.matches('input,select,textarea'))return;
    if((e.metaKey||e.ctrlKey)&&e.key.toLowerCase()==='z'){e.preventDefault();undoRedo(e.shiftKey);return;}
    if(e.ctrlKey||e.metaKey||e.altKey)return;
    const key=e.key.toLowerCase();
    if(key==='q'||key==='e'){e.preventDefault();chooseBrush(key==='q'?-10:-11);return;}
    const arrows={ArrowUp:[0,-1],ArrowDown:[0,1],ArrowLeft:[-1,0],ArrowRight:[1,0]};
    if(magic.active&&arrows[e.key]){
      e.preventDefault();const [dx,dy]=arrows[e.key];magic.apply({dx,dy});return;
    }
    if(magic.active||e.target!==canvas)return;
    if(arrows[e.key]){
      e.preventDefault();cursor||={x:8,y:9};const [dx,dy]=arrows[e.key];
      cursor={x:Math.max(0,Math.min(16,(cursor.anchorX??cursor.x)+dx)),y:Math.max(0,Math.min(18,(cursor.anchorY??cursor.y)+dy))};paint();
    }else if(['Enter',' '].includes(e.key)&&cursor){e.preventDefault();click({x:(cursor.anchorX??cursor.x)+1,y:(cursor.anchorY??cursor.y)+1},actionFor(false),e.shiftKey);}
  };
  slider.oninput=()=>setLevel(+slider.value);
  msg.textContent=dirty?'已恢复编辑草稿':'点选牌可查看坐标、遮盖和下层承接。';
  const observer=new ResizeObserver(()=>{if(container.isConnected)paint();else destroy();});
  for(const view of [original,current])if(view)observer.observe(view.canvas,{box:'device-pixel-content-box'});
  function destroy(){
    magic.off();disposed=true;closePlay?.();observer.disconnect();container.onkeydown=null;container.classList.remove('board-workbench');
    document.removeEventListener('fullscreenchange',paintFullscreen);
    modal?.removeEventListener('cancel',escapeFullscreen,true);modal?.classList.remove('be-expanded');
    if(document.fullscreenElement===container)void exitFullscreen();
  }
  if(dirty)report('已恢复编辑草稿。');
  refresh();return destroy;
}
