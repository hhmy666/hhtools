"""Source-preserving modifications and quantity planning for full rebuilds."""
from collections import Counter
from decimal import Decimal
import math
import random

import engine as e
import placement

A, B = e.A, e.B


class Satisfied(ValueError):
    """Valid source which does not need a new candidate."""


LABELS = dict(top='顶部张数',perLayer='单层非塔 Tile 上限',low='塔占比下限',high='塔占比上限',total='最终总量',lowTotal='张数下限',
              highTotal='张数上限',shareA='A 占比',value='补牌目标',addA='A 张数',addB='B 张数',
              newCount='新增塔数',direction='展开方向',multiple='总量倍数',amount='增加塔牌张数',
              bottom='底部张数',minLayers='最少新增层数',maxLayers='最多新增层数')


def number(r, key, default, limit=4000, *, decimal=False):
    v = r.get(key, default)
    if type(v) not in ((int, float) if decimal else (int,)) or not 0 <= v <= limit:
        raise ValueError(f'请检查{LABELS[key]}，须在 0–{limit} 之间' + ('' if decimal else '且为整数'))
    return v


def interval(r):
    low = number(r,'low',0,100,decimal=True)
    high = number(r,'high',25,100,decimal=True)
    if low >= high and low:
        raise ValueError('塔占比下限须小于上限，清空塔请填 0–0')
    return Decimal(str(low)), Decimal(str(high))


def within(r, towers, total):
    low, high = interval(r)
    return low*total <= 100*towers < high*total if high else towers == 0


def options(mode, source, params):
    r = params['remodel']
    if not source or not isinstance(r,dict) or r.get('kind') not in (
            ('global',) if mode=='B' else ('reduce','append','transfer','increase') if mode=='A' else ()):
        raise ValueError('改造方式与来源模式不匹配')
    return r


def totals(r, old):
    mode = r.get('totalMode','keep')
    if mode=='keep':
        return [old]
    if mode=='fixed':
        low = high = number(r,'total',None)
    elif mode in ('range','plus','minus'):
        low, high = number(r,'lowTotal',None), number(r,'highTotal',None)
        if mode=='plus':
            low,high = old+low,old+high
        elif mode=='minus':
            low,high = old-high,old-low
    else:
        raise ValueError('未知的总量设置')
    if low>high:
        raise ValueError('张数下限超过上限')
    low = max(3,low)
    values = range(low+(-low)%3,min(high,4000)+1,3)
    if not values:
        raise ValueError('总量区间内没有可用的三张成组方案')
    return values


