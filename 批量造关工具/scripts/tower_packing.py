"""Fit movable towers into a crop window without altering ordinary tile layers."""

from dataclasses import dataclass
from itertools import chain
from math import ceil, floor
from functools import lru_cache

from engine import VECTORS, _hits, _rect


SCALE = 5


def down_end_units(y, count):
    """Bottom centerline in fifths. The base tile adds no offset."""
    return (y + 1) * SCALE + (count - 1)


@dataclass(frozen=True)
class Shape:
    x: int
    y: int
    direction: int
    count: int
    body: tuple
    editor: tuple
    phases: tuple
    blocked: int


@lru_cache(maxsize=4096)
def _geometry(count, direction):
    body = _rect(0, 0, count, direction)
    editor = _rect(0, 0, count, direction, False)
    return body, editor


def _at(rect, x, y):
    return rect[0]+x, rect[1]+y, rect[2]+x, rect[3]+y


def _phases(pos, step, count, origin, span):
    # The window can start at any fifth of the interval [origin, origin + 1).
    tip = 5 * (pos-origin) + step*(count-1)
    head = 5 * (pos-origin)
    low = max(0, max(head,tip) + 10 - span*5)
    high = min(4, min(head,tip))
    return (low, high)


def _windows(normal_layouts, towers, canvas, frame, width_limit, incumbent, checkpoint=None):
    height_cap = frame[1]
    result = []
    tower_total = sum(t.count for t in towers)
    for angle, normals in normal_layouts:
        # Slide past each stationary anchor and include top-left windows for
        # solutions that move every tower away from its original region.
        def origins(axis, span):
            last = max(0, canvas[axis] + 1 - span)
            starts = {0, min(1, last)}
            for group in normals + towers:
                anchor = group.anchor[axis]
                starts.update(range(max(0, anchor-span+2), min(last, anchor)+1))
            return sorted(starts)

        x_starts, y_starts = origins(0, width_limit), origins(1, height_cap)
        for x in x_starts:
            if checkpoint:
                checkpoint()
            for y in y_starts:
                inside = [g for g in normals if x<=g.anchor[0]<=x+width_limit-2
                          and y<=g.anchor[1]<=y+height_cap-2
                          and g.anchor[0]<canvas[0] and g.anchor[1]<canvas[1]]
                if any(g.required and g not in inside for g in normals):
                    continue
                count = sum(g.count for g in inside)
                if count+tower_total > incumbent:
                    distance = sum(max(x-g.anchor[0],g.anchor[0]-(x+width_limit-2),0)
                                   +max(y-g.anchor[1],g.anchor[1]-(y+height_cap-2),0) for g in towers)
                    result.append((count, distance, angle, x, y, inside))
    return sorted(result,key=lambda r:(-r[0],abs(r[2]),r[1]))


def _cell_mask(left, top, right, bottom, stride, rows):
    left, top = max(0, left), max(0, top)
    right, bottom = min(stride-1, right), min(rows-1, bottom)
    if left>right or top>bottom:
        return 0
    run = ((1 << (right-left+1))-1) << left
    return sum(run << (y*stride) for y in range(top,bottom+1))


@lru_cache(maxsize=256)
def _catalog(count, frame, width_limit):
    # All windows reuse these shapes. Each bit identifies an ordinary anchor
    # touched by a tower in at least one of the two supported sprite geometries.
    options = []
    cols, rows = width_limit-1, frame[1]-1
    for d,(vx,vy) in enumerate(VECTORS):
        if (count-1)*abs(vx)+10>frame[0]*5 or (count-1)*abs(vy)+10>frame[1]*5:
            continue
        base,other = _geometry(count,d)
        for x in range(cols):
            px = _phases(x,vx,count,0,frame[0]) if width_limit==frame[0] else (0,4)
            if px[0]>px[1]:
                continue
            for y in range(rows):
                py = _phases(y,vy,count,0,frame[1])
                if py[0]>py[1]:
                    continue
                a,b = _at(base,x,y),_at(other,x,y)
                mask = 0
                for rect,face in ((a,_rect(0,0)),(b,_rect(0,0,client=False))):
                    mask |= _cell_mask(floor(rect[0]-face[2]+1e-8)+1,
                                       floor(rect[1]-face[3]+1e-8)+1,
                                       ceil(rect[2]-face[0]-1e-8)-1,
                                       ceil(rect[3]-face[1]-1e-8)-1,cols,rows)
                if width_limit<frame[0]:
                    lo = x*5 + min(0,vx*(count-1))
                    hi = x*5 + max(0,vx*(count-1))+10
                    mask |= _cell_mask(0,0,ceil(hi/5-frame[0])-1,rows-1,cols,rows)
                    mask |= _cell_mask(floor(lo/5+frame[0]-2)+1,0,cols-1,rows-1,cols,rows)
                if px[0]:
                    mask |= _cell_mask(0,0,0,rows-1,cols,rows)
                if py[0]:
                    mask |= (1<<cols)-1
                options.append(Shape(x,y,d,count,a,b,(px,py),mask))
    return options


