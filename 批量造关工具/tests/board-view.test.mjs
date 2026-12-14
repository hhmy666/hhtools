import test from 'node:test';
import assert from 'node:assert/strict';
import {boardState, cropDimensions, drawBoard, hitTile, outlineSegments} from '../frontend/board-view.js';

const tile=(x,y,z)=>({x,y,z,tile_id:-10});

test('D 模式按 12×14 个间隔居中绘制参考框，普通模式保留 13×15',t=>{
  const previousWindow=Object.getOwnPropertyDescriptor(globalThis,'window');
  Object.defineProperty(globalThis,'window',{value:{devicePixelRatio:4},configurable:true});
  t.after(()=>previousWindow?Object.defineProperty(globalThis,'window',previousWindow):delete globalThis.window);
  const rectangles=[];
  const context={
    setTransform(){},fillRect(){},translate(){},beginPath(){},moveTo(){},lineTo(){},stroke(){},arc(){},fill(){},
    setLineDash(dash){this.dash=dash;},
    strokeRect(...rect){rectangles.push({rect,dash:this.dash});}
  };
  const canvas={clientWidth:360,clientHeight:400,getContext:()=>context,
    getBoundingClientRect:()=>({width:360.25,height:400.5})};
  for(const mode of ['B','D'])drawBoard(canvas,{tiles:[],towers:[]},{mode});
  assert.deepEqual([canvas.width,canvas.height],[1441,1602]);
  const unit=360.25/18;
  assert.equal(rectangles.length,2);
  assert.deepEqual(rectangles[0].rect,[2.5*unit,2.5*unit,13*unit,15*unit]);
  assert.deepEqual(rectangles[1].rect,[3*unit,3*unit,12*unit,14*unit]);
  assert.ok(rectangles[0].dash.length&&rectangles[0].dash.every(n=>n>0));
});

test('D 模式外框计入四向展开的 2×2 牌面，用塔深度计五分之一格',()=>{
  const normal={tiles:[tile(1,1,0),tile(11,13,0)],towers:[]};
  assert.deepEqual(cropDimensions(normal),{width:12,height:14,fits:true});
  const shift=t=>({...t,x:t.x+2,y:t.y+2});
  assert.deepEqual(cropDimensions({...normal,tiles:normal.tiles.map(shift)}),cropDimensions(normal));
  for(const [x,y,direction,width,height] of [[11,13,3,12.2,14],[1,1,1,12.2,14],
    [1,1,0,12,14.2],[11,13,2,12,14.2]]){
    const b={tiles:[...normal.tiles,tile(x,y,7)],towers:[{x,y,direction}]};
    assert.deepEqual(cropDimensions(b),{width,height,fits:false});
  }
  assert.equal(cropDimensions({tiles:[],towers:[]}),null);
});

test('向下塔按首张零偏移校验，外框合格时也能识别末端越界',()=>{
  const board={tiles:Array.from({length:6},(_,z)=>tile(3,14,z)),towers:[{x:3,y:14,direction:2}]};
  assert.deepEqual(cropDimensions(board),{width:2,height:3,fits:true});
  board.tiles.push(tile(3,14,6));
  assert.deepEqual(cropDimensions(board),{width:2,height:3.2,fits:true,downOverflow:16.2});
});

test('原模板轮廓包含逐层展开的九张塔牌，点选也使用同一坐标',()=>{
  const board={tiles:Array.from({length:9},(_,z)=>tile(8,9,z)),towers:[{x:8,y:9,direction:3}]};
  const xs=outlineSegments(board).flatMap(([x,,xx])=>[x,xx]);
  assert.equal(Math.max(...xs),10+8*16/85);
  const canvas={clientWidth:360,clientHeight:400,getBoundingClientRect:()=>({left:0,top:0})};
  assert.equal(hitTile(canvas,board,{clientX:223,clientY:190}).z,8);
  assert.equal(Math.max(...outlineSegments(board,{layer:0}).flatMap(([x,,xx])=>[x,xx])),10);
});

