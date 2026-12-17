"""Explicit non-tower layouts on the editor's half-tile anchor grid."""
from collections import Counter
from functools import lru_cache
from heapq import heapify, heappop, heappush
from itertools import product
from math import ceil, floor, hypot

import engine as geom


EDGES = ((0, 1), (0, -1), (1, 0), (-1, 0))
GROUP_INSETS = (0, .5, 1)
COMPACT_RING_BASE = ((-2,0),(2,0),(0,-2),(0,2))
MIN_RING_BASE_AREA = 4 * len(COMPACT_RING_BASE)


def explicit(params):
    return params.get('normalStyle') in ('ring', 'groups')


def trend_base_options(areas, trend, layers, min_total, max_total):
    """A monotone layout bounds the ordinary tile count by its bottom floor times its height."""
    if trend == 'increase':
        viable = [area for area in areas if area // 4 * layers <= max_total]
        if not viable:
            required = min(areas) // 4 * layers
            raise ValueError(f'按逐层递增趋势，{layers} 层至少需要 {required} 张非塔牌，当前最多 {max_total} 张')
        return viable
    if trend == 'decrease':
        viable = [area for area in areas if area // 4 * layers >= min_total]
        if not viable:
            capacity = max(areas) // 4 * layers
            raise ValueError(f'按逐层递减趋势，{layers} 层最多可放 {capacity} 张非塔牌，当前至少 {min_total} 张')
        return viable
    return areas


def ring_total_ceiling(symmetry, minimum, maximum):
    if symmetry in ('center','both'):
        maximum -= maximum % 2
        if maximum < minimum:
            raise ValueError('中心对称的环形必须有偶数张非塔牌')
    return maximum


def ring_base_options(areas, symmetry, layers=None, total=None, trend='auto'):
    """Keep bottom areas compatible with hollow-ring symmetry and layer budgets."""
    centered = symmetry in ('center','both')
    per_floor = 2 if centered else 1
    step = 4 * per_floor
    name = '中心对称环形' if centered else '当前环形'
    options = [area for area in areas if area >= MIN_RING_BASE_AREA and area % step == 0]
    if not options:
        raise ValueError(f'{name}至少需要 {MIN_RING_BASE_AREA} 格底座，且底座面积须为 {step} 的倍数。'
                         '请调整底座铺牌面积或非塔区域风格。')
    if total is not None:
        ring_total_ceiling(symmetry,total,total)
    if total is None or layers is None:
        return options
    upper_tiles = per_floor * (layers-1)
    options = [area for area in options if area//4 + upper_tiles <= total]
    if not options:
        raise ValueError(f'{name}底座以上的 {layers-1} 层每层至少需要 {per_floor} 张，'
                         f'需预留 {upper_tiles} 张非塔牌。请减小底座面积、减少非塔层数或增加非塔牌。')
    return trend_base_options(options,trend,layers,total,total)


def check_ring_base(area, symmetry='auto', total=None, layers=None, trend='auto'):
    if area is None:
        # With no fixed base the smallest ring supplies a necessary lower bound;
        # a decreasing silhouette may always start with a larger base.
        area = MIN_RING_BASE_AREA
        if trend == 'decrease':
            trend = 'auto'
    ring_base_options([area], symmetry, layers, total, trend)


def _groups(params):
    layout = params.get('groupLayout', 'row')
    return layout, params.get('groupCount', 4 if layout in ('corners', 'sides') else 3)


def check_options(params):
    if params.get('normalStyle') not in (None, '', 'auto', 'ring', 'groups'):
        raise ValueError('未知的非塔造型')
    if params.get('normalStyle') != 'groups':
        return
    layout, count = _groups(params)
    if layout not in ('row', 'column', 'corners', 'sides'):
        raise ValueError('未知的分组排布方向')
    if type(count) is not int or count < 2 or count > 7:
        raise ValueError('排布组数须为 2 至 7 的整数，实际可用组数受画板跨度限制')
    if layout in ('corners', 'sides') and count != 4:
        raise ValueError('四角和四边排布均需恰好四组')
    tiles = params.get('groupTiles', [])
    if not isinstance(tiles, list) or tiles and (len(tiles) != count or any(type(v) is not int or v < 2 for v in tiles)):
        raise ValueError('每组张数需留空自动分配，或为每组填写至少 2 张的整数以形成堆叠')


def _offsets(layout, count):
    if layout == 'row':
        return [(2*i/(count-1)-1, 0) for i in range(count)]
    if layout == 'column':
        return [(0, 2*i/(count-1)-1) for i in range(count)]
    if layout == 'corners':
        return [(-1, -1), (1, -1), (-1, 1), (1, 1)]
    return [(0, -1), (-1, 0), (1, 0), (0, 1)]


def _partners(layout, count, symmetry):
    positions = _offsets(layout, count)
    if symmetry=='both':
        symmetry='center'
    return [min(range(count), key=lambda j: hypot(positions[j][0]-mx, positions[j][1]-my))
            for mx, my in (geom._mirror(x, y, (0, 0), symmetry) for x, y in positions)]


def group_axes(params, axes):
    layout,count = _groups(params)
    tiles = params['groupTiles']
    return [s for s in axes if all(tiles[i]==tiles[j] for i,j in enumerate(_partners(layout,count,s)))]


def check_plan(params, total, layers, locked, width, height, mode='C', source=None):
    check_options(params)
    if not explicit(params):
        return
    if layers < 2:
        raise ValueError('环形或分组非塔造型至少需要两层非塔牌')
    if params['normalStyle'] == 'ring':
        check_ring_base(None, params.get('symmetry'), total, layers, params.get('layerTrend'))
        if total < 8:
            raise ValueError('环形非塔牌量不足以围成有留白的闭环')
        return
    layout, count = _groups(params)
    limits = [(2, min(14, width-1)), (2, min(16, height-1))]
    if layout in ('row', 'column'):
        axis = int(layout == 'column')
        # Off-margin source tiles can also be retained without an explicit lock.
        original = geom._parts(source)[0] if source else locked
        coords = [p[axis] for p in original if p[2] < layers]
        low, high = limits[axis]
        span = max([high]+coords)-min([low]+coords)
        if (count-1)*3 > span:
            raise ValueError('安全区跨度不足以留出各组之间的空隙')
    if total < count*2 or total < layers+2*(count-1):
        raise ValueError('非塔张数不足以让每组堆叠并达到指定非塔层数')
    tiles = params.get('groupTiles')
    if params.get('symmetry')=='both' and layout=='corners' and total%4:
        raise ValueError('双轴对称要求四角等量，非塔总张数须为 4 的倍数')
    if not tiles:
        requested = params.get('symmetry', 'auto')
        if requested != 'auto':
            paired = _partners(layout,count,requested)
            if total%2 and all(i!=j for i,j in enumerate(paired)):
                raise ValueError('成对镜像组需要偶数张非塔牌')
        check_group_capacity(params, layers, width, height, mode, source, total)
        return
    if params.get('symmetry')=='both' and layout=='corners' and len(set(tiles))!=1:
        raise ValueError('双轴对称要求四角各组张数相同')
    if sum(tiles) != total:
        raise ValueError(f'每组张数合计 {sum(tiles)}，须等于非塔总张数 {total}')
    if max(tiles) < layers:
        raise ValueError('各组张数均不足以堆至指定非塔层数')
    sym = params.get('symmetry', 'auto')
    syms = ('x', 'y', 'center') if sym == 'auto' else (sym,)
    if not group_axes(params,syms):
        raise ValueError('镜像对应组的张数需相等，请调整组张数或对称方式')
    check_group_capacity(params, layers, width, height, mode, source)


def _flood(cells, start):
    seen, pending = {start}, [start]
    while pending:
        x,y = pending.pop()
        for dx,dy in EDGES:
            p = x+dx,y+dy
            if p in cells and p not in seen:
                seen.add(p)
                pending.append(p)
    return seen


def _components(normal):
    remaining = geom._cells({(x,y) for x,y,z in normal})
    parts = []
    while remaining:
        connected = _flood(remaining, next(iter(remaining)))
        remaining -= connected
        parts.append({p for p in normal if p[:2] in connected})
    return parts


def _box(part):
    xs,ys = zip(*(p[:2] for p in part))
    return min(xs),min(ys),max(xs),max(ys)


def _ordered(parts, layout):
    bounds = [_box(p) for p in parts]
    def order(axis, indices):
        return sorted(indices, key=lambda i: bounds[i][axis]+bounds[i][axis+2])
    def gap(left, right, axis):
        return bounds[left][axis+2]+2 < bounds[right][axis]
    def aligned(indices, axis):
        return max(bounds[i][axis] for i in indices) <= min(bounds[i][axis+2]+1 for i in indices)
    ids = list(range(len(parts)))
    if layout in ('row','column'):
        axis = int(layout=='column')
        seq = order(axis,ids)
        ok = aligned(seq,1-axis) and all(gap(a,b,axis) for a,b in zip(seq,seq[1:]))
    elif layout=='corners':
        vertical = order(1,ids)
        top,bottom = order(0,vertical[:2]),order(0,vertical[2:])
        seq = top+bottom
        ok = (all(gap(a,b,1) for a in top for b in bottom) and
              all(gap(a,b,0) for a in (top[0],bottom[0]) for b in (top[1],bottom[1])) and
              all(aligned(pair,axis) for pair,axis in [(top,1),(bottom,1),([top[0],bottom[0]],0),([top[1],bottom[1]],0)]))
    else:
        vertical = order(1,ids)
        t,b = vertical[0],vertical[-1]
        l,r = order(0,vertical[1:3])
        seq = [t,l,r,b]
        mid = lambda i,axis: (bounds[i][axis]+bounds[i][axis+2])/2
        ok = (aligned([t,b],0) and aligned([l,r],1) and gap(l,r,0) and gap(t,b,1) and
              all(mid(l,0) < mid(i,0) < mid(r,0) for i in (t,b)) and
              all(mid(t,1) < mid(i,1) < mid(b,1) for i in (l,r)))
    return [parts[i] for i in seq] if ok else []


def _ring_hole(normal):
    footprint = geom._cells({p[:2] for p in normal})
    x0,y0,x1,y1 = _box(footprint)
    empty = {(x,y) for x in range(x0-1,x1+2) for y in range(y0-1,y1+2)} - footprint
    inside = empty-_flood(empty,(x0-1,y0-1))
    # The full central tile-sized opening must be inside the closed silhouette.
    return any({(x+i,y+j) for i in (0,1) for j in (0,1)} <= inside
               for x in {floor((x0+x1-1)/2),ceil((x0+x1-1)/2)}
               for y in {floor((y0+y1-1)/2),ceil((y0+y1-1)/2)})


def shape_errors(params, normal):
    if not explicit(params):
        return []
    try:
        check_options(params)
    except ValueError as exc:
        return [str(exc)]
    parts = _components(normal)
    if params['normalStyle']=='ring':
        return [] if len(parts)==1 and _ring_hole(normal) else ['非塔牌投影须连成闭合环形，并在中心保留至少一张牌大小的空洞']
    layout,count = _groups(params)
    if len(parts)!=count:
        return [f'非塔成品应有 {count} 个彼此留空的组，实际 {len(parts)} 组']
    ordered = _ordered(parts,layout)
    if not ordered:
        return ['各组位置与选定的水平、垂直、四角或四边排布不符']
    if any(len({z for x,y,z in part})<2 for part in ordered):
        return ['每个非塔组都需要在独立区域内形成多层堆叠']
    actual = [len(part) for part in ordered]
    if params.get('groupTiles') and actual!=params['groupTiles']:
        return [f'各组实际张数 {actual} 与指定张数 {params["groupTiles"]} 不符']
    return []


def _totals(params, total, layers, partners, capacities, rng):
    tiles = params.get('groupTiles')
    if tiles:
        if any(tiles[i]!=tiles[j] for i,j in enumerate(partners)):
            raise ValueError('当前对称轴的镜像组张数不同')
        return tiles
    result = [2]*len(partners)
    reps = [i for i,j in enumerate(partners) if i<=j]
    limits=[min(capacities[i],capacities[j]) for i,j in enumerate(partners)]
    if min(limits)<2 or total>sum(limits):
        raise ValueError(f'自动分组目标 {total} 张，当前分区各组容量合计最多 {sum(limits)} 张，'
                         '且每组至少需要 2 张')
    left = total-sum(result)
    def can_add(i,n):
        j=partners[i]
        remaining=left-n*(1+(i!=j))
        if result[i]+n>limits[i] or remaining<0:
            return False
        # If only pairs have room afterward, the remainder must be even.
        return remaining%2==0 or any(k==partners[k] and result[k]+(n if i==k else 0)<limits[k]
                                     for k in reps)
    if ceil(total/len(partners)) < layers:
        choices=[i for i in reps if can_add(i,layers-2)]
        if not choices:
            raise ValueError('镜像组张数不足以同时达到指定非塔层数')
        i=rng.choice(choices)
        result[i]=result[partners[i]]=layers
        left=total-sum(result)
    while left:
        options = [i for i in reps if can_add(i,1)]
        if not options:
            raise ValueError('当前分区容量和镜像组无法分配剩余的非塔牌')
        i = min(options,key=lambda k: result[k]+rng.random())
        j = partners[i]
        result[i] += 1
        if i!=j:
            result[j] += 1
        left -= 1+(i!=j)
    return result


def _counts(size, height, base, trend, rng):
    values = [1]*height
    if base is not None:
        values[0] = base
    for _ in range(size-sum(values)):
        choices = range(int(base is not None),height)
        z = min(choices,key=lambda z: values[z]+rng.random()*.85)
        values[z]+=1
    if base is None:
        values.sort(reverse=trend!='increase')
    else:
        values[1:] = sorted(values[1:],reverse=trend!='increase')
    return values


def _center_counts(values, base, trend, allow_center, rng):
    # Odd floors consume the one invariant anchor. Two successive odd floors
    # would fully cover that anchor, and the ring leaves it empty on every floor.
    if not any(n%2 for n in values):
        return values
    height=len(values)
    parity=[0]*height
    if sum(values)%2:
        if not allow_center:
            raise ValueError('中心对称的环形必须有偶数张非塔牌')
        choices=list(range(height)) if base is None else list(range(1,height))
        if base is not None and base%2:
            choices=[0]
        if not choices:
            raise ValueError('固定底层与中心对称的组张数冲突')
        parity[rng.choice(choices)]=1
    elif base is not None and base%2:
        if not allow_center or height<3:
            raise ValueError('固定底层与中心对称需要的奇偶层预算冲突')
        parity[0]=parity[rng.randrange(2,height)]=1
    result=[1 if odd else 2 for odd in parity]
    if base is not None:
        result[0]=base
    if sum(result)>sum(values):
        # For a slender center group, use more non-consecutive singleton floors.
        for z in range(int(base is not None),height-2):
            if allow_center and all(result[i]==2 for i in range(max(0,z-1),min(height,z+4))):
                result[z]=result[z+2]=1
                if sum(result)<=sum(values):
                    break
    if sum(result)>sum(values):
        raise ValueError('中心对称的组内张数不足以承接每一层')
    for _ in range((sum(values)-sum(result))//2):
        z=min(range(int(base is not None),height),key=lambda j: result[j]-values[j]+rng.random())
        result[z]+=2
    if trend!='auto':
        start=int(base is not None)
        result[start:]=sorted(result[start:],reverse=trend=='decrease')
    return result


def _fit_trend(budgets, partners, layers, base, trend, sym):
    if trend=='auto':
        return
    def penalty(counts):
        return sum(max(0,(b-a) if trend=='decrease' else (a-b)) for a,b in zip(counts,counts[1:]))
    counts=[sum((1+(partners[i]!=i))*floor[z] for i,floor in budgets.items() if z<len(floor))
            for z in range(layers)]
    current=penalty(counts)
    while current:
        move=None
        best=(current,0)
        for i,floor in budgets.items():
            weight=1+(partners[i]!=i)
            step=2 if weight==1 and sym=='center' else 1
            unlocked=range(int(base is not None),len(floor))
            for donor in unlocked:
                if floor[donor]<=step:
                    continue
                for dest in unlocked:
                    if donor==dest:
                        continue
                    trial=counts.copy()
                    trial[donor]-=step*weight
                    trial[dest]+=step*weight
                    cost=penalty(trial)
                    rank=(cost,floor[dest]-floor[donor])
                    if cost<current and rank<best:
                        best=rank
                        move=i,donor,dest,step,trial
        if move is None:
            raise ValueError('组张数、底座面积和非塔逐层面积趋势难以同时分配')
        i,donor,dest,step,counts=move
        budgets[i][donor]-=step
        budgets[i][dest]+=step
        current=best[0]


def _group_heights(totals, layers):
    largest=max(totals)
    return [min(n,max(2,ceil(layers*n/largest))) for n in totals]


def _base_domain(reps, partners, totals, heights):
    # Each group starts with one base tile. Reserve one tile per upper floor.
    # Mirrored pairs add two base tiles at a time. One spare single-group tile
    # bridges every odd gap between these even sums.
    extra={i:totals[i]-heights[i] for i in reps}
    maximum=len(partners)+sum((1+(partners[i]!=i))*n for i,n in extra.items())
    step=1 if any(n and partners[i]==i for i,n in extra.items()) else 2
    return maximum,step


def group_base_options(params, areas, layers, max_total=None):
    """Filter base areas by group budgets and mirror orbits before geometry.

    All specified layer counts are alternative draws. With automatic quantities,
    max_total may be a conservative upper bound for a whole parameter range.
    """
    check_options(params)
    layout,count=_groups(params)
    if not areas:
        raise ValueError('底座面积没有可选值')
    area_low,area_high=(areas[0],areas[-1]) if isinstance(areas,range) and areas.step>0 else (min(areas),max(areas))
    if area_high<4*count:
        raise ValueError(f'{count} 组至少需要 {count} 张底牌，即 {4*count} 格。请增加底座铺牌面积或减少组数。')
    minimum_layers=min((h for h in layers if h>=2),default=None)
    if minimum_layers is None:
        raise ValueError('分组非塔造型至少需要两层非塔牌')
    tiles=params.get('groupTiles')
    if tiles and max(tiles)<minimum_layers:
        raise ValueError('各组张数均不足以堆至指定非塔层数')
    sym=params.get('symmetry','auto')
    domains=[]
    for symmetry in (geom.SYMMETRIES if sym=='auto' else (sym,)):
        partners=_partners(layout,count,symmetry)
        if tiles:
            if any(tiles[i]!=tiles[j] for i,j in enumerate(partners)):
                continue
            reps=[i for i,j in enumerate(partners) if i<=j]
            # Proportional heights are non-decreasing with requested layers.
            # Additional locks and space constraints can only raise them.
            domains.append(_base_domain(reps,partners,tiles,_group_heights(tiles,minimum_layers)))
        else:
            weight=1 if any(i==j for i,j in enumerate(partners)) else 2
            # Each group has a second floor. At least one orbit reaches full height.
            maximum=(max_total-count-weight*(minimum_layers-2) if max_total is not None
                     else area_high//4)
            domains.append((maximum,weight))
    if not domains:
        raise ValueError('镜像对应组的张数需相等，请调整组张数或对称方式')
    # Fixed totals give every compatible symmetry the same upper bound. With
    # automatic totals a single group permits at least as much as paired groups.
    maximum,step=max(domains,key=lambda option:(option[0],-option[1]))
    if sym=='both' and layout=='corners':
        step=4
    if step>1:
        maximum-=(maximum-count)%step
    if maximum<count:
        raise ValueError('非塔张数不足以让每组堆叠并达到指定非塔层数')
    low,high=4*count,4*maximum
    if isinstance(areas,range) and areas.step==4 and areas.start%4==0:
        first=max(areas.start,low)
        first+=(low-first)%(4*step)
        valid=range(first,min(areas.stop,high+1),4*step)
    else:
        valid=tuple(a for a in areas if low<=a<=high and (a-low)%(4*step)==0)
    if valid:
        return valid
    if area_low>high:
        raise ValueError(f'按各组张数和非塔层数预留上层后，底座最多 {maximum} 张牌，即 {high} 格。'
                         '请减少底座铺牌面积或调整各组张数、层数。')
    if step==4:
        raise ValueError('双轴对称要求四角等量，底座面积须为 16 格的倍数')
    raise ValueError(f'镜像组底牌须成对分配，底座面积须在 {low} 至 {high} 格内，从 {low} 格起每次增加 {4*step} 格。')


def _base_limits(totals, heights, partners, capacity, bottom):
    """Bounds shared by both members of each group and its mirror."""
    low=[max(1,n-(cap-floor)) for n,cap,floor in zip(totals,capacity,bottom)]
    high=[min(n-h+1,floor) for n,h,floor in zip(totals,heights,bottom)]
    return [(max(low[i],low[j]),min(high[i],high[j])) for i,j in enumerate(partners)]


def _bases(reps, partners, totals, heights, target, rng, limits=None):
    if any(heights[i]>totals[i] for i in reps):
        raise ValueError('组内张数不足以达到非塔层数')
    if target is None:
        return {i:None for i in reps}
    if limits is None:
        limits=[(1,n-h+1) for n,h in zip(totals,heights)]
    result={i:limits[i][0] for i in reps}
    extra=target-sum((1+(partners[i]!=i))*result[i] for i in reps)
    if extra<0 or any(lo>hi for lo,hi in limits):
        raise ValueError('底座面积与组张数、层数或镜像组的分配冲突')
    if not extra:
        return result
    # Minimize squared deviations from natural floor sizes, counting both piles
    # in a mirrored pair. Scale by pile size so a broad base draws more of its
    # excess from piles with more upper tiles available to cover it.
    prefixes={}
    for weight in (1,2):
        heap=[]
        for i in reps:
            low,high=limits[i]
            if 1+(partners[i]!=i)==weight and high>low:
                ideal=totals[i]/heights[i]+rng.uniform(-.5,.5)
                marginal=weight*(2*low+1-2*ideal)/totals[i]
                heap.append((marginal,i,high-low))
        heapify(heap)
        costs,indices=[0],[]
        while heap and len(indices)<extra//weight:
            cost,i,remaining=heappop(heap)
            costs.append(costs[-1]+cost)
            indices.append(i)
            if remaining>1:
                heappush(heap,(cost+2*weight/totals[i],i,remaining-1))
        prefixes[weight]=costs,indices
    single_cost,singles=prefixes[1]
    pair_cost,pairs=prefixes[2]
    allowed=range(max(0,(extra-len(singles)+1)//2),len(pairs)+1)
    if not allowed:
        raise ValueError('底座面积与组张数、层数或镜像组的分配冲突')
    n_pairs=min(allowed,key=lambda n:pair_cost[n]+single_cost[extra-2*n])
    for i in singles[:extra-2*n_pairs]+pairs[:n_pairs]:
        result[i]+=1
    return result


def _adjacent(p, others):
    x,y = p
    return any((x+i,y+j) in others for i,j in geom.NEIGHBORS)


def _grow_stack(budgets, slots, forced, center, axes, sym, old, special_base, rng, ring_size=None, aspect=(1,1)):
    """Place compact supported floors, prioritizing coverage of every exposed base card."""
    stack=set()
    previous=set()
    uncovered=set()
    cx,cy=center
    for z,wanted in enumerate(budgets):
        valid = slots[z]
        if z:
            valid={p for p in valid if p not in previous and _adjacent(p,previous)}
        fixed=forced.get(z,set())
        if any(p not in valid for p in fixed) or len(fixed)>wanted:
            raise ValueError('固定非塔牌缺少合法承接或超过组内层预算')
        phases=[(x,y) for x in range(2) for y in range(2)]
        rng.shuffle(phases)
        if fixed:
            phases.sort(key=lambda parity: -sum((x%2,y%2)==parity for x,y in fixed))
        if not ring_size and z==0 and sym in ('x','y') and wanted%2 and not fixed:
            # A single alignment can force every odd-budget tile onto the
            # mirror line in a narrow group, out of reach of its upper floors.
            phases.insert(0,None)
        else:
            phases.append(None)
        orbits=[]
        for x,y in sorted(valid):
            orbit=geom._orbit((x,y),axes,sym) if sym else ((x,y),)
            if orbit[0]!=(x,y) or any(p not in valid for p in orbit):
                continue
            if any(max(abs(x-u),abs(y-v))<2 for u,v in orbit[1:]):
                continue
            dx,dy=abs(x-cx),abs(y-cy)
            if ring_size:
                rx,ry=ring_size
                distance=abs(max(dx/rx,dy/ry)-1)*max(rx,ry)
            else:
                distance=hypot(dx*aspect[0],dy*aspect[1])
            score=-distance+rng.uniform(-.48,.48)+.8*sum(p in old.get(z,()) for p in orbit)/len(orbit)
            cover={p for p in uncovered if _adjacent(p,orbit)}
            orbits.append((score,orbit,cover))
        candidates=[]
        for parity in phases:
            selected=set(fixed)
            if any(_adjacent(p,selected-{p}) for p in selected):
                raise ValueError('固定普通牌在同层发生碰撞')
            blocked={(x+dx,y+dy) for x,y in selected for dx,dy in geom.NEIGHBORS}
            left_uncovered={p for p in uncovered if not _adjacent(p,selected)}
            eligible=[(score,group,cover) for score,group,cover in orbits
                      if not parity or all((x%2,y%2)==parity for x,y in group)]
            while len(selected)<wanted:
                opts=[(score+4*len(cover & left_uncovered)/len(group),group,cover)
                      for score,group,cover in eligible if len(group)<=wanted-len(selected)
                      and all(p not in blocked for p in group)]
                if not opts:
                    break
                _,group,cover=max(opts,key=lambda option:option[0])
                selected.update(group)
                left_uncovered-=cover
                blocked.update((x+i,y+j) for x,y in group for i,j in geom.NEIGHBORS)
            if len(selected)==wanted:
                candidates.append((len(left_uncovered), selected))
                if not left_uncovered:
                    break
        if not candidates:
            raise ValueError(f'第 {z+1} 层的空间、对称和承接无法放入组内 {wanted} 张牌')
        _,previous=min(candidates,key=lambda pair:pair[0])
        stack.update((x,y,z) for x,y in previous)
        if z==0:
            uncovered=previous-special_base
        else:
            uncovered={p for p in uncovered if not _adjacent(p,previous)}
    if uncovered:
        raise ValueError('组内底层普通牌缺少上层覆盖')
    return stack


def _regions(centers, slots):
    """Use separated bands across each cut. Diagonal quadrants separate the four sides."""
    regions=[set() for _ in centers]
    for x,y in slots:
        distances=[hypot(x-cx,y-cy) for cx,cy in centers]
        i=min(range(len(centers)),key=distances.__getitem__)
        cx,cy=centers[i]
        for j,(xx,yy) in enumerate(centers):
            if j==i:
                continue
            # Two 2×2 footprints on either side of this bisector leave an empty half-grid strip.
            nx,ny=xx-cx,yy-cy
            side=(x-(xx+cx)/2)*nx+(y-(yy+cy)/2)*ny
            if side > -(abs(nx)+abs(ny))-.001:
                break
        else:
            regions[i].add((x,y))
    return regions


def _group_centers(layout, count, axes, inset_x, inset_y):
    cx,cy=axes[0]/2,axes[1]/2
    rx=max(1,min(cx-2,14-cx)-inset_x)
    ry=max(1,min(cy-2,16-cy)-inset_y)
    return tuple((cx+dx*rx,cy+dy*ry) for dx,dy in _offsets(layout,count))


def _floor_capacity(anchors):
    # Each 2x2 block of adjacent anchor positions can hold at most one tile.
    # Try all four alignments. This is exact for a rectangular strip and is an
    # upper bound even for a sparse/diagonal region or an irregular source.
    return min(len({((x+dx)//2,(y+dy)//2) for x,y in anchors})
               for dx,dy in product(range(2),repeat=2))


@lru_cache(maxsize=512)
def _bottom_capacity(width,height,legacy,towers):
    anchors={(x,y) for x in range(2,min(15,width)) for y in range(2,min(17,height))}
    anchors.update(legacy)
    if towers:
        footprints=geom._tower_rects(towers)
        anchors={p for p in anchors if geom._clear_normal(*p,footprints)}
    return _floor_capacity(anchors)


def base_capacity(source, tower_options=((),)):
    board=source or {}
    width,height=board.get('width',17),board.get('height',19)
    old_towers={geom._xy(t) for t in board.get('towers',())}
    legacy=tuple(sorted(geom._xy(t) for t in board.get('tiles',()) if t['z']==0
                        and not geom._safe(geom._xy(t)) and geom._xy(t) not in old_towers))
    return max(_bottom_capacity(width,height,legacy,towers) for towers in tower_options)


@lru_cache(maxsize=256)
def _group_capacities(layout, count, axes, width, height, layers, legacy):
    safe={(x,y) for x in range(width) for y in range(height) if geom._safe((x,y))}
    extra={}
    for x,y,z in legacy:
        extra.setdefault(z,set()).add((x,y))
    # Most floors share the whole safe rectangle. Historical off-margin slots
    # can be reused only at their original Z. Ignore optional obstacles and
    # coverage constraints to avoid declaring a possible layout impossible.
    floors=Counter(frozenset(points) for points in extra.values())
    floors[frozenset()]+=layers-len(extra)
    slots=safe | {(x,y) for x,y,z in legacy}
    partitions={_group_centers(layout,count,axes,dx,dy) for dx,dy in product(GROUP_INSETS,repeat=2)}
    capacities=set()
    for centers in partitions:
        limits=[]
        bottom=[]
        for region in _regions(centers,slots):
            limits.append(sum(repeats*_floor_capacity(region & (safe | points))
                              for points,repeats in floors.items() if repeats))
            bottom.append(_floor_capacity(region & (safe | extra.get(0,set()))))
        capacities.add((tuple(limits),tuple(bottom)))
    return tuple(capacities)


def _group_capacity_variants(params, layers, width, height, mode, source):
    layout,count=_groups(params)
    board_axis=(width-1,height-1)
    axes={board_axis}
    legacy=()
    if source and mode!='C':
        normal,towers=geom._parts(source)
        independent=isinstance(geom._region_setting(params),tuple)
        old_axis=(geom._axes(normal,[]) if normal else board_axis) if independent else geom._axes(normal,towers)
        legacy=tuple(sorted(p for p in normal if p[2]<layers and not geom._safe(p[:2])))
        if mode=='A':
            axes={old_axis}
        else:
            locked=bool(params.get('lockedIndices') or geom._protected_heads(source) or
                        any(geom._is_protected(t) for t in source['tiles']))
            if locked:
                axes.add(old_axis)
            elif not params.get('lockTowers'):
                # Relative size goals may shift a board-centered axis by one.
                shifts=[]
                for field in ('widthDelta','heightDelta'):
                    targeted=field in params or any(field in goal for goal in params.get('layerTargets',()))
                    shifts.append((-1,0,1) if targeted else (0,))
                axes={(board_axis[0]+dx,board_axis[1]+dy) for dx,dy in product(*shifts)}
    return [variant for axis in axes for variant in _group_capacities(layout,count,axis,width,height,layers,legacy)]


def group_spatial_bases(params, areas, layers, width, height, mode, source):
    tiles=params['groupTiles']
    heights=_group_heights(tiles,layers)
    layout,count=_groups(params)
    symmetry=params.get('symmetry','auto')
    syms=geom.SYMMETRIES if symmetry=='auto' else (symmetry,)
    variants=_group_capacity_variants(params,layers,width,height,mode,source)
    domains=set()
    for sym in syms:
        partners=_partners(layout,count,sym)
        if any(tiles[i]!=tiles[j] for i,j in enumerate(partners)):
            continue
        for capacity,bottom in variants:
            limits=_base_limits(tiles,heights,partners,capacity,bottom)
            if any(lo>hi for lo,hi in limits):
                continue
            start=sum(lo for lo,hi in limits)
            stop=sum(hi for lo,hi in limits)
            step=1 if any(i==j and limits[i][0]<limits[i][1] for i,j in enumerate(partners)) else 2
            domains.add(range(4*start,4*stop+1,4*step))
    result=[a for a in areas if any(a in domain for domain in domains)]
    if not result:
        raise ValueError('当前分区的底层与上层空间无法同时容纳所选底座面积和各组张数，'
                         '请调整底座面积、层数或各组张数。')
    return result


def check_group_capacity(params, layers, width, height, mode='C', source=None, total=0):
    tiles=params.get('groupTiles')
    if params.get('normalStyle')!='groups' or not (tiles or total):
        return
    layout,count=_groups(params)
    variants=[caps for caps,_ in _group_capacity_variants(params,layers,width,height,mode,source)]
    if not tiles:
        sym=params.get('symmetry','auto')
        syms=geom.SYMMETRIES if sym=='auto' else (sym,)
        partners=[_partners(layout,count,s) for s in syms]
        maximum=max(sum(min(caps[i],caps[j]) for i,j in enumerate(paired))
                    for caps in variants for paired in partners)
        if total>maximum:
            raise ValueError(f'自动分组目标 {total} 张非塔牌，当前布局 {count} 组容量合计最多 {maximum} 张。'
                             '请减少非塔张数、增加非塔层数或调整分组排布。')
        return
    if any(all(goal<=cap for goal,cap in zip(tiles,caps)) for caps in variants):
        return
    for i,goal in enumerate(tiles):
        maximum=max(caps[i] for caps in variants)
        if goal>maximum:
            raise ValueError(f'第 {i+1} 组目标 {goal} 张，当前布局最多 {maximum} 张。'
                             '请减少该组张数、增加非塔层数或调整分组排布。')
    closest=min(variants,key=lambda caps:(sum(max(0,n-cap) for n,cap in zip(tiles,caps)),caps))
    positions={'sides':('上','左','右','下'),'corners':('左上','右上','左下','右下')}.get(layout)
    conflicts=[]
    for i,(goal,cap) in enumerate(zip(tiles,closest)):
        if goal>cap:
            label=f'{positions[i]}组' if positions else f'第 {i+1} 组'
            conflicts.append(f'{label}目标 {goal} 张、最多 {cap} 张')
    raise ValueError('没有同一种摆法能容纳全部指定牌量。最接近的摆法中，'+'；'.join(conflicts)
                     +'。请调整各组张数、增加非塔层数或调整分组排布。')


def _group_stacks(params,total,layers,axes,sym,slots,required,old,base,trend,rng,special):
    layout,count=_groups(params)
    if sym=='both' and layout=='corners':
        if total%4 or (base is not None and base%16) or len(set(params.get('groupTiles') or []))>1:
            raise ValueError('双轴对称四角组需要四组等量，底层张数和总张数均需为 4 的倍数')
        params=dict(params,groupTiles=[total//4]*4)
    partner_axis='center' if sym=='both' else sym
    partners=_partners(layout,count,partner_axis)
    reps=[i for i,j in enumerate(partners) if i<=j]
    centers=_group_centers(layout,count,axes,rng.choice(GROUP_INSETS),rng.choice(GROUP_INSETS))
    regions=_regions(centers,set.union(*slots))
    if any(not region for region in regions):
        raise ValueError('塔展开区或安全区未给每组留出可用空间')
    if any(not any(p in region for region in regions) for points in required.values() for p in points):
        raise ValueError('锁定普通牌位于分组留白或超出可用区域')
    group_slots={}
    capacities=[0]*count
    floor_caps={}
    for i in reps:
        j=partners[i]
        group_slots[i]=[]
        for floor_slots in slots:
            mirrored_slots=floor_slots & regions[j]
            allowed={p for p in floor_slots & regions[i] if geom._mirror(*p,axes,partner_axis) in mirrored_slots}
            group_slots[i].append(allowed)
        if not params.get('groupTiles') or base is not None:
            floor_caps[i]=[]
            for floor in group_slots[i]:
                if not floor:
                    break
                floor_caps[i].append(_floor_capacity(floor))
            capacities[i]=capacities[j]=sum(floor_caps[i]) if len(floor_caps[i])>=2 else 0
    totals=_totals(params,total,layers,partners,capacities,rng)
    heights=_group_heights(totals,layers)
    for i in reps:
        minimum=max((z+1 for z,points in required.items() if points & regions[i]),default=2)
        heights[i]=max(heights[i],minimum)
        if not params.get('groupTiles'):
            while heights[i]<layers and sum(floor_caps[i][:heights[i]])<totals[i]:
                heights[i]+=1
    if max(heights)<layers:
        raise ValueError('组内张数不足以达到非塔层数')
    limits=None
    if base is not None:
        caps=[floor_caps[min(i,j)][:heights[min(i,j)]] for i,j in enumerate(partners)]
        if any(len(c)<h for c,h in zip(caps,heights)):
            raise ValueError('各组牌层空间不足以承载目标层数')
        limits=_base_limits(totals,heights,partners,[sum(c) for c in caps],[c[0] for c in caps])
    first=_bases(reps,partners,totals,heights,None if base is None else base//4,rng,limits)
    floor_counts={i:_counts(totals[i],heights[i],first[i],trend,rng) for i in reps}
    for i in reps:
        if i==partners[i] and sym in ('center','both'):
            floor_counts[i]=_center_counts(floor_counts[i],first[i],trend,True,rng)
    _fit_trend(floor_counts,partners,layers,base,trend,sym)
    normal=set()
    for i in reps:
        j=partners[i]
        budgets=floor_counts[i]
        forced={z:required.get(z,set()) & regions[i] for z in range(heights[i])}
        protected={p[:2] for p in special if p[2]==0}
        if i!=j:
            protected={p for p in protected if geom._mirror(*p,axes,partner_axis) in protected}
        # Stretch a larger horizontal pile vertically so its budget is also clear in silhouette.
        ratio=1
        if totals[i]>min(totals) and (layout,sym) not in (('row','y'),('column','x')):
            ratio=rng.uniform(1,totals[i]/min(totals))
        aspect=(ratio,1) if layout=='row' else (1,ratio) if layout=='column' else (1,1)
        inner=sym if i==j else None
        if sym=='both':
            if layout=='corners' and i:
                continue
            cx,cy=centers[i]
            inner='both' if i==j else 'x' if 2*cx==axes[0] else 'y' if 2*cy==axes[1] else None
            if layout=='corners' and base is not None:
                budgets=_counts(totals[i],heights[i],base//16,trend,rng)
        stack=_grow_stack(budgets,group_slots[i],forced,centers[i],axes,inner,old,protected,rng,
                          aspect=aspect)
        normal |= stack
        if sym=='both':
            normal.update((*p,z) for x,y,z in stack for p in geom._orbit((x,y),axes,sym))
        elif i!=j:
            normal.update((*geom._mirror(x,y,axes,sym),z) for x,y,z in stack)
    if layout in ('row','column') and count==3 and totals[1]>=2*max(totals[0],totals[2]):
        axis=int(layout=='row')
        spans=[]
        for region in regions:
            coords=[p[axis] for p in normal if p[:2] in region]
            spans.append(max(coords)-min(coords))
        if spans[1]<=max(spans[0],spans[2]):
            raise ValueError('中组张数较多，当前结果未形成突出的中组轮廓')
    return normal


def _paired_ring_counts(total, layers, base, trend):
    """Allocate whole mirror pairs; the central opening excludes the fixed anchor."""
    pairs = total // 2
    if base is None:
        average = pairs // layers if trend == 'increase' else (pairs+layers-1) // layers
        bottom = max(MIN_RING_BASE_AREA//8, average)
    else:
        bottom = base // 8
    count, remainder = divmod(pairs-bottom, layers-1)
    upper = [count+1]*remainder + [count]*(layers-1-remainder)
    if trend == 'increase':
        upper.reverse()
    return [2*n for n in [bottom, *upper]]


def _ring_bridges(cx, cy, axes, sym, slots, fixed, base, budget, rng):
    """Choose one supported tile at each corner of a four-sided compact base."""
    if budget < 4:
        return fixed
    corners = [((cx+2*i, cy+j), (cx+i, cy+2*j)) for i,j in product((-1,1), repeat=2)]
    best = None
    for anchors in product(*corners):
        bridges = fixed | set(anchors)
        if len(bridges) > budget or not bridges <= slots or bridges & base:
            continue
        if any(not set(geom._orbit(p, axes, sym)) <= bridges or _adjacent(p, bridges-{p})
               for p in bridges):
            continue
        covered = sum(_adjacent(p, bridges) for p in base)
        score = (covered, rng.random())
        if best is None or score > best[0]:
            best = (score, bridges)
    return best[1] if best else fixed


def _vary_ring_counts(budgets, base, trend, sym, rng):
    # Evenly filled floors on a compact rectangle have very few distinct
    # stackings. Transfer a few whole symmetry groups between unlocked floors.
    floors = list(range(int(base is not None), len(budgets)))
    step = 2 if sym in ('center','both') else 1
    if len(floors) < 2 or not rng.randrange(4):
        return budgets
    counts = budgets.copy()
    moves = max(1, min(5, sum(counts)//(2*len(counts)*step)))
    for _ in range(rng.randint(1,moves)):
        donor, receiver = rng.sample(floors, 2)
        minimum = MIN_RING_BASE_AREA//4 if donor == 0 else step
        if counts[donor]-step >= minimum:
            counts[donor] -= step
            counts[receiver] += step
    if trend in ('increase','decrease'):
        start = floors[0]
        counts[start:] = sorted(counts[start:], reverse=trend=='decrease')
        if counts != sorted(counts, reverse=trend=='decrease'):
            return budgets
    return counts if counts[0] >= MIN_RING_BASE_AREA//4 else budgets


def _ring_stack(total,layers,axes,sym,slots,required,old,base,trend,rng,special):
    check_ring_base(base, sym, total, layers, trend)
    cx,cy=axes[0]/2,axes[1]/2
    # A two-cell opening is centered on the same axis as the normal silhouette.
    hole_x=int(floor(cx))
    hole_y=int(floor(cy))
    opening={(hole_x+i,hole_y+j) for i in (0,1) for j in (0,1)}
    allowed=[{p for p in floor_slots if not geom._cells({p}) & opening} for floor_slots in slots]
    if sym in ('center','both'):
        budgets=_paired_ring_counts(total,layers,base,trend)
    else:
        budgets=_counts(total,layers,None if base is None else base//4,trend,rng)
    if not required:
        budgets=_vary_ring_counts(budgets,base,trend,sym,rng)
    options=[]
    for x0 in range(2,ceil(cx)):
        for y0 in range(2,ceil(cy)):
            x1,y1=int(axes[0]-x0),int(axes[1]-y0)
            if x1-x0<4 or y1-y0<4:
                continue
            # Use two staggered edges for odd spans (e.g. historic source axes).
            xs=range(x0,x1+1,2)
            ys=range(y0,y1+1,2)
            edge={(x,y) for x in xs for y in (y0,y1)} | {(x,y) for x in (x0,x1) for y in ys}
            edge|={q for p in edge for q in geom._orbit(p,axes,sym)}
            if any(_adjacent(p,edge-{p}) for p in edge) or not edge<=allowed[0]:
                continue
            if len(edge)>budgets[0]:
                continue
            rx,ry=cx-x0,cy-y0
            options.append((min(rx,ry)+rng.uniform(-1.5,1.5),rx,ry,edge))
    if not options and cx.is_integer() and cy.is_integer():
        # On a compact ring, the four side anchors can be joined at the corners
        # by staggered upper tiles. The independent flood fill checks closure.
        edge={(int(cx)+dx,int(cy)+dy) for dx,dy in COMPACT_RING_BASE}
        if base is None and total>=layers-1+len(edge) and rng.randrange(3):
            if sym in ('center','both'):
                if trend!='decrease' or total<=len(edge)*layers:
                    budgets=_paired_ring_counts(total,layers,MIN_RING_BASE_AREA,trend)
            else:
                budgets=geom._budgets(total,layers,{},False,rng,MIN_RING_BASE_AREA,trend)
        if budgets[0]>=len(edge) and edge<=allowed[0]:
            options.append((0,2,2,edge))
    if not options:
        raise ValueError('塔展开、留白或底层预算不足以围成闭合非塔环')
    _,rx,ry,edge=max(options,key=lambda o:o[0])
    forced={**required,0:edge | required.get(0,set())}
    if len(edge)==len(COMPACT_RING_BASE) and rng.randrange(4):
        forced[1]=_ring_bridges(int(cx),int(cy),axes,sym,allowed[1],required.get(1,set()),
                                forced[0],budgets[1],rng)
    return _grow_stack(budgets,allowed,forced,(cx,cy),axes,sym,old,
                       {p[:2] for p in special if p[2]==0},rng,(rx,ry))


def generate(params, total, layers, axes, sym, available, legacy, locked, old,
             base_area, trend, goals, rng, special):
    """Use actual per-layer slots, source marks and the engine's exact mirror axis."""
    slots=[]
    for z in range(layers):
        window=geom._span_window(axes,goals,z,rng)
        floor_slots=available | {p[:2] for p in legacy if p[2]==z}
        slots.append({p for p in floor_slots if geom._in_window(p,window)})
    required=geom._required_support(locked,set.union(*slots),old,axes,sym,rng) if locked else {}
    if params['normalStyle']=='groups':
        normal=_group_stacks(params,total,layers,axes,sym,slots,required,old,base_area,trend,rng,special)
    else:
        normal=_ring_stack(total,layers,axes,sym,slots,required,old,base_area,trend,rng,special)
    if len(normal)!=total or not set(locked)<=normal:
        raise ValueError('成品张数或锁定来源牌与计划冲突')
    errors=shape_errors(params,normal)
    if errors:
        raise ValueError(errors[0])
    return normal
