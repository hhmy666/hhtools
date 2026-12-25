import {labelOf,isStructure,boardState, drawBackdrop, projection} from './board-view.js';
import {tileIcons} from './tile-icons.js';
import {defaults,parseCode,parameters,towerLuck} from './parameters.js';
import {generateFaces} from './level-gen.js';

export function fixedFaceIssues(tiles){
  const counts=new Map();
  for(const {tile_id:id} of tiles){
    if(id>=1000&&id<=9999)counts.set(id,(counts.get(id)||0)+1);
  }
  return [...counts].filter(([,n])=>n%3).map(([id,n])=>
    '固定图案 '+id+' 有 '+n+' 张，还差 '+(3-n%3)+' 张成组');
}

export function createPlaySession(board,mode,config={dup:parseCode(board,defaults(board))}){
  const sorted=[...board.tiles].sort((a,b)=>a.z-b.z||a.y-b.y||a.x-b.x);
  const a=sorted.filter(t=>t.tile_id===-10).length;
  const b=sorted.filter(t=>t.tile_id===-11).length;
  if(!sorted.length)throw new Error('棋盘上还没有牌。');
  if(a%3||b%3)throw new Error('请先将普通和塔内的 A、B 总数分别补足三张一组，再开始试玩。');
  const groups=new Map();
  for(const t of sorted)if(isStructure(t))groups.set(labelOf(t),(groups.get(labelOf(t))||0)+1);
  for(const [letter,count] of groups)if(count%3)throw Error(letter+' 有 '+count+' 张，请补足三张一组再试玩。');
  if(mode==='D'){
    const issues=fixedFaceIssues(sorted);
    if(issues.length)throw Error(issues.join('；'));
  }
  const faces=generateFaces(sorted.map(t=>({tileId:t.tile_id})),
    config.dup,config.pool||{list1:[],list2:[]}).tileIds;
  const swap=towerLuck(config);
  let remaining={...board,tiles:sorted.map((t,i)=>({...t,face:faces[i],playId:i}))};
  // The bag retains arrival order for undo, independently of its grouped display.
  const bag=[], stage=[];
  let capacity=7;
  const geometry=()=>boardState(remaining,{mode}).state;
  const normal=tile=>isStructure(tile)||(tile.face>=1000&&tile.face<=9999);
  function status(){
    if(bag.length>=capacity)return 'full';
    if(remaining.tiles.length||stage.length)return 'playing';
    return bag.length?'unmatched':'won';
  }
  function detach(tiles){
    const removed=new Set(tiles);
    remaining={...remaining,tiles:remaining.tiles.filter(t=>!removed.has(t))};
  }
  function putInBag(tile){
    bag.push(tile);
    const matches=bag.filter(t=>t.face===tile.face);
    if(matches.length===3){
      for(let i=bag.length-1;i>=0;i--)if(bag[i].face===tile.face)bag.splice(i,1);
    }
  }
  function take(id){
    if(status()!=='playing')return false;
    const i=remaining.tiles.findIndex(t=>t.playId===id);
    if(i<0||!geometry()[i].open)return false;
    const tile=remaining.tiles[i];
    swap(remaining.tiles,geometry(),i,bag,stage,sorted.length);
    detach([tile]);putInBag(tile);
    return true;
  }
  function takeStage(i){
    if(status()!=='playing'||!stage[i])return false;
    putInBag(stage.splice(i,1)[0]);
    return true;
  }
  function undo(count){
    const tiles=bag.splice(Math.max(0,bag.length-count)).reverse();
    stage.push(...tiles);
    return tiles.length;
  }
  function counts(tiles){
    const result=new Map();
    for(const t of tiles)result.set(t.face,(result.get(t.face)||0)+1);
    return result;
  }
  function magnet(){
    if(status()!=='playing')return 0;
    const candidates=counts(bag.length?bag:remaining.tiles.filter(normal));
    const [target,have]=[...candidates].sort((a,b)=>b[1]-a[1])[0]||[];
    if(target===undefined)return 0;
    const need=bag.length?3-have:Math.min(3,have);
    const state=geometry();
    const matches=remaining.tiles.filter(t=>t.face===target);
    const open=new Set(remaining.tiles.filter((_,i)=>state[i].open));
    const picked=[...matches.filter(t=>open.has(t)),...matches.filter(t=>!open.has(t))].slice(0,need);
    detach(picked);
    for(let i=stage.length-1;i>=0&&picked.length<need;i--){
      if(stage[i].face===target)picked.push(stage.splice(i,1)[0]);
    }
    picked.forEach(putInBag);
    return picked.length;
  }
  function crane(){
    if(status()!=='playing')return 0;
    const wanted=counts(bag);
    let grabbed=0;
    while(grabbed<3){
      const state=geometry();
      const surface=remaining.tiles.map((t,i)=>i).filter(i=>state[i].open&&normal(remaining.tiles[i]));
      if(!surface.length)break;
      // Removing the sole cover of a lower tile reveals it immediately.
      const reveals=new Map();
      for(const {upper} of state)if(upper.length===1)reveals.set(upper[0],(reveals.get(upper[0])||0)+1);
      const index=surface.find(i=>wanted.has(remaining.tiles[i].face))??
        surface.reduce((best,i)=>(reveals.get(i)||0)>(reveals.get(best)||0)?i:best);
      const tile=remaining.tiles[index];
      detach([tile]);stage.push(tile);grabbed++;
    }
    return grabbed;
  }
  function shuffle(random=Math.random){
    if(status()!=='playing'||remaining.tiles.length<2)return false;
    const faces=remaining.tiles.map(t=>t.face);
    for(let i=faces.length-1;i>0;i--){
      const j=Math.floor(random()*(i+1));
      [faces[i],faces[j]]=[faces[j],faces[i]];
    }
    const state=geometry();
    const surface=faces.map((_,i)=>i).filter(i=>state[i].open);
    const reserved=new Set();
    const pairs=[...counts(bag)].filter(([,n])=>n===2).map(([face])=>face);
    for(const face of pairs){
      const visible=surface.find(i=>faces[i]===face);
      if(visible!==undefined)reserved.add(visible);
    }
    for(const face of pairs){
      if(surface.some(i=>faces[i]===face))continue;
      const slot=surface.find(i=>!reserved.has(i));
      const donor=faces.findIndex((f,i)=>f===face&&!state[i].open);
      if(slot===undefined||donor<0)continue;
      [faces[slot],faces[donor]]=[faces[donor],faces[slot]];
      reserved.add(slot);
    }
    remaining={...remaining,tiles:remaining.tiles.map((t,i)=>({...t,face:faces[i]}))};
    return true;
  }
  function expandBag(){
    if(capacity===8||status()==='won')return false;
    capacity++;
    return true;
  }
  return {get remaining(){return remaining;},get bag(){return bag.map(t=>t.face).sort((a,b)=>a-b);},
    get stage(){return stage.map(t=>t.face);},get capacity(){return capacity;},get status(){return status();},
    take,takeStage,undo:()=>undo(1),spring:()=>undo(3),magnet,crane,shuffle,expandBag};
}