test('承接牌序号、覆盖面积、悬空以及分层查看时的高亮',()=>{
  const board={tiles:[tile(7,9,0),tile(9,9,0),tile(8,9,1),tile(14,15,2)],towers:[]};
  const {state}=boardState(board);
  assert.deepEqual(state[2].supports,[{ordinal:0,area:2},{ordinal:1,area:2}]);
  assert.equal(state[0].covered,2);
  assert.ok(state[3].errors.some(e=>e.includes('悬空')));
  const view=boardState(board,{layer:0,onlyLayer:true});
  assert.deepEqual(view.order,[0,1]);assert.equal(view.state[0].open,true);
});

import {cropSummary,cropTags,newTower,rotateRegion,symmetry,towerPlan} from '../frontend/board.js';

test('旋转操作使用统一标签，摘要区分整板、分区与塔原位转向，旧报告仍可读取',()=>{
  for(const [fields,label] of [
    [{rotation:90},'整板顺时针旋转 90°'],
    [{rotation:0,normalRotation:-90,towerRotation:0},'非塔区逆时针旋转 90°'],
    [{rotation:0,normalRotation:0,towerRotation:180},'塔区旋转 180°'],
    [{rotation:0,normalRotation:90,towerRotation:-90},'非塔区顺时针旋转 90°，塔区逆时针旋转 90°'],
    [{rotation:0,normalRotation:90,towerRotation:90,rotationScope:'regions'},'非塔区顺时针旋转 90°，塔区顺时针旋转 90°'],
    [{rotation:0,normalRotation:90,towerRotation:-90,rotationScope:'regions',towerDirectionOnly:true},'非塔区顺时针旋转 90°，塔头原位，塔朝向逆时针旋转 90°'],
    [{rotation:0,normalRotation:0,towerRotation:90,rotationScope:'towerDirections'},'塔头原位，塔朝向顺时针旋转 90°'],
  ]){
    const crop={...fields,removed:0,before:[6,5],after:[5,6]};
    assert.ok(cropSummary(crop).startsWith(label));
    assert.deepEqual(cropTags(crop),[['rotated','已旋转']]);
  }
});

test('分区旋转绕本区中心，保留原始序号、层级、属性及另一区域',()=>{
  const normal=[tile(3,5,0),tile(6,5,1)];
  const towers=[{x:11,y:9,direction:0},{x:11,y:13,direction:2}];
  const board={width:17,height:19,tiles:[...normal,...towers.flatMap(t=>[tile(t.x,t.y,0),tile(t.x,t.y,2)])]
    .map((t,index)=>({...t,index})),towers:towers.map((t,index)=>({...t,index}))};
  const normalTurn=rotateRegion(board,'normal','cw');
  assert.deepEqual(normalTurn.tiles.slice(0,2),[{...board.tiles[0],x:4,y:4},{...board.tiles[1],x:4,y:7}]);
  assert.deepEqual(normalTurn.tiles.slice(2),board.tiles.slice(2));
  assert.deepEqual(normalTurn.towers,board.towers);
  assert.deepEqual(rotateRegion(normalTurn,'normal','ccw'),board);
  const towerTurn=rotateRegion(board,'towers','ccw');
  assert.deepEqual(towerTurn.tiles.slice(0,2),board.tiles.slice(0,2));
  assert.deepEqual(towerTurn.tiles.slice(2),board.tiles.slice(2).map(t=>({...t,x:t.y,y:11})));
  assert.deepEqual(towerTurn.towers,board.towers.map(t=>({...t,x:t.y,y:11,direction:(t.direction+1)%4})));
  assert.deepEqual(rotateRegion(towerTurn,'towers','cw'),board);
  const directions=rotateRegion(board,'towerDirections','cw');
  assert.deepEqual(directions.tiles,board.tiles);
  assert.deepEqual(directions.towers,board.towers.map(t=>({...t,direction:(t.direction+3)%4})));
});

test('分区旋转原子地拒绝改变保护牌、塔归属或新增展开相交',()=>{
  const board={tiles:[tile(4,8,0),tile(12,8,0),tile(8,4,0),tile(8,4,2)],towers:[{x:8,y:4,direction:0}]};
  const before=structuredClone(board);
  assert.throws(()=>rotateRegion(board,'normal','cw'),/共用锚点/);
  assert.deepEqual(board,before);
  const spread={tiles:[tile(12,7,0),...Array.from({length:17},(_,z)=>tile(8,7,z))],towers:[{x:8,y:7,direction:0}]};
  assert.throws(()=>rotateRegion(spread,'towerDirections','cw'),/展开.*相交/);
  const edge={tiles:[0,1,2].map(z=>tile(16,7,z)),towers:[{x:16,y:7,direction:0}]};
  assert.throws(()=>rotateRegion(edge,'towerDirections','cw'),/超出画布/);
  spread.tiles[0].x=15;
  spread.towers[0].protected=true;
  assert.throws(()=>rotateRegion(spread,'towers','cw'),/扩展字段/);
  delete spread.towers[0].protected;
  spread.tiles[1].protected=true;
  assert.throws(()=>rotateRegion(spread,'towerDirections','cw'),/特殊属性/);
  assert.throws(()=>rotateRegion({tiles:[],towers:[]},'normal','cw'),/没有普通牌/);
});