def rebuild(source, params, rng=None, board=None):
    r = options('B',source,params)
    p = dict(params)
    del p['remodel']
    old = e.metrics(source)
    how = r.get('towers','free')
    if how=='remove':
        p.update(towerCount=0,towerTiles=0,towerRegions=[])
    elif how=='locked':
        p.update(lockTowers=True,quantityMode='ordinaryOnly',towerRegions=[])
    elif how=='count':
        p['towerCount'] = old['towerCount']
    elif how!='free':
        raise ValueError('未知的塔处理方式')
    if r.get('totalMode')=='ab':
        return p
    allowed = totals(r,old['count'])
    special = old['count']-old['a']-old['b']
    locked, _, _ = e._layout_locks(source,p)
    minimum = Counter(t['tile_id'] for t in locked)
    if how=='locked':
        minimum = Counter(t['tile_id'] for t in e._layout_locks(source,p)[1])
        minimum.update({A:old['towerA'],B:old['towerB']})
    a0,b0 = (3*math.ceil(minimum[k]/3) for k in (A,B))
    valid = [v for v in allowed if v>=special+a0+b0]
    if not valid:
        raise ValueError('总量不足以保留受保护的牌与锁定塔')
    if board is not None:
        total = len(board['tiles'])
        if total not in valid:
            raise ValueError('成品总牌量不在指定范围')
    else:
        total = rng.choice(valid) if rng else valid[len(valid)//2]
    ab = total-special
    a = 3*round(ab*old['a']/max(1,old['a']+old['b'])/3)
    p['a'] = min(ab-b0,max(a0,a))
    p['b'] = ab-p['a']
    return p


def groups(towers):
    # Prefer changes in mirrored pairs, also for staggered groups.
    if not towers:
        return []
    axes = e._axes(set(),towers)
    indices = {t[:2]:i for i,t in enumerate(towers)}
    def pair(i,sym):
        x,y,h,d = towers[i]
        j = indices.get(e._mirror(x,y,axes,sym),i)
        return j if towers[j][2]==h else i
    sym = max(e.SYMMETRIES,key=lambda s:sum(pair(i,s)!=i for i in range(len(towers))))
    return [sorted({i,pair(i,sym)}) for i in range(len(towers)) if i<=pair(i,sym)]


def height_choices(source,r,stacks,minimum):
    heights = [t[2] for t in stacks]
    if 'heights' in r:
        target = r['heights']
        if not isinstance(target,list) or len(target)!=len(stacks) or any(
                type(v)!=int or not lo<=v<=h for v,h,lo in zip(target,heights,minimum)):
            raise ValueError('逐塔保留张数与原塔或受保护牌冲突')
        if any(len({target[i] for i in group})>1 for group in groups(stacks)):
            raise ValueError('对称塔的保留张数须一致')
        yield target
        return
    pairs = groups(stacks)
    while True:
        valid = [g for g in pairs if all(heights[i]>minimum[i] for i in g)]
        if not valid:
            return
        group = max(valid,key=lambda g:(heights[g[0]]/stacks[g[0]][2],heights[g[0]]))
        for i in group:
            heights[i] -= 1
        yield heights.copy()


def mix_counts(r,n,a,b,removed):
    # a and b are the inventory after removing all selected tower suffixes.
    choices = range((-a)%3,n+1,3)
    if not choices or (a+b+n)%3:
        return None
    mix = r.get('mix','auto') if n else 'auto'
    if mix=='original':
        choices = [x for x in choices if x<=removed[A] and n-x<=removed[B]]
        if not choices:
            return None
        target = n*removed[A]/max(1,sum(removed.values()))
    elif mix in ('A','B','exact'):
        target = {'A':n,'B':0}.get(mix,r.get('fillA'))
        if type(target)!=int or target not in choices:
            return None
    elif mix=='ratio':
        target = n*number(r,'shareA',50,100,decimal=True)/100
    elif mix in ('mainA','mainB','auto'):
        target = n if mix=='mainA' or (mix=='auto' and a<=b) else 0
    else:
        raise ValueError('未知的补牌类型')
    x = min(choices,key=lambda k:abs(k-target))
    return x,n-x


def reductions(source,r,stacks,counts):
    size = len(source['tiles'])
    anchors = {t[:2]:i for i,t in enumerate(stacks)}
    old = sum(t[2] for t in stacks)
    interval(r)
    if not stacks and interval(r)[0]>0:
        raise ValueError('没有可减少的塔牌，目标下限大于零，请选择「提高塔占比」')
    if not stacks or (within(r,old,size) and 'heights' not in r and r.get('fill','all') in ('all','none','percent')):
        raise Satisfied('已满足 · 无需降低塔占比')
    minimum = [int(bool(t.get('protected'))) for t in source['towers']]
    stack_rows = [[] for _ in stacks]
    for t in source['tiles']:
        i = anchors.get(e._xy(t))
        if i is not None:
            stack_rows[i].append(t)
            if e._is_protected(t):
                minimum[i] = max(minimum[i],t['z']+1)
    fill = r.get('fill','all')
    for heights in height_choices(source,r,stacks,minimum):
        left = sum(heights)
        moved = old-left
        if not moved or any(0<h<e._min_tower_height(sum(bool(x) for x in heights)) for h in heights):
            continue
        if fill=='all':
            n = moved
        elif fill=='none':
            n = 0
        elif fill=='count':
            n = number(r,'value',None)
        elif fill=='percent':
            n = math.floor(moved*number(r,'value',None,100,decimal=True)/100+.5)
        elif fill=='total':
            n = number(r,'value',None)-size+moved
        else:
            raise ValueError('未知的补回方式')
        total = size-moved+n
        if not 0<=n<=moved or total<=0 or total%3 or not within(r,left,total):
            continue
        removed = Counter(t['tile_id'] for h,rows in zip(heights,stack_rows) for t in rows if t['z']>=h)
        mix = mix_counts(r,n,counts[A]-removed[A],counts[B]-removed[B],removed)
        if mix:
            yield dict(heights=heights,total=total,tower=left,a=counts[A]-removed[A]+mix[0],
                       b=counts[B]-removed[B]+mix[1],add=mix,moved=moved)


def plans(source,r):
    normal,stacks = e._parts(source)
    size = len(source['tiles'])
    old = sum(t[2] for t in stacks)
    counts = Counter(t['tile_id'] for t in source['tiles'])
    if size%3 or counts[A]%3 or counts[B]%3:
        raise ValueError('来源总量与 A、B 须各自三张成组')
    a,b = counts[A],counts[B]
    kind = r['kind']
    if kind=='reduce':
        yield from reductions(source,r,stacks,counts)
        return
    if kind=='append':
        how = r.get('quantity','add')
        if how=='total':
            if r.get('totalMode')=='range' and number(r,'lowTotal',90)<=size<=number(r,'highTotal',99):
                raise Satisfied('已满足 · 原总量在目标范围内')
            for total in totals(r,size):
                mix = mix_counts(r,total-size,a,b,{}) if total>size else None
                if mix:
                    x,y = mix
                    yield dict(total=total,tower=old,a=a+x,b=b+y,add=(x,y))
            return
        if how not in ('add','target'):
            raise ValueError('未知的普通牌数量方式')
        x,y = (number(r,key,0) for key in ('addA','addB'))
        if how=='target':
            x,y = x-a,y-b
        if min(x,y)<0 or not x+y or x%3 or y%3 or size+x+y>4000:
            raise ValueError('请至少增加一种牌，增量均须为非负三的倍数且总量不超过 4000')
        yield dict(total=size+x+y,tower=old,a=a+x,b=b+y,add=(x,y))
        return
    transfer = kind=='transfer'
    placement = r.get('placement','auto')
    if placement not in ('auto','existing','new','mixed'):
        raise ValueError('未知的增塔方式')
    if placement in ('new','mixed'):
        count = number(r,'newCount',0,16)
        if count+len(stacks)>16:
            raise ValueError('连同已有塔，总塔数不能超过 16')
        if r.get('region','auto') not in ('auto','left','right','top','bottom','center'):
            raise ValueError('未知的新塔区域')
        if 'direction' in r:
            number(r,'direction',None,3)
    if placement in ('existing','mixed') and not stacks:
        raise ValueError('来源没有可加层的塔')
    cap = min(4000-size if not transfer else sum(
        e._point(t) in normal and not e._is_protected(t) for t in source['tiles']), 16*100-old)
    how = r.get('quantity','count')
    heights = None
    if how=='manual':
        heights = r.get('heights')
        if not isinstance(heights,list) or len(heights)!=len(stacks) or any(
                type(h)!=int or not s[2]<=h<=100 for h,s in zip(heights,stacks)):
            raise ValueError('请按原塔顺序填写各塔最终高度，不可低于原高度')
        if any(len({heights[i] for i in g})>1 for g in groups(stacks)):
            raise ValueError('逐塔增高须保持原有对称组等高')
        amounts = [sum(heights)-old]
    elif how=='ratio':
        interval(r)
        if within(r,old,size):
            raise Satisfied('已满足 · 无需提高塔占比')
        amounts = range(1,cap+1)
    elif how=='multiplier' and not transfer:
        scale = number(r,'multiple',None,100,decimal=True)
        if scale<=1:
            raise ValueError('最终总量倍数须大于 1')
        amounts = [max(3,3*math.floor(size*(scale-1)/3+.5))]
    elif how=='count':
        amounts = [number(r,'amount',12)]
    else:
        raise ValueError('未知的增塔数量方式')
    for n in amounts:
        total = size if transfer else size+n
        if not 0<n<=cap or total%3 or (how=='ratio' and not within(r,old+n,total)):
            continue
        if placement=='existing' and heights is None and n%2 and all(len(g)==2 for g in groups(stacks)):
            continue
        if placement in ('new','mixed') and heights is None:
            c = count or 1
            if n < c*e._min_tower_height(len(stacks)+c)+int(placement=='mixed') and (count or n<4):
                continue
            if count and not c%2 and n%2 and placement=='new':
                continue
        mix = (0,0) if transfer else mix_counts(r,n,a,b,{})
        if not mix:
            continue
        x,y = mix
        yield dict(total=total,tower=old+n,a=a+x,b=b+y,add=(x,y),moved=n,heights=heights)


def previews(source,r):
    last = None
    found = False
    for plan in plans(source,r):
        if r['kind'] in ('append','reduce') and sum(plan['add']):
            try:
                check_layers(source,r,sum(plan['add']))
            except ValueError as exc:
                last = exc
                continue
        found = True
        yield plan
    if not found and last:
        raise last


NO_PLAN = '数量冲突，请检查目标占比、可移动牌量、补牌类型及三张成组条件'


def preview(source,r):
    plan = next(previews(source,r),None)
    if not plan:
        raise ValueError(NO_PLAN)
    return plan


def check_layers(source,r,n):
    side = r.get('side','top')
    if side not in ('top','bottom','both','random'):
        raise ValueError('未知的补牌位置')
    bottom = number(r,'bottom',max(1,2*(n//4)),n) if side=='both' else n if side=='bottom' else 0
    if r['kind']=='append' and side=='both' and not 0<bottom<n:
        raise ValueError('上下分配需要两侧都能补牌，请检查底部张数')
    normal,_ = e._parts(source)
    if not normal:
        raise ValueError('原模板没有可承接的普通牌层')
    low = number(r,'minLayers',0,50)
    high = min(number(r,'maxLayers',50,50),n,49-max(z for x,y,z in normal))
    if low>high:
        raise ValueError('新增层数与补牌张数或位置冲突')
    if 'top' in r and number(r,'top',0,n)+bottom!=n:
        raise ValueError('顶部与底部张数之和须等于新增张数')
    blocked = any(e._point(t) in normal and (e._is_protected(t) or not e._safe(e._xy(t))) for t in source['tiles'])
    if blocked and side=='bottom':
        if low or ('maxLayers' not in r and 'minLayers' not in r):
            raise ValueError('原普通牌含保护牌或边缘牌，无法抬升，请改为顶部补牌')
        high = 0
    cap = number(r,'perLayer',20 if r['kind']=='reduce' else 56)
    if not cap:
        raise ValueError('单层非塔 Tile 上限须大于零')
    available = sum(max(0,cap-c) for c in Counter(z for x,y,z in normal).values())
    if available+high*cap<n:
        raise ValueError('单层非塔 Tile 上限或最多新增层数不足')
    return bottom,low,high,cap


def fill_surface(board,r,types,rng,checkpoint):
    normal,stacks = e._parts(board)
    _,low,high,cap = check_layers(board,r,len(types))
    result = placement.solve((board['width'],board['height']), normal, stacks,
                             e._normal_symmetries(normal), r, len(types), low, high, cap, rng, checkpoint)
    if result is None:
        raise ValueError('已有层空位不足，请检查补牌位置、单层上限或最多新增层数' if not high
                         else '未找到满足承接和层数限制的合法补牌位置')
    points,shift = result
    for t in board['tiles']:
        if e._point(t) in normal:
            t['z'] += shift
    rng.shuffle(types)
    board['tiles'].extend(dict(x=x,y=y,z=z,tile_id=k) for (x,y,z),k in zip(points,types,strict=True))


def check_additions(old, normal, source, r, added):
    bottom,lo,hi,cap = check_layers(source,r,added)
    top = max(z for x,y,z in old)
    levels = max(z for x,y,z in normal)-top
    if not lo<=levels<=hi:
        raise ValueError('新增普通牌层数超出设置')
    side = r.get('side','top')
    counts = Counter(z for x,y,z in normal)
    for shift in range(levels+1):
        if (side=='top' and shift) or (side=='bottom' and shift!=levels):
            continue
        moved = {(x,y,z+shift) for x,y,z in old}
        if not moved<=normal:
            continue
        delta = normal-moved
        if any(counts[z]>cap for x,y,z in delta):
            continue
        if r['kind']=='append':
            if any((side=='top' and z<shift+top) or (side=='bottom' and z>shift)
                   or (side=='both' and shift<z<shift+top) for x,y,z in delta):
                continue
            if side=='both' and 'bottom' in r:
                if sum(z<=shift for x,y,z in delta)!=bottom:
                    continue
        return shift
    raise ValueError('补牌位置、单层上限或原牌位置与设置不一致')


def edges(point):
    x,y,z = point
    return ((x+dx,y+dy,z-1) for dx,dy in e.NEIGHBORS)


def take(board,n,rng):
    normal,_ = e._parts(board)
    by_point = {e._point(t):t for t in board['tiles'] if not e._is_protected(t)}
    axes = e._axes(normal,[])
    syms = e._normal_symmetries(normal)
    sym = rng.choice(syms) if syms else 'none'
    movable = sorted(normal & by_point.keys())
    rng.shuffle(movable)
    taken = []
    for x,y,z in sorted(movable,key=lambda p:-p[2]):
        group = {(*q,z) for q in e._orbit((x,y),axes,sym)}
        if not group<=normal or not group<=by_point.keys() or len(group)>n-len(taken):
            continue
        remaining = normal-group
        if any(not any(q in remaining for q in edges(p)) for p in remaining if p[2]==z+1):
            continue
        if z==1 and any(not any((x+i,y+j,1) in remaining for i,j in e.NEIGHBORS)
                         for x,y,k in remaining if not k):
            continue
        normal = remaining
        taken.extend(by_point[p] for p in sorted(group))
        if len(taken)==n:
            return taken
    raise ValueError('普通牌不能在保留支撑、对称和保护牌的条件下转入塔')


def extend(stacks,n,rng):
    pairs = groups(stacks)
    heights = [s[2] for s in stacks]
    while n:
        valid = [g for g in pairs if len(g)<=n and (not (n-len(g))%2 or any(len(p)==1 for p in pairs))]
        if not valid:
            raise ValueError('增量与原塔对称分组不匹配，请改为自动或新建塔')
        group = min(valid,key=lambda g:heights[g[0]]/stacks[g[0]][2]+rng.random()*.09)
        for i in group:
            heights[i] += 1
        n -= len(group)
    return heights


def new_stacks(board,r,n,towers,normal,rng):
    w,h = board['width'],board['height']
    region = r.get('region','auto')
    direction = r.get('direction')
    if region not in ('auto','left','right','top','bottom','center') or (
            direction is not None and (type(direction)!=int or direction not in range(4))):
        raise ValueError('请检查新塔区域和方向')
    count = number(r,'newCount',0,16)
    counts = [count] if count else list(range(1,min(6,n//2,16-len(towers))+1))
    rng.shuffle(counts)
    cells = {p[:2] for p in normal}
    for c in counts:
        if c+len(towers)>16 or n<c*e._min_tower_height(c+len(towers)):
            continue
        axes = (w-1,h-1)
        sym = 'y' if region in ('left','right') else 'x'
        pairs = c//2
        heights = [n//c]*pairs
        if c%2==0 and n%2:
            continue
        for i in range((n%c)//2):
            heights[i] += 1
        groups_to_add = [(x,2) for x in heights]
        if c%2:
            groups_to_add.append((n-2*sum(heights),1))
        added = []
        for height,size in groups_to_add:
            candidates = [(x,y,d) for x in range(2,min(w,15)) for y in range(2,min(h,17))
                          for d in (range(4) if direction is None else [direction])
                          if len(e._orbit((x,y),axes,sym))==size
                          and (region=='auto' or (e._sector(x,y,w,h)=='center' if region=='center'
                               else e._inside_half((x,y,height,d),region,w,h)))]
            rng.shuffle(candidates)
            for x,y,d in candidates:
                group = [(x,y,height,d)]
                if size==2:
                    group.append((*e._mirror(x,y,axes,sym),height,e._direction(d,sym)))
                elif d!=e._direction(d,sym):
                    continue
                def fits(bounds):
                    for i,t in enumerate(group):
                        box = bounds(*t)
                        if not e._inside(box,w,h) or any(e._hits(box,bounds(*p)) for p in cells):
                            return False
                        if any(e._hits(box,bounds(*q)) for q in towers+added+group[:i]):
                            return False
                    return True
                if all(fits(bounds) for bounds in e._SPRITE_RECTS):
                    added.extend(group)
                    break
            else:
                break
        else:
            return added
    raise ValueError('没有找到满足数量、方向和展开空间的新塔位置')


def grow(board,r,plan,rng):
    normal,stacks = e._parts(board)
    n = plan['moved']
    if r['kind']=='transfer':
        pool = take(board,n,rng)
        normal -= {e._point(t) for t in pool}
    else:
        pool = [dict(tile_id=k) for k,v in zip((A,B),plan['add']) for _ in range(v)]
        board['tiles'].extend(pool)
    rng.shuffle(pool)
    heights = plan['heights']
    if heights is None:
        how = r.get('placement','auto')
        if how=='auto':
            how = rng.choice(['existing','new','mixed'] if stacks else ['new'])
        amount = n if how=='existing' else rng.randrange(1,n) if how=='mixed' and n>1 else 0
        if how=='mixed' and not amount:
            raise ValueError('混合增塔需要足够的牌来同时加层与建塔')
        heights = extend(stacks,amount,rng)
    targets = [(x,y,h,d) for (x,y,_,d),h in zip(stacks,heights)]
    extra = plan['tower']-sum(heights)
    if extra:
        new = new_stacks(board,r,extra,targets,normal,rng)
        board['towers'].extend(dict(x=x,y=y,direction=d) for x,y,h,d in new)
        targets.extend(new)
    old = {(x,y):h for x,y,h,d in stacks}
    for x,y,h,d in targets:
        for z in range(old.get((x,y),0),h):
            pool.pop().update(x=x,y=y,z=z)


def validate(board,source,r,lineage):
    errors = e.validate(board,source,lineage,preserve=True)
    if errors:
        return errors
    normal,stacks = e._parts(board)
    old,previous = e._parts(source)
    counts = Counter(t['tile_id'] for t in board['tiles'])
    inventory = {e._point(t):t['tile_id'] for t in board['tiles']}
    heights = {(x,y):h for x,y,h,d in stacks}
    before = {(x,y):h for x,y,h,d in previous}
    kind = r['kind']
    def matches(plan):
        if (plan['total'],plan['a'],plan['b'],plan['tower'])!=(
                len(inventory),counts[A],counts[B],sum(heights.values())):
            return False
        return plan.get('heights') is None or plan['heights']==[heights.get(k,0) for k in before]
    plan = next((p for p in plans(source,r) if matches(p)),None)
    if not plan:
        return ['成品的塔牌、总量或 A/B 与改造设置不一致']
    dirs = {s[:2]:s[3] for s in stacks}
    if kind=='transfer' and not normal<=old:
        return ['固定总量增塔占比只能移入原普通牌，不能改动其他位置']
    if kind in ('transfer','increase'):
        new = [t for t in stacks if t[:2] not in before]
        grew = any(heights.get(k,0)>h for k,h in before.items())
        how = r.get('placement','auto')
        if (how=='existing' and new or how=='new' and grew or how=='mixed' and not (new and grew)
                or r.get('newCount') and len(new)!=r['newCount']):
            return ['增塔方式或新增塔数与设置不一致']
        if new:
            region = r.get('region','auto')
            if region in e.HALF_REGIONS and any(not e._inside_half(t,region,board['width'],board['height']) for t in new):
                return ['新塔超出指定区域']
            if region=='center' and any(e._sector(*t[:2],board['width'],board['height'])!='center' for t in new):
                return ['新塔超出中心区域']
            sym = 'y' if region in ('left','right') else 'x'
            axes = board['width']-1,board['height']-1
            for x,y,h,d in new:
                partner = e._direction(d,sym)
                if (*e._mirror(x,y,axes,sym),h,partner) not in new or r.get('direction',d) not in (d,partner):
                    return ['新塔未按指定方向镜像展开']
        if any(len({heights.get(previous[i][:2]) for i in group})>1 for group in groups(previous)):
            return ['原有对称塔组高度不匹配']
    if any(dirs.get((x,y),d)!=d for x,y,h,d in previous):
        return ['原塔方向发生变化']
    if kind in ('reduce','append'):
        if heights.keys()-before.keys() or kind=='append' and heights!=before:
            return ['不允许新增或改动未指定的塔']
    elif any(heights.get(k,0)<v for k,v in before.items()):
        return ['增塔时原塔不能减层']
    added = len(normal)-len(old)
    offset = 0
    if added>0:
        try:
            offset = check_additions(old,normal,source,r,added)
        except ValueError as exc:
            return [str(exc)]
    for t in source['tiles']:
        x,y,z = e._point(t)
        if (x,y) in before:
            if z>=heights.get((x,y),0):
                continue
        else:
            z += offset
            if kind=='transfer' and (x,y,z) not in normal and not e._is_protected(t):
                continue
            if (x,y,z) not in normal:
                return ['原普通牌位置发生变化']
        if inventory.get((x,y,z))!=t['tile_id']:
            return ['未参与改造的牌型发生变化']
    return []


def generate(source,r,seed,checkpoint,variant=0):
    rng = random.Random(seed)
    choices = []
    # Try distinct admissible totals before declaring a range exhausted.
    ranged = r.get('quantity')=='total'
    for p in previews(source,r):
        choices.append(p)
        if not ranged and len(choices)==12:
            break
    if ranged:
        rng.shuffle(choices)
    if not choices:
        raise ValueError(NO_PLAN)
    # Repeated no-refill candidates can only differ by their retained stacks.
    if r['kind']=='reduce' and not sum(choices[0]['add']) and len(choices)>1:
        index = variant % len(choices)
        choices[0],choices[index] = choices[index],choices[0]
    last = ''
    refill = r['kind'] in ('reduce','append') and any(choices[0]['add'])
    for attempt in range(4 if refill else 32):
        if checkpoint:
            checkpoint()
        index = attempt%len(choices) if ranged else min(attempt//(2 if refill else 6),len(choices)-1)
        plan = choices[index]
        board = dict(width=source.get('width',17),height=source.get('height',19),
                     tiles=[dict(t) for t in source['tiles']], towers=[dict(t) for t in source['towers']])
        try:
            if r['kind'] in ('increase','transfer'):
                grow(board,r,plan,rng)
            else:
                if r['kind']=='reduce':
                    keep = {e._xy(t):h for t,h in zip(board['towers'],plan['heights'])}
                    board['towers'] = [t for t in board['towers'] if keep[e._xy(t)]]
                    board['tiles'] = [t for t in board['tiles'] if e._xy(t) not in keep or t['z']<keep[e._xy(t)]]
                if sum(plan['add']):
                    types = [k for k,v in zip((A,B),plan['add']) for _ in range(v)]
                    fill_surface(board,r,types,rng,checkpoint)
            errors = validate(board,source,r,None)
            if not errors:
                return board
            last = errors[0]
        except ValueError as exc:
            last = str(exc)
    raise ValueError(last)
