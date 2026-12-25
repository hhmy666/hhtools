"""Geometry and seeded search on the editor's half-tile anchor grid."""
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from functools import lru_cache, partial
from hashlib import sha256
from itertools import combinations, product
import math
import random

import normal_layout
from layers import allocate, PROFILES

A, B = -10, -11
METRIC_VERSION = 4
VECTORS = ((0, -1), (-1, 0), (0, 1), (1, 0))
_INHERIT_DIRECTION = object()
SYMMETRIES = ('x', 'y', 'center')
REGION_GRID = (('topLeft','top','topRight'),('left','center','right'),('bottomLeft','bottom','bottomRight'))
REGIONS = tuple(name for row in REGION_GRID for name in row)
HALF_REGIONS = ('top','bottom','left','right')
NEIGHBORS = tuple((dx, dy) for dx in (-1, 0, 1) for dy in (-1, 0, 1))
MATRICES = tuple((a, 0, 0, b) if not swap else (0, a, b, 0)
                 for swap in (False, True) for a in (1, -1) for b in (1, -1))
SQUARE = ((0, 0), (0, 1), (1, 0), (1, 1))


def _point(t):
    return t['x'], t['y'], t['z']


def _xy(t):
    return t['x'], t['y']


def _parts(board):
    towers = {_xy(t): t['direction'] for t in board['towers']}
    points = {_point(t) for t in board['tiles']}
    normal = {p for p in points if p[:2] not in towers}
    heights = Counter((x, y) for x, y, z in points if (x, y) in towers)
    return normal, [(x, y, heights[x, y], direction) for (x, y), direction in towers.items()]


def _min_tower_height(count):
    return 4 if count == 1 else 3 if count == 2 else 2


def _tower_depth_error(towers):
    minimum = _min_tower_height(len(towers))
    short = [f'({x},{y}) {h} 层' for x,y,h,_ in towers if h < minimum]
    if short:
        return f'{len(towers)} 座塔时每座至少 {minimum} 层，未达标的塔有 ' + '、'.join(short)
    return ''


def _bounds(points):
    xs, ys = zip(*points)
    return min(xs), min(ys), max(xs), max(ys)


def _mirror(x, y, axes, sym):
    return (axes[0] - x if sym in ('x', 'center') else x,
            axes[1] - y if sym in ('y', 'center') else y)


def _direction(d, sym):
    x, y = VECTORS[d]
    return VECTORS.index(_mirror(x, y, (0, 0), sym))


def _matches_axis(sym, axes):
    return 'x' in axes and 'y' in axes if sym=='both' else sym in axes


def _orbit(p, axes, sym):
    if sym=='both':
        return tuple(sorted({p, *(_mirror(*p,axes,s) for s in SYMMETRIES)}))
    return tuple(sorted({p, _mirror(*p, axes, sym)}))


def _orbit_overlaps(group):
    return any(abs(x-u)<2 and abs(y-v)<2 for (x,y),(u,v) in combinations(group,2))


def _axes(normal, towers):
    points = {p[:2] for p in normal} | {t[:2] for t in towers}
    x0, y0, x1, y1 = _bounds(points)
    return x0 + x1, y0 + y1


def _symmetries(normal, towers):
    axes = _axes(normal, towers)
    tower_set = set(towers)
    return [sym for sym in SYMMETRIES
            if all((*_mirror(x, y, axes, sym), z) in normal for x, y, z in normal)
            and all((*_mirror(x, y, axes, sym), h, _direction(d, sym)) in tower_set
                    for x, y, h, d in towers)]


def _normal_symmetries(normal):
    return _symmetries(normal,[]) if normal else SYMMETRIES


def _region_setting(params):
    outside = params.get('towerOutsideNormal',False)
    if type(outside) is not bool:
        raise ValueError('沿非塔外圈摆塔须为开启或关闭')
    if params.get('symmetry')=='both' and 'towerRegions' not in params:
        if params.get('towerRegion') not in (None,'auto'):
            raise ValueError('双轴对称请使用九宫格设置塔区域')
        return ()
    if 'towerRegions' not in params:
        if outside:
            raise ValueError('请在塔生成区域选择位置或自动选择，再启用沿非塔外圈摆塔')
        region = params.get('towerRegion') or 'auto'
        if region not in ('auto',*HALF_REGIONS):
            raise ValueError('未知的塔半区')
        return region
    regions = params['towerRegions']
    if not isinstance(regions,list) or any(r not in REGIONS for r in regions) or len(set(regions))!=len(regions):
        raise ValueError('塔位置须为九宫格中的互异选项，自动选择用空数组')
    if outside and regions==['center']:
        raise ValueError('沿非塔外圈摆塔需要至少一个外围塔位置，可同时选中间')
    return tuple(r for r in REGIONS if r in regions)


def _tower_directions(params):
    outer = params.get('towerDirection')
    center = params.get('centerTowerDirection',outer)
    for label,value in [('塔',outer),('中心塔',center)]:
        if value is not None and (type(value) is not int or value not in range(4)):
            raise ValueError(f'{label}方向须为 0、1、2、3')
    if params.get('centerTowerDirection') is not None and 'center' not in (params.get('towerRegions') or []):
        raise ValueError('指定中心塔展开方向前，请在塔生成区域勾选中间')
    return outer,center


def _sector(x,y,w,h):
    # Split the canvas in thirds, classifying each anchor by its tile center.
    def third(p,extent):
        return 0 if 3*(p+1)<extent+1 else 2 if 3*(p+1)>2*(extent+1) else 1
    return REGION_GRID[third(y,h)][third(x,w)]


def _tower_models(regions,w,h,count):
    axes = (w-1,h-1)
    if len(regions)==1:
        region = regions[0]
        if region in HALF_REGIONS:
            return [(axes,'x' if region in ('top','bottom') else 'y')]
        if region=='center' and count==1:
            return [(axes,'single')]
        if region!='center':
            # A corner group can mirror within its own third of the board.
            points = [(x,y) for x in range(w) for y in range(h) if _safe((x,y)) and _sector(x,y,w,h)==region]
            if not points:
                return []
            x0,y0,x1,y1 = _bounds(points)
            axes = (x0+x1,y0+y1)
            if count==1:
                return [(axes,'single')]
    if len(regions)>1:
        selected = {(i,j) for j,row in enumerate(REGION_GRID) for i,r in enumerate(row) if r in regions}
        syms = [s for s in SYMMETRIES if {_mirror(x,y,(2,2),s) for x,y in selected}==selected]
        if ('x' in syms and 'y' in syms and
                (set(HALF_REGIONS)<=set(regions) or {'topLeft','topRight','bottomLeft','bottomRight'}<=set(regions))):
            syms = ['both']
    else:
        syms = SYMMETRIES
    return [(axes,s) for s in syms]


def _transforms(sym,x,y,axes,w,h):
    mirrors = ('x','y','center') if sym=='both' else () if sym=='single' else (sym,)
    # Only an unpaired stack at the physical canvas center chooses its own
    # heading. A stack elsewhere on a mirror axis still has to face along it.
    if (2*x,2*y)==(w-1,h-1) and all(_mirror(x,y,axes,s)==(x,y) for s in mirrors):
        return ('identity',)
    return ('identity',*mirrors)


def _region_coverage(x,y,regions,w,h):
    if not regions:
        return 0
    if len(regions)==1 and regions[0] in HALF_REGIONS:
        region = regions[0]
        inside = {'top':2*y<h-1,'bottom':2*y>h-1,'left':2*x<w-1,'right':2*x>w-1}[region]
        return 1 if inside else -1
    sector = _sector(x,y,w,h)
    return 1<<regions.index(sector) if sector in regions else -1


def _inside_half(t,region,w,h):
    for client in (False,True):
        x0,y0,x1,y1 = _rect(*t,client)
        if not {'top':y1<=(h+1)/2+1e-8,'bottom':y0>=(h+1)/2-1e-8,
                'left':x1<=(w+1)/2+1e-8,'right':x0>=(w+1)/2-1e-8}[region]:
            return False
    return True


def _regional_tower_policy(towers,regions,direction,w,h,center_direction=_INHERIT_DIRECTION):
    if center_direction is _INHERIT_DIRECTION:
        center_direction = direction
    if not towers:
        return not regions
    coverage = 0
    for t in towers:
        mask = _region_coverage(*t[:2],regions,w,h)
        if mask<0 or (len(regions)==1 and regions[0] in HALF_REGIONS and not _inside_half(t,regions[0],w,h)):
            return False
        coverage |= mask
    if coverage!=(1<<len(regions))-1:
        return False
    pieces = set(towers)
    models = (_tower_models(regions,w,h,len(towers)) if regions else
              [(_axes(set(),towers),s) for s in SYMMETRIES])
    for axes,sym in models:
        if sym=='single' and any(abs(2*t[i]-axes[i])>1 for t in towers for i in range(2)):
            continue
        for x,y,levels,d in towers:
            orbit = {(*_mirror(x,y,axes,s),levels,_direction(d,s)) for s in _transforms(sym,x,y,axes,w,h)}
            required = center_direction if 'center' in regions and _sector(x,y,w,h)=='center' else direction
            if not orbit<=pieces or (required is not None and not any(t[3]==required for t in orbit)):
                break
        else:
            return True
    return False


def _rect(x, y, h=1, d=0, client=True):
    # Body height and offsets match tower_reducer/increase_geometry.py.
    vx, vy = VECTORS[d]
    shift = .2 if client else 16 / 85
    height = 2 * 1.8 / 1.48 if client else 2 * 203.81146 / 181.77777
    pivot = .5 if client else .554
    ex, ey = x + vx * (h - 1) * shift, y + vy * (h - 1) * shift
    return (min(x, ex), min(y, ey) + 1 - height * (1 - pivot),
            max(x, ex) + 2, max(y, ey) + 1 + height * pivot)


CROP_SCALE = 5


def crop_rect(x, y, h=1, d=0):
    """Mode D uses only the drawn 2×2 faces, offset by one fifth per layer."""
    vx, vy = VECTORS[d]
    ex, ey = x + vx*(h-1)/CROP_SCALE, y + vy*(h-1)/CROP_SCALE
    return min(x,ex), min(y,ey), max(x,ex)+2, max(y,ey)+2


_SPRITE_RECTS = (_rect, partial(_rect, client=False))


def _hits(a, b):
    return (min(a[2], b[2]) - max(a[0], b[0]) > 1e-8 and
            min(a[3], b[3]) - max(a[1], b[1]) > 1e-8)


def _inside(rect, width, height):
    return (rect[0] >= -1e-8 and rect[1] >= -1e-8 and
            rect[2] <= width + 1 + 1e-8 and rect[3] <= height + 1 + 1e-8)


def _tower_half(regions):
    if isinstance(regions,tuple) and len(regions)==1 and regions[0] in HALF_REGIONS:
        return regions[0]
    return None


@lru_cache(maxsize=8192)
def _anchor_height(x,y,d,w,h,half):
    """Largest height fitting both projections at this exact anchor and heading."""
    low,high = 0,4001
    while low+1<high:
        height = (low+high)//2
        tower = (x,y,height,d)
        if _tower_fits_area(tower,w,h,half):
            low = height
        else:
            high = height
    return low


def _tower_fits_area(tower,w,h,half):
    return (all(_inside(_rect(*tower,client),w,h) for client in (False,True))
            and (half is None or _inside_half(tower,half,w,h)))


@lru_cache(maxsize=512)
def _board_tower_height(w,h,direction,regions,center_direction,single=False,axes=SYMMETRIES):
    """Absolute height bound for a new stack in the editor and client projections."""
    independent = isinstance(regions,tuple)
    half = _tower_half(regions)
    if single and independent:
        anchors = set()
        for center,sym in _tower_models(regions,w,h,1):
            patterns = _regional_patterns(regions,center,sym,w,h,direction,center_direction)
            anchors.update(group[0] for group in patterns.get((1,(1<<len(regions))-1),()))
    else:
        anchors = []
        for x in range(2,min(w,15)):
            for y in range(2,min(h,17)):
                if independent and _region_coverage(x,y,regions,w,h)<0:
                    continue
                heading = (center_direction if independent and 'center' in regions and _sector(x,y,w,h)=='center'
                           else direction)
                for d in range(4):
                    # Mirror partners can reverse a heading. A lone legacy stack must face along its axis.
                    if heading is not None and (d!=heading if single else d%2!=heading%2):
                        continue
                    if single and not any(_direction(d,axis)==d for axis in axes):
                        continue
                    anchors.append((x,y,d))

    best = 0
    for x,y,d in anchors:
        if _tower_fits_area((x,y,best+1,d),w,h,half):
            best = _anchor_height(x,y,d,w,h,half)
    return best


def _tower_height_bound(params,source,single=False):
    w,h = (source.get('width',17),source.get('height',19)) if source else (17,19)
    direction,center = _tower_directions(params)
    region = _region_setting(params)
    if source and single:
        heads = _protected_heads(source)
        if len(heads)==1:
            return _anchor_height(*heads[0],w,h,_tower_half(region))
    axes = tuple(_common_axes(params,1,1,direction)) if single and not isinstance(region,tuple) else SYMMETRIES
    limit = _board_tower_height(w,h,direction,region,center,single,axes or SYMMETRIES)
    # A legacy source stack may legally remain at its original off-margin anchor.
    if source:
        existing = _parts(source)[1]
        if single and isinstance(region,tuple):
            existing = [t for t in existing if _regional_tower_policy([t],region,direction,w,h,center)]
        elif single:
            existing = [t for t in existing if any(_direction(t[3],s)==t[3] and
                        _tower_policy([t],(2*t[0],2*t[1]),s,direction,region,w,h) for s in axes)]
        limit=max(limit,max((t[2] for t in existing),default=0))
    return limit


def _common_axes(params,count,amount,direction):
    preferred = params.get('symmetry') or 'auto'
    axes = SYMMETRIES if preferred=='auto' else (preferred,)
    if params.get('normalStyle')=='groups' and params.get('groupTiles'):
        axes = normal_layout.group_axes(params,axes)
    if count%2 or amount%2:
        return [s for s in axes if s!='center' and (direction is None or _direction(direction,s)==direction)]
    return axes


def _rect_corners(rect):
    x0,y0,x1,y1 = rect
    return ((x0,y0),(x1,y0),(x1,y1),(x0,y1))


def _outer_hull(anchors,client):
    """Convex envelope of the visible non-tower bodies across all levels."""
    points = sorted({p for x,y in anchors for p in _rect_corners(_rect(x,y,client=client))})
    def chain(vertices):
        half = []
        for x,y in vertices:
            while len(half)>=2:
                ax,ay = half[-2]
                bx,by = half[-1]
                if (bx-ax)*(y-ay)-(by-ay)*(x-ax)>1e-8:
                    break
                half.pop()
            half.append((x,y))
        return half[:-1]
    return chain(points)+chain(reversed(points))


def _tower_inside_envelope(rect,hull):
    # Separating axes of the two convex polygons. Contact at an edge is allowed.
    if not _hits(rect,_bounds(hull)):
        return False
    for (x,y),(xx,yy) in zip(hull,hull[1:]+hull[:1]):
        nx,ny = y-yy,xx-x
        # Hull vertices run counterclockwise, so positive is the interior.
        rx = rect[2] if nx>=0 else rect[0]
        ry = rect[3] if ny>=0 else rect[1]
        if nx*(rx-x)+ny*(ry-y)<=1e-8:
            return False
    return True


def _perimeter_towers(towers,regions,w,h):
    return [t for t in towers if 'center' not in regions or _sector(*t[:2],w,h)!='center']


def _perimeter_error(normal,outer):
    if not normal or not outer:
        return '沿非塔外圈摆塔需要非塔牌及至少一座外围塔'
    anchors = {p[:2] for p in normal}
    for client in (False,True):
        hull = _outer_hull(anchors,client)
        for t in outer:
            if _tower_inside_envelope(_rect(*t,client),hull):
                return f'外围塔 ({t[0]},{t[1]}) 展开后进入非塔外轮廓，请调整塔位置或非塔布局'
    return ''


def _inward_slots(slots,outer,w,h):
    """Reserve space between each peripheral stack and the edge of the canvas."""
    for t in outer:
        nx,ny = 2*t[0]-(w-1),2*t[1]-(h-1)
        if not (nx or ny):
            continue
        for client in (False,True):
            limit = min(nx*x+ny*y for x,y in _rect_corners(_rect(*t,client)))
            body = max(nx*x+ny*y for x,y in _rect_corners(_rect(0,0,client=client)))
            slots = {p for p in slots if nx*p[0]+ny*p[1]+body<=limit+1e-8}
    return slots


def _visual(normal, towers, step=16/85):
    points = [p[:2] for p in normal]
    for x, y, h, d in towers:
        vx, vy = VECTORS[d]
        points.extend([(x, y), (x + vx * (h - 1) * step, y + vy * (h - 1) * step)])
    return _bounds(points)


def _cells(points):
    return {(x + dx, y + dy) for x, y in points for dx, dy in SQUARE}


def _outline(normal, towers):
    # All rectangles are in 1/85 of a half-cell. A tower's successive 2×2
    # tiles overlap along one axis, so their exact union is one rectangle.
    rectangles = {(85*x,85*y,85*x+170,85*y+170) for x,y,z in normal}
    for x,y,h,d in towers:
        vx,vy = VECTORS[d]
        ex,ey = 16*vx*(h-1),16*vy*(h-1)
        rectangles.add((85*x+min(0,ex),85*y+min(0,ey),
                        85*x+170+max(0,ex),85*y+170+max(0,ey)))
    return rectangles


def _profile(board):
    normal, towers = _parts(board)
    layers = defaultdict(set)
    for x, y, z in normal:
        layers[z].add((x, y))
    open_tiles = set()
    seen = set()
    upper_cells = set()
    visible = {}
    combined = separated = 0
    for z in sorted(layers, reverse=True):
        current = layers[z]
        open_tiles.update((x, y, z) for x, y in current
                          if all((x+dx, y+dy) not in seen for dx, dy in NEIGHBORS))
        for x,y in current:
            if all((x+i,y+j) in upper_cells for i,j in SQUARE):
                if (x,y) not in seen:
                    combined+=1
                elif (x,y) not in layers.get(z+1,()):
                    separated+=1
        seen.update(current)
        layer = _cells(current)
        visible[z] = len(layer - upper_cells)
        upper_cells |= layer
    open_tiles.update((x, y, h-1) for x, y, h, d in towers if h)
    return normal, towers, layers, visible, open_tiles, combined, separated


def _safe(p):
    return 2 <= p[0] <= 14 and 2 <= p[1] <= 16


def _upper_coverage(normal):
    """Base anchors that overlap the footprint of at least one higher ordinary tile."""
    return {(x + dx, y + dy) for x, y, z in normal if z > 0 for dx, dy in NEIGHBORS}


def _span(points):
    if not points:
        return 0,0
    x0,y0,x1,y1 = _bounds(points)
    return x1-x0+2, y1-y0+2


def _projected_span(normal, towers):
    """Footprint width and height in half-grid units, rounded up after tower expansion."""
    if not normal and not towers:
        return 0, 0
    x0, y0, x1, y1 = _visual(normal, towers)
    return math.ceil(x1 - x0 + 2 - 1e-9), math.ceil(y1 - y0 + 2 - 1e-9)


def _waves(board):
    """Simultaneously remove every open card; depth is 1+max(blockers' depth)."""
    by_level = defaultdict(list)
    for t in board['tiles']:
        by_level[t['z']].append(_xy(t))
    depths = {}
    waves = defaultdict(set)
    for z,layer in sorted(by_level.items(),reverse=True):
        current = {}
        for x,y in layer:
            depth = 1+max(depths.get((x+dx,y+dy),0) for dx,dy in NEIGHBORS)
            current[x,y] = depth
            waves[depth].add((x,y,z))
        depths.update(current)
    return waves


def _wave_comparison(new,old,dx,dy):
    paired = []
    different = union = 0
    for wave in range(1,max(max(new,default=0),max(old,default=0))+1):
        previous = {(x+dx,y+dy,z) for x,y,z in old.get(wave,())}
        current = new.get(wave,set())
        changed = len(previous ^ current)
        size = len(previous | current)
        if wave>=2:
            different += changed
            union += size
        paired.append(dict(wave=wave,source=len(previous),candidate=len(current),
                           changed=changed,common=len(previous & current)))
    before = {(x+dx,y+dy,z):wave for wave,positions in old.items() for x,y,z in positions}
    after = {p:wave for wave,positions in new.items() for p in positions}
    shared = before.keys() & after.keys()
    # Actual changes in reveal timing are independent of moving a card between
    # positions which are both uncovered in exactly the same round.
    timing = sum(before[p]!=after[p] for p in shared)
    count_delta = sum(abs(row['source']-row['candidate']) for row in paired if row['wave']>=2)
    return round(100*different/max(1,union),2),paired,timing,count_delta


def _transform(x, y, m):
    a, b, c, d = m
    return a*x + b*y, c*x + d*y


def fingerprint(board):
    """Translation, dihedral-transform, input order and marker invariant."""
    normal, towers = _parts(board)
    if not normal and not towers:
        return sha256(b'empty').hexdigest()
    forms = []
    for m in MATRICES:
        records = [(*_transform(x, y, m), 0, z, 0) for x, y, z in normal]
        records.extend((*_transform(x, y, m), 1, h, VECTORS.index(_transform(*VECTORS[d], m)))
                       for x, y, h, d in towers)
        minx = min(r[0] for r in records)
        miny = min(r[1] for r in records)
        forms.append(tuple(sorted((x-minx, y-miny, k, z, d) for x,y,k,z,d in records)))
    return sha256(repr(min(forms)).encode()).hexdigest()