test('带扩展字段的塔头允许补高，禁止转向，普通塔仍可转向',()=>{
  const board={tiles:[tile(4,8,0),tile(12,8,0)],towers:[{x:4,y:8,direction:1,protected:true},{x:12,y:8,direction:3}]};
  assert.throws(()=>towerPlan(board,{x:4,y:8},2,3,'none'),/扩展字段/);
  assert.deepEqual(towerPlan(board,{x:4,y:8},1,3,'none')[0].missing,[1,2]);
  assert.equal(towerPlan(board,{x:12,y:8},2,3,'none')[0].anchor.direction,2);
});

test('正中央单塔可独立朝左，上方塔仍按左右轴镜像',()=>{
  const board={width:17,height:19,tiles:[tile(8,3,0),tile(8,9,0)],towers:[{x:8,y:3,direction:0},{x:8,y:9,direction:1}]};
  assert.equal(symmetry(board,'x'),'x');
  assert.equal(towerPlan(board,{x:8,y:9},1,4,'x')[0].anchor.direction,1);
  assert.throws(()=>towerPlan(board,{x:8,y:3},1,4,'x'),/无法保持对称/);
});

test('对称建塔按每个锚点现有层补齐，规划时保留棋盘、旧牌和来源序号',()=>{
  const board={tiles:[{...tile(4,8,2),index:5,tile_id:-11},tile(12,8,0)],towers:[]};
  const before=structuredClone(board),plan=towerPlan(board,{x:4,y:8},1,3,'x');
  assert.deepEqual(board,before);
  assert.deepEqual(plan.map(p=>[p.anchor.x,p.anchor.direction,p.existing,p.missing]),[[4,1,1,[0,1]],[12,3,1,[1,2]]]);
  assert.throws(()=>towerPlan(board,{x:4,y:8},1,2,'x'),/超出目标/);
  board.tiles[0].protected=true;
  assert.throws(()=>towerPlan(board,{x:4,y:8},1,3,'x'),/特殊属性/);
});

test('精修可建低于生成门槛的塔，已占用高层、联动方向冲突均给出原因',()=>{
  const board={tiles:[tile(4,8,0),tile(12,8,0)],towers:[]};
  assert.deepEqual(towerPlan(board,{x:4,y:8},0,1,'none')[0].missing,[]);
  assert.throws(()=>towerPlan(board,{x:8,y:8},1,4,'x'),/无法保持对称/);
  board.towers=[{x:3,y:9,direction:1},{x:13,y:9,direction:3}];
  assert.equal(towerPlan(board,{x:4,y:8},0,2,'none')[0].missing.length,1);
  board.tiles.push(tile(4,8,3));
  assert.throws(()=>towerPlan(board,{x:4,y:8},0,2,'none'),/超出目标/);
});

test('多牌合盖只变暗，红框仅标同锚点问题对的端点且按牌去重',()=>{
  const board={tiles:[tile(4,4,0),tile(3,4,1),tile(5,4,1),tile(12,10,0),tile(12,10,1),tile(12,10,3)],towers:[]};
  const {state,coverPairs}=boardState(board);
  assert.equal(state[0].covered,4);
  assert.deepEqual(state.map(t=>t.fullyCovered),[false,false,false,true,true,true]);
  assert.deepEqual(coverPairs,[{lower:3,upper:4},{lower:4,upper:5}]);
  assert.deepEqual(state.map(t=>t.floating),[false,false,false,false,false,true]);
  const filtered=boardState(board,{layer:0,onlyLayer:true}).state;
  assert.equal(filtered[3].open,true);
  assert.equal(filtered[3].fullyCovered,true);
  assert.equal(filtered[5].floating,true);
});

