// A stroke changes the selection. Only a completed move enters the edit history.
export function createMagicBrush({canvas,pointOf,hits,transform,commit,paint,status,error}){
  let mode='off', stroke=null, preview=null;
  const indices=new Set();
  function cancel(){
    const id=stroke?.id;
    stroke=null;preview=null;
    if(id!=null&&canvas.hasPointerCapture(id))canvas.releasePointerCapture(id);
  }
  function clear(){
    cancel();indices.clear();
    if(mode==='move')mode='select';
  }
  function toggle(){
    clear();mode=mode==='off'?'select':'off';
  }
  function off(){clear();mode='off';}
  function apply(operation){
    if(!indices.size&&operation?.towerDirection===undefined)return;
    try{commit(transform(indices,operation));}
    catch(e){error(e.message);}
  }
  function update(point){
    if(mode==='move'){
      const dx=Math.round(point.x-stroke.start.x),dy=Math.round(point.y-stroke.start.y);
      if(dx===stroke.dx&&dy===stroke.dy)return;
      Object.assign(stroke,{dx,dy,problem:''});preview=null;
      if(dx||dy){
        try{preview=transform(indices,{dx,dy});}
        catch(e){stroke.problem=e.message;}
      }
      status();paint();return;
    }
    const last=stroke.last;
    const steps=Math.max(1,Math.ceil(Math.hypot(point.x-last.x,point.y-last.y)*4));
    let changed=false;
    for(let i=1;i<=steps;i++){
      const p={x:last.x+(point.x-last.x)*i/steps,y:last.y+(point.y-last.y)*i/steps};
      for(const index of hits(p)){
        if(stroke.subtract){if(indices.delete(index))changed=true;}
        else if(!indices.has(index)){indices.add(index);changed=true;}
      }
    }
    stroke.last=point;
    if(changed){status();paint();}
  }
  function start(e){
    if(stroke||e.button!==0)return;
    const point=pointOf(e);
    if(mode==='move'&&![...hits(point)].some(i=>indices.has(i)))return;
    stroke={id:e.pointerId,start:point,last:point,subtract:e.shiftKey,dx:0,dy:0};
    canvas.setPointerCapture(e.pointerId);
    update(point);
  }
  function move(e){if(stroke?.id===e.pointerId)update(pointOf(e));}
  function finish(e){
    if(stroke?.id!==e.pointerId)return;
    move(e);
    const result=preview, problem=stroke.problem;
    cancel();
    if(result)commit(result);
    else if(problem)error(problem);
    status();paint();
  }
  return {indices,toggle,off,clear,apply,start,move,finish,
    get active(){return mode!=='off';},
    get moving(){return mode==='move';},
    get preview(){return preview;},
    get problem(){return stroke?.problem;},
    toggleMove(){cancel();if(indices.size)mode=mode==='move'?'select':'move';},
    cancelPointer(e){if(stroke?.id===e.pointerId){cancel();status();paint();}},
  };
}