def _choices(g,x0,y0,occupied,locked,weights,frame,canvas,width_limit,down_limit,loss_limit, *, full_height=False, checkpoint=None):
    slots = []
    minimum = g.count if full_height else max(2, g.required, g.count-loss_limit)
    for count in range(g.count,minimum-1,-1):
        if checkpoint:
            checkpoint()
        for s in _catalog(count,frame,width_limit):
            x,y = x0+s.x,y0+s.y
            if (g.required and ((x,y)!=g.source or s.direction!=g.direction)
                    or s.direction==2 and down_end_units(y,count)>down_limit*SCALE):
                continue
            blocked = s.blocked & occupied
            if blocked & locked or sum((blocked & level).bit_count() for level in weights)+g.count-count>loss_limit:
                continue
            if not all(rect[0]+x0>=-1e-8 and rect[1]+y0>=-1e-8 and
                       rect[2]+x0<=canvas[0]+1+1e-8 and rect[3]+y0<=canvas[1]+1+1e-8
                       for rect in (s.body,s.editor)):
                continue
            slots.append(s)
    return sorted(slots,key=lambda s:(g.count-s.count+sum((s.blocked & level).bit_count() for level in weights),
                  abs(x0+s.x-g.source[0])+abs(y0+s.y-g.source[1]),s.direction!=g.direction))


def _compatible(a, b, a_extent, b_extent, frame):
    ax, ay = a.phases
    bx, by = b.phases
    lo, hi = a_extent
    bl, bh = b_extent
    return (ax[0] <= bx[1] and bx[0] <= ax[1] and ay[0] <= by[1] and by[0] <= ay[1]
            and hi-bl <= frame[0]*5 and bh-lo <= frame[0]*5
            and not _hits(a.body,b.body) and not _hits(a.editor,b.editor))


def _x_extent(s):
    tip = s.x*5 + VECTORS[s.direction][0]*(s.count-1)
    return min(s.x*5,tip), max(s.x*5,tip)+10


def _arrange(towers,domains,weights,allowance,frame, *, allow_removal=True, checkpoint=None):
    """Select mutually compatible placements, charging a displaced ordinary tile once."""
    # Lift each occupied cell to one bit per layer, so overlaps with multiple
    # towers are charged by a single union and popcount.
    stride = max((level.bit_length() for level in weights), default=0)
    losses = [[sum((s.blocked & mask) << (k*stride) for k,mask in enumerate(weights))
               for s in domain] for domain in domains]
    extensions = [[_x_extent(s) for s in domain] for domain in domains]
    compatible = {}
    def choices_after(i,k,j):
        key = i,k,j
        if key in compatible:
            return compatible[key]
        a = domains[i][k]
        equal = towers[i].count==towers[j].count and not (towers[i].required or towers[j].required)
        mask = 0
        for n,b in enumerate(domains[j]):
            if checkpoint and n % 256 == 0:
                checkpoint()
            if equal and (((a.x,a.y)<(b.x,b.y)) != (i<j)):
                continue
            if _compatible(a, b, extensions[i][k], extensions[j][n], frame):
                mask |= 1<<n
        compatible[key]=mask
        return mask

    placed=[]
    def visit(available,blocked,spent):
        if checkpoint:
            checkpoint()
        if not available:
            return True
        i=min(available,key=lambda j:available[j].bit_count())
        choices=available[i]
        rest={j:m for j,m in available.items() if j!=i}
        g=towers[i]
        while choices:
            bit=choices & -choices
            k=bit.bit_length()-1
            if checkpoint and k % 256 == 0:
                checkpoint()
            choices ^= bit
            shape=domains[i][k]
            lost=blocked|losses[i][k]
            cut=spent+g.count-shape.count
            left=allowance-cut-lost.bit_count()
            if left<0:
                continue
            child={}
            for j,m in rest.items():
                legal=m & choices_after(i,k,j)
                if not legal and (not allow_removal or towers[j].required or towers[j].count>left):
                    break
                child[j]=legal
            else:
                placed.append((g,shape))
                if visit(child,lost,cut):
                    return True
                placed.pop()
        return (allow_removal and not g.required and spent+g.count+blocked.bit_count()<=allowance
                and visit(rest,blocked,spent+g.count))

    masks={j:(1<<len(domain))-1 for j,domain in enumerate(domains)}
    return placed if visit(masks,0,0) else None


