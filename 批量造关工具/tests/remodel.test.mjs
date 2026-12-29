import test from 'node:test';
import assert from 'node:assert/strict';
import {packRemodel,readout} from '../frontend/remodel.js';

test('减少塔牌保留零层和单层限制，不补时清掉补牌设置',()=>{
  const base={kind:'reduce',maxLayers:0,perLayer:16};
  assert.deepEqual(packRemodel(base),{...base,minLayers:0,side:'top',low:0,high:25,fill:'all',mix:'auto'});
  assert.deepEqual(packRemodel({...base,fill:'none',mix:'A'}),{kind:'reduce',low:0,high:25,fill:'none'});
  assert.throws(()=>packRemodel({...base,retention:'manual'}),/逐塔/);
});

test('增加普通牌切换类型、固定零层与上下配额，重新载入后结果相同',()=>{
  const r={kind:'append'};
  assert.deepEqual(packRemodel(r),{...r,quantity:'add',addB:18,side:'bottom',minLayers:0,maxLayers:3});
  const plan=packRemodel({...r,tileType:'both',side:'both',split:'custom',layerMode:'exact',maxLayers:0});
  assert.deepEqual(plan,{...r,quantity:'add',addA:6,addB:12,side:'both',top:9,bottom:9,minLayers:0,maxLayers:0});
  assert.deepEqual(packRemodel(plan),plan);
  assert.ok(readout(plan).some(([label,value])=>label==='指定新增层数'&&value==='0'));
  assert.equal(packRemodel({...plan,tileType:'A',side:'top'}).addB,undefined);
});

test('塔占比上下限传数值，方案回显带百分号',()=>{
  for(const kind of ['reduce','increase','transfer']){
    const plan=packRemodel({kind,quantity:'ratio',low:'12.5',high:'25'});
    assert.deepEqual([plan.low,plan.high],[12.5,25]);
    const result=Object.fromEntries(readout(plan));
    assert.deepEqual([result['塔占比下限'],result['塔占比上限']],['12.5%','25%']);
  }
});
