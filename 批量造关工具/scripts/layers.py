"""Allocate non-tower tiles by the largest-remainder method."""
import math

PROFILES = ('hourglass','column','middle','wave','custom')


def allocate(total, count, profile, fixed=None, base=None):
    if not count or total<count or profile not in PROFILES:
        raise ValueError('逐层分配需要足够的非塔牌和有效层数')
    if fixed is not None and (profile!='custom' or not isinstance(fixed,list) or len(fixed)!=count):
        raise ValueError('自定义张数需与非塔层数一致')
    sizes = list(fixed) if fixed is not None else [None]*count
    if any(v is not None and (type(v)!=int or not 1<=v<=4000) for v in sizes):
        raise ValueError('每层张数须为正整数，留空自动分配')
    if base is not None:
        if sizes[0] not in (None,base//4):
            raise ValueError('第一层张数与底座面积冲突，每张占 4 格')
        sizes[0] = base//4
    free = [i for i,n in enumerate(sizes) if n is None]
    left = total-sum(n or 1 for n in sizes)
    if left<0 or (not free and left):
        raise ValueError(f'逐层分配总数与 {total} 张非塔牌不符，每层至少 1 张')
    def weight(i):
        x=i/max(count-1,1)
        return {'hourglass':1+2*abs(2*x-1),'middle':3-2*abs(2*x-1),
                'wave':2+math.sin(4*math.pi*x)}.get(profile,1)
    weights = {i:weight(i) for i in free}
    scale = left/(sum(weights.values()) or 1)
    for i in free:
        sizes[i]=1+int(weights[i]*scale)
    for i in sorted(free,key=lambda i:weights[i]*scale%1,reverse=True)[:total-sum(sizes)]:
        sizes[i]+=1
    return sizes