test('隔层全遮盖排除中间承接，投影边界相切可命中，塔偏移进入一小部分即排除',()=>{
  const range=[tile(8,8,0),tile(8,8,2)];
  const board={tiles:[...range,tile(10,8,1)],towers:[]};
  const filtered=boardState(board);
  assert.equal(filtered.coverPairs.length,1);
  assert.equal(filtered.state[1].floating,true);
  const tower={...board,towers:[{x:10,y:8,direction:1}]};
  const {state,coverPairs}=boardState(tower);
  assert.equal(coverPairs.length,0);
  assert.equal(state[1].floating,false);
  assert.deepEqual(state[1].supports,[{ordinal:2,area:2*16/85}]);
  assert.equal(state[2].floating,false);
  assert.equal(boardState({...tower,towers:[{x:8,y:8,direction:0}]}).coverPairs.length,0);
});

test('遮盖与承接使用与渲染相同的塔深度，D 模式按实际塔内序号',()=>{
  const board={tiles:[tile(8,6,0),tile(10,6,0),tile(10,6,2)],towers:[{x:10,y:6,direction:1}]};
  const normal=boardState(board),crop=boardState(board,{mode:'D'});
  assert.equal(normal.state[0].covered,2*32/85);
  assert.equal(crop.state[0].covered,.4);
  assert.equal(crop.state[2].floating,true);
  assert.equal(crop.state[2].fullyCovered,false);
});

test('整排靠近和逐塔转向分别显示，原样与削牌标签随实际结果变化',()=>{
  const move={source:[4,13],anchor:[4,12],fromDirection:2,direction:2};
  const crop={rotationScope:'individual',towerMoves:[move,{...move,source:[6,13],anchor:[6,12]}],removed:0};
  assert.match(cropSummary(crop),/2 座塔向上平移 1 个间隔/);
  assert.deepEqual(cropTags(crop),[['translated','已平移塔']]);
  crop.towerMoves[0]={...move,anchor:[4,13],direction:0};
  crop.removed=1;
  assert.match(cropSummary(crop),/1 座塔转向，1 座塔向上平移 1 个间隔/);
  assert.deepEqual(cropTags(crop).map(([key])=>key),['trimmed','rotated','translated']);
});

test('分侧对称的结果显示两侧的层数、座数和实际移动',()=>{
  const crop={rotationScope:'pairedFlanks',normalRotation:90,removed:9,
    towerBanks:[{count:2,depth:6},{count:4,depth:7}],
    towerMoves:[{source:[1,3],anchor:[3,2],fromDirection:0,direction:2}]};
  assert.match(cropSummary(crop),/非塔区顺时针旋转 90°，1 座塔转向/);
  assert.match(cropSummary(crop),/左侧 2 座 6 层塔，右侧 4 座 7 层塔，上下对称/);
  assert.deepEqual(cropTags(crop).map(([key])=>key),['trimmed','rotated','translated']);
});

test('四向塔底座放置两张所选牌型，拒绝占位、展开相交和越界',()=>{
  const board={width:17,height:19,tiles:[tile(5,5,0)],towers:[]};
  for(const direction of [0,1,2,3]){
    const created=newTower(board,{x:10,y:10},direction,-11);
    assert.deepEqual(created.head,{x:10,y:10,direction});
    assert.deepEqual(created.tiles,[0,1].map(z=>({x:10,y:10,z,tile_id:-11})));
  }
  assert.doesNotThrow(()=>newTower(board,{x:5,y:7},2,-10,'D'));
  assert.throws(()=>newTower(board,{x:5,y:7},0,-10,'D'),/碰到/);
  assert.throws(()=>newTower(board,{x:5,y:7},2,-10,'B'),/碰到/);
  assert.throws(()=>newTower(board,{x:5,y:5},0,-10),/已有牌/);
  assert.throws(()=>newTower(board,{x:7,y:5},1,-10),/碰到/);
  assert.throws(()=>newTower(board,{x:0,y:8},1,-10),/超出/);
});

test('为保留整塔而做的最小平移显示真实方向，不标为居中',()=>{
  const crop={boardShift:[0,-3],removed:0};
  assert.match(cropSummary(crop),/整板向上3 格/);
  assert.deepEqual(cropTags(crop),[['translated','已平移整板']]);
});