def _diff(a, b):
    return round(100 * len(a ^ b) / max(1, len(a | b)), 2)


def _projection(rects):
    """Horizontal strips with exact union bitsets; each bit covers 1/85 grid."""
    left = min(r[0] for r in rects)
    low = min(r[1] for r in rects)
    right = max(r[2] for r in rects)
    high = max(r[3] for r in rects)
    ys = sorted({v for r in rects for v in (r[1],r[3])})
    bands = []
    size = 0
    for y,ny in zip(ys,ys[1:]):
        row = 0
        for x,y0,xx,y1 in rects:
            if y0<=y<y1:
                row |= ((1 << (xx-x)) - 1) << (x-left)
        if row:
            bands.append((y,ny,row))
            size += (ny-y)*row.bit_count()
    return (left,low,right,high),bands,size


def _align_outline(current, old):
    """Compare exact projected unions under D4 and nearest whole-grid shifts."""
    box,bands,area = _projection(current)
    best = None
    for m in MATRICES:
        rects = []
        for x,y,xx,yy in old:
            u,v = _transform(x,y,m)
            uu,vv = _transform(xx,yy,m)
            rects.append((min(u,uu),min(v,vv),max(u,uu),max(v,vv)))
        old_box,old_bands,old_area = _projection(rects)
        cx = (box[0]+box[2]-old_box[0]-old_box[2])/170
        cy = (box[1]+box[3]-old_box[1]-old_box[3])/170
        for dx in sorted({math.floor(cx), math.ceil(cx)}):
            shift = old_box[0]+85*dx-box[0]
            moved = [(y,yy,(bits<<shift if shift>=0 else bits>>-shift)) for y,yy,bits in old_bands]
            for dy in sorted({math.floor(cy), math.ceil(cy)}):
                intersection = i = j = 0
                while i<len(bands) and j<len(moved):
                    y,yy,bits = bands[i]
                    oy,oyy,other = moved[j]
                    oy += 85*dy
                    oyy += 85*dy
                    height = min(yy,oyy)-max(y,oy)
                    if height>0:
                        intersection += height*(bits&other).bit_count()
                    if yy<=oyy:
                        i+=1
                    if oyy<=yy:
                        j+=1
                delta = round(100*(area+old_area-2*intersection)/(area+old_area-intersection),2)
                score = delta,abs(dx)+abs(dy)
                if best is None or score<best[0]:
                    best = score,m,dx,dy
    return best[0][0],best[1],best[2],best[3]


def _record_changes(board,source):
    if not source:
        return dict(addedTiles=len(board['tiles']),removedTiles=0,movedTiles=0,convertedTiles=0)
    old={t.get('index',i):t for i,t in enumerate(source['tiles'])}
    old_towers={_xy(t):t['direction'] for t in source['towers']}
    new_towers={_xy(t):t['direction'] for t in board['towers']}
    seen=set()
    added=moved=converted=0
    for t in board['tiles']:
        i=t.get('index')
        if i not in old:
            added+=1
            continue
        seen.add(i)
        previous=old[i]
        moved+=(_point(t)!=_point(previous) or
                old_towers.get(_xy(previous))!=new_towers.get(_xy(t)))
        converted+=t['tile_id']!=previous['tile_id']
    return dict(addedTiles=added,removedTiles=len(old.keys()-seen),movedTiles=moved,convertedTiles=converted)


def metrics(board, source=None):
    normal, towers, layers, visible, highlights, combined, separated = _profile(board)
    counts = Counter(t['tile_id'] for t in board['tiles'])
    count = sum(counts.values())
    tower_tiles = sum(t[2] for t in towers)
    anchors = {t[:2] for t in towers}
    tower_types = Counter(t['tile_id'] for t in board['tiles'] if _xy(t) in anchors)
    width,height = _projected_span(normal,towers)
    waves = _waves(board)
    result = dict(metricVersion=METRIC_VERSION,revealTimingChanged=0,revealCountDelta=0,width=width,height=height,towerA=tower_types[A],towerB=tower_types[B],
                  ordinaryA=counts[A]-tower_types[A],ordinaryB=counts[B]-tower_types[B],
                  revealWaves=[len(waves[k]) for k in sorted(waves)],sourceRevealWaves=[],
                  revealDelta=0,revealPaired=[],
                  layerWidths={str(z):_span(v)[0] for z,v in layers.items()},
                  layerHeights={str(z):_span(v)[1] for z,v in layers.items()},
                  count=count, a=counts[A], b=counts[B], layers=max(layers, default=-1)+1,
                  towerTiles=tower_tiles, towerCount=len(towers), towerRatio=round(100*tower_tiles/max(count,1),2),
                  highlightCount=len(highlights), jointFullCover=combined, separatedFullCover=separated, outlineDelta=0, highlightDelta=0, baseDelta=0,
                  retainedPositions=0, changedLayers=0, towerChanged=False,
                  layerAreas={str(z):len(_cells(points)) for z,points in sorted(layers.items())},
                  visibleAreas={str(z):v for z,v in sorted(visible.items())})
    if source and count and source['tiles']:
        old, old_towers, old_layers, old_visible, old_highlights, _, _ = _profile(source)
        delta,m,dx,dy = _align_outline(_outline(normal,towers),_outline(old,old_towers))
        def remap(x,y):
            # Each logical anchor is the upper-left corner of a two-cell body.
            xx, yy = _transform(x+1,y+1,m)
            return xx+dx-1, yy+dy-1
        mapped_base = _cells(remap(x,y) for x,y in old_layers.get(0,()))
        mapped_towers = {(*remap(x,y),h,VECTORS.index(_transform(*VECTORS[d],m))) for x,y,h,d in old_towers}
        points = {_point(t) for t in board['tiles']}
        old_points = {_point(t) for t in source['tiles']}
        retention,offx,offy = _retention(points,old_points)
        old_waves = _waves(source)
        wave_delta,paired,timing,count_delta = _wave_comparison(waves,old_waves,offx,offy)
        result.update(outlineDelta=delta,revealDelta=wave_delta,revealPaired=paired,
                      revealTimingChanged=timing,revealCountDelta=count_delta,
                      sourceRevealWaves=[len(old_waves[k]) for k in sorted(old_waves)],
                      # Local mode specifically compares the initial highlights in the editor's shared frame.
                      highlightDelta=len(highlights ^ old_highlights),
                      alignedHighlightDelta=len(highlights ^ {(x+offx,y+offy,z) for x,y,z in old_highlights}),
                      retainedPositions=retention, retainedInPlace=len(points & old_points),
                      baseDelta=_diff(_cells(layers.get(0,())),mapped_base),
                      towerChanged=set(towers)!=mapped_towers,
                      changedLayers=sum(abs(visible.get(z,0)-old_visible.get(z,0)) /
                                        max(1,visible.get(z,0),old_visible.get(z,0)) >= .15
                                        for z in set(visible) | set(old_visible)))
    result['protectedTiles'] = sum(bool(_is_protected(t)) for t in board['tiles'])
    structures = {letter: counts[k] for k,letter in STRUCTURES.items() if counts[k]}
    if structures:
        result['structures'] = structures
    result['movableTiles'] = count - result['protectedTiles']
    result.update(_record_changes(board,source))
    return result