def best_pack(normal_layouts,towers,canvas,frame,width_limit,down_limit,incumbent,checkpoint=None):
    """Search cropped ordinary regions in decreasing order of their retention bound."""
    windows = _windows(normal_layouts,towers,canvas,frame,width_limit,incumbent,checkpoint)
    if not windows:
        return None
    towers = sorted(towers,key=lambda t:(not t.required,-t.count))
    total = sum(g.count for g in towers)
    upper = windows[0][0]+total
    # Deepen in allowable losses. Zero-loss searches never enumerate shorter
    # prefixes or layouts with fewer ordinary tiles than the incumbent target.
    for target in range(upper,incumbent,-1):
        for count,_,angle,x,y,normals in windows:
            allowance = count+total-target
            if allowance<0:
                break
            bits = [1 << ((g.anchor[1]-y)*(width_limit-1)+g.anchor[0]-x) for g in normals]
            occupied = sum(bits)
            locked = sum(bit for bit,g in zip(bits,normals) if g.required)
            weights = [sum(bit for bit,g in zip(bits,normals) if g.count>depth)
                       for depth in range(max((g.count for g in normals),default=0))]
            domains = []
            for g in towers:
                options = _choices(g,x,y,occupied,locked,weights,frame,canvas,width_limit,down_limit,allowance,
                                   checkpoint=checkpoint)
                if not options and (g.required or g.count>allowance):
                    break
                domains.append(options)
            else:
                placed = _arrange(towers,domains,weights,allowance,frame,checkpoint=checkpoint)
                if placed is not None:
                    blocked=0
                    for _,s in placed:
                        blocked |= s.blocked
                    keep = [g for bit,g in zip(bits,normals) if not blocked&bit]
                    return angle,keep,[(g,(s.x+x,s.y+y),s.direction,s.count) for g,s in placed]
    return None


