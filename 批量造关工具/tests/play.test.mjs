import test from 'node:test';
import assert from 'node:assert/strict';
import {symmetry} from '../frontend/board.js';
import {createPlaySession} from '../frontend/play.js';

const tile=(x,y,z,tile_id)=>({x,y,z,tile_id});
test('塔位置左右成对、四塔均朝左时，默认只有上下轴成立',()=>{
  const towers=[{x:3,y:5},{x:13,y:5},{x:3,y:13},{x:13,y:13}].map(t=>({...t,direction:1}));
  const tiles=towers.flatMap(t=>Array.from({length:6},(_,z)=>tile(t.x,t.y,z,-11)));
  assert.equal(symmetry({towers,tiles},'x'),'y');
  assert.equal(symmetry({towers,tiles:tiles.slice(1)}),'none');
});

test('试玩按叠层解锁、同号三消，重开牌面一致且保留草稿',()=>{
  const board={tiles:[tile(8,9,0,-10),tile(8,9,1,-10),tile(8,9,2,-10)],towers:[{x:8,y:9,direction:2}]};
  const source=structuredClone(board),game=createPlaySession(board);
  assert.deepEqual(game.remaining,createPlaySession(board).remaining);
  assert.equal(game.take(0),false);
  for(const id of [2,1,0])assert.equal(game.take(id),true);
  assert.equal(game.status,'won');assert.deepEqual(game.bag,[]);assert.deepEqual(board,source);
});

test('固定牌面进入背包，七张未消即满，第七张组成三张时先消除',()=>{
  const board=ids=>({towers:[],tiles:ids.map((n,i)=>tile(i*2,4,0,n))});
  const full=createPlaySession(board([1,2,3,4,5,6,7,8]));
  for(let i=0;i<7;i++)assert.equal(full.take(i),true);
  assert.equal(full.status,'full');assert.equal(full.take(7),false);
  const match=createPlaySession(board([1,2,3,4,5,1,1,8]));
  for(let i=0;i<7;i++)match.take(i);
  assert.deepEqual(match.bag,[2,3,4,5]);assert.equal(match.status,'playing');
});

const flat=(...faces)=>({towers:[],tiles:faces.map((face,i)=>tile(i%8*2,Math.floor(i/8)*2,0,face))});
test('满包时可撤回、弹簧或加格救局，重开恢复七格',()=>{
  const board=flat(1000,1001,1002,1003,1004,1005,1006,1007,1008);
  const source=structuredClone(board),game=createPlaySession(board);
  for(let i=0;i<7;i++)game.take(i);
  assert.equal(game.status,'full');
  assert.equal(game.crane(),0);assert.equal(game.magnet(),0);assert.equal(game.shuffle(),false);
  assert.equal(game.expandBag(),true);assert.equal(game.capacity,8);assert.equal(game.status,'playing');
  assert.equal(game.expandBag(),false);game.take(7);assert.equal(game.status,'full');
  assert.equal(game.undo(),1);assert.deepEqual(game.stage,[1007]);
  assert.equal(game.spring(),3);assert.deepEqual(game.stage,[1007,1006,1005,1004]);
  game.takeStage(3);assert.equal(game.undo(),1);assert.deepEqual(game.stage,[1007,1006,1005,1004]);
  assert.deepEqual(board,source);assert.equal(createPlaySession(board).capacity,7);
});
test('抓钩逐张翻开优先凑组的普通牌，在整理区点回后才算消除',()=>{
  const board={towers:[],tiles:[tile(4,4,0,1000),tile(4,4,1,1000),tile(4,4,2,1000),tile(10,4,0,1001)]};
  const game=createPlaySession(board);
  assert.equal(game.crane(),3);assert.deepEqual(game.stage,[1000,1000,1000]);assert.deepEqual(game.bag,[]);
  game.takeStage(1);game.takeStage(0);
  assert.equal(game.magnet(),1);assert.deepEqual(game.bag,[]);assert.deepEqual(game.stage,[]);
  const last=createPlaySession(flat(1000,1000,1000));
  last.crane();assert.equal(last.status,'playing');
  for(let i=0;i<3;i++)last.takeStage(0);
  assert.equal(last.status,'won');assert.equal(last.expandBag(),false);
});
test('磁铁优先补对子，按亮牌、被盖牌、整理区的顺序吸入',()=>{
  const board=flat(1000,1001,1001,1001,1001,1001);
  board.tiles.push(tile(6,0,1,1002)); // covers id 3
  const game=createPlaySession(board);
  game.take(0);game.take(1);game.take(2);game.take(4); // 1001 triplet clears
  game.take(5);game.undo();                              // 1001 waits in stage
  game.takeStage(0);
  assert.equal(game.magnet(),0);                         // first tied face is 1000
  game.undo();game.undo();game.takeStage(0);             // only 1001 in bag
  assert.equal(game.magnet(),1);                         // pulls covered id 3
  assert.equal(game.remaining.tiles.some(t=>t.playId===3),false);
  assert.deepEqual(game.bag,[1001,1001]);
  const pair=createPlaySession(flat(1000,1001,1001,1001,1000,1000));
  pair.take(0);pair.take(1);pair.take(2);assert.equal(pair.magnet(),1);
  assert.deepEqual(pair.bag,[1000]);
});
test('洗牌保留已取牌和几何，优先把对子缺的牌换至可点击表面',()=>{
  const board=flat(1000,1000,1000,1001,1002);
  board.tiles.push(tile(4,0,1,1003)); // covers the third 1000
  const before=structuredClone(board),game=createPlaySession(board);
  game.take(0);game.take(1);
  const old=game.remaining.tiles;
  assert.equal(game.shuffle(()=>.999),true);
  assert.deepEqual(game.bag,[1000,1000]);
  assert.deepEqual(game.remaining.tiles.map(t=>[t.x,t.y,t.z,t.playId]),old.map(t=>[t.x,t.y,t.z,t.playId]));
  assert.deepEqual(game.remaining.tiles.map(t=>t.face).sort(),old.map(t=>t.face).sort());
  assert.equal(game.take(game.remaining.tiles.find(t=>t.face===1000).playId),true);
  assert.deepEqual(game.bag,[]);assert.deepEqual(board,before);
});

test('D 模式试玩要求每种固定图案分别凑成三张',()=>{
  const board={tiles:[1001,1001,1002].map((tile_id,i)=>({x:i*2,y:4,z:0,tile_id})),towers:[]};
  assert.throws(()=>createPlaySession(board,'D'),/固定图案 1001 有 2 张，还差 1 张成组/);
});