def _editor_structure_warnings(board, crop_projection=False, *, issue_points=None):
    """Diagnose the actual tile faces shown in the editor, including tower offsets."""
    anchors = defaultdict(list)
    directions = {_xy(t): t['direction'] for t in board['towers']}
    for tile in board['tiles']:
        anchors[_xy(tile)].append(tile['z'])
    scale, step = (CROP_SCALE, 1) if crop_projection else (85, 16)
    side = 2 * scale
    faces = []
    # Buckets index the half-grid cells touched by each face. Integer edges
    # that merely touch do not occupy a common cell.
    by_cell = defaultdict(lambda: defaultdict(list))
    for (x, y), levels in anchors.items():
        direction = directions.get((x, y))
        vx, vy = VECTORS[direction] if direction in range(4) else (0, 0)
        for depth, z in enumerate(sorted(levels)):
            offset = step * (depth if crop_projection else z)
            px, py = x * scale + vx * offset, y * scale + vy * offset
            cells = [(cx, cy) for cx in range(px//scale, (px+side-1)//scale+1)
                     for cy in range(py//scale, (py+side-1)//scale+1)]
            for cell in cells:
                by_cell[cell][z].append((px, py))
            faces.append((x, y, z, px, py, cells))

    warnings = []
    occupied_layers = {cell: sorted(layers) for cell, layers in by_cell.items()}
    for (x, y), levels in sorted(anchors.items()):
        if (x, y) in directions:
            continue
        levels = sorted(set(levels))
        for low, high in zip(levels, levels[1:]):
            # A normal face covers exactly four complete buckets, so any
            # intermediate face occupying one of them interrupts the pair.
            for dx, dy in SQUARE:
                seen = occupied_layers[(x+dx, y+dy)]
                next_layer = bisect_right(seen, low)
                if next_layer < len(seen) and seen[next_layer] < high:
                    break
            else:
                if issue_points is not None:
                    issue_points.update(((x,y,low),(x,y,high)))
                warnings.append(f'全遮盖：({x},{y}) 第 {low+1} 层与第 {high+1} 层的非塔牌完全重合')
    for x, y, z, px, py, cells in sorted(faces):
        if z and not any(abs(px-bx)<side and abs(py-by)<side for cell in cells
                         for bx, by in by_cell[cell].get(z-1, ())):
            if issue_points is not None:
                issue_points.add((x,y,z))
            warnings.append(f'悬空：第 {z+1} 层 ({x},{y}) 紧邻下层无牌面承接')
    return warnings


TOWER_SYMMETRY_WARNING = '塔坐标、层高与展开方向未满足塔组对称'


def validate(board,source=None,lineage=None,*,check_groups=True,check_tower_depth=True,crop_projection=False,preserve=False):
    """Independent whole-board validation; return human-readable diagnostics."""
    if not isinstance(board, dict) or not isinstance(board.get('tiles'),list) or not board['tiles']:
        return ['模板缺少牌']
    if not isinstance(board.get('towers'),list):
        return ['塔列表格式不正确']
    w,h = board.get('width',17), board.get('height',19)
    if type(w) is not int or type(h) is not int or not (1<=w<=17 and 1<=h<=19):
        return ['画布尺寸无效（最大 17×19 个锚点）']
    for group,keys in [('tiles',('x','y','z','tile_id')),('towers',('x','y','direction'))]:
        for i,t in enumerate(board[group]):
            if not isinstance(t,dict) or any(type(t.get(k)) is not int for k in keys):
                return [f'{group}[{i}] 缺少整数字段']
    errors = []
    points = [_point(t) for t in board['tiles']]
    if len(set(points))!=len(points):
        errors.append('同层锚点重复')
    for x,y,z in points:
        if not (0<=x<w and 0<=y<h and z>=0):
            return [f'牌 ({x},{y},{z}) 超出画板']
    if len({_xy(t) for t in board['towers']})!=len(board['towers']):
        errors.append('塔锚点重复')
    counts = Counter(t['tile_id'] for t in board['tiles'])
    if check_groups and (len(points)%3 or counts[A]%3 or counts[B]%3):
        errors.append('总量、A 张数和 B 张数需各自按三张成组')
    normal,towers = _parts(board)
    for x,y,z in sorted(normal):
        if any((x+dx,y+dy,z) in normal for dx,dy in NEIGHBORS if dx or dy):
            errors.append(f'第 {z+1} 层 ({x},{y}) 与同层牌相交')
            break
    if check_groups:
        # Automatic layouts require an adjacent ordinary support for every
        # upper ordinary tile. A tower cannot substitute for that structure.
        for x,y,z in sorted(normal):
            if z and (x,y,z-1) in normal:
                errors.append(f'第 {z+1} 层 ({x},{y}) 与下层单牌完全重合（全遮盖）')
                break
            if z and not any((x+dx,y+dy,z-1) in normal for dx,dy in NEIGHBORS):
                errors.append(f'第 {z+1} 层 ({x},{y}) 悬空，缺少紧邻下层承接')
                break
    else:
        errors.extend(_editor_structure_warnings(board, crop_projection))
    coverage = _upper_coverage(normal)
    isolated = [_xy(t) for t in board['tiles'] if t['tile_id'] in (A,B) and t['z'] == 0
                and _point(t) in normal and _xy(t) not in coverage]
    if isolated:
        positions = '、'.join(f'({x},{y})' for x,y in sorted(isolated)[:5])
        errors.append(f'底层有 {len(isolated)} 张孤立非塔 A/B：{positions}。需与上层牌有面积重叠')
    errors.extend(_safety_errors(board,source,lineage,crop=crop_projection))
    all_xy = {p[:2] for p in normal}
    depth_error = _tower_depth_error(towers) if check_tower_depth else None
    if depth_error:
        errors.append(depth_error)
    for i,(x,y,count,d) in enumerate(towers):
        if d not in range(4) or count<1 or sorted(z for xx,yy,z in points if (xx,yy)==(x,y))!=list(range(count)):
            return errors+[f'塔 ({x},{y}) 方向无效或层不连续']
        for bounds in ((crop_rect,) if crop_projection else _SPRITE_RECTS):
            rect = bounds(x,y,count,d)
            if not _inside(rect,w,h):
                errors.append(f'塔 ({x},{y}) 展开越界')
                break
            if any(_hits(rect,bounds(xx,yy)) for xx,yy in all_xy):
                errors.append(f'塔 ({x},{y}) 展开与普通牌相交')
                break
            if any(_hits(rect,bounds(*t)) for t in towers[:i]):
                errors.append(f'塔 ({x},{y}) 展开与其他塔相交')
                break
    if not _normal_symmetries(normal) and (not preserve or _normal_symmetries(_parts(source)[0])):
        errors.append('非塔各层占位未满足同一对称方式')
    if preserve:
        # Ordinary additions and tower changes keep the source coordinate frame.
        return errors
    if towers and not _regional_tower_policy(towers,(),None,w,h):
        errors.append(TOWER_SYMMETRY_WARNING)
    x0,y0,x1,y1 = _visual(normal,towers,step=0.2 if crop_projection else 16/85)
    if abs(x0+x1-w+1)>1+1e-8 or abs(y0+y1-h+1)>1+1e-8:
        errors.append('阵型偏离画布中心超过半格。如需居中，可勾选模板后点击「批量居中新模板」。' if crop_projection
                      else '完全展开后的整体外框中心偏差超过半格')
    return errors


def _safety_errors(board,source,lineage,*,crop=False):
    """Grandfather only the exact old off-margin member, at its old geometry."""
    for key in ('tiles','towers'):
        originals = source[key] if source else []
        original_by_id = {t.get('index',i):t for i,t in enumerate(originals)}
        old_anchors = {_xy(t) for t in source['towers']} if source else set()
        new_anchors = {_xy(t) for t in board['towers']}
        fields = ('x','y','z','tile_id') if key=='tiles' else ('x','y','direction')
        records = (lineage or board)[key]
        if lineage is not None and sorted(tuple(t[f] for f in fields) for t in records)!=sorted(
                tuple(t[f] for f in fields) for t in board[key]):
            return ['回读盘面与源索引记录不一致']
        if key=='towers':
            by_index = {t.get('index'):t for t in records}
            for idx,original in original_by_id.items():
                if original.get('protected') and (idx not in by_index or any(
                        original[k]!=by_index[idx][k] for k in fields)):
                    return ['来源塔头含扩展字段，需要保留原始位置、方向和来源索引']
        for t in records:
            if _safe(_xy(t)):
                continue
            before = original_by_id.get(t.get('index'))
            if (not before or any(t[k]!=before[k] for k in fields)
                    or key=='tiles' and ((_xy(t) in old_anchors)!=(_xy(t) in new_anchors))):
                if crop:
                    piece = '塔头' if key=='towers' else f'第 {t["z"]+1} 层的牌'
                    return [f'{piece}位于 ({t["x"]},{t["y"]})，在常规摆牌范围外（横坐标 2–14，纵坐标 2–16）。可在编辑器查看这处边缘位置。']
                return [f'安全区 X=2–14、Y=2–16：({t["x"]},{t["y"]}) 只允许原记录原位保留']
    return []


def _dimension_targets(params,original):
    goals = {}
    for key in ('width','height'):
        if key+'Delta' in params:
            goals[(-1,key)] = original[key]+_read_int(params[key+'Delta'],key+'Delta')
    for target in params.get('layerTargets',[]):
        z = _read_int(target.get('layer'),'layer')-1
        if z<0 or z>=original['layers']:
            raise ValueError('相对层目标的层号须为来源中存在的非塔层（从 1 起）')
        for field,metric in [('width','layerWidths'),('height','layerHeights'),('visible','visibleAreas')]:
            k = field+'Delta'
            if k in target:
                goal = original[metric][str(z)]+_read_int(target[k],k)
                if (z,field) in goals and goals[z,field]!=goal:
                    raise ValueError(f'非塔第 {z+1} 层的 {field} 目标重复且冲突')
                goals[z,field]=goal
    return goals


def _thresholds(params):
    limits = []
    for key,default,maximum in [('aMinOutline',15,100),('aMinHighlight',4,8000),('aMinReveal',5,100)]:
        value = params.get(key,default)
        if type(value) not in (int,float) or not math.isfinite(value) or not 0<=value<=maximum:
            raise ValueError(f'{key} 超出范围')
        limits.append(value)
    return limits


def _goal_values(normal,towers,goals):
    layers = defaultdict(set)
    for x,y,z in normal:
        layers[z].add((x,y))
    values = {}
    for z,field in goals:
        if field=='visible':
            higher = _cells(p[:2] for p in normal if p[2]>z)
            values[z,field] = len(_cells(layers[z])-higher)
        elif z<0:
            values[z,field] = _projected_span(normal,towers)[field=='height']
        else:
            values[z,field] = _span(layers[z])[field=='height']
    return values


def _locked_source(source,params):
    indices = params.get('lockedIndices',[])
    if not isinstance(indices,list) or any(type(i) is not int for i in indices) or len(set(indices))!=len(indices):
        raise ValueError('锁定牌需填写互异的来源普通牌整数索引')
    if not indices:
        return {}
    records = {t.get('index',i):t for i,t in enumerate(source['tiles'])} if source else {}
    towers = {_xy(t) for t in source['towers']} if source else set()
    if any(i not in records or _xy(records[i]) in towers for i in indices):
        raise ValueError('所选源索引不存在或属于塔内牌')
    return {i:records[i] for i in indices}


def _layout_locks(source,params):
    selected=_locked_source(source,params)
    anchors={_xy(t) for t in source['towers']} if source else set()
    locked=[t for i,t in enumerate((source or {}).get('tiles',()))
            if _is_protected(t) or t.get('index',i) in selected]
    regular=[t for t in locked if _xy(t) not in anchors]
    return locked,regular,anchors


def _check_locked_height(regular,layers):
    required=max((t['z']+1 for t in regular),default=0)
    if layers<required:
        raise ValueError(f'所选 {layers} 个非塔层不能保留第 {required} 层的锁定源牌')


def _base_area_baseline(prior,ordinary,layers):
    return prior.get('layerAreas',{}).get('0',4*max(1,ordinary//max(1,layers)))


def _ratio_parts(params, prior, has_source):
    rule = params.get('rules',{}).get('towerRatio',{})
    if has_source and params.get('towerRatio') is None and rule.get('mode')=='keep':
        return (prior['towerTiles'],),prior['count']
    percentages = _number_options(params,'towerRatio',round(prior.get('towerRatio',20)))
    if not 0<=percentages[0]<=percentages[-1]<=100:
        raise ValueError('塔占比需为 0–100')
    return percentages,100


def _rounded_tower_tiles(total,numerator,denominator):
    return (2*total*numerator+denominator)//(2*denominator)


def _ratio_amounts(params, total, prior, source):
    """Integer percentage targets use the same rounding for planning and final review."""
    numerators,scale = _ratio_parts(params,prior,source)
    return {_rounded_tower_tiles(total,n,scale) for n in numerators}


def _requested_quantities(board,source,params,actual,prior):
    if not source:
        prior=dict(a=72,b=18,layers=4,towerCount=2,towerRatio=20,towerTiles=round(actual['count']*.2))
    errors=[]
    for k in ('a','b','layers','towerCount','towerTiles','towerRatio','baseArea'):
        rule=(params.get('rules') or {}).get(k,{})
        exact=params.get(k)
        if exact is None and not rule:
            if source and params.get('quantityMode')=='ordinaryOnly' and k in ('a','b'):
                if actual[k]!=prior[k]:
                    errors.append(f'{k.upper()} 张数需保持源值 {prior[k]}，实际 {actual[k]}')
            continue
        baseline=(_base_area_baseline(prior,actual['count']-actual['towerTiles'],actual['layers'])
                  if k=='baseArea' else prior[k])
        current=actual['layerAreas'].get('0',0) if k=='baseArea' else actual.get(k)
        if exact is not None:
            low=high=exact
        elif rule.get('mode')=='keep':
            low=high=baseline
        elif rule.get('mode') in ('random','range','fixed','increase','decrease'):
            low=rule.get('min',rule.get('value',baseline))
            high=rule.get('max',rule.get('value',low))
            if rule['mode']=='increase':
                low,high=baseline+low,baseline+high
            elif rule['mode']=='decrease':
                low,high=baseline-high,baseline-low
        else:
            continue
        if k=='towerRatio':
            if actual['towerTiles'] not in _ratio_amounts(params,actual['count'],prior,source):
                errors.append(f"塔内 {actual['towerTiles']} 张与所选整数百分比换算的塔牌张数不符")
            continue
        if not low<=current<=high:
            errors.append(f'{k} 要求 {low:g}–{high:g}，实际 {current}')
    if source and params.get('quantityMode')=='preserveTotal' and actual['count']!=prior['count']:
        errors.append('总量守恒要求最终总张数与来源一致')
    ratio=params.get('towerRatioRange')
    if 'towerRatioMin' in params or 'towerRatioMax' in params:
        ratio=(params.get('towerRatioMin',0),params.get('towerRatioMax',100.000001))
    if ratio and not ratio[0]<=100*actual['towerTiles']/actual['count']<ratio[1]:
        errors.append('实际塔牌张数不在指定的左闭右开占比区间')
    if source and params.get('lockTowers') and set(_parts(board)[1])!=set(_parts(source)[1]):
        errors.append('已锁定的塔位置、方向和高度必须保持')
    normal,towers = _parts(board)
    requested_axis = params.get('symmetry','auto')
    region = _region_setting(params)
    independent = isinstance(region,tuple)
    valid_axes = _normal_symmetries(normal) if independent else _symmetries(normal,towers)
    if not independent and not valid_axes:
        errors.append('历史方案要求非塔层与塔共同满足对称')
    if requested_axis!='auto':
        if not _matches_axis(requested_axis,valid_axes):
            errors.append('成品与指定对称方式不符')
        if requested_axis!='both':
            valid_axes = [axis for axis in valid_axes if axis==requested_axis]
    tower_direction,center_direction = _tower_directions(params)
    if independent:
        if not _regional_tower_policy(towers,region,tower_direction,board.get('width',17),board.get('height',19),center_direction):
            errors.append('塔位置、选区覆盖、展开方向或塔组对称与方案不符')
    elif towers and (tower_direction is not None or region!='auto'):
        axes = _axes(normal,towers)
        if not any(_tower_policy(towers,axes,axis,tower_direction,region,
                                 board.get('width',17),board.get('height',19)) for axis in valid_axes):
            errors.append('塔方向或半区与方案不符')
    if params.get('towerOutsideNormal'):
        reason = _perimeter_error(normal,_perimeter_towers(towers,region,board.get('width',17),board.get('height',19)))
        if reason:
            errors.append(reason)
    trend = params.get('layerTrend','auto')
    if trend in PROFILES:
        counts=Counter(z for x,y,z in normal)
        if trend=='custom' and any(v is not None and counts[i]!=v for i,v in enumerate(params.get('layerCounts',[]))):
            errors.append('自定义非塔层张数与成品不一致')
    if trend in ('increase','decrease'):
        layer_counts = Counter(z for x,y,z in normal)
        sizes = [layer_counts[z] for z in sorted(layer_counts)]
        if sizes!=sorted(sizes,reverse=trend=='decrease'):
            errors.append('非塔层铺牌面积与设定的逐层趋势不符')
    errors.extend(normal_layout.shape_errors(params,normal))
    return errors


def locked_tile_errors(board,source,params,lineage):
    locked = _locked_source(source,params)
    records = {t.get('index'):t for t in (lineage or board)['tiles']}
    towers = {_xy(t) for t in board['towers']}
    return [f'锁定的来源普通牌 {index} 坐标、层级、归属或类型改变'
            for index,t in locked.items()
            if (index not in records or _point(t)!=_point(records[index])
                or t['tile_id']!=records[index]['tile_id'] or _xy(records[index]) in towers)]


STRUCTURES = { -12-i: letter for i, letter in enumerate('CDEFGHIJKLMN') }


def structure_errors(board):
    counts = Counter(t['tile_id'] for t in board['tiles'])
    return [f'{letter} 有 {counts[k]} 张，还差 {-counts[k]%3} 张成组'
            for k,letter in STRUCTURES.items() if counts[k]%3]


def edit_errors(board):
    counts = Counter(t['tile_id'] for t in board['tiles'])
    return structure_errors(board) + [f'{label} 有 {counts[marker]} 张，还差 {-counts[marker]%3} 张成组'
            for label,marker in [('A',A),('B',B)] if counts[marker]%3]


def validate_candidate(mode, board, source=None, measured=None, params=None, lineage=None, *, review=False):
    if params and 'remodel' in params:
        import remodel
        r = remodel.options(mode,source,params)
        if mode=='A':
            return remodel.validate(board,source,r,lineage)
        try:
            params = remodel.rebuild(source,params,board=board)
        except ValueError as exc:
            return [str(exc)]
    stored_settings = params is not None
    params = params or {}
    if measured is not None and measured.get('metricVersion')!=METRIC_VERSION:
        measured = None
    errors = validate(board,source,lineage,check_groups=not review)
    original={}
    if params and (review or not errors):
        original=metrics(source) if source else {}
        actual=metrics(board)
        errors.extend(_requested_quantities(board,source,params,actual,original))
    elif stored_settings and not params and not errors and not _symmetries(*_parts(board)):
        errors.append('历史方案要求非塔层与塔共同满足对称')
    if source and (review or not errors):
        towers = {_xy(t) for t in board['towers']}
        errors.extend(locked_tile_errors(board,source,params,lineage))
        if params.get('quantityMode')=='ordinaryOnly':
            if any(actual[k]!=original[k] for k in ('towerTiles','towerA','towerB')):
                errors.append('只增删普通牌要求塔内 A、B 各自守恒')
            source_anchors = {_xy(t) for t in source['towers']}
            tower_ids = {t.get('index',i):t['tile_id'] for i,t in enumerate(source['tiles']) if _xy(t) in source_anchors}
            if any(tower_ids.get(t.get('index'))!=t['tile_id'] for t in (lineage or board)['tiles'] if _xy(t) in towers):
                errors.append('新增或非塔区来源的牌不能进入塔')
        goals = _dimension_targets(params,original)
        if goals:
            actual = _goal_values(*_parts(board),goals)
            errors += [f'{("整盘" if z<0 else "非塔第"+str(z+1)+"层")} {k} 目标 {v}，实际 {actual[z,k]}'
                       for (z,k),v in goals.items() if actual[z,k]!=v]

    if (errors and not review) or mode=='C' or not source:
        return errors
    if fingerprint(board)==fingerprint(source):
        return errors+['与原型仅相差平移、旋转、镜像或牌型']
    m = measured if measured is not None else metrics(board,source)
    if mode=='A':
        outline_min,highlight_min,reveal_min = _thresholds(params)
        if m['outlineDelta']<max(.01,outline_min):
            errors.append(f'局部搬牌轮廓变化 {m["outlineDelta"]}%，低于目标 {outline_min}%')
        if min(m['highlightDelta'],m.get('alignedHighlightDelta',m['highlightDelta']))<max(1,highlight_min):
            errors.append(f'局部搬牌开局高亮变化不足 {highlight_min} 个位置')
        both_single = max(len(m['revealWaves']),len(m['sourceRevealWaves']))<=1
        if both_single and 'aMinReveal' not in params:
            reveal_min=0
        if reveal_min>0 and not (m['revealTimingChanged'] or m['revealCountDelta']):
            errors.append('保留位置的揭露轮次和后续各轮揭露张数均未变化')
        if m['revealDelta']<reveal_min:
            errors.append(f'第二轮起揭露变化 {m["revealDelta"]}%，低于目标 {reveal_min}%')
        if m['retainedPositions']<math.ceil(min(len(board['tiles']),len(source['tiles']))*.45):
            errors.append('局部搬牌需保留足够的原型位置')
    elif mode=='B':
        old = metrics(source)
        evidence = sum((m['baseDelta']>=20,m['changedLayers']>=2,m['towerChanged'],m['layers']!=old['layers']))
        # A single ordinary layer has no independent upper-layer or tower measure.
        threshold = 1 if max(m['layers'],old['layers'])<=1 and not (m['towerCount'] or old['towerCount']) else 2
        if max(len(m['revealWaves']),len(m['sourceRevealWaves']))>1:
            if m['revealDelta']<5 or not (m['revealTimingChanged'] or m['revealCountDelta']):
                errors.append('重排需使第二轮起揭露变化至少5%，且改变共用位置的揭露轮次或后续各轮张数')
        if m['outlineDelta']<20 or evidence<threshold:
            errors.append('重排差异不足：轮廓需变化至少20%，并达到底座、层面积、层数、塔变化门槛')
    return errors


def _retention(points,original):
    choices = [(0,0)]+[(i,j) for i in range(-3,4) for j in range(-3,4) if i or j]
    return max(((sum((x+dx,y+dy,z) in points for x,y,z in original),dx,dy) for dx,dy in choices),
               key=lambda item:(item[0],-abs(item[1])-abs(item[2])))


def _read_int(v, name):
    if type(v) is not int:
        raise ValueError(f'{name} 需为整数')
    return v


def _number_options(params,key,default):
    rule = (params.get('rules') or {}).get(key) or {}
    policy = rule.get('mode','keep')
    if params.get(key) not in (None,''):
        return (_read_int(params[key],key),)
    if policy in ('keep','auto'):
        return (_read_int(default,key),)
    if policy not in ('increase','decrease','random','range','fixed'):
        raise ValueError(f'{key} 未知的数量规则 {policy}')
    low = rule.get('min',rule.get('value',default))
    high = rule.get('max',rule.get('value',low))
    low,high = _read_int(low,key),_read_int(high,key)
    if low>high:
        raise ValueError(f'{key} 取值下限超过上限')
    if policy=='decrease':
        low,high = default-high,default-low
    elif policy=='increase':
        low,high = default+low,default+high
    maximum = {'layers':50,'towerCount':16,'towerRatio':100,'baseArea':4000*4}.get(key,4000)
    low=max(low,0)
    high=min(high,maximum)
    step = 3 if key in ('a','b') else (4 if key=='baseArea' else 1)
    options = range(low+(-low)%step,high+1,step)
    if not options:
        raise ValueError(f'{key} 区间内无合法成组张数')
    return options


def _numeric(params, defaults, rng):
    resolved = {}
    for key,default in defaults.items():
        options = _number_options(params,key,default)
        resolved[key] = rng.choice(options) if isinstance(options,range) else options[0]
    return resolved


def _clear_normal(x,y,rectangles):
    return not any(_hits(r,_rect(x,y,client=client)) for r,client in rectangles)


def _tower_rects(towers):
    return [(_rect(*t,client),client) for t in towers for client in (False,True)]


@lru_cache(maxsize=256)
def _regional_patterns(regions,axes,sym,w,h,direction,center_direction):
    """Group actual anchor/direction orbits by tower count and covered sectors."""
    patterns = defaultdict(set)
    for x in range(w):
        for y in range(h):
            if not _safe((x,y)) or sym=='single' and any(abs(2*p-a)>1 for p,a in zip((x,y),axes)):
                continue
            required = center_direction if 'center' in regions and _sector(x,y,w,h)=='center' else direction
            for d in (range(4) if required is None else (required,)):
                group = tuple(sorted({(*_mirror(x,y,axes,s),_direction(d,s)) for s in _transforms(sym,x,y,axes,w,h)}))
                anchors = {t[:2] for t in group}
                if len(anchors)!=len(group) or any(not _safe(p) or not(0<=p[0]<w and 0<=p[1]<h) for p in anchors):
                    continue
                masks = [_region_coverage(*p,regions,w,h) for p in anchors]
                if min(masks)<0:
                    continue
                mask = 0
                for bit in masks:
                    mask |= bit
                patterns[len(group),mask].add(group)
    return {key:tuple(sorted(groups)) for key,groups in patterns.items()}


@lru_cache(maxsize=65536)
def _pack_choices(classes,slots,missing,unit):
    """Select orbit multiplicities. Extra height can be allocated in units of 1, 2 or 4."""
    if not slots:
        return (0,) if not missing and not unit else ()
    if not classes:
        return ()
    size,mask,capacity = classes[0]
    return tuple(n for n in range(min(capacity,slots//size)+1)
                 if _pack_choices(classes[1:],slots-n*size,missing & ~mask if n else missing,
                                  0 if n and size<=unit else unit))


@lru_cache(maxsize=1024)
def _regional_packs(regions,count,extra_mod,w,h,direction,center_direction):
    result = []
    unit = 1 if extra_mod%2 else 2 if extra_mod else 0
    for axes,sym in _tower_models(regions,w,h,count):
        patterns = _regional_patterns(regions,axes,sym,w,h,direction,center_direction)
        classes = tuple(sorted((size,mask,len({tuple(p[:2] for p in g) for g in groups}))
                               for (size,mask),groups in patterns.items()))
        if _pack_choices(classes,count,(1<<len(regions))-1,unit):
            result.append((axes,sym,classes))
    return tuple(result)


def _tower_heights(sizes,minimum,amount,limit,rng):
    """Split the tower budget into equal-height symmetry orbits without exceeding the canvas."""
    heights=[minimum]*len(sizes)
    remaining=amount-minimum*sum(sizes)
    limits = [limit]*len(sizes) if isinstance(limit,int) else limit
    if remaining<0 or any(bound<minimum for bound in limits):
        raise ValueError('塔层高与对称组张数冲突')
    # Orbit sizes are powers of two. The largest-first capacity check is exact for 1, 2, 4.
    capacity=Counter()
    for size,bound in zip(sizes,limits):
        capacity[size]+=bound-minimum
    def can_finish(rest,used):
        for size in (4,2,1):
            rest-=size*min(rest//size,capacity[size]-(size==used))
        return rest==0
    while remaining:
        allowed={size for size in capacity if size<=remaining and capacity[size]
                 and can_finish(remaining-size,size)}
        choices=[i for i,size in enumerate(sizes) if size in allowed and heights[i]<limits[i]]
        if not choices:
            raise ValueError('塔层高与对称组张数超过可用展开空间')
        i=rng.choice(choices)
        heights[i]+=1
        size=sizes[i]
        capacity[size]-=1
        remaining-=size
    return heights


def _head_orbits(heads,regions,axes,sym,w,h,direction,center_direction):
    occupied,required = set(),{}
    for x,y,d in heads:
        orbit = tuple(sorted({(*_mirror(x,y,axes,s),_direction(d,s))
                              for s in _transforms(sym,x,y,axes,w,h)}))
        if orbit in required:
            continue
        anchors = {t[:2] for t in orbit}
        masks = [_region_coverage(*p,regions,w,h) for p in anchors]
        heading = center_direction if 'center' in regions and _sector(x,y,w,h)=='center' else direction
        if (anchors & occupied or len(anchors)!=len(orbit) or min(masks)<0 or
                sym=='single' and any(abs(2*p-a)>1 for p,a in zip((x,y),axes)) or
                heading is not None and not any(t[2]==heading for t in orbit)):
            return None
        mask = 0
        for bit in masks:
            mask |= bit
        occupied.update(anchors)
        required[orbit] = (len(orbit),mask)
    return occupied,required


@lru_cache(maxsize=2048)
def _fixed_orbit_height(orbit,w,h,half):
    high = min(_anchor_height(x,y,d,w,h,half) for x,y,d in orbit)
    if len(orbit)==1:
        return high
    def clear(height):
        for client in (False,True):
            rects = [_rect(x,y,height,d,client) for x,y,d in orbit]
            if any(_hits(r,other) for i,r in enumerate(rects) for other in rects[:i]):
                return False
        return True
    if clear(high):
        return high
    low = 0
    while low+1<high:
        mid = (low+high)//2
        if clear(mid):
            low = mid
        else:
            high = mid
    return low


def _fixed_orbit_limits(orbits,w,h,regions):
    return [_fixed_orbit_height(orbit,w,h,_tower_half(regions)) for orbit in orbits]


@lru_cache(maxsize=8192)
def _free_sizes(classes,slots,missing):
    """Reachable orbit-size sequences after covering the remaining selected sectors."""
    if not slots:
        return ((),) if not missing else ()
    if not classes:
        return ()
    size,mask,capacity = classes[0]
    return tuple(sorted({(size,)*n+suffix for n in range(min(capacity,slots//size)+1)
                         for suffix in _free_sizes(classes[1:],slots-n*size,missing & ~mask if n else missing)}))


@lru_cache(maxsize=2048)
def _height_amounts(minimum,sizes,limits):
    """Bit n is set when bounded, equal-height orbits can spend exactly n tiles."""
    if any(limit<minimum for limit in limits):
        return 0
    amounts = 1 << (minimum*sum(sizes))
    for size,limit in zip(sizes,limits):
        extra,block = limit-minimum,1
        # Add 0..extra increments in logarithmically many bounded shifts.
        while extra:
            take = min(block,extra)
            amounts |= amounts << (take*size)
            extra -= take
            block *= 2
    return amounts


@lru_cache(maxsize=16384)
def _separate_orbits(left,lh,right,rh):
    for client in (False,True):
        boxes = [_rect(x,y,rh,d,client) for x,y,d in right]
        for x,y,d in left:
            rect = _rect(x,y,lh,d,client)
            if any(_hits(rect,b) for b in boxes):
                return False
    return True


@lru_cache(maxsize=1024)
def _safe_height_boxes(orbits,minimum,limits):
    """Cover every legal height assignment by monotone, collision-free upper bounds."""
    for i,left in enumerate(orbits):
        for j in range(i):
            right = orbits[j]
            if _separate_orbits(left,limits[i],right,limits[j]):
                continue
            # With a taller left stack the highest legal right stack can only shrink.
            # Keep the largest left height for each distinct right limit.
            frontier = {}
            rh = limits[j]
            for lh in range(minimum,limits[i]+1):
                while rh>=minimum and not _separate_orbits(left,lh,right,rh):
                    rh -= 1
                if rh<minimum:
                    break
                frontier[rh] = lh
            result = set()
            for rh,lh in frontier.items():
                caps = list(limits)
                caps[i],caps[j] = lh,rh
                result.update(_safe_height_boxes(orbits,minimum,tuple(caps)))
            return tuple(sorted(result))
    return (limits,)


@lru_cache(maxsize=2048)
def _sum_amounts(left,right):
    """Convolve the two sets of available tile totals."""
    if left.bit_count()>right.bit_count():
        left,right = right,left
    result = 0
    while left:
        bit = left & -left
        result |= right << (bit.bit_length()-1)
        left ^= bit
    return result


@lru_cache(maxsize=1024)
def _joint_heights(orbits,minimum,sizes,limits):
    # Only protected orbits have fixed positions at budgeting time. Factor
    # their collision graph so distant pairs never multiply each other's boxes.
    # Reserve the minimum footprint of every other protected stack first. This
    # removes spurious edges between distant towers before building components.
    caps = list(limits)
    for i,left in enumerate(orbits):
        for j,right in enumerate(orbits):
            if i==j or _separate_orbits(left,caps[i],right,minimum):
                continue
            low,high = minimum-1,caps[i]
            while low+1<high:
                mid = (low+high)//2
                if _separate_orbits(left,mid,right,minimum):
                    low = mid
                else:
                    high = mid
            caps[i] = low
            if low<minimum:
                return (),0
    limits = tuple(caps)
    neighbors = [set() for _ in orbits]
    for i,left in enumerate(orbits):
        for j in range(i):
            if not _separate_orbits(left,limits[i],orbits[j],limits[j]):
                neighbors[i].add(j)
                neighbors[j].add(i)
    remaining = {i for i,adjacent in enumerate(neighbors) if adjacent}
    components = []
    independent = set(range(len(sizes)))-remaining
    while remaining:
        pending = [remaining.pop()]
        component = []
        while pending:
            i = pending.pop()
            component.append(i)
            linked = remaining & neighbors[i]
            pending.extend(linked)
            remaining -= linked
        indices = tuple(sorted(component))
        boxes = _safe_height_boxes(tuple(orbits[i] for i in indices),minimum,tuple(limits[i] for i in indices))
        components.append((indices,boxes))
    if independent:
        indices = tuple(sorted(independent))
        components.append((indices,(tuple(limits[i] for i in indices),)))
    blocks = []
    tail = 1
    for indices,boxes in reversed(components):
        weights = tuple(sizes[i] for i in indices)
        options = [(caps,_height_amounts(minimum,weights,caps)) for caps in boxes]
        possible = 0
        for _,mask in options:
            possible |= mask
        blocks.append((indices,weights,options,possible,tail))
        tail = _sum_amounts(possible,tail)
    return tuple(reversed(blocks)),tail


def _place_head_heights(orbits,minimum,sizes,limits,amount,rng):
    blocks,possible = _joint_heights(orbits,minimum,tuple(sizes),tuple(limits))
    if not (possible >> amount & 1):
        raise ValueError('含扩展字段塔头按目标层高展开后会重叠')
    if len(blocks)==1 and len(blocks[0][2])==1:
        return _tower_heights(sizes,minimum,amount,blocks[0][2][0][0],rng)
    heights = [0]*len(sizes)
    for indices,weights,options,possible,tail in blocks:
        subtotals = [n for n in range(min(amount+1,possible.bit_length())) if possible >> n & 1 and tail >> (amount-n) & 1]
        chosen = rng.choice(subtotals)
        caps = rng.choice([caps for caps,mask in options if mask >> chosen & 1])
        for i,height in zip(indices,_tower_heights(weights,minimum,chosen,caps,rng)):
            heights[i] = height
        amount -= chosen
    return heights


@lru_cache(maxsize=256)
def _head_model(heads,regions,axes,sym,count,w,h,direction,center_direction,limit):
    fixed = _head_orbits(heads,regions,axes,sym,w,h,direction,center_direction)
    if fixed is None:
        return None
    occupied,required = fixed
    slots = count-len(occupied)
    if slots<0:
        return None
    missing = (1<<len(regions))-1
    for size,mask in required.values():
        missing &= ~mask
    patterns = _regional_patterns(regions,axes,sym,w,h,direction,center_direction)
    free = {key:tuple(g for g in groups if not any(t[:2] in occupied for t in g))
            for key,groups in patterns.items()}
    classes = tuple(sorted((size,mask,len({tuple(p[:2] for p in g) for g in groups}))
                           for (size,mask),groups in free.items() if groups))
    sizes = tuple(map(len,required))
    limits = tuple(_fixed_orbit_limits(required,w,h,regions))
    options = []
    amounts = 0
    for extra in _free_sizes(classes,slots,missing):
        _,possible = _joint_heights(tuple(required),_min_tower_height(count),sizes+extra,limits+(limit,)*len(extra))
        if possible:
            options.append((extra,possible))
            amounts |= possible
    return required,free,classes,slots,missing,options,amounts


def _head_pack(heads,regions,models,count,amount,w,h,direction,center_direction,limit,rng):
    models = list(models)
    rng.shuffle(models)
    for axes,sym in models:
        model = _head_model(heads,regions,axes,sym,count,w,h,direction,center_direction,limit)
        if not model or not (model[-1] >> amount & 1):
            continue
        required,free,classes,slots,missing,options,_ = model
        extra = rng.choice([sizes for sizes,possible in options if possible >> amount & 1])
        groups = list(required.values())
        while slots:
            size,mask,capacity = classes[0]
            choices = [n for n in range(min(capacity,extra.count(size))+1)
                       if extra[:n]==(size,)*n and extra[n:] in _free_sizes(
                           classes[1:],slots-size*n,missing & ~mask if n else missing)]
            n = rng.choice(choices)
            groups.extend([(size,mask)]*n)
            if n:
                missing &= ~mask
            slots -= n*size
            classes,extra = classes[1:],extra[n:]
        return free,groups,required
    raise ValueError('含扩展字段塔头的等高镜像组无法按指定位置、方向和层高分配塔牌')


def _regional_layout(count,amount,regions,w,h,rng,direction,fixed_normal,all_towers,center_direction,outside=False,
                     heads=(),models=None):
    if not count:
        return []
    minimum = _min_tower_height(count)
    extra = amount-count*minimum
    missing,slots,unit = (1<<len(regions))-1,count,1 if extra%2 else 2 if extra%4 else 0
    required = {}
    limit = _board_tower_height(w,h,direction,regions,center_direction,count==1)
    if heads:
        models = models or _tower_models(regions,w,h,count)
        patterns,groups,required = _head_pack(
            heads,regions,models,count,amount,w,h,direction,center_direction,limit,rng)
    else:
        packs = _regional_packs(regions,count,extra%4,w,h,direction,center_direction)
        axes,sym,classes = rng.choice(packs)
        patterns = _regional_patterns(regions,axes,sym,w,h,direction,center_direction)
        groups = []
        while slots:
            size,mask,_ = classes[0]
            n = rng.choice(_pack_choices(classes,slots,missing,unit))
            groups.extend([(size,mask)]*n)
            if n:
                missing &= ~mask
                unit = 0 if size<=unit else unit
            slots -= n*size
            classes = classes[1:]
    limits = _fixed_orbit_limits(required,w,h,regions)+[limit]*(len(groups)-len(required))
    sizes = [size for size,_ in groups]
    heights = (_place_head_heights(tuple(required),minimum,sizes,limits,amount,rng) if heads else
               _tower_heights(sizes,minimum,amount,limits,rng))
    towers = []
    obstacles = {c:[_rect(*p,client=c) for p in fixed_normal] for c in (False,True)}
    fixed_patterns = list(required)
    order = sorted(range(len(groups)),key=lambda i:(i>=len(fixed_patterns),-heights[i]))
    for i in order:
        group,levels = groups[i],heights[i]
        choices = [fixed_patterns[i]] if i<len(fixed_patterns) else list(patterns[group])
        rng.shuffle(choices)
        if all_towers:
            choices.sort(key=lambda g:max(abs(p[0]-(w-1)/2)+abs(p[1]-(h-1)/2) for p in g)+rng.uniform(-1,1))
        elif outside and ('center' not in regions or group[1] != 1<<regions.index('center')):
            def clearance(pattern):
                x,y,d = pattern[0]
                dx,dy = x-(w-1)/2,y-(h-1)/2
                distance = math.hypot(dx,dy)
                if not distance:
                    return 0
                return min(((px-(w+1)/2)*dx+(py-(h+1)/2)*dy)/distance
                           for px,py in _rect_corners(_rect(x,y,levels,d)))
            choices.sort(key=lambda g:clearance(g)+rng.uniform(-.35,.35),reverse=True)
        elif len(regions)>1 and ('center' not in regions or group[1] != 1<<regions.index('center')):
            # Keep edge and corner groups near their edges so the ordinary
            # stack can still occupy the corridors between tower sectors.
            choices.sort(key=lambda g:-sum(abs(x-(w-1)/2)+abs(y-(h-1)/2) for x,y,d in g)/len(g)+rng.uniform(-2,2))
        for pattern in choices:
            proposed = [(x,y,levels,d) for x,y,d in pattern]
            if len(regions)==1 and regions[0] in HALF_REGIONS and any(not _inside_half(t,regions[0],w,h) for t in proposed):
                continue
            rectangles = {c:[_rect(*t,c) for t in proposed] for c in obstacles}
            if any(not _inside(rect,w,h) or any(_hits(rect,r) for r in obstacles[c]) or
                   any(_hits(rect,r) for r in rects[:i])
                   for c,rects in rectangles.items() for i,rect in enumerate(rects)):
                continue
            towers.extend(proposed)
            for c,rects in rectangles.items():
                obstacles[c].extend(rects)
            break
        else:
            raise ValueError('塔位置、方向与层高展开后无法避开其他牌，请调整区域或塔牌张数')
    return towers


def _tower_policy(towers,axes,sym,direction,region,w,h):
    if (direction is None and region=='auto') or not towers:
        return True
    by_xy = {(x,y):d for x,y,height,d in towers}
    for x,y in by_xy:
        orbit = _orbit((x,y),axes,sym)
        representatives = []
        for xx,yy in orbit:
            member_direction = by_xy.get((xx,yy))
            if member_direction is None or (direction is not None and direction!=member_direction):
                continue
            if (region=='auto' or region=='top' and 2*yy<h-1 or region=='bottom' and 2*yy>h-1
                    or region=='left' and 2*xx<w-1 or region=='right' and 2*xx>w-1):
                representatives.append((xx,yy))
        if not representatives:
            return False
    return True


def _tower_layout(count,amount,axes,sym,w,h,rng,direction,fixed_normal=(),region='auto'):
    if not count:
        if amount:
            raise ValueError('0 座塔无法承载塔牌')
        return []
    if sym=='center' and (count%2 or amount%2):
        raise ValueError('中心对称要求方向成对，塔数及塔牌总数需为偶数')
    singles = count%2
    if not singles and amount%2:
        singles = 2
    sizes = [1]*singles+[2]*((count-singles)//2)
    minimum = _min_tower_height(count)
    limit = _board_tower_height(w,h,direction,region,None,count==1,(sym,))
    heights = _tower_heights(sizes,minimum,amount,limit,rng)
    towers = []
    for size,levels in zip(sizes,heights):
        # Start near the periphery, preserving interior board capacity.
        options = []
        for x in range(1,w-1):
            for y in range(1,h-1):
                group = _orbit((x,y),axes,sym)
                if len(group)!=size or group[0]!=(x,y) or any(not _safe(q) for q in group) or any(not(0<=xx<w and 0<=yy<h) for xx,yy in group):
                    continue
                if region!='auto':
                    def in_region(p):
                        xx,yy = p
                        return {'top':2*yy<axes[1], 'bottom':2*yy>axes[1],
                                'left':2*xx<axes[0], 'right':2*xx>axes[0]}[region]
                    if not any(in_region(p) for p in group):
                        continue
                    group = tuple(sorted(group,key=lambda p:not in_region(p)))
                ds = [direction] if direction is not None else list(range(4))
                rng.shuffle(ds)
                for d in ds:
                    if size==1 and d!=_direction(d,sym):
                        continue
                    partner = _direction(d,sym)
                    proposed = [(xx,yy,levels,d if i==0 else partner) for i,(xx,yy) in enumerate(group)]
                    ok = True
                    for i,t in enumerate(proposed):
                        for client in (True,False):
                            r = _rect(*t,client)
                            if (not _inside(r,w,h) or any(_hits(r,_rect(*u,client)) for u in towers+proposed[:i])
                                    or any(_hits(r,_rect(*p,client=client)) for p in fixed_normal)):
                                ok=False
                                break
                        if not ok:
                            break
                    if ok:
                        score = abs(x-axes[0]/2)/(w/2)+abs(y-axes[1]/2)/(h/2)+rng.uniform(-1.4,1.4)
                        options.append((score,proposed))
                        break
        if not options:
            raise ValueError('塔数量、方向、层高与展开空间冲突')
        towers.extend(max(options,key=lambda o:o[0])[1])
    return towers


def _budgets(total, layers, old_layers, local, rng, base_area, trend):
    if layers==0:
        return []
    if old_layers and local and len(old_layers)==layers and total==sum(old_layers.values()) and base_area is None and trend=='auto':
        return [old_layers[z] for z in range(layers)]
    if local and len(old_layers)==1 and layers==2:
        # A legacy single floor needs a real second layer to cover its base.
        weights = [1.4,1]
    elif local and old_layers:
        weights = [max(1,old_layers.get(z,1)) for z in range(layers)]
    else:
        slope = rng.uniform(.25,.85)
        weights = [(1-slope*z/max(1,layers-1))*rng.uniform(.82,1.18) for z in range(layers)]
    raw = [(total-layers)*v/sum(weights) for v in weights]
    budgets = [1+int(v) for v in raw]
    for i in sorted(range(layers),key=lambda i:raw[i]-int(raw[i]),reverse=True)[:total-sum(budgets)]:
        budgets[i]+=1
    if base_area is not None:
        delta = base_area//4-budgets[0]
        if delta:
            budgets[0]+=delta
            for _ in range(abs(delta)):
                choices = [i for i in range(1,layers) if delta<0 or budgets[i]>1]
                if not choices:
                    raise ValueError('底座面积占用了其他非塔层的预算')
                i = rng.choice(choices)
                budgets[i] += -1 if delta>0 else 1
    if base_area is not None and layers>2 and trend!='decrease':
        # A tiny fixed base cannot carry a broad next layer. Move its excess
        # along the available upper levels, preserving the total exactly.
        for z in range(1,layers-1):
            surplus = max(0,budgets[z]-max(2,2*budgets[z-1]))
            budgets[z] -= surplus
            for _ in range(surplus):
                receiver = min(range(z+1,layers),key=lambda j:budgets[j]+rng.random())
                budgets[receiver] += 1
    if trend!='auto':
        if base_area is None:
            budgets.sort(reverse=trend=='decrease')
        else:
            budgets[1:]=sorted(budgets[1:],reverse=trend=='decrease')
            if sorted(budgets,reverse=trend=='decrease')!=budgets:
                # The initial random weights can violate a feasible fixed base.
                # Balancing the upper floors gives a monotone integer allocation.
                normal_layout.trend_base_options((base_area,),trend,layers,total,total)
                size,extra=divmod(total-budgets[0],layers-1)
                upper=[size]*(layers-1-extra)+[size+1]*extra
                budgets[1:]=upper if trend=='increase' else upper[::-1]
    return budgets


def _score(x,y,axes,shape,stretch,w,h):
    u,v = abs(2*x-axes[0])/w, abs(2*y-axes[1])/h
    if shape=='wide':
        return u*.75+v*1.6
    if shape=='waist':
        return abs(u-(.12+.55*v))*.95+v*.65
    if shape=='step':
        return max(u*stretch,v/stretch) + .25*(int(u*3)+int(v*4))
    if shape=='wings':
        return abs(u-.55)*1.5+v*.8
    return math.hypot(u*stretch,v/stretch)


def _balance_dual_floors(budgets,required,base_area,rng):
    # A locked center (including an obligatory support) makes its floor odd.
    # Transfer single tiles between flexible floors without moving a fixed base.
    pinned={i for i,points in required.items() if len(points)%2}
    if base_area is not None and budgets[0]%2:
        pinned.add(0)
    if not any(n%2 and budgets[i-1]%2 for i,n in enumerate(budgets) if i) and all(budgets[i]%2 for i in pinned):
        return
    flexible=[i for i in range(len(budgets)) if i or base_area is None]
    if (sum(budgets)-len(pinned))%2:
        choices=[i for i in flexible if not pinned.intersection((i-1,i,i+1))]
        if not choices:
            raise ValueError('锁定中心牌与双轴对称层张数冲突')
        pinned.add(rng.choice(choices))
    wrong=[i for i in flexible if budgets[i]%2!=(i in pinned)]
    rng.shuffle(wrong)
    wrong.sort(key=lambda i:budgets[i]-max(1,len(required.get(i,()))))
    for j,i in zip(wrong[:len(wrong)//2],reversed(wrong)):
        if budgets[i]<=max(1,len(required.get(i,()))):
            raise ValueError('锁定牌与双轴对称层张数冲突')
        budgets[i]-=1
        budgets[j]+=1


def _choose_layer(z,wanted,axes,sym,shape,stretch,rng,available,previous,old,fixed,local):
    phases = [(i,j) for i in range(2) for j in range(2)]
    rng.shuffle(phases)
    if z and previous:
        parity = Counter((x%2,y%2) for x,y in previous).most_common(1)[0][0]
        phases.sort(key=lambda p:p==parity)
    # Mixing parity is sometimes necessary for imported hand-made ordinary layers.
    if local or fixed:
        phases.insert(0,None)
    else:
        phases.append(None)
    fixed = {p for original in fixed for p in _orbit(original,axes,sym)}
    def supported(p):
        x,y = p
        return not z or (p not in previous and any((x+dx,y+dy) in previous for dx,dy in NEIGHBORS))
    if len(fixed)>wanted or any(p not in available or not supported(p) for p in fixed):
        raise ValueError('受保护的牌缺少合法承接或超过目标层预算')
    w = 17
    h = 19
    for phase in phases:
        taken = set(fixed)
        forbidden = {(x+dx,y+dy) for x,y in taken for dx,dy in NEIGHBORS}
        if any((x+dx,y+dy) in fixed for x,y in fixed for dx,dy in NEIGHBORS if dx or dy):
            continue
        options = []
        for x,y in sorted(available):
            if (x,y) in forbidden or (phase and (x%2,y%2)!=phase):
                continue
            group = _orbit((x,y),axes,sym)
            if group[0]!=(x,y) or any(p not in available or not supported(p) for p in group):
                continue
            if _orbit_overlaps(group):
                continue
            old_count = sum(p in old for p in group)
            priority = -_score(x,y,axes,shape,stretch,w,h)+rng.uniform(-.45,.45)
            if local:
                priority += 4*old_count/len(group)
            options.append((priority,group))
        options.sort(reverse=True)
        for priority,group in options:
            left = wanted-len(taken)
            if not left:
                break
            if len(group)>left or any(p in forbidden for p in group):
                continue
            if len(group)==1 and left%2==0 and sym in ('center','both'):
                continue
            taken.update(group)
            forbidden.update((x+dx,y+dy) for x,y in group for dx,dy in NEIGHBORS)
        if len(taken)==wanted:
            return taken
    raise ValueError(f'非塔第 {z+1} 层无法同时放置 {wanted} 张牌、承接和对称组')


def _center_by_local_move(normal,towers,axes,sym,available,locked,w,h,rng):
    # Moving one exposed orbit to the ground can center the silhouette without
    # translating every original position (or disturbing a protected marker).
    working = set(normal)
    def distance(points):
        l,t,r,b = _visual(points,towers)
        return max(0,abs(l+r-w+1)-1)+max(0,abs(t+b-h+1)-1)
    for _ in range(2):
        before = distance(working)
        if before<1e-8:
            break
        layers = defaultdict(set)
        for x,y,z in working:
            layers[z].add((x,y))
        # One representative per orbit and a strict decrease in visual error.
        groups = [(p,z) for z,layer in sorted(layers.items()) for p in sorted(layer)
                  if p==_orbit(p,axes,sym)[0]]
        rng.shuffle(groups)
        best = before
        improved = None
        for p,z in groups:
            group = set(_orbit(p,axes,sym))
            if any((*q,z) in locked for q in group) or (z and len(group)==len(layers[z])):
                continue
            survivors = layers[z]-group
            if any(not any((x+i,y+j) in survivors for i,j in NEIGHBORS)
                   for x,y in layers[z+1]):
                continue
            base = survivors if z==0 else layers[0]
            removed = working-{(*q,z) for q in group}
            bx,by,ex,ey = _visual(removed,towers) if removed or towers else (w//2,h//2,w//2,h//2)
            covered = _upper_coverage(removed)
            open_base = [(x,y) for x,y in sorted(available & covered)
                         if (x<=bx or x>=ex or y<=by or y>=ey) and (x,y) not in layers[1]]
            rng.shuffle(open_base)
            for x,y in open_base:
                target = _orbit((x,y),axes,sym)
                if len(target)!=len(group) or (x,y)!=target[0] or not all(q in available for q in target):
                    continue
                if _orbit_overlaps(target):
                    continue
                if any(q in layers[1] or any((q[0]+i,q[1]+j) in base for i,j in NEIGHBORS) for q in target):
                    continue
                trial = removed | {(*q,0) for q in target}
                error = distance(trial)
                if error+1e-8<best:
                    improved,best = trial,error
                    if best<1e-8:
                        return improved
        if improved is None:
            break
        working = improved
    return working


def _stack_base(normal, axes, sym, available, locked, special, rng):
    """Relocate exposed bottom orbits into the existing stack without changing floor budgets."""
    covered = _upper_coverage(normal)
    base = {(x,y) for x,y,z in normal if z == 0}
    isolated = {p for p in base - covered if (*p,0) not in special}
    if not isolated:
        return normal
    orbits = sorted({_orbit(p,axes,sym) for p in isolated})
    removed = {p for group in orbits for p in group}
    if any((*p,0) in locked for p in removed):
        raise ValueError('底层锁定普通牌缺少上层堆叠，请调整上层牌量或解除锁定')
    # Uncovered base tiles never support any upper tile. Preserve every other
    # base tile; a replacement may overlap Z>=2 exactly, but never Z=1 exactly.
    next_floor = {(x,y) for x,y,z in normal if z == 1}
    remaining = base - removed
    forbidden = {(x+dx,y+dy) for x,y in remaining for dx,dy in NEIGHBORS}
    slots = (available & covered) - next_floor - forbidden
    options = defaultdict(list)
    for p in sorted(slots):
        group = _orbit(p,axes,sym)
        if p!=group[0] or not all(q in slots for q in group):
            continue
        if _orbit_overlaps(group):
            continue
        options[len(group)].append(group)
    # Reserve the scarcer group size first. Use near placements when possible
    # to retain the contour of a local move. The outer search retries this floor.
    orbits.sort(key=lambda g:len(options[len(g)]))
    for group in orbits:
        choices = [g for g in options[len(group)] if all(q not in forbidden for q in g)]
        if not choices:
            raise ValueError('当前上层无法覆盖全部底层普通牌，请减少底座面积或增加上层牌量')
        x,y = group[0]
        target = min(choices,key=lambda g:abs(g[0][0]-x)+abs(g[0][1]-y)+rng.random())
        remaining.update(target)
        forbidden.update((u+i,v+j) for u,v in target for i,j in NEIGHBORS)
    return {(x,y,z) for x,y,z in normal if z} | {(x,y,0) for x,y in remaining}


def _required_support(locked,available,old_layers,axes,sym,rng):
    required = defaultdict(set)
    for x,y,z in locked:
        required[z].update(_orbit((x,y),axes,sym))
    for z in range(max(required,default=0),0,-1):
        for x,y in sorted(required[z]):
            if any((x+i,y+j) in required[z-1] for i,j in NEIGHBORS if i or j):
                continue
            choices = []
            for dx,dy in NEIGHBORS:
                if not (dx or dy):
                    continue
                orbit = _orbit((x+dx,y+dy),axes,sym)
                if any(p not in available or p in required[z] for p in orbit):
                    continue
                if _orbit_overlaps(orbit):
                    continue
                if any((xx+i,yy+j) in required[z-1] for xx,yy in orbit for i,j in NEIGHBORS):
                    continue
                old_hits = sum(p in old_layers.get(z-1,()) for p in orbit)
                choices.append((old_hits/len(orbit)+rng.uniform(0,.35),orbit))
            if not choices:
                raise ValueError(f'第 {z+1} 层锁定牌 ({x},{y}) 无法构造对称承接')
            required[z-1].update(max(choices)[1])
    return required


def _center(normal,towers,w,h,locked=()):
    x0,y0,x1,y1 = _visual(normal,towers)
    tx,ty = (w-1-x0-x1)/2,(h-1-y0-y1)/2
    candidates = [(dx,dy) for dx in {math.floor(tx),math.ceil(tx)} for dy in {math.floor(ty),math.ceil(ty)}
                  if abs(dx-tx)<=.5+1e-8 and abs(dy-ty)<=.5+1e-8]
    for dx,dy in sorted(candidates,key=lambda d:abs(d[0])+abs(d[1])):
        if locked and (dx or dy):
            continue
        n = {(x+dx,y+dy,z) for x,y,z in normal}
        t = [(x+dx,y+dy,hg,d) for x,y,hg,d in towers]
        if all(0<=x<w and 0<=y<h for x,y,z in n) and all(_inside(_rect(*s,c),w,h) for s in t for c in (True,False)):
            return n,t
    raise ValueError('对称结构无法在画板内居中或移动了锁定牌')


def _center_with_regions(normal,towers,w,h,regions,direction,lock_normal,lock_towers,center_direction):
    # Keep configured tower orbits anchored to the canvas. A rigid translation
    # of the ordinary stack preserves all its levels, supports and symmetries.
    if not towers:
        return _center(normal,towers,w,h,lock_normal)
    def centered(points,stacks):
        x0,y0,x1,y1 = _visual(points,stacks)
        return abs(x0+x1-w+1)<=1+1e-8 and abs(y0+y1-h+1)<=1+1e-8
    if centered(normal,towers):
        return normal,towers
    if normal and not lock_normal:
        points = {p[:2] for p in normal}
        x0,y0,x1,y1 = _bounds(points)
        offsets = sorted(product(range(2-x0,min(w-1,14)-x1+1),range(2-y0,min(h-1,16)-y1+1)),
                         key=lambda shift:abs(shift[0])+abs(shift[1]))
        rects = _tower_rects(towers)
        for dx,dy in offsets:
            shifted = {(x+dx,y+dy,z) for x,y,z in normal}
            if centered(shifted,towers) and all(_clear_normal(x+dx,y+dy,rects) for x,y in points):
                return shifted,towers
    if not (lock_normal or lock_towers):
        shifted,stacks = _center(normal,towers,w,h)
        if (all(_safe(t[:2]) for t in stacks) and all(_safe(p[:2]) for p in shifted)
                and _regional_tower_policy(stacks,regions,direction,w,h,center_direction)):
            return shifted,stacks
    raise ValueError('在固定塔位置和安全区约束下，展开后的整体外框无法居中')


def _is_protected(tile):
    return tile.get('protected') or tile['tile_id'] not in (A,B)


def _assign(normal,towers,source,a,b,rng,w,h,ordinary_only=False,locked=None):
    tower_anchors = {t[:2] for t in towers}
    positions = normal | {(x,y,z) for x,y,height,d in towers for z in range(height)}
    source_tiles = source['tiles'] if source else []
    by_pos = {_point(t):(t.get('index',i),t) for i,t in enumerate(source_tiles)}
    old_anchors = {_xy(t) for t in source['towers']} if source else set()
    locked = set(locked or ())
    categories = [False,True] if ordinary_only else [False]
    prior_tower_types = Counter(t['tile_id'] for t in source_tiles if _xy(t) in old_anchors)
    rows = []
    for inside in categories:
        # Distinct inventories prevent both a new source-less record and an
        # existing ordinary marker from being substituted into a tower.
        if ordinary_only:
            section = {p for p in positions if (p[:2] in tower_anchors)==inside}
            previous = [(t.get('index',i),t) for i,t in enumerate(source_tiles)
                        if (_xy(t) in old_anchors)==inside]
            remaining = {k:(prior_tower_types[k] if inside else n-prior_tower_types[k])
                         for k,n in ((A,a),(B,b))}
        else:
            section = positions
            previous = [(t.get('index',i),t) for i,t in enumerate(source_tiles)]
            remaining = {A:a,B:b}
        allowed_ids = {i for i,t in previous}
        free = []
        used = set()
        for p in sorted(section):
            original = by_pos.get(p)
            if original and original[0] in allowed_ids and (_is_protected(original[1])
                    or original[0] in locked or not _safe(p)):
                i,t = original
                row = dict(x=p[0],y=p[1],z=p[2],tile_id=t['tile_id'],index=i)
                if t.get('protected'):
                    row['protected']=True
                rows.append(row)
                used.add(i)
                if t['tile_id'] in remaining:
                    remaining[t['tile_id']]-=1
            else:
                free.append(p)
        if any((_is_protected(t) or i in locked) and i not in used for i,t in previous):
            raise ValueError('锁定牌的原始坐标不可保留')
        if min(remaining.values())<0 or sum(remaining.values())!=len(free):
            raise ValueError('A/B 数量与塔内守恒或锁定牌不兼容')
        deferred = []
        rng.shuffle(free)
        for p in free:
            original = by_pos.get(p)
            if original and original[0] in allowed_ids and remaining.get(original[1]['tile_id'],0):
                i,t = original
                rows.append(dict(x=p[0],y=p[1],z=p[2],tile_id=t['tile_id'],index=i))
                remaining[t['tile_id']]-=1
                used.add(i)
            else:
                deferred.append(p)
        pools = defaultdict(list)
        for i,t in previous:
            if i not in used:
                pools[t['tile_id']].append(i)
        ids = [tile_id for tile_id,n in remaining.items() for _ in range(n)]
        rng.shuffle(ids)
        unassigned=[]
        for p,tile_id in zip(deferred,ids):
            row = dict(x=p[0],y=p[1],z=p[2],tile_id=tile_id)
            if pools[tile_id]:
                row['index']=pools[tile_id].pop()
            else:
                unassigned.append(row)
            rows.append(row)
        leftover=[i for pool in pools.values() for i in pool]
        for row,i in zip(unassigned,leftover):
            row['index']=i
    old_towers = {_xy(t):(t.get('index',i),t) for i,t in enumerate(source['towers'])} if source else {}
    stacks = []
    for x,y,height,d in sorted(towers):
        t = dict(x=x,y=y,direction=d)
        if (x,y) in old_towers:
            t['index'],original = old_towers[x,y]
            if original.get('protected'):
                t['protected'] = True
        stacks.append(t)
    return dict(width=w,height=h,tiles=sorted(rows,key=lambda t:(t['z'],t['y'],t['x'])),towers=stacks)


def _mutate_local(normal,towers,axes,sym,allowed,locked,rng):
    # Move complete visible/boundary orbits, with local rollback if a lower
    # move would strand even one immediately higher tile.
    points = set(normal)
    groups = []
    levels = defaultdict(set)
    for x,y,z in points:
        levels[z].add((x,y))
    visible = _cells(p[:2] for p in points)
    covered = _upper_coverage(points)
    for x,y,z in sorted(points):
        group = _orbit((x,y),axes,sym)
        if group[0]!=(x,y) or any((*p,z) not in points or (*p,z) in locked for p in group):
            continue
        boundary = any((x+i+dx,y+j+dy) not in visible for i,j in SQUARE for dx,dy in VECTORS)
        priority = rng.random() + .65*boundary
        groups.append((priority,group,z))
    rng.shuffle(groups)
    moved = 0
    limit = rng.randint(3, max(4,min(14,len(points)//5)))
    for _,group,z in sorted(groups,reverse=True):
        if not all(p in levels[z] for p in group):
            continue
        original = group[0]
        choices = [(dx,dy) for dx in range(-3,4) for dy in range(-3,4) if dx or dy]
        rng.shuffle(choices)
        keep = levels[z]-set(group)
        for dx,dy in choices:
            new = _orbit((original[0]+dx,original[1]+dy),axes,sym)
            if len(new)!=len(group) or new==group or not all(p in allowed for p in new):
                continue
            if _orbit_overlaps(new):
                continue
            if any((x+i,y+j) in keep for x,y in new for i,j in NEIGHBORS):
                continue
            if z==0 and any(p not in covered for p in new):
                continue
            if z and any((x,y) in levels[z-1] or not any((x+i,y+j) in levels[z-1] for i,j in NEIGHBORS)
                         for x,y in new):
                continue
            trial = keep | set(new)
            if any((x,y) in trial or not any((x+i,y+j) in trial for i,j in NEIGHBORS) for x,y in levels[z+1]):
                continue
            if z:
                new_coverage = _upper_coverage({(x,y,k) for k,layer in levels.items() if k
                                                for x,y in (trial if k==z else layer)})
                if (levels[0] & covered) - new_coverage:
                    continue
                covered = new_coverage
            levels[z] = trial
            moved+=1
            break
        if moved>=limit:
            break
    if not moved:
        raise ValueError('局部范围内无可移动的对称组')
    return {(x,y,z) for z,layer in levels.items() for x,y in layer}


def _span_window(axes,goals,z,rng):
    # Forbid destinations outside a requested extent first. Exact attainment of
    # both edges is evaluated on actual geometry after placement and centering.
    windows=[]
    for axis,field in enumerate(('width','height')):
        span=goals.get((z,field))
        if span is None:
            windows.append((-100,100))
            continue
        low=(axes[axis]-span+2)/2
        lo=rng.choice(sorted({math.floor(low),math.ceil(low)}))
        windows.append((lo,lo+span-2))
    return windows


def _in_window(p,window):
    return all(lo<=v<=hi for v,(lo,hi) in zip(p,window))


def _target_budgets(budgets,goals,base,trend):
    if not goals:
        return
    minima=[1]*len(budgets)
    fixed={}
    if base is not None:
        fixed[0]=base//4
    for (z,k),goal in goals.items():
        if z>=0 and k=='visible':
            minima[z]=max(1,math.ceil(goal/4))
            if z==len(budgets)-1:
                if z in fixed and fixed[z]!=goal//4:
                    raise ValueError('同层底座张数与顶层可见面积冲突')
                fixed[z]=goal//4
    total=sum(budgets)
    for z,amount in fixed.items():
        budgets[z]=amount
    for z,lower in enumerate(minima):
        budgets[z]=max(budgets[z],lower)
    while sum(budgets)!=total:
        add=sum(budgets)<total
        choices=[z for z in range(len(budgets)) if z not in fixed and (add or budgets[z]>minima[z])]
        if not choices:
            raise ValueError('可见面积与分层预算相冲突')
        z=min(choices,key=lambda i:budgets[i]) if add else max(choices,key=lambda i:budgets[i]-minima[i])
        budgets[z]+=1 if add else -1
    if trend!='auto' and budgets!=sorted(budgets,reverse=trend=='decrease'):
        raise ValueError('可见面积与层面积趋势冲突')


def _tune_goals(normal,towers,goals,available,legacy,axes,sym,locked,rng,checkpoint=None):
    if not goals:
        return normal
    def score(p):
        values=_goal_values(p,towers,goals)
        return sum(abs(values[key]-target) for key,target in goals.items())
    points=set(normal)
    best=score(points)
    if not best:
        return points
    floors=defaultdict(set)
    for x,y,z in normal:
        floors[z].add((x,y))
    for _ in range(5):
        improved=False
        options=[(x,y,z) for x,y,z in sorted(points) if (x,y)==_orbit((x,y),axes,sym)[0]]
        rng.shuffle(options)
        for x,y,z in options:
            if checkpoint:
                checkpoint()
            group=set(_orbit((x,y),axes,sym))
            old_group={(*p,z) for p in group}
            if old_group & locked:
                continue
            remain=floors[z]-group
            positions=sorted(available | {p[:2] for p in legacy if p[2]==z})
            rng.shuffle(positions)
            for p in positions:
                new=set(_orbit(p,axes,sym))
                if p!=min(new) or new==group or len(new)!=len(group):
                    continue
                if any(q not in available and (*q,z) not in legacy for q in new):
                    continue
                if _orbit_overlaps(new):
                    continue
                if any((u+i,v+j) in remain for u,v in new for i,j in NEIGHBORS):
                    continue
                if z and any((u,v) in floors[z-1] or not any((u+i,v+j) in floors[z-1] for i,j in NEIGHBORS)
                             for u,v in new):
                    continue
                trial_layer=remain|new
                if any((u,v) in trial_layer or not any((u+i,v+j) in trial_layer for i,j in NEIGHBORS)
                       for u,v in floors[z+1]):
                    continue
                trial=(points-old_group)|{(*q,z) for q in new}
                trial_score=score(trial)
                if trial_score<best:
                    points=trial
                    floors[z]=trial_layer
                    best=trial_score
                    improved=True
                    break
            if not best:
                return points
            if improved:
                break
        if not improved:
            break
    return points


def _specified(params,key):
    rule = (params.get('rules') or {}).get(key,{})
    return params.get(key) not in (None,'') or rule.get('mode') not in (None,'auto')


def _source_towers_locked(source,params):
    if not source:
        return False
    anchors = {_xy(t) for t in source['towers']}
    return bool(params.get('lockTowers') or
                any(_xy(t) in anchors and _is_protected(t) for t in source['tiles']))


def _protected_heads(source):
    return tuple((t['x'],t['y'],t['direction']) for t in (source or {}).get('towers',()) if t.get('protected'))


def _tower_amount_masks(counts,heads,source,params,region,direction,center_direction):
    """Bitsets of eligible amounts, with the forced mirror orbits of protected heads."""
    bounds = {single:_tower_height_bound(params,source,single) for single in {c==1 for c in counts if c}}
    if not heads:
        return {c:(1 << (c*bounds[c==1]+1))-1 if c else 1 for c in counts}
    w,h = source.get('width',17),source.get('height',19)
    normal,towers = _parts(source)
    independent = isinstance(region,tuple)
    regions = region if independent else ()
    result = {}
    for count in counts:
        if count<len(heads):
            continue
        if independent:
            models = _tower_models(region,w,h,count)
            if not region and count==len(towers):
                # Automatic placement may retain an existing, off-center tower group.
                models += [(_axes(set(),towers),s) for s in SYMMETRIES]
        else:
            origins = {(w-1,h-1),_axes(normal,towers)}
            models = [(origin,s) for origin in origins for s in _common_axes(params,count,0,direction)]
        for axes,sym in models:
            model = _head_model(heads,regions,axes,sym,count,w,h,direction,center_direction,bounds[count==1])
            if model is None:
                continue
            if not independent:
                forced = [(x,y,1,d) for orbit in model[0] for x,y,d in orbit]
                if not _tower_policy(forced,axes,sym,direction,region,w,h):
                    continue
            result[count] = result.get(count,0) | model[-1]
        # Source-only off-margin towers may be kept together at their original heights.
        if count==len(towers) and not _tower_depth_error(towers) and any(not _safe(t[:2]) for t in towers):
            keep = (_regional_tower_policy(towers,region,direction,w,h,center_direction) if independent else
                    any(s in _symmetries(normal,towers) and _tower_policy(towers,origin,s,direction,region,w,h)
                        for origin,s in models))
            if keep:
                result[count] = result.get(count,0) | (1 << sum(t[2] for t in towers))
    if not result:
        raise ValueError('来源含扩展字段的塔头须保留原位和方向，与指定塔数、区域或对称方向冲突')
    return result


def _tower_ratio_interval(params):
    interval = params.get('towerRatioRange')
    if 'towerRatioMin' in params or 'towerRatioMax' in params:
        interval = (params.get('towerRatioMin',0),params.get('towerRatioMax',100.000001))
    if interval is not None:
        if not isinstance(interval,(tuple,list)) or len(interval)!=2:
            raise ValueError('塔占比区间需要提供上下限')
        lo,hi = interval
        if not (type(lo) in (float,int) and type(hi) in (float,int) and 0<=lo<hi<=100.000001):
            raise ValueError('塔占比区间需要满足 0 ≤ 下限 < 上限 ≤ 100')
    return interval


def _check_protected_ratio_domain(head_amounts,source,params,old):
    ratio_set = _specified(params,'towerRatio')
    interval = _tower_ratio_interval(params)
    if not ratio_set and interval is None:
        return
    quantity = params.get('quantityMode','combined')
    locked = _source_towers_locked(source,params)
    mask = 0
    for count,possible in head_amounts.items():
        if not locked or count==old['towerCount']:
            mask |= possible
    eligible = {n for n in range(mask.bit_length()) if mask >> n & 1}
    if _specified(params,'towerTiles'):
        eligible.intersection_update(_number_options(params,'towerTiles',old['towerTiles']))
    if locked or quantity=='ordinaryOnly':
        eligible.intersection_update([old['towerTiles']])
    groups = params.get('groupTiles') if params.get('normalStyle')=='groups' else None
    if quantity=='preserveTotal':
        totals = (old['count'],)
    else:
        min_a,max_a,min_b,max_b = _ab_bounds(source,params,old,quantity)
        specials = old['count']-old['a']-old['b']
        totals = range(specials+min_a+min_b,min(4000,specials+max_a+max_b)+1,3)
    for total in totals:
        if total<=0:
            continue
        amounts = eligible & _ratio_amounts(params,total,old,source) if ratio_set else eligible
        if groups:
            amounts = amounts & {total-sum(groups)}
        if any(n<=total and (interval is None or interval[0]<=100*n/total<interval[1]) for n in amounts):
            return
    raise ValueError('塔占比与含扩展字段塔头的等高镜像组可取张数无交集')


def _tower_budget(source,params,old,total,layers,quantity,rng,ordinary=None,check_ordinary=None):
    prior_count = old.get('towerCount',2)
    prior_amount = old.get('towerTiles',round(total*.2))
    fixed_count = _specified(params,'towerCount')
    counts = _number_options(params,'towerCount',prior_count) if fixed_count else range(17)
    if any(not 0<=c<=16 for c in counts):
        raise ValueError('塔数需为 0–16')
    heads = _protected_heads(source)
    if heads:
        counts = [c for c in counts if c>=len(heads)]
        if not counts:
            raise ValueError(f'来源有 {len(heads)} 座含扩展字段的塔头，不能删除或减少到目标塔数')
    grouped = ordinary is not None
    if grouped:
        required = total-ordinary
        amounts = {required} if 0<=required<=total else set()
    else:
        amounts = set(range(total+1))
    ratio_set = _specified(params,'towerRatio')
    amount_set = _specified(params,'towerTiles')
    if amount_set:
        options = _number_options(params,'towerTiles',prior_amount)
        if grouped:
            if required not in options:
                amounts.clear()
        else:
            amounts.intersection_update(options)
    if ratio_set:
        amounts.intersection_update(_ratio_amounts(params,total,old,source))
    if not grouped and not amounts:
        raise ValueError('指定的塔张数、塔占比与整盘张数无交集')
    interval = _tower_ratio_interval(params)
    if interval is not None:
        lo,hi = interval
        amounts = {n for n in amounts if lo<=100*n/total<hi}
        if not grouped and not amounts:
            raise ValueError('塔占比区间与目标塔张数、百分比或整盘可取整数张数无交集')
    locked = _source_towers_locked(source,params)
    if locked:
        reason = _tower_depth_error(_parts(source)[1])
        if reason:
            raise ValueError('源塔已锁定，'+reason+'；请调整锁定或更换来源')
        counts = [c for c in counts if c==prior_count]
    if locked or quantity=='ordinaryOnly' and source:
        amounts.intersection_update([prior_amount])
    if grouped and not amounts:
        raise ValueError(f'各组张数合计 {ordinary}，与整盘 {total} 张和所选塔牌量冲突')
    if params.get('towerOutsideNormal'):
        counts = [c for c in counts if c>0]
        amounts = {n for n in amounts if 0<n<total}
        if not counts or not amounts or (_specified(params,'layers') and layers==0):
            raise ValueError('沿非塔外圈摆塔需要非塔牌及至少一座外围塔，请调整塔数、塔牌张数或非塔层数')
    if _specified(params,'layers'):
        allowed = {n for n in amounts if total-n>=layers and bool(total-n)==bool(layers)}
        if amounts and not allowed:
            if not layers:
                raise ValueError('非塔层数为 0 要求全部牌都在塔内，请核对塔张数和 100% 是否落在占比范围内')
            raise ValueError(f'{layers} 个非塔层各需至少一张牌，与塔牌张数或占比冲突')
        amounts = allowed
    symmetry = params.get('symmetry','auto')
    direction,center_direction = _tower_directions(params)
    region = _region_setting(params)
    independent = isinstance(region,tuple)
    if independent:
        counts = [c for c in counts if c>=len(region)]
        if not counts:
            raise ValueError(f'选中 {len(region)} 个塔位置，每个位置至少一座塔，当前塔数不足')
    elif symmetry=='center':
        counts = [c for c in counts if c%2==0]
        amounts = {n for n in amounts if n%2==0}
    elif symmetry in ('x','y') and type(direction) is int and direction in range(4) and _direction(direction,symmetry)!=direction:
        # An axis singleton can only point along the axis. Paired towers
        # are the only available orbits when the direction rules out singles.
        counts = [c for c in counts if c%2==0]
        amounts = {n for n in amounts if n%2==0}
    # For each amount, all towers must reach the minimum for the *final*
    # count. Intersect the actual domains before consuming the seed.
    amount_masks = _tower_amount_masks(counts,heads,source,params,region,direction,center_direction)
    counts = sorted(amount_masks)
    positive_min = min((c*_min_tower_height(c) for c in counts if c),default=total+1)
    can_allocate = {}
    if independent and not heads:
        w,h = (source.get('width',17),source.get('height',19)) if source else (17,19)
        if not _tower_models(region,w,h,max(counts)):
            raise ValueError('所选塔位置缺少镜像或中心对称伙伴，请补选对应位置')
        # A model's sum of equal-height orbits only depends on the remainder
        # after paying the minimum; the possible orbit sizes divide four.
        for c in counts:
            for rem in range(4):
                can_allocate[c,rem] = bool(c and _regional_packs(region,c,rem,w,h,direction,center_direction))
    grouped_axes = not independent and params.get('normalStyle')=='groups' and params.get('groupTiles')
    pair_axes = _common_axes(params,2,4,direction) if grouped_axes else SYMMETRIES
    single_axes = _common_axes(params,1,4,direction) if grouped_axes else SYMMETRIES
    def permits(c,n):
        if grouped_axes and not (single_axes if c%2 or n%2 else pair_axes):
            return False
        if not (amount_masks[c] >> n & 1):
            return False
        if not c:
            return n==0
        extra = n-c*_min_tower_height(c)
        return extra>=0 and (bool(heads) or not independent or can_allocate[c,extra%4])
    feasible = sorted(n for n in amounts if (n>=positive_min or n==0) and any(permits(c,n) for c in counts))
    if not feasible:
        if heads and not any(n>=c*_min_tower_height(c) for c in counts for n in amounts):
            raise ValueError('来源含扩展字段的塔头必须原位保留，所选塔数或塔牌量不足')
        if grouped_axes and amounts and counts and not any(
                single_axes if c%2 or n%2 else pair_axes for c in counts for n in amounts):
            raise ValueError('非塔各组张数与塔数、塔牌层高或展开方向没有共同对称方式')
        maximum = max((mask.bit_length()-1 for mask in amount_masks.values()),default=0)
        if any(counts) and amounts and min(amounts)>maximum:
            if heads:
                raise ValueError(f'保留含扩展字段塔头的位置和方向并避开塔间重叠后，指定区域最多可容 {max(0,maximum)} 张塔牌')
            raise ValueError(f'塔展开后超出画布：可选塔数最多可容 {maximum} 张，请减少塔牌或增加塔数')
        if heads and amounts and not any(mask >> n & 1 for mask in amount_masks.values() for n in amounts):
            raise ValueError('含扩展字段塔头的等高镜像组无法在可用层高内分配指定张数')
        if not counts and symmetry=='center':
            raise ValueError('中心对称要求塔数为偶数，与指定塔数或锁定源塔冲突')
        if not counts and symmetry in ('x','y') and direction is not None:
            raise ValueError('轴上单塔的方向与指定对称方式冲突')
        if locked:
            raise ValueError('锁定源塔与请求的塔数、塔张数、占比、层数或对称方式冲突')
        if source and quantity=='ordinaryOnly':
            raise ValueError('只增删普通牌要求塔牌张数守恒，与塔数、占比或最低层高冲突')
        if independent and any(n>=positive_min for n in amounts):
            raise ValueError('塔数、塔牌张数与所选区域的对称组或展开方向不兼容，对称伙伴需等高')
        if fixed_count and len(counts)==1:
            c = counts[0]
            if c==0:
                raise ValueError('0 座塔无法承载目标塔牌，请核对塔张数、占比与非塔层数')
            minimum = _min_tower_height(c)
            raise ValueError(f'{c} 座塔每座至少 {minimum} 层，共需至少 {c*minimum} 张；请核对塔张数、占比、非塔层数与对称方式')
        raise ValueError('塔数、塔张数、占比、非塔层数与对称条件无交集；可无塔，1 座至少 4 层、2 座每座至少 3 层、3 座及以上每座至少 2 层')
    if check_ordinary is not None:
        viable = []
        last_error = None
        for n in feasible:
            try:
                check_ordinary(total-n)
                viable.append(n)
            except ValueError as exc:
                last_error = exc
        if not viable:
            raise last_error
        feasible = viable
    if ratio_set or amount_set or interval is not None:
        amount = rng.choice(feasible) if len(feasible)>1 else feasible[0]
    else:
        if fixed_count and len(counts)>1:
            # When only the count varies, every affordable requested count
            # can be drawn, even if it needs more tiles than the source.
            possible = [c for c in counts if any(permits(c,n) for n in feasible)]
            chosen = rng.choice(possible)
            counts = [chosen]
            feasible = [n for n in feasible if permits(chosen,n)]
        target = prior_amount
        if fixed_count and 0 not in counts and not target:
            target = round(total*.2)
        if independent and not fixed_count:
            # Keep the default/source count when possible, growing only enough
            # to cover the selected regions. Then choose its closest tile total.
            possible = [c for c in counts if any(permits(c,n) for n in feasible)]
            chosen = min(possible,key=lambda c:abs(c-prior_count))
            counts = [chosen]
            feasible = [n for n in feasible if permits(chosen,n)]
        amount = min(feasible,key=lambda n:abs(n-target))
    options = [c for c in counts if permits(c,amount)]
    if fixed_count and len(options)>1:
        count = rng.choice(options)
    else:
        count = min(options,key=lambda c:abs(c-(prior_count or 2)))
    return count,amount


def _ab_bounds(source, params, old, quantity):
    domains = [_number_options(params,key,old.get(key,default)) for key,default in (('a',72),('b',18))]
    if source and quantity=='preserveTotal' and _specified(params,'a') != _specified(params,'b'):
        derived = 1 if _specified(params,'a') else 0
        domains[derived] = range(0,old['a']+old['b']+1,3)
    a_domain,b_domain = domains
    if any(d[0]<0 or d[0]%3 for d in domains):
        raise ValueError('A 和 B 的张数必须是非负的三的倍数')
    min_a,min_b = a_domain[0],b_domain[0]
    if source:
        locked,regular,_ = _layout_locks(source,params)
        if quantity=='ordinaryOnly':
            fixed = Counter(t['tile_id'] for t in regular)
            for tile_id,label,domain in ((A,'A',a_domain),(B,'B',b_domain)):
                tower = old['tower'+label]
                non_tower = fixed[tile_id]
                fixed[tile_id] += tower
                if fixed[tile_id]>domain[-1]:
                    raise ValueError(f'塔内 {label} {tower} 张与锁定的非塔 {label} {non_tower} 张'
                                     f'合计至少需要 {fixed[tile_id]} 张，目标最多 {domain[-1]} 张')
        else:
            fixed = Counter(t['tile_id'] for t in locked)
        min_a = max(min_a,3*((fixed[A]+2)//3))
        min_b = max(min_b,3*((fixed[B]+2)//3))
    return min_a,a_domain[-1],min_b,b_domain[-1]


def _a_choices(ab, bounds):
    min_a,max_a,min_b,max_b = bounds
    if ab%3 or min_a>max_a or min_b>max_b:
        return range(0)
    return range(max(min_a,ab-max_b),min(max_a,ab-min_b)+1,3)


def _ordinary_ratio_totals(params,old,bounds):
    """Total A+B counts compatible with the immutable source tower tiles."""
    tower = old['towerTiles']
    if _specified(params,'towerTiles') and tower not in _number_options(params,'towerTiles',tower):
        raise ValueError(f'只增删普通牌须保留 {tower} 张塔牌，与目标塔牌张数冲突')
    interval = _tower_ratio_interval(params)
    ratio = _specified(params,'towerRatio')
    if not ratio and interval is None:
        return None

    min_a,max_a,min_b,max_b = bounds
    specials = old['count']-old['a']-old['b']
    low = specials+min_a+min_b
    totals = range(low if low>0 else 3,min(4000,specials+max_a+max_b)+1,3)
    if ratio:
        numerators,scale = _ratio_parts(params,old,has_source=True)
        matching = set()
        for n in numerators:
            # Rounded tower count is monotone, so its complete preimage is one interval.
            def amount(total):
                return _rounded_tower_tiles(total,n,scale)
            start = bisect_left(totals,tower,key=amount)
            end = bisect_right(totals,tower,lo=start,key=amount)
            matching.update(totals[start:end])
        totals = sorted(matching)
    if interval is not None:
        totals = [t for t in totals if interval[0]<=100*tower/t<interval[1]]
    if not totals:
        raise ValueError(f'只增删普通牌须保留 {tower} 张塔牌，A/B 张数与所选塔占比没有可行组合')
    return [t-specials for t in totals]


def _preserved_a_choices(source, params, old):
    ab = old['a']+old['b']
    choices = _a_choices(ab,_ab_bounds(source,params,old,'preserveTotal'))
    if not choices:
        raise ValueError(f'总量守恒要求 A、B 合计 {ab} 张，指定牌量与可用范围或锁定牌冲突')
    return choices


def _group_quantities(source, params, old, layers, quantity, rng, check_base_amount=None):
    """For each possible total there is exactly one tower budget and one interval of A/B splits."""
    normal_layout.check_options(params)
    ordinary = sum(params['groupTiles'])
    bounds = _ab_bounds(source,params,old,quantity)
    min_a,max_a,min_b,max_b = bounds
    specials = old.get('count',0)-old.get('a',0)-old.get('b',0)
    if specials%3:
        raise ValueError('模板总张数需为正数且是三的倍数')

    # Intersect tight bounds before checking ratios, mirrored towers and minimum heights.
    low,high = max(ordinary,specials+min_a+min_b),min(4000,specials+max_a+max_b)
    if source and quantity=='preserveTotal':
        low,high = max(low,old['count']),min(high,old['count'])
    max_count = (_number_options(params,'towerCount',old.get('towerCount',2))[-1]
                 if _specified(params,'towerCount') else 16)
    no_towers = max_count==0
    max_tower_tiles = max_count*_tower_height_bound(params,source,max_count==1) if max_count else 0
    high = min(high,ordinary+max_tower_tiles)
    if source and (quantity=='ordinaryOnly' or _source_towers_locked(source,params)):
        low,high = max(low,ordinary+old['towerTiles']),min(high,ordinary+old['towerTiles'])
    tower_policy = (params.get('rules') or {}).get('towerTiles',{}).get('mode')
    if _specified(params,'towerTiles') and (source or params.get('towerTiles') is not None
                                            or tower_policy in ('fixed','range','random')):
        amounts = _number_options(params,'towerTiles',old.get('towerTiles',18))
        low,high = max(low,ordinary+amounts[0]),min(high,ordinary+amounts[-1])
        no_towers = no_towers or amounts[-1]==0

    totals = list(range(low+(-low)%3,high+1,3))
    rng.shuffle(totals)
    last_error = ''
    for total in totals:
        ab = total-specials
        choices = _a_choices(ab,bounds)
        if not choices:
            continue
        try:
            count,amount = _tower_budget(source,params,old,total,layers,quantity,rng,ordinary)
            if check_base_amount is not None:
                check_base_amount(amount)
        except ValueError as exc:
            last_error = str(exc)
            continue
        a = rng.choice(choices) if len(choices)>1 else choices[0]
        return a,ab-a,count,amount

    message = f'各组张数合计 {ordinary} 张，'
    if no_towers:
        message += f'无塔时 A、B 合计须为 {ordinary-specials} 张。'
    elif specials+min_a+min_b>ordinary+max_tower_tiles:
        message += f'所需塔牌超过画布展开容量（至多 {max_tower_tiles} 张）。'
    else:
        message += 'A、B 总量与可用塔牌量没有可行组合。'
    raise ValueError(message+(last_error+'。' if last_error else '')+'请调整 A/B 取值、各组张数或塔牌设置。')


def _resolved_layers(params, layers, ordinary, has_ordinary_ab):
    if _specified(params,'layers'):
        return layers
    layers = min(layers,ordinary)
    if ordinary and layers<2 and has_ordinary_ab:
        layers = min(ordinary,2)
    return layers


def _center_base_capacities(source,w,h,direction,center_direction,height):
    sites=_regional_patterns(('center',),(w-1,h-1),'single',w,h,direction,center_direction).get((1,1),())
    limits={}
    for ((x,y,d),) in sites:
        capacity=normal_layout.base_capacity(source,(((x,y,height,d),),))
        limits[d]=max(limits.get(d,0),capacity)
    return limits


def _base_limit_resolver(source,params,old,regular):
    """Minimum locked bottom count and maximum spatial count for a given tower budget."""
    minimum=sum(t['z']==0 for t in regular)
    heads=_protected_heads(source)
    tower_options=(tuple((x,y,1,d) for x,y,d in heads),)
    if _source_towers_locked(source,params):
        tower_options=(tuple(_parts(source)[1]),)
    elif _region_setting(params)==('center',) and _specified(params,'towerCount'):
        counts=_number_options(params,'towerCount',old.get('towerCount',2))
        if counts[-1]==1:
            # At least one tower must occupy the selected center. A larger
            # stack can only remove anchors. Keep every permitted position and direction.
            least_height=_min_tower_height(1)
            tile_rule=params.get('rules',{}).get('towerTiles',{}).get('mode')
            if _specified(params,'towerTiles') and (source or params.get('towerTiles') is not None
                                                   or tile_rule in ('fixed','range','random')):
                least_height=max(least_height,_number_options(params,'towerTiles',old.get('towerTiles',18))[0])
            w,h=(source or {}).get('width',17),(source or {}).get('height',19)
            outer,direction=_tower_directions(params)
            def limits(amount=None):
                height=least_height if amount is None else amount
                capacities=_center_base_capacities(source,w,h,outer,direction,height)
                return minimum,max(capacities.values(),default=0)
            return limits
    fixed=(minimum,normal_layout.base_capacity(source,tower_options))
    return lambda amount=None: fixed


def _affordable_bases(areas,min_ordinary,max_ordinary,layers,visible,limits):
    locked,capacity=limits
    if areas[-1]<4*locked:
        raise ValueError(f'底座至少需要容纳 {locked} 张锁定底牌（{4*locked} 格）')
    if layers<1:
        raise ValueError('指定底座面积至少需要一层非塔牌')
    # A descendant at floor Z must lie within Chebyshev distance Z of
    # a base tile. Its (2Z+1)-square can fit at most (Z+1)^2 tiles at that floor.
    per_base=layers*(layers+1)*(2*layers+1)//6
    support=(min_ordinary+per_base-1)//per_base
    if areas[-1]<4*support:
        raise ValueError(f'当前底座不足以承接 {min_ordinary} 张非塔牌，{layers} 层至少需要 {support} 张底牌')

    if areas[0]>4*capacity:
        raise ValueError(f'底座至少需要 {areas[0]//4} 张牌，单层可用位置最多容纳 {capacity} 张（{4*capacity} 格）')
    maximum = 4*min(capacity,max_ordinary-layers+1)
    minimum = max(4,visible,4*locked,4*support)
    if isinstance(areas,range):
        areas = range(max(areas[0],minimum+(-minimum)%4),min(areas.stop,maximum+1),areas.step)
    else:
        areas = tuple(n for n in areas if minimum<=n<=maximum and n%4==0)
    if not areas:
        if visible and visible<=maximum:
            raise ValueError('底层可见面积不能超过底座铺牌面积')
        raise ValueError('底座铺牌面积需为 4 的正倍数，且为其余层预留牌数')
    return areas


def _coverable_bases(areas,ordinary,layers,old):
    # A single upper tile can cover at most four collision-free bottom anchors.
    # Along the top tile's support chain, each adjacent pair's combined coverage
    # also fits within a 4x4 box of half-grid anchors, hence covers at most four.
    pairs=max(0,(layers-1)//2)
    specials=old.get('count',0)-old.get('a',0)-old.get('b',0)
    # bottom - specials <= 4 * (ordinary - bottom - pairs)
    limit=(4*(ordinary-pairs)+specials)//5
    if areas[0]>4*limit:
        raise ValueError(f'上层牌量不足以覆盖底层 A/B，底座最多 {limit} 张牌（{4*limit} 格）')
    if areas[-1]<=4*limit:
        return areas
    return [area for area in areas if area<=4*limit]


def _base_options(params, old, ordinary, layers, visible, limits):
    if not _specified(params,'baseArea'):
        return (None,)
    baseline = _base_area_baseline(old,ordinary,layers)
    areas = _affordable_bases(_number_options(params,'baseArea',baseline),ordinary,ordinary,layers,visible,limits)
    if params.get('normalStyle')=='ring':
        areas=normal_layout.ring_base_options(areas,params.get('symmetry','auto'),layers,ordinary,
                                              params.get('layerTrend','auto'))
    else:
        if params.get('normalStyle')=='groups':
            areas=normal_layout.group_base_options(params,areas,(layers,),ordinary)
        areas=normal_layout.trend_base_options(areas,params.get('layerTrend'),layers,ordinary,ordinary)
    return _coverable_bases(areas,ordinary,layers,old)


def _plan_groups(mode, source, params, old, default, w, h, visible, limits_for_towers, quantity, rng):
    ordinary = sum(params['groupTiles'])
    domain = _number_options(params,'layers',default)
    options = list(domain)
    rng.shuffle(options)
    failures = {}
    _,regular,_ = _layout_locks(source,params)
    for layers in options:
        # A fixed group contains at least two tiles. Its ordinary count is
        # independent of the A/B split and of every compatible tower amount.
        height = _resolved_layers(params,layers,ordinary,True)
        try:
            _check_locked_height(regular,height)
            normal_layout.check_plan(params,ordinary,height,(),w,h,mode,source)
            areas = _base_options(params,old,ordinary,height,visible,limits_for_towers())
            check_base_amount=None
            if areas[0] is not None:
                areas=normal_layout.group_spatial_bases(params,areas,height,w,h,mode,source)
                def check_base_amount(amount):
                    return _affordable_bases(areas,ordinary,ordinary,height,visible,limits_for_towers(amount))
            a,b,count,amount=_group_quantities(source,params,old,layers,quantity,rng,check_base_amount)
            if check_base_amount is not None:
                areas=check_base_amount(amount)
            return a,b,layers,count,amount,areas
        except ValueError as exc:
            failures[layers] = str(exc)
    if len(set(failures.values()))==1:
        raise ValueError(next(iter(failures.values())))
    low,high = min(failures),max(failures)
    raise ValueError(f'可选非塔层数 {low}–{high} 均无法同时满足分组和底座要求。'
                     f'{low} 层：{failures[low]} {high} 层：{failures[high]}')


def _plan(mode, source, params, rng, baseline=None):
    if mode not in ('A','B','C') or (mode!='C' and not source):
        raise ValueError('A/B 需要源模板，C 从零生成')
    if mode=='C':
        source = None
    old = baseline if baseline is not None else (metrics(source) if source else {})
    initial = dict(a=old.get('a',72),b=old.get('b',18),layers=old.get('layers',4))
    quantity = params.get('quantityMode','combined')
    if quantity not in ('preserveTotal','ordinaryOnly','combined'):
        raise ValueError('未知的总量调整方式')
    w,h = (source.get('width',17),source.get('height',19)) if source else (17,19)
    visible = (_dimension_targets(params,old).get((0,'visible'),0)
               if source and params.get('layerTargets') and _specified(params,'baseArea') else 0)
    grouped = params.get('normalStyle')=='groups' and params.get('groupTiles')
    limits_for_towers=(_base_limit_resolver(source,params,old,_layout_locks(source,params)[1])
                       if _specified(params,'baseArea') else lambda amount=None: None)
    if grouped:
        a,b,layers,count,amount,areas = _plan_groups(mode,source,params,old,initial['layers'],w,h,
                                                    visible,limits_for_towers,quantity,rng)
        total = sum(grouped)+amount
    else:
        if quantity=='preserveTotal' and source:
            choices = _preserved_a_choices(source,params,old)
            a = rng.choice(choices) if len(choices)>1 else choices[0]
            b = old['a']+old['b']-a
            layers = _numeric(params,{'layers':initial['layers']},rng)['layers']
        elif quantity=='ordinaryOnly' and source:
            bounds = _ab_bounds(source,params,old,quantity)
            totals = _ordinary_ratio_totals(params,old,bounds)
            if totals is None:
                min_a,max_a,min_b,max_b = bounds
                a = rng.randrange(min_a,max_a+1,3) if min_a<max_a else min_a
                b = rng.randrange(min_b,max_b+1,3) if min_b<max_b else min_b
            else:
                ab = rng.choice(totals) if len(totals)>1 else totals[0]
                choices = _a_choices(ab,bounds)
                a = rng.choice(choices) if len(choices)>1 else choices[0]
                b = ab-a
            layers = _numeric(params,{'layers':initial['layers']},rng)['layers']
        else:
            settings = _numeric(params,initial,rng)
            a,b,layers = (settings[k] for k in initial)
        if min(a,b)<0 or a%3 or b%3:
            raise ValueError('A 和 B 的张数必须是非负的三的倍数')
        total = a+b+sum(t['tile_id'] not in (A,B) for t in source['tiles']) if source else a+b
        if total<=0 or total%3:
            raise ValueError('模板总张数需为正数且是三的倍数')
        if total>4000:
            raise ValueError('目标牌量超出画板及层数容量')
        check_ordinary = None
        if params.get('normalStyle')=='ring' or _specified(params,'baseArea'):
            def check_ordinary(n):
                height = _resolved_layers(params,layers,n,not source or a+b>total-n)
                normal_layout.check_plan(params,n,height,(),w,h,mode,source)
                _base_options(params,old,n,height,visible,limits_for_towers(total-n))
        count,amount = _tower_budget(source,params,old,total,layers,quantity,rng,check_ordinary=check_ordinary)
    if not 0<=layers<=50:
        raise ValueError('非塔层数需为 0–50')
    ordinary = total-amount
    layers = _resolved_layers(params,layers,ordinary,not source or a+b>amount)
    if ordinary<layers or (layers==0)!=(ordinary==0):
        raise ValueError(f'普通牌 {ordinary} 张与 {layers} 层不兼容')
    if ordinary>layers*((w+1)//2)*((h+1)//2):
        raise ValueError('普通牌数量超过每层可放置的几何上限')
    if not grouped:
        areas = _base_options(params,old,ordinary,layers,visible,limits_for_towers(amount))
    base_area = rng.choice(areas) if len(areas)>1 else areas[0]
    trend = params.get('layerTrend') or 'auto'
    region = _region_setting(params)
    if trend in PROFILES:
        if grouped or params.get('normalStyle')=='ring':
            raise ValueError('环形和分组已有独立分层规则，请切回自动布局或使用原有递增、递减趋势')
        allocate(ordinary,layers,trend,params.get('layerCounts'),base_area)
    elif trend not in ('auto','decrease','increase'):
        raise ValueError('未知的面积趋势')
    shape = params.get('shape') or 'auto'
    preferred = params.get('symmetry') or 'auto'
    direction,center_direction = _tower_directions(params)
    if shape not in ('auto','wide','waist','step','wings') or preferred not in ('auto','both',*SYMMETRIES):
        raise ValueError('未知的外形或对称方式')
    return a,b,layers,count,amount,ordinary,w,h,base_area,trend,region,shape,preferred,direction,center_direction,quantity,old


def _check_movable_budget(total, source_count, locked_count, automatic):
    if locked_count!=source_count or total>locked_count:
        return
    remedy = '增加普通 A/B 张数并预留摆放空间，或更换源模板'
    if locked_count>automatic:
        remedy = '解除普通牌锁定、' + remedy
    raise ValueError(f'{locked_count}/{source_count} 张源牌已固定（{automatic} 张自动保护），无可移动牌。请{remedy}')


def _check_targets(mode,source,params,plan):
    a,b,layers,count,amount,ordinary,w,h,base_area,trend,region,shape,sym,direction,center_direction,quantity,old = plan
    if mode=='C' and any(params.get(k) is not None for k in ('widthDelta','heightDelta','layerTargets','lockedIndices')):
        if params.get('lockedIndices') or params.get('layerTargets') or 'widthDelta' in params or 'heightDelta' in params:
            raise ValueError('相对源模板目标或锁定索引需要来源模板')
    if mode=='A':
        _,highlight_min,reveal_min=_thresholds(params)
        if highlight_min>ordinary+amount+old['highlightCount']:
            raise ValueError('高亮变化目标超过原新高亮位置总数的上限')
        if ('aMinReveal' in params and reveal_min>0 and len(old['revealWaves'])<=1 and
                layers<=1 and amount==count):
            raise ValueError('原新都无后续揭露波次，不能指定正的揭露变化门槛')
    locked,regular,anchors = _layout_locks(source,params)
    if params.get('lockedIndices') and mode!='B':
        raise ValueError('按索引锁定普通牌适用于重排模式 B')
    if regular and params.get('towerOutsideNormal') and _source_towers_locked(source,params):
        fixed_outer = _perimeter_towers(_parts(source)[1],region,w,h)
        reason = _perimeter_error({_point(t) for t in regular},fixed_outer)
        if reason:
            raise ValueError('锁定源牌与沿非塔外圈摆塔冲突：'+reason)
    normal_layout.check_plan(params,ordinary,layers,[_point(t) for t in regular],w,h,mode,source)
    if source:
        _check_movable_budget(ordinary+amount,len(source['tiles']),len(locked),old['protectedTiles'])
        fixed_types = Counter(t['tile_id'] for t in locked)
        if fixed_types[A]>a or fixed_types[B]>b:
            raise ValueError('指定的 A/B 张数少于必须保留的固定或锁定来源牌')
    if layers==1 and ordinary>sum(t['tile_id'] not in (A,B) for t in regular):
        raise ValueError('非塔底层 A/B 需要上层堆叠，请把非塔层数设为至少 2，或调整为全塔')
    _check_locked_height(regular,layers)
    if params.get('lockTowers') and (count!=old.get('towerCount') or amount!=old.get('towerTiles')):
        raise ValueError('锁定源塔与请求的塔数或塔牌张数冲突')
    if isinstance(region,tuple):
        if source and _source_towers_locked(source,params) and not _regional_tower_policy(_parts(source)[1],region,direction,w,h,center_direction):
            raise ValueError('锁定源塔的位置、展开方向或对称方式与所选区域冲突')
        if not ordinary and len(region)==1 and region[0] in HALF_REGIONS:
            raise ValueError('全塔盘面完全位于一个半区时无法使整盘居中')
        if not ordinary and region==('center',) and count==1:
            options = [(x,y,amount,d) for x in {(w-1)//2,w//2} for y in {(h-1)//2,h//2}
                       for d in (range(4) if center_direction is None else (center_direction,))]
            for t in options:
                x0,y0,x1,y1 = _visual((),[t])
                if (abs(x0+x1-w+1)<=1+1e-8 and abs(y0+y1-h+1)<=1+1e-8
                        and all(_inside(_rect(*t,c),w,h) for c in (True,False))):
                    break
            else:
                raise ValueError('全塔盘面的中心单塔按指定层高展开后无法居中，请增加非塔牌或调整塔牌量')
    elif sym=='center' and (count%2 or amount%2):
        raise ValueError('中心对称要求塔数和塔牌总数均为偶数')
    if not isinstance(region,tuple) and count%2 and sym in ('x','y') and direction is not None and _direction(direction,sym)!=direction:
        raise ValueError('奇数塔需要轴上单塔，而指定方向与对称轴冲突')
    if ordinary > layers*56 + sum(not _safe(_xy(t)) and t['z']<layers for t in (source or {}).get('tiles',[])):
        raise ValueError('安全区按同层无碰撞最多容纳 56 张新牌，超出层数容量')
    if not source:
        return
    _check_dimension_goals(params,source,_dimension_targets(params,old),locked,regular,anchors,
                           layers,count,ordinary,base_area)


def _check_dimension_goals(params,source,goals,locked,regular,anchors,layers,count,ordinary,base_area):
    w,h=source.get('width',17),source.get('height',19)
    for (z,k),goal in goals.items():
        if z>=layers:
            raise ValueError(f'非塔第 {z+1} 层已超出目标层数')
        if k in ('width','height'):
            axis = k=='height'
            origin = [t['y' if axis else 'x'] for t in source['tiles']
                      if z<0 or t['z']==z and _xy(t) not in anchors]
            lo,hi = min([2]+origin),max([16 if axis else 14]+origin)
            limit = (h+1 if axis else w+1) if z<0 and count else hi-lo+2
            if not 2<=goal<=limit:
                raise ValueError(f'{k} 目标 {goal} 超出安全区与可保留原始位置的跨度')
            relevant = [_xy(t) for t in (locked if z<0 else regular) if z<0 or t['z']==z]
            if relevant and _span(relevant)[axis]>goal:
                raise ValueError(f'{k} 目标无法容纳锁定牌')
        elif goal<0 or goal>4*(ordinary-layers+1):
            raise ValueError(f'第 {z+1} 层可见面积 {goal} 超出可用牌量')
        elif z==layers-1 and (goal<=0 or goal%4):
            raise ValueError('非塔顶层可见面积必须是 4 的正倍数')
        elif z==layers-1 and params.get('normalStyle')=='ring' and params.get('symmetry') in ('center','both') and goal%8:
            raise ValueError('中心对称空心环的非塔顶层成对铺牌，顶层可见面积须为 8 的倍数')
    if base_area is not None and (0,'visible') in goals and goals[0,'visible']>base_area:
        raise ValueError('底层可见面积不能超过底座铺牌面积')


def _minimum_group_total(params,source,original,defaults,dynamic_tiles):
    # Lower bound across random quantities. Losing correlation is safe here:
    # a batch may be blocked only when even the smallest ordinary budget fails.
    if source and params.get('quantityMode')=='preserveTotal':
        total=original['count']
    else:
        specials=original.get('count',0)-original.get('a',0)-original.get('b',0)
        total=specials+sum(_number_options(params,key,defaults[key])[0] for key in ('a','b'))
    upper=total
    if _specified(params,'towerCount') and _number_options(params,'towerCount',defaults['towerCount'])[-1]==0:
        return total
    if source and (_source_towers_locked(source,params) or params.get('quantityMode')=='ordinaryOnly'):
        upper=min(upper,original['towerTiles'])
    if _specified(params,'towerTiles') and not dynamic_tiles:
        upper=min(upper,_number_options(params,'towerTiles',defaults['towerTiles'])[-1])
    if _specified(params,'towerRatio'):
        rule=params.get('rules',{}).get('towerRatio',{})
        if source and rule.get('mode')=='keep' and params.get('towerRatio') is None:
            amount=(2*total*original['towerTiles']+original['count'])//(2*original['count'])
        else:
            percent=_number_options(params,'towerRatio',defaults['towerRatio'])[-1]
            amount=(total*percent+50)//100
        upper=min(upper,amount)
    interval=_tower_ratio_interval(params)
    if total>0 and isinstance(interval,(tuple,list)) and len(interval)==2:
        high=interval[1]
        if type(high) in (float,int) and 0<high<=100.000001:
            upper=next(n for n in range(upper,-1,-1) if 100*n/total<high)
    return total-upper


def _check_layout_domain(source,params,old,defaults,dynamic_tiles):
    """Reject a layout request only when even the relaxed bounds fail at every possible height."""
    grouped=params.get('normalStyle')=='groups' and params.get('groupTiles')
    goals=_dimension_targets(params,old) if source else {}
    ring=params.get('normalStyle')=='ring'
    locked,regular,anchors=_layout_locks(source,params)
    explicit_base=_specified(params,'baseArea')
    base_rule=params.get('rules',{}).get('baseArea',{}).get('mode')
    stable_base=(params.get('baseArea') is not None or base_rule in ('fixed','range','random')
                 or old.get('layerAreas',{}).get('0') is not None)
    constrained_base=explicit_base and stable_base
    if not (goals or regular or ring or constrained_base and not grouped):
        return

    counts=(_number_options(params,'towerCount',defaults['towerCount'])
            if _specified(params,'towerCount') else range(17))
    if source and _source_towers_locked(source,params):
        counts=(old['towerCount'],)
    if grouped:
        min_normal=max_normal=sum(grouped)
    else:
        if source and params.get('quantityMode')=='preserveTotal':
            total_max=old['count']
        else:
            specials=old.get('count',0)-old.get('a',0)-old.get('b',0)
            total_max=specials+sum(_number_options(params,k,defaults[k])[-1] for k in ('a','b'))
        tower_min=min(c*_min_tower_height(c) for c in counts)
        if _specified(params,'towerTiles') and not dynamic_tiles:
            tower_min=max(tower_min,_number_options(params,'towerTiles',defaults['towerTiles'])[0])
        if source and (_source_towers_locked(source,params) or params.get('quantityMode')=='ordinaryOnly'):
            tower_min=max(tower_min,old['towerTiles'])
        # For a fixed percentage, total minus rounded tower tiles is
        # nondecreasing. Its maximum uses the largest total and lowest ratio.
        capped_total=min(4000,total_max)
        if _specified(params,'towerRatio'):
            tower_min=max(tower_min,min(_ratio_amounts(params,capped_total,old,source)))
        interval=_tower_ratio_interval(params)
        if capped_total>0 and isinstance(interval,(tuple,list)) and len(interval)==2:
            low=interval[0]
            if type(low) in (float,int) and 0<low<=100:
                tower_min=max(tower_min,next(n for n in range(capped_total+1) if 100*n/capped_total>=low))
        max_normal=capped_total-tower_min
        min_normal=_minimum_group_total(params,source,old,defaults,dynamic_tiles)
    areas=_number_options(params,'baseArea',defaults['baseArea']) if constrained_base else None
    capacity=_base_limit_resolver(source,params,old,regular)() if areas is not None else None
    heights=_number_options(params,'layers',defaults['layers'])
    if not _specified(params,'layers'):
        lowest=_resolved_layers(params,heights[0],max(0,min_normal),False)
        highest=_resolved_layers(params,heights[-1],max(0,max_normal),True)
        heights=range(lowest,highest+1)
    if ring:
        sym=params.get('symmetry','auto')
        maximum=normal_layout.ring_total_ceiling(sym,min_normal,max_normal)
        if sym in ('center','both'):
            fixed_total=(source and params.get('quantityMode')=='preserveTotal'
                         or all(len(_number_options(params,k,defaults[k]))==1 for k in ('a','b')))
            if fixed_total:
                if not 0<total_max<=4000:
                    raise ValueError('模板总张数须在 1–4000 张以内')
                if isinstance(_region_setting(params),tuple):
                    # The tower model has its own axes. Intersect its actual budgets
                    # with the ring parity; an independent single stack can take an odd total.
                    def even_ring(ordinary):
                        if ordinary%2:
                            raise ValueError(f'中心对称空心环需要偶数张非塔牌，{total_max} 张总量与所选区域的可用塔牌张数冲突')
                    _tower_budget(source,params,old,total_max,2,params.get('quantityMode','combined'),
                                  random.Random(0),check_ordinary=even_ring)
                else:
                    normal_layout.ring_total_ceiling(sym,total_max,total_max)
    last='环形或分组非塔造型至少需要两层非塔牌'
    for height in heights:
        if normal_layout.explicit(params) and height<2:
            continue
        try:
            _check_locked_height(regular,height)
            options=areas
            trend=params.get('layerTrend')
            if ring:
                normal_layout.check_plan(params,maximum,height,(),
                                         (source or {}).get('width',17),(source or {}).get('height',19))
            if options is not None and not grouped:
                options=_affordable_bases(options,min_normal,max_normal,height,goals.get((0,'visible'),0),capacity)
                if ring:
                    options=normal_layout.ring_base_options(options,sym,height,maximum)
                elif params.get('normalStyle')=='groups':
                    options=normal_layout.group_base_options(params,options,(height,),max_normal)
                options=normal_layout.trend_base_options(options,trend,height,min_normal,max_normal)
                options=_coverable_bases(options,max_normal,height,old)
            if source and goals:
                _check_dimension_goals(params,source,goals,locked,regular,anchors,height,max(counts),
                                       max_normal,max(options) if options else None)
            return
        except ValueError as exc:
            last=str(exc)
    raise ValueError(last)


def structure_targets(source, params):
    current = Counter(t['tile_id'] for t in source['tiles'] if t['tile_id'] in STRUCTURES)
    if params['structureMode']=='shuffle':
        return current
    if params['structureMode']!='custom':
        raise ValueError('请选择结构块处理方式')
    groups = params.get('structureGroups')
    values = groups.replace('，', ',').split(',') if isinstance(groups, str) else []
    if len(values) not in (1, len(STRUCTURES)) or any(
        not v.strip().isdecimal() or len(v.strip()) > 4 for v in values
    ):
        raise ValueError('请填写统一组数，或按 C 到 N 顺序用逗号分隔 12 个非负整数组数')
    if len(values) == 1:
        values *= len(STRUCTURES)
    return Counter({k:int(v)*3 for k,v in zip(STRUCTURES, values)})


def structure_budget(targets, current, a, b):
    # Spend whole groups of A first, then B. Return surplus to A.
    difference = sum(targets.values())-current
    if difference%3 or difference>a+b:
        raise ValueError('结构块组数与可用 A/B 张数冲突，请调整组数')
    return a-min(difference,a), b-max(0,difference-a)


def assign_structures(board, source, params, seed):
    targets = structure_targets(source,params)
    rng = random.Random(seed)
    locked = set(params.get('lockedIndices',[]))
    anchors = {_xy(h) for h in board['towers']}
    available = {k:[] for k in (A,B,*STRUCTURES)}
    for t in board['tiles']:
        k = t['tile_id']
        if k not in available:
            continue
        if t.get('protected') or t.get('index') in locked or _xy(t) in anchors:
            if k in targets:
                targets[k] -= 1
            elif k in STRUCTURES:
                raise ValueError('塔内或带特殊属性的结构块需保留')
        else:
            available[k].append(t)
    if any(n<0 for n in targets.values()):
        raise ValueError('指定组数少于必须保留的结构块')
    pool = [t for k in STRUCTURES for t in available[k]]
    difference = sum(targets.values())-len(pool)
    for k in (A,B):
        choices = available[k]
        amount = min(max(difference,0),len(choices)//3*3)
        if amount:
            rng.shuffle(choices)
        pool.extend(choices[:amount])
        del choices[:amount]
        difference -= amount
    if difference>0:
        raise ValueError('可调整的非塔 A/B 牌不足，请减少结构块组数或解除锁定')
    # Only exchange faces at the old and new structure positions.
    # All other A/B assignments keep their original location.
    types = list(targets.elements())
    rng.shuffle(types)
    positions = pool + available[A] + available[B]
    selected = rng.sample(range(len(positions)),len(types))
    changes = {i:kind for i,kind in zip(selected,types)}
    displaced = [positions[i]['tile_id'] for i in selected if i>=len(pool)]
    displaced.extend([A]*(-difference))
    for i in range(len(pool)):
        if i not in changes:
            changes[i] = displaced.pop()
    for i,kind in changes.items():
        tile = positions[i]
        if tile['tile_id']!=kind:
            tile['previousType'] = tile['tile_id']
            tile['tile_id'] = kind
    board.pop('_metrics',None)


def preflight(mode,source,params,estimate=None):
    if not isinstance(params,dict) or 'structureMode' not in params:
        return _preflight(mode,source,params,estimate)
    if mode not in ('A','B') or not source:
        return ['结构块配置需要原模板']
    plan = estimate if estimate is not None else {}
    errors = _preflight(mode,source,params,plan)
    if errors or 'skip' in plan:
        return errors
    try:
        targets = structure_targets(source,params)
        current = sum(t['tile_id'] in STRUCTURES for t in source['tiles'])
        if 'a' in plan:
            plan['a'],plan['b'] = structure_budget(targets,current,plan['a'],plan['b'])
            plan['structureCount'] = sum(targets.values())
        return []
    except ValueError as exc:
        return [str(exc)]


def _preflight(mode,source,params,estimate=None):
    """Report certain contradictions without running randomized geometry search."""
    try:
        if not isinstance(params,dict) or not isinstance(params.get('rules',{}),dict):
            raise ValueError('生成参数必须为对象')
        if 'remodel' in params:
            import remodel
            r = remodel.options(mode,source,params)
            if mode=='A':
                try:
                    plan = remodel.preview(source,r)
                except remodel.Satisfied as exc:
                    if estimate is None:
                        return [str(exc)]
                    estimate['skip'] = str(exc)
                    return []
                if estimate is not None:
                    estimate.update(plan)
                return []
            params = remodel.rebuild(source,params)
        if not isinstance(params.get('layerTargets',[]),list) or any(
                not isinstance(t,dict) for t in params.get('layerTargets',[])):
            raise ValueError('逐层目标需要层号与相对目标数组')
        _locked_source(source,params)
        trend=params.get('layerTrend') or 'auto'
        if trend not in ('auto','decrease','increase',*PROFILES):
            raise ValueError('未知的面积趋势')
        if trend in PROFILES and params.get('normalStyle') in ('groups','ring'):
            raise ValueError('环形和分组已有独立分层规则，请切回自动布局或使用原有递增、递减趋势')
        if trend=='custom':
            values=params.get('layerCounts')
            if not isinstance(values,list) or not values or len(values)!=params.get('layers'):
                raise ValueError('自定义分布需要指定非塔层数，并按层填写张数或留空')
            if any(n is not None and (type(n) is not int or not 1<=n<=4000) for n in values):
                raise ValueError('每层张数须为正整数，留空自动分配')
        elif 'layerCounts' in params:
            raise ValueError('逐层张数仅用于自定义分布')
        _thresholds(params)
        normal_layout.check_options(params)
        original = metrics(source) if source else {}
        if source:
            _dimension_targets(params,original)
            if _source_towers_locked(source,params):
                reason = _tower_depth_error(_parts(source)[1])
                if reason:
                    raise ValueError('源塔已锁定，'+reason+'；请调整锁定或更换来源')
        defaults={'a':original.get('a',72),'b':original.get('b',18),'layers':original.get('layers',4),
                  'towerCount':original.get('towerCount',2),'towerRatio':round(original.get('towerRatio',20)),
                  'towerTiles':original.get('towerTiles',18),'baseArea':original.get('layerAreas',{}).get('0',72)}
        # With no source the default tower budget is 20% of the resolved
        # A+B total. Relative tower-tile rules get resolved inside each plan.
        tile_rule = params.get('rules',{}).get('towerTiles',{})
        dynamic_tiles = (not source and params.get('towerTiles') is None and isinstance(tile_rule,dict)
                         and tile_rule.get('mode') in ('keep','increase','decrease'))
        varying={}
        for key,r in params.get('rules',{}).items():
            if not isinstance(r,dict) or key not in defaults:
                raise ValueError('数量规则或字段无效')
            # Resolve the full base domain after ordinary count and layers are
            # known. Relative rules use the same baseline as generation.
            if key=='baseArea':
                if r.get('mode') not in ('increase','decrease','keep') or original.get('layerAreas',{}).get('0') is not None:
                    _number_options(params,key,defaults[key])
                continue
            if key=='towerTiles' and dynamic_tiles:
                continue
            options = _number_options(params,key,defaults[key])
            if len(options)>1:
                varying[key]=options
        if source and params.get('quantityMode')=='preserveTotal':
            choices = _preserved_a_choices(source,params,original)
            varying.pop('a',None)
            varying.pop('b',None)
            if len(choices)>1:
                # With a fixed total B is fully determined by A.
                varying['a']=choices
        splits = [{}]
        if original and params.get('quantityMode')=='ordinaryOnly':
            bounds = _ab_bounds(source,params,original,'ordinaryOnly')
            totals = _ordinary_ratio_totals(params,original,bounds)
            if totals is None:
                min_a,max_a,min_b,max_b = bounds
                for key,low,high in (('a',min_a,max_a),('b',min_b,max_b)):
                    if key in varying:
                        varying[key] = range(low,high+1,3)
            else:
                # Quantities in a split already cover every locked tile. Geometry
                # depends on their sum, so one such split per total is sufficient.
                splits = []
                for ab in totals:
                    a = _a_choices(ab,bounds)[0]
                    splits.append({'a':a,'b':ab-a})
                for key in ('a','b','towerRatio','towerTiles'):
                    varying.pop(key,None)
        region = _region_setting(params)
        direction,center_direction = _tower_directions(params)
        if isinstance(region,tuple):
            w,h = (source.get('width',17),source.get('height',19)) if source else (17,19)
            if not _tower_models(region,w,h,1):
                raise ValueError('所选塔位置缺少镜像或中心对称伙伴，请补选对应位置')
            count_options = (_number_options(params,'towerCount',defaults['towerCount'])
                             if _specified(params,'towerCount') else range(17))
            if max(count_options)<len(region):
                raise ValueError(f'选中 {len(region)} 个塔位置，每个位置至少一座塔，当前最多 {max(count_options)} 座')
            if source and _source_towers_locked(source,params) and not _regional_tower_policy(
                    _parts(source)[1],region,direction,w,h,center_direction):
                raise ValueError('锁定源塔的位置、展开方向或对称方式与所选区域冲突')
        elif params.get('symmetry')=='center':
            for key in ('towerCount','towerTiles'):
                candidates=varying.get(key,[params.get(key)] if key in params else [])
                if candidates and not any(v%2==0 for v in candidates):
                    raise ValueError(f'中心对称要求 {key} 可取偶数')
        # Exhaust short domains exactly. For a huge combination do not classify
        # an arbitrarily sampled failure as a proof that every value is invalid.
        limits={'a':(0,4000,3),'b':(0,4000,3),'layers':(0,50,1),'towerCount':(0,16,1),
                'towerTiles':(0,4000,1),'towerRatio':(0,100,1),'baseArea':(4,16000,4)}
        for key,(low,high,step) in limits.items():
            value=params.get(key)
            if value is not None and (type(value) is not int or not low<=value<=high or value%step):
                raise ValueError(f'{key} 超出范围或不能按 {step} 成组')
        heads = _protected_heads(source)
        if heads:
            counts = (_number_options(params,'towerCount',defaults['towerCount'])
                      if _specified(params,'towerCount') else range(17))
            minimum = min((c*_min_tower_height(c) for c in counts if c>=len(heads)),default=None)
            if minimum is None:
                raise ValueError(f'来源有 {len(heads)} 座含扩展字段的塔头，不能删除或减少到目标塔数')
            if isinstance(region,tuple) and any(_region_coverage(x,y,region,w,h)<0 for x,y,d in heads):
                raise ValueError('来源含扩展字段的塔头必须原位保留，与所选塔位置冲突')
            head_amounts = _tower_amount_masks(counts,heads,source,params,region,direction,center_direction)
            if isinstance(region,tuple):
                count_options = head_amounts
            max_total = (original['count'] if params.get('quantityMode')=='preserveTotal' else
                         min(4000,original['count']-original['a']-original['b']+
                             sum(_number_options(params,k,defaults[k])[-1] for k in ('a','b'))))
            max_amount = (_number_options(params,'towerTiles',defaults['towerTiles'])[-1]
                          if _specified(params,'towerTiles') else max_total)
            if _specified(params,'towerRatio'):
                max_amount = min(max_amount,max(_ratio_amounts(params,max_total,original,source)))
            interval = params.get('towerRatioRange')
            upper = params.get('towerRatioMax')
            if upper is None and 'towerRatioMin' not in params and isinstance(interval,(tuple,list)) and len(interval)==2:
                upper = interval[1]
            if max_amount<minimum or type(upper) in (float,int) and minimum*100>=max_total*upper:
                raise ValueError('来源含扩展字段的塔头必须原位保留，所选塔牌量或占比不足')
        # These tower bounds hold for every draw of unrelated random quantities.
        if _specified(params,'towerTiles') and not dynamic_tiles:
            amounts = _number_options(params,'towerTiles',defaults['towerTiles'])
            counts = (_number_options(params,'towerCount',defaults['towerCount'])
                      if _specified(params,'towerCount') else range(17))
            if heads:
                counts = head_amounts
                maximum = max(0,max(mask.bit_length()-1 for mask in head_amounts.values()))
                if amounts[0]>maximum:
                    raise ValueError(f'保留含扩展字段塔头的位置和方向并避开塔间重叠后，指定区域最多可容 {maximum} 张塔牌')
                if not any(mask >> n & 1 for mask in head_amounts.values() for n in amounts):
                    raise ValueError('含扩展字段塔头的等高镜像组无法在可用层高内分配指定张数')
            elif max(counts)>0 and amounts[0]>max(counts)*_tower_height_bound(params,source,max(counts)==1):
                raise ValueError('所需塔牌超过画布展开容量，请增加塔数或减少塔牌')
            if not any((0 in amounts if c==0 else amounts[-1]>=c*_min_tower_height(c)) for c in counts):
                if len(counts)==1:
                    c = counts[0]
                    if not c:
                        raise ValueError('0 座塔无法承载目标塔牌')
                    raise ValueError(f'{c} 座塔每座至少 {_min_tower_height(c)} 层，与指定塔张数冲突')
                raise ValueError('指定的塔张数与可选塔数对应的最低层高冲突')
        if varying and params.get('normalStyle')=='groups':
            max_layers=_number_options(params,'layers',defaults['layers'])[-1]
            if not _specified(params,'layers'):
                max_layers=max(2,max_layers)
            w,h=(source.get('width',17),source.get('height',19)) if source else (17,19)
            minimum=_minimum_group_total(params,source,original,defaults,dynamic_tiles)
            normal_layout.check_group_capacity(params,max_layers,w,h,mode,source,minimum)
        if varying or len(splits)>1:
            _check_layout_domain(source,params,original,defaults,dynamic_tiles)
        if len(splits)*math.prod(len(v) for v in varying.values())>128:
            if heads:
                _check_protected_ratio_domain(head_amounts,source,params,original)
            if params.get('normalStyle')=='groups' and params.get('groupTiles'):
                _plan(mode,source,params,random.Random(0),original)
            if isinstance(region,tuple):
                counts = [c for c in count_options if c>=len(region)]
                fixed_amounts = (_number_options(params,'towerTiles',defaults['towerTiles'])
                                 if _specified(params,'towerTiles') and not dynamic_tiles else None)
                def compatible(c):
                    if not c:
                        return fixed_amounts is None or 0 in fixed_amounts
                    if heads:
                        return bool(head_amounts[c]) if fixed_amounts is None else any(
                            head_amounts[c] >> n & 1 for n in fixed_amounts)
                    extra = range(4)
                    if fixed_amounts is not None:
                        minimum = c*_min_tower_height(c)
                        maximum = c*_tower_height_bound(params,source,c==1)
                        extra = {(n-minimum)%4 for n in fixed_amounts if minimum<=n<=maximum}
                    return any(_regional_packs(region,c,rem,w,h,direction,center_direction) for rem in extra)
                if not any(compatible(c) for c in counts):
                    raise ValueError('塔数、塔牌张数与所选区域的等高对称组或展开方向不兼容')
            if source and mode!='C':
                selected = _locked_source(source,params)
                locked_count = original['protectedTiles'] + sum(not _is_protected(t) for t in selected.values())
                max_total = original['count']
                if splits[0]:
                    max_total += sum(splits[-1].values())-original['a']-original['b']
                elif params.get('quantityMode')!='preserveTotal':
                    max_total -= original['a'] + original['b']
                    for key in ('a','b'):
                        max_total += (varying[key][-1] if key in varying else
                                      _numeric(params,{key:defaults[key]},random.Random(0))[key])
                _check_movable_budget(max_total,original['count'],locked_count,original['protectedTiles'])
            return []
        outcomes=product(splits,*varying.values())
        last='目标参数不兼容'
        for split,*values in outcomes:
            candidate={**params,**split,**dict(zip(varying,values))}
            plan=None
            try:
                plan=_plan(mode,source,candidate,random.Random(0),original)
                _check_targets(mode,source,candidate,plan)
                if estimate is not None and mode=='B':
                    estimate.update(total=plan[4]+plan[5],tower=plan[4],a=plan[0],b=plan[1])
                return []
            except ValueError as exc:
                last=str(exc)
                # Ratio intervals can admit other tower allocations. Retry
                # their exact integer counts before declaring the branch empty.
                if (not _specified(candidate,'towerTiles') and not _specified(candidate,'towerRatio') and
                        not (candidate.get('normalStyle')=='groups' and candidate.get('groupTiles')) and
                        any(k in candidate for k in ('towerRatioRange','towerRatioMin','towerRatioMax'))
                        and plan is not None):
                    total=plan[4]+plan[5]
                    for amount in range(total+1):
                        exact={**candidate,'towerTiles':amount}
                        try:
                            option=_plan(mode,source,exact,random.Random(0),original)
                            _check_targets(mode,source,exact,option)
                            return []
                        except ValueError:
                            continue
        return [last]
    except (ValueError,TypeError,KeyError,OverflowError) as exc:
        return [str(exc)]


def generate(mode, source, params, seed, checkpoint=None):
    board = _generate(mode,source,params,seed,checkpoint)
    if 'structureMode' in params:
        assign_structures(board,source,params,seed)
    return board


def _generate(mode, source, params, seed, checkpoint=None):
    if mode=='C':
        source=None
    rng = random.Random(seed)
    if 'remodel' in params:
        import remodel
        r = remodel.options(mode,source,params)
        if mode=='A':
            return remodel.generate(source,r,seed,checkpoint,params.get('_variant',0))
        params = remodel.rebuild(source,params,rng)
    local = mode=='A'
    plan = _plan(mode,source,params,rng)
    _check_targets(mode,source,params,plan)
    a,b,layers,count,amount,ordinary,w,h,base_area,trend,region,shape,preferred,direction,center_direction,quantity,old = plan
    old_n,old_t = _parts(source) if source else (set(),[])
    old_l = defaultdict(set)
    for x,y,z in old_n:
        old_l[z].add((x,y))
    locked_index = _locked_source(source,params)
    locked = ({_point(t) for t in source['tiles'] if _is_protected(t)} if source else set())
    locked |= {_point(t) for t in locked_index.values()}
    goals = _dimension_targets(params,old) if source else {}
    lock_n = locked & old_n
    special = {_point(t) for t in (source or {}).get('tiles',()) if t['tile_id'] not in (A,B)}
    independent = isinstance(region,tuple)
    if independent:
        old_axes = _axes(old_n,[]) if old_n else (w-1,h-1)
        old_syms = _normal_symmetries(old_n) if source else ()
    else:
        old_axes = _axes(old_n,old_t) if source else (w-1,h-1)
        old_syms = _symmetries(old_n,old_t) if source else []
    # Historical locked members keep their tower membership and topology.
    old_anchors = {t[:2] for t in old_t}
    locked_towers = {p[:2] for p in locked if p[:2] in old_anchors}
    heads = _protected_heads(source)
    last = '搜索预算内没有找到合法方案'
    changed_local_towers = local and (count!=len(old_t) or amount!=old['towerTiles'])
    tries = 40 if goals else 28
    if params.get('towerOutsideNormal'):
        # Each tower arrangement leaves a different interior for the ordinary layers.
        tries *= 2
    syms = [preferred] if preferred!='auto' else list(SYMMETRIES)
    if not independent:
        syms = _common_axes(params,count,amount,direction)
    if not syms:
        raise ValueError('指定的中心对称与塔数或塔牌张数奇偶性冲突')
    if preferred=='auto' and normal_layout.explicit(params):
        eligible=[]
        for axis in syms:
            try:
                if params['normalStyle']=='ring':
                    normal_layout.check_ring_base(base_area,axis,ordinary,layers,trend)
                elif base_area is not None:
                    normal_layout.group_base_options(dict(params,symmetry=axis),(base_area,),(layers,),ordinary)
                eligible.append(axis)
            except ValueError as exc:
                last=str(exc)
        if not eligible:
            raise ValueError(last)
        syms=eligible
    center_options=()
    if region==('center',) and count==1 and base_area is not None:
        capacities=_center_base_capacities(source,w,h,direction,center_direction,amount)
        permitted=tuple(d for d,capacity in capacities.items() if 4*capacity>=base_area)
        if not permitted:
            raise ValueError('中心塔展开后，单层可用位置不足以容纳目标底座')
        if len(permitted)<len(capacities):
            center_options=permitted
    for attempt in range(tries):
        if checkpoint:
            checkpoint()
        sym = rng.choice([s for s in syms if s in old_syms] or syms) if local else rng.choice(syms)
        axes = old_axes if local or ((locked or heads) and _matches_axis(sym,old_syms)) else (w-1,h-1)
        if goals and not locked and not heads and not local and not params.get('lockTowers'):
            axes=list(axes)
            for i,k in enumerate(('width','height')):
                aimed=[v for (z,field),v in goals.items() if field==k]
                if aimed and (axes[i]-aimed[0])%2:
                    axes[i]+=rng.choice((-1,1))
            axes=tuple(axes)
        try:
            preserve_towers = (source and (local or locked_towers or params.get('lockTowers'))
                               and not _tower_depth_error(old_t)
                               and count==len(old_t) and amount==sum(t[2] for t in old_t)
                               and (_regional_tower_policy(old_t,region,direction,w,h,center_direction) if independent
                                    else _tower_policy(old_t,axes,sym,direction,region,w,h)))
            if preserve_towers:
                towers = list(old_t)
            else:
                if locked_towers or params.get('lockTowers'):
                    raise ValueError('塔锁定与目标塔数、塔张数或方向冲突')
                obstacles = {p[:2] for p in lock_n}
                if independent:
                    heading=rng.choice(center_options) if center_options else center_direction
                    towers = _regional_layout(count,amount,region,w,h,rng,direction,obstacles,not ordinary,
                                               heading,params.get('towerOutsideNormal',False),heads)
                elif heads:
                    towers = _regional_layout(count,amount,(),w,h,rng,direction,obstacles,not ordinary,
                                               direction,heads=heads,models=[(axes,sym)])
                else:
                    towers = _tower_layout(count,amount,axes,sym,w,h,rng,direction,obstacles,region)
            if towers and base_area is not None:
                capacity=normal_layout.base_capacity(source,(tuple(towers),))
                if 4*capacity<base_area:
                    raise ValueError(f'塔展开后，单层可用位置最多容纳 {capacity} 张底牌')
            rects = _tower_rects(towers)
            available = {(x,y) for x in range(w) for y in range(h) if _safe((x,y)) and _clear_normal(x,y,rects)}
            # Old off-margin footprints may remain only at the same Z, with
            # the same source identity and ownership. Never use them as new slots.
            legacy = {(x,y,z) for x,y,z in old_n if not _safe((x,y)) and _clear_normal(x,y,rects)}
            if params.get('towerOutsideNormal') and attempt%3!=2:
                # Construct outward-facing arrangements first. Also allow concave
                # or shifted source layouts to find a different separating axis.
                outer = _perimeter_towers(towers,region,w,h)
                inward = _inward_slots(available|{p[:2] for p in legacy},outer,w,h)
                if all(p[:2] in inward for p in lock_n):
                    available &= inward
                    legacy = {p for p in legacy if p[:2] in inward}
            global_window=_span_window(axes,goals,-1,rng)
            if goals and any(not _in_window(t[:2],global_window) for t in towers):
                raise ValueError('塔坐标超出目标整体宽高')
            available={p for p in available if _in_window(p,global_window)}
            legacy={p for p in legacy if _in_window(p[:2],global_window)}
            # Use a fixed common template-centered symmetry for all ordinary levels.
            planned_normal = normal_layout.explicit(params)
            if planned_normal:
                normal = normal_layout.generate(params,ordinary,layers,axes,sym,available,legacy,lock_n,
                                                old_l,base_area,trend,goals,rng,special)
            elif local and layers==len(old_l) and ordinary==len(old_n) and _matches_axis(sym,old_syms) and attempt%3!=2 and base_area is None and trend=='auto' and shape=='auto':
                normal = old_n
            else:
                floor_count = layers
                compact = trend not in PROFILES and params.get('towerOutsideNormal') and base_area is None and not local and attempt%3!=2
                if compact:
                    phase_counts = Counter((x%2,y%2) for x,y in available)
                    if mode=='C' and not _specified(params,'layers') and attempt>=tries//2:
                        # The alternate lattice on the next level also needs
                        # room. Auto layers may use the remaining vertical space.
                        phases = sorted(phase_counts.values(),reverse=True)
                        if len(phases)>1:
                            floor_count = min(50, max(layers, math.ceil(ordinary/phases[1])))
                budgets = allocate(ordinary,layers,trend,params.get("layerCounts"),base_area) if trend in PROFILES else _budgets(ordinary,floor_count,{z:len(g) for z,g in old_l.items()},local,rng,base_area,trend)
                if compact and max(budgets)>max(phase_counts.values(),default=0):
                    budgets = [(ordinary+i)//floor_count for i in range(floor_count)]
                    if trend!='increase':
                        budgets.reverse()
                _target_budgets(budgets,goals,base_area,trend)
                if sym=='center':
                    # An odd layer consumes its fixed center. Adjacent odd layers
                    # would place two identical centers directly on top.
                    if any(budgets[i]%2 and budgets[i-1]%2 for i in range(1,len(budgets))):
                        continue
                normal = set()
                previous = set()
                required = _required_support(lock_n,available|{p[:2] for p in legacy},old_l,axes,sym,rng) if lock_n else {}
                for z in sorted(required):
                    if z>=len(budgets):
                        raise ValueError('非塔层数低于锁定牌所在层')
                    while budgets[z]<len(required[z]):
                        if base_area is not None and z==0:
                            raise ValueError('底座面积低于锁定牌所需面积')
                        donors = [i for i in range(layers) if i!=z and (i or base_area is None)
                                  and budgets[i]>max(1,len(required.get(i,())))]
                        if not donors or trend!='auto':
                            raise ValueError('分层预算无法承接全部锁定牌')
                        source_layer = max(donors,key=lambda i:budgets[i]-len(required.get(i,())))
                        budgets[source_layer]-=1
                        budgets[z]+=1
                if sym=='both':
                    if trend=='auto' and not goals:
                        _balance_dual_floors(budgets,required,base_area,rng)
                    if any(a%2 and b%2 for a,b in zip(budgets,budgets[1:])):
                        raise ValueError('双轴对称相邻层不能同时为奇数张，中心牌会重叠')
                actual_shape = rng.choice(('wide','waist','step','wings','oval')) if shape=='auto' else shape
                stretch = rng.uniform(.65,1.5)
                for z,wanted in enumerate(budgets):
                    fixed = required.get(z,set())
                    floor_slots = available | {p[:2] for p in legacy if p[2]==z}
                    if goals:
                        window=_span_window(axes,goals,z,rng)
                        floor_slots={p for p in floor_slots if _in_window(p,window)}
                    layer = _choose_layer(z,wanted,axes,sym,actual_shape,stretch,rng,floor_slots,previous,
                                          old_l.get(z,set()),fixed,local)
                    normal.update((x,y,z) for x,y in layer)
                    previous = layer
            # Reallocating many tower tiles already changes the outline and
            # reveal order. Try the rebuilt floors before displacing more of
            # the source positions needed by local-mode retention.
            if not planned_normal:
                if local and (not changed_local_towers or attempt%2==0):
                    normal = _mutate_local(normal,towers,axes,sym,available,locked,rng)
                normal = _stack_base(normal,axes,sym,available,locked,special,rng)
                if goals:
                    normal=_tune_goals(normal,towers,goals,available,legacy,axes,sym,locked,rng,checkpoint)
                if (local or locked or heads or params.get('lockTowers')) and normal and base_area is None and trend=='auto':
                    normal = _center_by_local_move(normal,towers,axes,sym,available,locked,w,h,rng)
                normal = _stack_base(normal,axes,sym,available,locked,special,rng)
            off_margin = any(not _safe(p[:2]) for p in normal)
            if independent:
                normal,towers = _center_with_regions(normal,towers,w,h,region,direction,lock_n or off_margin,
                                                     locked_towers or heads or params.get('lockTowers'),center_direction)
                if not _matches_axis(sym,_normal_symmetries(normal)) or not _regional_tower_policy(towers,region,direction,w,h,center_direction):
                    raise ValueError('居中后的非塔对称或塔位置、选区覆盖、展开方向与目标不兼容')
            else:
                normal,towers = _center(normal,towers,w,h,locked or heads or params.get('lockTowers') or off_margin)
                if not _matches_axis(sym,_symmetries(normal,towers)):
                    raise ValueError('成组排布与轴或塔方向不兼容')
                if not _tower_policy(towers,_axes(normal,towers),sym,direction,region,w,h):
                    raise ValueError('居中后的塔组无法满足指定半区与方向')
            board = _assign(normal,towers,source,a,b,rng,w,h,quantity=='ordinaryOnly' and bool(source),locked_index)
            measured = metrics(board,source)
            errors = validate_candidate(mode,board,source,measured,params)
            if not errors:
                board['_metrics'] = measured
                return board
            last = errors[0]
        except ValueError as exc:
            last = str(exc)
    raise ValueError(last)