function node(tag,text,className){
  const el=document.createElement(tag);
  if(text!=null)el.textContent=text;
  if(className)el.className=className;
  return el;
}

function drawFace(el, id){
  if(isStructure({tile_id:id})){
    el.textContent=labelOf({tile_id:id});
    el.title='结构块 '+el.textContent;
    return;
  }
  const icon=tileIcons.get(id);
  if(!icon){el.textContent=String(id);el.title='缺少图案资源 · '+id;return;}
  const [file,label]=icon;
  const image=node('img');
  image.alt=label+'（'+id+'）';
  image.src=new URL('./assets/tiles/'+file+'.png',import.meta.url).href;
  image.draggable=false;
  image.onerror=()=>{el.textContent=String(id);el.title='图案未载入 · '+id;};
  el.title=label+' · '+id;
  el.append(image);
}

export function openPlay(board,name,onClose,mode,id,initial){
  const dialog=node('dialog',null,'play-dialog');
  dialog.setAttribute('aria-labelledby','play-title');
  const header=node('header',null,'play-heading');
  const title=node('h2','试玩当前候选');
  title.id='play-title';
  const surface=node('div',null,'play-surface');
  const back=node('button','返回候选');
  const fullscreen=node('button','全屏');
  const reset=node('button','重新试玩');
  const navigation=node('div',null,'play-navigation');
  navigation.append(fullscreen,back);
  header.append(title,navigation);
  const subtitle=node('p',name||'当前草稿','play-subtitle');
  const field=node('div',null,'play-field');
  field.setAttribute('role','group');
  field.setAttribute('aria-label','试玩棋盘');
  const grid=node('canvas',null,'play-grid');
  grid.setAttribute('aria-hidden','true');
  const gridObserver=new ResizeObserver(()=>drawBackdrop(grid,mode));
  const side=node('section',null,'play-controls');
  const tray=node('ol',null,'play-bag');
  tray.setAttribute('aria-label','背包');
  const message=node('p',null,'play-status');
  message.setAttribute('role','status');
  const count=node('strong');
  const stageLabel=node('strong','整理区');
  const stage=node('div',null,'play-stage');
  stage.setAttribute('role','group');
  stage.setAttribute('aria-label','整理区');
  const tools=node('div',null,'play-items');
  const items=[
    ['undo','撤回','将最近入包的 1 张牌退到整理区'],
    ['spring','弹簧×3','将最近入包的最多 3 张牌退到整理区'],
    ['magnet','磁铁','从棋盘和整理区吸入同图案牌，优先补齐背包已有的一对'],
    ['crane','抓钩×3','抓最多 3 张表面牌到整理区，优先抓背包已有的图案'],
    ['shuffle','洗牌','重新分配棋盘上的图案，优先让背包里的对子可消除'],
    ['expandBag','背包+1','本局增加 1 个背包格，最多 8 格']
  ];
  const toolButtons=new Map();
  for(const [key,label,hint] of items){
    const button=node('button',label);
    button.title=hint;
    button.onclick=()=>{
      const changed=game[key]();
      const feedback={undo:'已退到整理区 '+changed+' 张',spring:'已退到整理区 '+changed+' 张',
        magnet:changed?'已吸入 '+changed+' 张':'没有可吸的同图案牌',crane:changed?'已抓到整理区 '+changed+' 张':'没有可抓的普通牌',
        shuffle:'洗牌完成',expandBag:'背包已增至 8 格'};
      paint(false,feedback[key]);
    };
    toolButtons.set(key,button);tools.append(button);
  }
  const hint=node('p','点选亮牌或整理区的牌放入背包，三个相同图案自动消除。','play-hint');
  const scope=node('small','固定种子分配 A/B 牌面，保留固定编号。特殊效果以客户端为准。');
  side.append(count,tray,stageLabel,stage,tools,message,reset,hint,scope);
  const layout=node('div',null,'play-layout');
  layout.append(field,side);
  const settings=node('details',null,'play-settings'),controls=node('div'),apply=node('button','应用并重新试玩');
  settings.append(node('summary','试玩参数'),controls,apply);
  apply.className='primary';apply.disabled=true;
  surface.append(header,subtitle,settings,layout);dialog.append(surface);
  let game;
  const buttons=new Map();
  function paint(focusBoard=false,feedback=''){
    const tiles=game.remaining.tiles;
    const {state,order}=boardState(game.remaining,{mode});
    const present=new Set(tiles.map(t=>t.playId));
    for(const [id,btn] of buttons)if(!present.has(id)){btn.remove();buttons.delete(id);}
    for(const i of order){
      const t=tiles[i];
      let btn=buttons.get(t.playId);
      if(!btn){
        btn=node('button',null,'play-tile');
        btn.dataset.layer=String(t.z+1);
        btn.onclick=event=>{if(game.take(t.playId))paint(event.detail===0);};
        buttons.set(t.playId,btn);field.append(btn);
      }
      if(btn.dataset.face!==String(t.face)){
        btn.replaceChildren();drawFace(btn,t.face);btn.dataset.face=String(t.face);
      }
      const f=state[i],p=projection(t,f.tower,mode,f.depth);
      btn.style.left=p.x/18*100+'%';btn.style.top=p.y/20*100+'%';
      const description=['图案 '+labelOf({tile_id:t.face}),'第 '+(t.z+1)+' 层','坐标 '+t.x+'、'+t.y,f.open?'完全无遮盖':'有遮盖'];
      if(f.fullyCovered)description.push('全遮盖问题牌');
      if(f.floating)description.push('悬空');
      btn.setAttribute('aria-label',description.join('，'));
      btn.classList.toggle('is-covered',!f.open);
      btn.classList.toggle('is-full-cover',f.fullyCovered);
      btn.classList.toggle('is-floating',f.floating);
      btn.disabled=!f.open||game.status!=='playing';
    }
    const bag=game.bag;
    count.textContent='背包 '+bag.length+' / '+game.capacity;
    tray.style.gridTemplateColumns='repeat('+game.capacity+', minmax(0, 1fr))';
    tray.replaceChildren(...Array.from({length:game.capacity},(_,i)=>{
      const slot=node('li');
      if(i<bag.length)drawFace(slot,bag[i]);
      return slot;
    }));
    stage.replaceChildren(...game.stage.map((face,i)=>{
      const button=node('button');
      drawFace(button,face);
      button.setAttribute('aria-label','将图案 '+labelOf({tile_id:face})+' 放入背包');
      button.disabled=game.status!=='playing';
      button.onclick=event=>{
        if(!game.takeStage(i))return;
        paint();
        if(event.detail===0)(stage.querySelector('button:enabled')||field.querySelector('button:enabled')||reset).focus();
      };
      return button;
    }));
    if(!stage.childElementCount)stage.append(node('span','暂无牌'));
    const enabled={undo:bag.length>0,spring:bag.length>0,magnet:game.status==='playing',
      crane:game.status==='playing'&&tiles.length>0,shuffle:game.status==='playing'&&tiles.length>1,
      expandBag:game.capacity===7&&game.status!=='won'};
    for(const [key,button] of toolButtons)button.disabled=!enabled[key];
    const status={playing:'棋盘剩余 '+tiles.length+' 张',full:'背包已满',won:'已清空棋盘与背包',unmatched:'棋盘已清空，背包仍有未成组的牌'}[game.status];
    message.textContent=feedback?feedback+' · '+status:status;
    if(focusBoard)(field.querySelector('button:enabled')||stage.querySelector('button:enabled')||reset).focus();
  }
  let config=initial,form;
  apply.onclick=()=>{
    try{config=form.read();settings.open=false;restart();}
    catch(error){message.textContent=error.message;}
  };
  for(const button of toolButtons.values())button.disabled=true;
  reset.disabled=true;
  fetch('/api/strategies',{method:'POST',headers:{'Content-Type':'application/json'},body:'{}'}).then(r=>r.json()).then(data=>{
    if(data.error)throw Error(data.error);
    form=parameters(controls,board,id,data);
    if(initial)form.set(initial.code,initial.level,initial.strategy);
    apply.disabled=false;
    if(!game){config=form.read();restart();}
  }).catch(error=>{controls.textContent=error.message;settings.open=true;if(!game)restart();});
  function restart(){
    try{game=createPlaySession(board,mode,config);reset.disabled=false;
      settings.querySelector('summary').textContent='试玩参数 · '+(config?.code||defaults(board))+(config?' · 策略 '+config.strategy:' · 离线基础发牌');buttons.clear();field.replaceChildren(grid);drawBackdrop(grid,mode);paint();}
    catch(error){
      count.textContent='暂时无法试玩';message.textContent=error.message;
      for(const el of [reset,tray,stageLabel,stage,tools,hint])el.hidden=true;
    }
  }
  // A <dialog> cannot itself enter the Fullscreen API. Its child keeps modal focus.
  let fallback=false;
  const expanded=()=>document.fullscreenElement===surface||fallback;
  function syncFullscreen(){
    dialog.classList.toggle('play-expanded',expanded());
    fullscreen.textContent=expanded()?'退出全屏':'全屏';
    fullscreen.setAttribute('aria-pressed',String(expanded()));
  }
  async function leaveFullscreen(){
    if(document.fullscreenElement===surface){
      try{await document.exitFullscreen();}catch(error){console.warn('退出试玩全屏失败',error);}
    }
    fallback=false;syncFullscreen();
  }
  fullscreen.onclick=async()=>{
    if(expanded()){await leaveFullscreen();return;}
    try{await surface.requestFullscreen();}catch(error){console.warn('浏览器全屏不可用，改用窗口内全屏',error);fallback=true;}
    syncFullscreen();
  };
  document.addEventListener('fullscreenchange',syncFullscreen);
  dialog.addEventListener('cancel',event=>{
    if(expanded()){event.preventDefault();void leaveFullscreen();}
  });
  async function close(){
    if(expanded())await leaveFullscreen();
    if(dialog.open)dialog.close();
  }
  dialog.addEventListener('close',()=>{
    document.removeEventListener('fullscreenchange',syncFullscreen);
    gridObserver.disconnect();dialog.remove();onClose?.();
  },{once:true});
  back.onclick=close;reset.onclick=restart;
  document.body.append(dialog);dialog.showModal();syncFullscreen();if(initial)restart();gridObserver.observe(field);back.focus();
  return close;
}
