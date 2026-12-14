"""Clip at the editor's fixed D frame and make bounded local repairs."""
from dataclasses import replace

import engine
import tile_crop


def _frame(target_columns):
    # The editor draws the dashed frame on an 18 × 20 grid. Use tenths to
    # represent centered half-interval margins and fifth-interval tower steps.
    width,height = tile_crop.max_width(target_columns),tile_crop.FRAME_INTERVALS[1]
    return tuple(((canvas-size)*5,(canvas+size)*5) for canvas,size in ((18,width),(20,height)))


def _prefix(group, frame):
    count = tile_crop._keep_count(group,0)
    direction = (0,0) if group.direction is None else engine.VECTORS[group.direction]
    for pos,step,(low,high) in zip(group.anchor,direction,frame):
        face = pos*10
        if face<low or face+20>high:
            return 0
        if step:
            clearance = face-low if step<0 else high-face-20
            count = min(count,clearance//2+1)
    return 0 if group.direction is not None and count<2 else count


def frame_errors(board, target_columns=None):
    frame = _frame(target_columns)
    if any(_prefix(group,frame)!=group.count for group in tile_crop._groups(board)):
        return ['纯削结果仍有牌超出虚线框或向下塔限制，请调整后再导出。']
    return []


def clip(board, target_columns=None, checkpoint=None):
    original = tile_crop._groups(board)
    if tile_crop._empty_head_errors(board,original):
        raise tile_crop.ManualCropRequired('原模板有塔头缺少塔牌，已保留原始塔头')
    frame = _frame(target_columns)
    kept = []
    for group in original:
        if checkpoint:
            checkpoint()
        count = _prefix(group,frame)
        if count<group.required:
            raise tile_crop.ManualCropRequired(f'纯削会删除虚线框外的受保护牌或塔头 {group.anchor}，已保留原模板')
        if count:
            kept.append((group,count))
    if not kept:
        raise tile_crop.ManualCropRequired('虚线框内没有可保留的牌，已保留原模板供人工处理')
    cropped,report = tile_crop._render_placement(board,original,('none',0,0,False,kept,(0,0)),target_columns)
    report.update(strategy='pure',clipRemoved=report['removed'],repairRemoved=0,alignmentMoves=0)
    return cropped,report


def _alignment(board, axes):
    normal,towers = engine._parts(board)
    tower_set = set(towers)
    return min(sum((*engine._mirror(x,y,axes,sym),z) not in normal for x,y,z in normal)
               + sum(h for x,y,h,d in towers
                     if (*engine._mirror(x,y,axes,sym),h,engine._direction(d,sym)) not in tower_set)
               for sym in engine.SYMMETRIES)


def structural_issue(warning):
    return any(word in warning for word in
               ('全遮盖','悬空','相交','锚点重复','超出画板','展开越界','层不连续'))


def structural_alerts(warnings):
    return {w for w in warnings if structural_issue(w)}


def issues(board):
    return structural_alerts(engine.validate(board,check_groups=False,check_tower_depth=False,crop_projection=True))


def _move(board, anchor, pos, direction):
    x,y = pos
    return dict(board,tiles=[dict(t,x=x,y=y) if tile_crop._xy(t)==anchor else t for t in board['tiles']],
                towers=[dict(h,x=x,y=y,direction=direction) if tile_crop._xy(h)==anchor else h for h in board['towers']])


def align(board, target_columns, checkpoint=None):
    """At most two local anchor edits. Prefer sound support, then symmetry."""
    original = tile_crop._groups(board)
    axes = tuple(min(g.anchor[a] for g in original)+max(g.anchor[a] for g in original) for a in range(2))
    frame = _frame(target_columns)
    width,height = board.get('width',17),board.get('height',19)
    result = board
    alerts = issues(board)
    score = len(alerts),_alignment(board,axes)
    moved = set()
    for _ in range(2):
        if score==(0,0):
            break
        proposals = []
        groups = tile_crop._groups(result)
        occupied = {g.anchor for g in groups}
        for g in groups:
            if g.required or g.anchor in moved:
                continue
            x,y = g.anchor
            offsets = [(x+dx,y+dy,g.direction) for dx,dy in engine.VECTORS]
            if g.direction is not None:
                offsets.extend((x,y,(g.direction+turn)%4) for turn in (-1,1))
            for nx,ny,d in offsets:
                if checkpoint:
                    checkpoint()
                if not (0<=nx<width and 0<=ny<height):
                    continue
                pos = (nx,ny)
                turn = replace(g,anchor=pos,direction=d)
                if (pos!=g.anchor and pos in occupied) or _prefix(turn,frame)!=g.count:
                    continue
                changed = _move(result,g.anchor,pos,d)
                symmetry = _alignment(changed,axes)
                if alerts or symmetry<score[1]:
                    proposals.append((symmetry,g.count,g.anchor,pos,d))
        best = None
        for symmetry,_,anchor,pos,d in sorted(proposals)[:96]:
            if checkpoint:
                checkpoint()
            candidate = _move(result,anchor,pos,d)
            # Check all tower projections against previously intersecting faces.
            after = [replace(g,anchor=pos,direction=d) if g.anchor==anchor else g for g in groups]
            if tile_crop._conflicts(groups,after,checkpoint):
                continue
            after_alerts = issues(candidate)
            rank = len(after_alerts),symmetry
            if rank<score and after_alerts<=alerts and (best is None or rank<best[0]):
                best = rank,candidate,after_alerts,pos
        if best is None:
            break
        score,result,alerts,pos = best
        moved.add(pos)
    return result,len(moved)
