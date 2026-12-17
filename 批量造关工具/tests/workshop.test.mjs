import test from 'node:test';
import assert from 'node:assert/strict';
import {expand,parsePaste,recommend,targets,validatePlan} from '../frontend/calibrate.js';
import {limits,parseCode,defaults,towerLuck} from '../frontend/parameters.js';

test('参数按实际 A/B 数量与图案上限校验',()=>{
  const board={tiles:Array.from({length:108},(_,i)=>({tile_id:i<90?-10:-11}))};
  assert.deepEqual(limits(board),[19,6]);
  assert.equal(defaults(board),'8|0|100|4');
  assert.equal(parseCode(board,'19|0|100|6').b,6);
  assert.deepEqual(parseCode(board,'22|7|100|8'),{a:19,seed:7,lucky:100,b:6});
  assert.equal(parseCode({tiles:board.tiles.slice(90)},'9|0|100|8').a,0);
  assert.equal(parseCode({tiles:[]},'8|0|100|4').b,0);
  validatePlan(['8|0|100|6','8|0|100|9'],{a:90,b:18});
  for(const s of ['0|0|100|4','8||100|4'])assert.throws(()=>parseCode(board,s));
});

test('双向扩展、跳过锁定档以及全路径单调选择',()=>{
  const rows=Array.from({length:10},()=>({code:'12|0|100|6'}));
  const bounds=[[1,19],[1,6]];
  const first=expand(rows,0,rows[0].code,2,bounds,0,9);
  assert.deepEqual(first.slice(0,4),['12|0|100|6','12|0|100|6','11|0|100|6','11|0|100|5']);
  rows[9]={code:'5|0|100|3',locked:true};
  const extended=expand(rows,2,'10|7|100|5',2,bounds,0,9);
  assert.equal(extended[9],rows[9].code);
  assert.equal(extended[0],'11|7|100|6');
  const m={a:90,b:18,towers:0,other:0};
  assert.throws(()=>validatePlan(['7|0|100|4','8|3|100|5'],m));
  assert.deepEqual(parsePaste('8|0|100|49|0|100|5',false,2,m).values,['8|0|100|4','9|0|100|5']);
  assert.deepEqual(parsePaste('20001800900500300',true,10,m).values,['2000','1800','900','500','300']);
  assert.equal(targets(Array(10).fill(''),2000,'','200,300,400,300,100')[9],300);
  validatePlan(recommend({counts:m}),m);
});

test('按背包已占格数选择幸运值，换牌守恒',()=>{
  const tower={x:1,y:1},cells=[{...tower,face:2},{x:4,y:4,face:3},{...tower,face:1}];
  const state=[{tower},{tower:{x:4,y:4}},{tower,open:true}];
  towerLuck({dup:{seed:0,lucky:100},rule:{progress:[100],bag:[0,0,100]}})(cells,state,2,[{face:3},{face:3}],[],5);
  assert.deepEqual(cells.map(t=>t.face),[3,2,1]);
});
