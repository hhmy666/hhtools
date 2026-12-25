import test from 'node:test';
import assert from 'node:assert/strict';
import {brushHits,brushTransform,rotateRegion} from '../frontend/board.js';

const tile=(x,y,z,index)=>({x,y,z,index,tile_id:-10});
const board=(tiles,towers=[])=>({width:17,height:19,tiles,towers});
const select=(...indices)=>new Set(indices);

test('结构块和普通牌可以混选移动，同字母的未选牌留在原位',()=>{
  const b=board([{...tile(2,5,0,0),tile_id:-12},tile(3,5,1,1),{...tile(10,9,0,2),tile_id:-12}]);
  for(const mode of ['A','B','D']){
    const selected=brushHits(b,{x:3.5,y:5.5},{mode});
    assert.deepEqual(selected,select(0,1));
    const moved=brushTransform(b,selected,{dx:1,dy:0},mode);
    assert.deepEqual(moved.tiles.map(t=>[t.x,t.tile_id]),[[3,-12],[4,-10],[10,-12]]);
  }
});

test('按指针穿过遮盖牌，并遵循逐层显示范围和牌面右下开边界',()=>{
  const b=board([tile(2,2,0,90),tile(3,3,1,99),tile(2,2,2,10)]);
  const p={x:3.5,y:3.5};
  assert.deepEqual(brushHits(b,p),select(0,1,2));
  assert.deepEqual(brushHits(b,p,{layer:1}),select(0,1));
  assert.deepEqual(brushHits(b,p,{layer:1,onlyLayer:true}),select(1));
  assert.deepEqual(brushHits(b,{x:4,y:4}),select(1));
  assert.deepEqual(brushHits(b,{x:12,y:12}),select());
});

test('刷中展开的一张塔牌即可选整塔，实际投影与当前显示模式一致',()=>{
  const b=board([tile(5,5,7,70),tile(5,5,0,20),tile(5,8,7,25)],[{x:5,y:5,direction:3}]);
  const options={layer:7,onlyLayer:true,mode:'D'};
  assert.deepEqual(brushHits(b,{x:7.1,y:6},options),select(0,1));
  assert.deepEqual(brushHits(b,{x:7.8,y:6},options),select());
  assert.deepEqual(brushHits(b,{x:7.8,y:6},{...options,mode:'B'}),select(0,1));
  assert.deepEqual(brushHits(b,{x:7.1,y:6},{...options,layer:0}),select());
});

test('按半格平移，部分层可落在异层牌上，保留其余牌和来源字段',()=>{
  const b=board([tile(4,4,0,29),tile(4,4,1,8),tile(7,4,0,71)]);
  const before=structuredClone(b);
  const after=brushTransform(b,select(1),{dx:3,dy:0});
  assert.deepEqual(after.tiles,[b.tiles[0],{...b.tiles[1],x:7},b.tiles[2]]);
  assert.equal(after.tiles[0],b.tiles[0]);
  assert.deepEqual(b,before);
});

test('多选绕整组选区中心旋转，命中部分塔层时整塔转向，保留未选塔',()=>{
  const b=board([tile(4,6,0,98),tile(8,6,1,18),tile(8,6,0,5),tile(12,11,0,62)],
    [{x:8,y:6,direction:3,index:9},{x:12,y:11,direction:1,index:19}]);
  const indices=select(0,1),before=structuredClone(b);
  const moved=brushTransform(b,indices,{dx:0,dy:1});
  assert.deepEqual(moved.tiles.map(t=>t.y),[7,7,7,11]);
  assert.deepEqual(moved.towers[0],{...b.towers[0],y:7});
  const turned=brushTransform(b,indices,'cw');
  assert.deepEqual(turned.tiles.map(t=>[t.x,t.y]),[[6,4],[6,8],[6,8],[12,11]]);
  assert.deepEqual(turned.towers,[{...b.towers[0],x:6,y:8,direction:2},b.towers[1]]);
  assert.deepEqual(brushTransform(turned,indices,'ccw'),b);
  assert.deepEqual(indices,select(0,1));
  assert.deepEqual(before,b);
});

test('新同层交叠、加重旧交叠和同锚点占位都被阻止，远离允许',()=>{
  const b=board([tile(4,4,0,1),tile(7,5,0,9),tile(4,7,0,12)]);
  assert.throws(()=>brushTransform(b,select(0),{dx:2,dy:0}),/同层/);
  assert.doesNotThrow(()=>brushTransform(b,select(0),{dx:1,dy:0}));
  const partial=board([tile(4,5,0,1),tile(5,5,0,2)]);
  assert.throws(()=>brushTransform(partial,select(0),{dx:1,dy:0}),/同层/);
  assert.doesNotThrow(()=>brushTransform(partial,select(0),{dx:-1,dy:0}));
  const turn=board([tile(4,6,0,1),tile(8,6,0,9),tile(6,4,0,12)]);
  assert.throws(()=>brushTransform(turn,select(0,1),'cw'),/同层/);
});

