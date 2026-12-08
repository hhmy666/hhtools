'use strict';
const test=require('node:test');
const assert=require('node:assert/strict');
const preview=require('../../frontend/assets/template-preview.js');

const tile=(index,x,y,z,other={})=>({index,x,y,z,tile_id:-10,tower_index:null,changed:false,...other});

test('warning and tower lookup work grows linearly with board size',()=>{
  let tileIndexReads=0,towerIndexReads=0;
  const tiles=Array.from({length:400},(_,i)=>({
    ...tile(i,2+Math.floor(i/2)%6*2,4, i%2,{tower_index:Math.floor(i/4)}),
    get index(){tileIndexReads++;return i;},
  }));
  const towers=Array.from({length:100},(_,i)=>({get index(){towerIndexReads++;return i;},direction:i%4}));
  const warnings=Array.from({length:200},(_,i)=>({code:'inherited_full_cover',lower_index:i*2,upper_index:i*2+1}));
  const view=preview.boardView({tiles,towers,geometry_warnings:warnings});
  assert.equal(view.tiles.length,400);
  assert.equal(view.tiles.filter(t=>t.issue).length,400);
  assert.ok(tileIndexReads<4000,`tile index read ${tileIndexReads} times for 400 tiles`);
  assert.ok(towerIndexReads<400,`tower index read ${towerIndexReads} times for 100 towers`);
});

test('board markup reuses an already prepared view without recomputing geometry',()=>{
  let tileReads=0;
  const tiles=[tile(0,4,4,0),tile(1,5,5,1,{changed:true})];
  const board={template_id:'prepared',towers:[],get tiles(){tileReads++;return tiles;}};
  const options={mode:'through',layer:2,issues:[{index:1,message:'定位问题'}]};
  const view=preview.boardView(board,options);
  const expected=preview.boardMarkup(board,options);
  tileReads=0;
  assert.equal(preview.boardMarkup(board,options,view),expected);
  assert.equal(tileReads,0,'rendering and summary should share one geometry pass');
});

test('subsequent renders reflect in-place tile edits and tower direction changes',()=>{
  const board={template_id:'mutable',towers:[{index:0,direction:0}],tiles:[tile(0,4,4,1,{tower_index:0})]};
  const before=preview.thumbnailMarkup(board);
  board.towers[0].direction=3;
  board.tiles[0].x=7;
  board.tiles[0].tile_id=-11;
  board.tiles[0].changed=true;
  board.tiles[0].support_indices=[4];
  board.tiles[0].support_areas=[2];
  const after=preview.thumbnailMarkup(board);
  assert.notEqual(after,before);
  assert.match(after,/is-b/);
  assert.match(after,new RegExp(`x="${7+16/85}" y="4"`));
  assert.equal(preview.boardView(board).tiles[0].projectedX,7+16/85);
  assert.match(preview.boardMarkup(board),/is-moved/);
});