def side_line(layouts, towers, canvas, frame, width_limit, down_limit, optimum, checkpoint=None, *, extra):
    """Keep an exterior row of towers together within the allowed extra cuts."""
    if len(towers) < 2:
        return None
    original_axis = next((a for a in (0, 1) if len({g.source[1-a] for g in towers}) == 1), None)
    if original_axis is None or not layouts[0][1]:
        return None
    ordered = sorted(towers, key=lambda g: g.source[original_axis])
    axis_limit = (width_limit-2, frame[1]-2)
    if 2*(len(ordered)-1) > max(axis_limit):
        return None
    cross_axis = 1-original_axis
    source_edge = [g.source[cross_axis] for g in layouts[0][1]]
    separation = 2*ordered[0].source[cross_axis]-min(source_edge)-max(source_edge)
    source_side = (separation > 0) - (separation < 0)
    tower_count = sum(g.count for g in ordered)
    minimum = max(1, optimum-extra)
    windows = _windows(layouts, ordered, canvas, frame, width_limit, minimum-1, checkpoint)
    best = result = None
    for normal_count, _, angle, x, y, normals in windows:
        allowance = normal_count+tower_count-minimum
        if allowance < 0 or not normals:
            continue
        stride = width_limit-1
        bits = [1 << ((g.anchor[1]-y)*stride+g.anchor[0]-x) for g in normals]
        occupied = sum(bits)
        locked = sum(bit for g,bit in zip(normals,bits) if g.required)
        weights = [sum(bit for g,bit in zip(normals,bits) if g.count>layer)
                   for layer in range(max(g.count for g in normals))]
        domains = []
        for g in ordered:
            options = {}
            for shape in _choices(g,x,y,occupied,locked,weights,frame,canvas,width_limit,down_limit,allowance,
                                  checkpoint=checkpoint):
                options.setdefault((shape.x, shape.y, shape.direction), []).append(shape)
            domains.append(options)
        if not all(domains):
            continue
        for axis, start, line in _tower_lines(ordered, domains, axis_limit, checkpoint):
            cross = 1-axis
            placements = _fit_outer_line(ordered, line, cross, start, x, y, normals, bits,
                                         occupied, locked, weights, allowance, frame, checkpoint)
            for total, plan, keep, side_sign, base in placements:
                edges = [g.anchor[axis] for g in keep]
                # Mirror the visible tower tips as well as the bases.
                tips = [5*p[axis]+VECTORS[d][axis]*(n-1) for _,p,d,n in plan]
                heads = [5*p[axis] for _,p,_,_ in plan]
                mid_error = abs(min(heads+tips)+max(heads+tips)-5*(min(edges)+max(edges)))
                axis_mid = heads[0]+heads[-1]
                mirror_error = sum(abs(a+b-axis_mid) for a,b in zip(tips,reversed(tips)))
                side = [0, 0]
                side[cross_axis] = source_side
                for _ in range((angle//90)%4):
                    side = (-side[1],side[0])
                alignment = side[cross] * side_sign
                original_mid = sum(g.source[cross] for g in ordered)/len(ordered)
                motion = sum(abs(p[0]-g.source[0])+abs(p[1]-g.source[1]) for g,p,_,_ in plan)
                # All these rows are exterior and equally spaced. Prefer fewer
                # cuts, then full tower heights and mirror the visible tips.
                trimmed = any(n < g.count for g, _, _, n in plan)
                score = (-total, trimmed, mid_error>5, mirror_error>0,
                         mid_error, mirror_error,
                         -alignment, abs(angle), axis!=original_axis, abs(base-original_mid), motion)
                if best is None or score < best:
                    best, result = score, (angle, keep, plan)
    return result


def _tower_lines(towers, domains, axis_limit, checkpoint=None):
    for axis in (0, 1):
        # Preserve the source direction pattern under a quarter turn, or
        # unfold a row with all tips parallel / mirrored about its midpoint.
        patterns = {tuple((g.direction+turn)%4 for g in towers) for turn in range(4)}
        patterns.update((d,)*len(towers) for d in range(4))
        mirror = (3,1) if axis == 0 else (2,0)
        if len(towers)%2 == 0:
            for a,b in (mirror,mirror[::-1]):
                patterns.add((a,)*(len(towers)//2)+(b,)*(len(towers)//2))
        for directions in sorted(patterns):
            if checkpoint:
                checkpoint()
            for sx,sy,d in domains[0]:
                if d != directions[0]:
                    continue
                start = (sx,sy)
                for step in range(2,(axis_limit[axis]-start[axis])//(len(towers)-1)+1):
                    line = [domain.get((sx+(i*step if axis==0 else 0),
                                        sy+(i*step if axis==1 else 0),directions[i]))
                            for i,domain in enumerate(domains)]
                    if not all(line):
                        continue
                    yield axis, start, line


def _fit_outer_line(ordered, line, cross, start, x, y, normals, bits, occupied, locked, weights, allowance, frame,
                    checkpoint=None):
    # Only consider an outer strip. Tiles on its far side
    # would turn an aligned row back into an interior cluster.
    base = (x+start[0],y+start[1])[cross]
    low = sum(bit for bit,g in zip(bits,normals) if g.anchor[cross] < base+2)
    high = sum(bit for bit,g in zip(bits,normals) if g.anchor[cross] > base-2)
    for outside in (low,high):
        if outside & locked or outside == occupied:
            continue
        cut = sum((outside & mask).bit_count() for mask in weights)
        if cut > allowance:
            continue
        # Try full towers within the loss budget first. If that would displace
        # the entire ordinary region, shorter prefixes can still form a row.
        active = [mask & ~outside for mask in weights]
        remaining = allowance - cut
        full = [[s for s in slots if s.count == g.count] for g, slots in zip(ordered, line)]
        full_attempt = [(full, remaining)] if all(full) else []
        prefixes = ((line, budget) for budget in range(remaining + 1))
        for slots, budget in chain(full_attempt, prefixes):
            placed = _arrange(ordered, slots, active, budget, frame, allow_removal=False, checkpoint=checkpoint)
            if placed is None:
                continue
            blocked = outside
            for _, shape in placed:
                blocked |= shape.blocked
            keep = [g for bit, g in zip(bits, normals) if not bit & blocked]
            if keep:
                plan = [(g, (x+s.x, y+s.y), s.direction, s.count) for g, s in placed]
                plan.sort(key=lambda t: t[1][1-cross])
                total = sum(g.count for g in keep) + sum(n for _, _, _, n in plan)
                yield total, plan, keep, (1 if outside==high else -1), base
                break


def paired_flanks(layouts, towers, canvas, frame, width_limit, down_limit, optimum, checkpoint=None, *, extra):
    """Place full-height pairs across one horizontal axis, shorter towers on the left."""
    heights = sorted({g.count for g in towers})
    if len(heights) != 2 or not layouts[0][1]:
        return None
    banks = [sorted((g for g in towers if g.count == h), key=lambda g: g.source) for h in heights]
    if any(len(bank) % 2 for bank in banks) or len(towers) > width_limit:
        return None
    pairs = [pair for bank in banks for pair in zip(bank[::2], bank[1::2])]
    ordered = [g for pair in pairs for g in pair]
    first_right = len(banks[0])//2
    total_tower = sum(g.count for g in towers)
    best = result = None
    for count, _, angle, x, y, normals in _windows(layouts,towers,canvas,frame,width_limit,optimum-extra-1,checkpoint):
        if not normals:
            continue
        allowance = count+total_tower-max(optimum-extra, -best[0] if best else 0)
        if allowance < 0:
            continue
        bits = [1 << ((g.anchor[1]-y)*(width_limit-1)+g.anchor[0]-x) for g in normals]
        occupied = sum(bits)
        weights = [sum(b for g,b in zip(normals,bits) if g.count>layer)
                   for layer in range(max(g.count for g in normals))]
        locked = sum(b for g,b in zip(normals,bits) if g.required)
        def available(g):
            options = _choices(g,x,y,occupied,locked,weights,frame,canvas,width_limit,
                               down_limit,allowance,full_height=True,checkpoint=checkpoint)
            return {(s.x,s.y,s.direction):s for s in options}
        columns = []
        for top, bottom in pairs:
            bottom_slots = available(bottom)
            by_rows = {}
            for a in available(top).values():
                # Reflection across a horizontal axis reverses up/down only.
                direction = (2,1,0,3)[a.direction]
                for row in range(a.y+2,frame[1]-1):
                    b = bottom_slots.get((a.x,row,direction))
                    if b and _compatible(a,b,_x_extent(a),_x_extent(b),frame):
                        by_rows.setdefault((a.y,row),[]).append((a,b))
            columns.append(by_rows)
        # Both banks use the same top and bottom baselines. Within a bank every
        # top faces the same way, and the bottom is its exact physical mirror.
        def extend(i, rows, placed, blocked):
            nonlocal best, result
            if checkpoint:
                checkpoint()
            loss = sum((blocked & level).bit_count() for level in weights)
            retained = count+total_tower-loss
            if loss > allowance or (best and retained < -best[0]):
                return
            if i == len(pairs):
                keep = [g for g,bit in zip(normals,bits) if not blocked & bit]
                if not keep:
                    return
                xs, ys = zip(*(g.anchor for g in keep))
                middle = min(xs)+max(xs)
                if not 2*(x+placed[2*first_right-2].x) < middle < 2*(x+placed[2*first_right].x):
                    return
                midpoint_error = abs(2*y+sum(rows)-min(ys)-max(ys))
                outer_gap = abs(x+placed[0].x-min(xs))+abs(x+placed[-1].x-max(xs))
                key = (-retained, midpoint_error, outer_gap, abs(angle), rows[0]-rows[1])
                if best is None or key < best:
                    best = key
                    assignments = [(g,(x+s.x,y+s.y),s.direction,s.count)
                                   for g,s in zip(ordered,placed)]
                    result = angle,keep,assignments
                return
            for a,b in columns[i].get(rows,()):
                if placed and (a.x<placed[-2].x+2 or
                               (i!=first_right and a.direction!=placed[-2].direction)):
                    continue
                if all(_compatible(new,old,_x_extent(new),_x_extent(old),frame)
                       for new in (a,b) for old in placed):
                    extend(i+1,rows,placed+[a,b],blocked|a.blocked|b.blocked)

        for rows in columns[0]:
            if all(rows in choices for choices in columns[1:]):
                extend(0,rows,[],0)
    return result


def aligned_corners(normals, towers, canvas, frame, width_limit, down_limit, minimum, accept, checkpoint=None):
    """Move a source's two exterior pairs inward and mirror them at full tower height."""
    if not normals or len(towers)!=4:
        return None
    rows = sorted({g.source[1] for g in towers})
    if len(rows)!=2:
        return None
    pairs = [sorted((g for g in towers if g.source[1]==y),key=lambda g:g.source[0]) for y in rows]
    if any(len(pair)!=2 or pair[0].levels!=pair[1].levels for pair in pairs):
        return None
    if [g.source[0] for g in pairs[0]] != [g.source[0] for g in pairs[1]]:
        return None
    left,right = [g.source[0] for g in pairs[0]]
    axis_sum = left+right
    total_tower = sum(g.count for g in towers)
    best = result = None
    for count, _, _, x, y, inside in _windows([(0,normals)],towers,canvas,frame,width_limit,minimum-1,checkpoint):
        allowance = count+total_tower-max(minimum,-best[0] if best else 0)
        if allowance<0 or not inside:
            continue
        bits = [1 << ((g.anchor[1]-y)*(width_limit-1)+g.anchor[0]-x) for g in inside]
        occupied = sum(bits)
        locked = sum(bit for g,bit in zip(inside,bits) if g.required)
        weights = [sum(bit for g,bit in zip(inside,bits) if g.count>layer)
                   for layer in range(max(g.count for g in inside))]

        def choices(g):
            return _choices(g,x,y,occupied,locked,weights,frame,canvas,width_limit,down_limit,allowance,
                            full_height=True,checkpoint=checkpoint)

        pair_slots = []
        for a,b in pairs:
            mates = {(s.x,s.y,s.direction):s for s in choices(b)}
            slots = []
            for s in choices(a):
                if not left<=x+s.x<axis_sum/2:
                    continue
                t = mates.get((axis_sum-2*x-s.x,s.y,(0,3,2,1)[s.direction]))
                if t and _compatible(s,t,_x_extent(s),_x_extent(t),frame):
                    slots.append((s,t))
            pair_slots.append(slots)
        for upper in pair_slots[0]:
            if checkpoint:
                checkpoint()
            for lower in pair_slots[1]:
                if upper[0].y+2>lower[0].y:
                    continue
                if any(not _compatible(a,b,_x_extent(a),_x_extent(b),frame) for a in upper for b in lower):
                    continue
                blocked = upper[0].blocked|upper[1].blocked|lower[0].blocked|lower[1].blocked
                loss = sum((blocked & layer).bit_count() for layer in weights)
                if loss>allowance:
                    continue
                placed = [(g,(x+s.x,y+s.y),s.direction,s.count)
                          for pair,slots in zip(pairs,(upper,lower)) for g,s in zip(pair,slots)]
                retained = count+total_tower-loss
                motion = sum(abs(p[0]-g.source[0])+abs(p[1]-g.source[1]) for g,p,_,_ in placed)
                key = (-retained,upper[0].x!=lower[0].x,motion,sum(d!=g.direction for g,p,d,_ in placed),
                       abs(2*y+upper[0].y+lower[0].y-sum(rows)))
                if best is not None and key>=best:
                    continue
                keep = [g for g,bit in zip(inside,bits) if not blocked&bit]
                if keep and accept(keep,placed):
                    best,result = key,(0,keep,placed)
    return result
