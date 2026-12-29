import test from 'node:test';
import assert from 'node:assert/strict';
import {groups} from '../frontend/help.js';
import {readout} from '../frontend/remodel.js';
import {profiles} from '../frontend/layers.js';
import {expand} from '../frontend/calibrate.js';

const chapters=groups.flatMap(([,items])=>items);
const rows=key=>chapters.find(([id])=>id===key)[2];
const normalize=s=>s.replace(/[\s/]/g,'').replace(/（[^）]*）|%/g,'');
const manual=normalize(chapters.flat(Infinity).join('\n'));

test('说明目录可唯一定位，每个名词都有解释',()=>{
  assert.equal(new Set(chapters.map(c=>c[0])).size,chapters.length);
  for(const [key,title,entries] of chapters){
    assert.ok(key&&title&&Array.isArray(entries)&&entries.length);
    for(const [term,copy] of entries)assert.ok(term&&copy.length>10,term);
  }
  assert.doesNotMatch(manual,/\bD(?:10|[1-9])\b|点击D编号/);
});

test('生成面板的动态字段和逐层分布选项可在说明中查到',()=>{
  const forms=[
    {kind:'global',totalMode:'range'}, {kind:'global',totalMode:'fixed'},
    {kind:'append',tileType:'both',side:'both',split:'custom',layerMode:'exact'},
    {kind:'append',quantity:'target'}, {kind:'append',quantity:'total',mix:'exact'},
    {kind:'reduce',retention:'manual',heights:'6,6',fill:'percent',mix:'ratio'},
    {kind:'reduce',fill:'count'}, {kind:'reduce',fill:'total'},
    {kind:'increase',placement:'new',newCount:2,direction:1},
    {kind:'increase',quantity:'manual',heights:'6,6'},
    {kind:'increase',quantity:'multiplier'}, {kind:'transfer',quantity:'ratio'},
  ];
  const labels=forms.flatMap(form=>readout(form).map(([label])=>label));
  for(const label of new Set([...labels,...Object.values(profiles),'A 类牌数','B 类牌数','塔牌占比','塔内张数','非塔层数','底座面积','可见面积增减','批次回执','并行工作进程','同步预览','已模拟副本数'])){
    assert.ok(manual.includes(normalize(label)),label);
  }
});

test('全部模拟指标都有独立词条或同义并列词条',()=>{
  const titles=rows('metrics').map(([term])=>term).join(' ');
  for(const term of ['人均消耗','裸胜率','时长','进度','首次无解进度','失败无解样本','失败无解进度','失败 FUUU','首次满包','高压','道具','复活','扩容消耗','到达局数','平均占格','剩一格','满包','8 格占比','道具次数','胜利 FUUU','道具后胜率','平均点击次数','生命消耗','复活消耗','道具消耗']){
    assert.ok(titles.includes(term),term);
  }
});

test('说明中的推演示例与实际生成的副本顺序一致',()=>{
  const plan=Array.from({length:10},()=>({code:'8|0|100|6'}));
  for(const [label,rule,count] of [['每两档递减','2',6],['从副本2开始递减','early',5]]){
    const sample=expand(plan,0,plan[0].code,rule,[[1,19],[1,19]],0,9)
      .slice(0,count).map(code=>code.split('|').filter((_,i)=>i===0||i===3).join('/')).join('、');
    assert.ok(rows('expand').find(([term])=>term===label)[1].includes(sample),label);
  }
});