test('塔底座方向键只原位转向刷选的塔，并拒绝碰撞和改动受保护塔',()=>{
  const b=board([tile(4,5,0,1),tile(4,5,1,2),tile(9,8,0,3),tile(9,8,1,4),tile(6,5,0,5)],
    [{x:4,y:5,direction:0,index:0},{x:9,y:8,direction:2,index:1}]);
  const selected=select(1,3,4);
  const after=brushTransform(b,selected,{towerDirection:1},'D');
  assert.deepEqual(after.towers,b.towers.map(head=>({...head,direction:1})));
  assert.equal(after.tiles,b.tiles);
  assert.throws(()=>brushTransform(b,selected,{towerDirection:3},'D'),/相交/);
  assert.throws(()=>brushTransform(b,select(4),{towerDirection:1},'D'),/选中.*塔/);
  b.towers[1].protected=true;
  assert.throws(()=>brushTransform(b,selected,{towerDirection:1},'D'),/扩展字段/);
  assert.deepEqual(b.towers.map(head=>head.direction),[0,2]);
});

test('保护源牌、塔头、塔归属及展开空间，失败后原棋盘和选区均完整',()=>{
  const b=board([tile(4,8,0,1),tile(8,8,0,3),tile(8,8,1,9)],[{x:8,y:8,direction:1}]);
  const selection=select(2),before=structuredClone(b);
  assert.throws(()=>brushTransform(b,selection,{dx:-4,dy:0}),/共用锚点/);
  assert.throws(()=>brushTransform(b,selection,{dx:-2,dy:0}),/展开.*相交/);
  assert.throws(()=>brushTransform(b,selection,{dx:-8,dy:0}),/展开.*超出/);
  assert.throws(()=>brushTransform(b,select(0),{dx:0,dy:20}),/超出/);
  assert.deepEqual(b,before);
  assert.deepEqual(selection,select(2));
  b.tiles[1].protected=true;
  assert.throws(()=>brushTransform(b,selection,{dx:1,dy:1}),/特殊属性/);
  assert.throws(()=>brushTransform(b,selection,'cw'),/特殊属性/);
  delete b.tiles[1].protected;
  b.towers[0].protected=true;
  assert.throws(()=>brushTransform(b,selection,'cw'),/扩展字段/);
  b.tiles[0].tile_id=23;
  assert.throws(()=>brushTransform(b,select(0),{dx:1,dy:0}),/特殊属性/);
});

test('拒绝空选区、失效下标、非半格平移和无效操作',()=>{
  const b=board([tile(4,4,0,41)]);
  assert.throws(()=>brushTransform(b,select(),'cw'),/先.*选/);
  assert.throws(()=>brushTransform(b,select(41),'cw'),/重新刷选/);
  assert.throws(()=>brushTransform(b,select(0),{dx:.5,dy:0}),/整数/);
  assert.throws(()=>brushTransform(b,select(0),'flip'),/整数/);
});

test('D 模式允许后台标记的固定牌面变换，真实扩展字段和其他模式继续保护',()=>{
  const b=board([{...tile(4,4,0,8),tile_id:1001,protected:true,cropRemovable:true},tile(8,4,0,9)]);
  assert.deepEqual(brushTransform(b,select(0),{dx:1,dy:1},'D').tiles[0],{...b.tiles[0],x:5,y:5});
  const after=brushTransform(b,select(0,1),'cw','D');
  assert.deepEqual(after,rotateRegion(b,'normal','cw'));
  assert.throws(()=>brushTransform(b,select(0,1),'cw','B'),/特殊属性/);
  assert.throws(()=>rotateRegion(b,'normal','cw','C'),/特殊属性/);
  delete b.tiles[0].cropRemovable;
  assert.throws(()=>brushTransform(b,select(0),{dx:1,dy:1},'D'),/特殊属性/);
});

test('非 D 模式按原始层号检查不连续塔的实际展示碰撞',()=>{
  const b=board([tile(4,5,0,4),tile(4,5,12,12),tile(9,5,0,16)],[{x:4,y:5,direction:3}]);
  assert.throws(()=>brushTransform(b,select(2),{dx:-1,dy:0},'B'),/展开.*相交/);
  assert.doesNotThrow(()=>brushTransform(b,select(2),{dx:-1,dy:0},'D'));
});

test('放大模式双塔与普通牌留缝、贴边都允许，重叠 0.2 格则拒绝',()=>{
  for(const height of [5,6,7]){
    const b=board([tile(8,11,0,0)],[]);
    for(const x of [7,9]){
      b.towers.push({x,y:15,direction:0});
      for(let z=0;z<height;z++)b.tiles.push(tile(x,15,z,b.tiles.length));
    }
    const move=mode=>brushTransform(b,select(0),{dx:0,dy:1},mode);
    if(height===7)assert.throws(()=>move('D'),/相交/);
    else assert.doesNotThrow(()=>move('D'));
    assert.throws(()=>move('B'),/相交/);
  }
});
