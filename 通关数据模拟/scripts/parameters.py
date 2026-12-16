"""Search configured A/B group ranges with bounded, reproducible sampling."""

from __future__ import annotations

import random
from collections import Counter

from scenario_inputs import Parameters


def int_field(value, name, lo, hi, default=None):
    if value is None or value == "":
        if default is not None:
            return default
        raise ValueError(f"请填写{name}。")
    if isinstance(value, bool):
        raise ValueError(f"{name}须为整数。")
    try:
        number = int(value)
        if isinstance(value, float) and value != number:
            raise ValueError
    except (ValueError, TypeError, OverflowError) as exc:
        raise ValueError(f"{name}须为整数。") from exc
    if not lo <= number <= hi:
        raise ValueError(f"{name}范围为 {lo}–{hi}。")
    return number


def _bounds(ranges, key, name, low, high, defaults):
    begin = int_field(ranges.get(f"{key}_min"), f"{name}下限", low, high, defaults[0])
    end = int_field(ranges.get(f"{key}_max"), f"{name}上限", low, high, defaults[1])
    if begin > end:
        raise ValueError(f"{name}下限不能高于上限。")
    return begin, end


def _kind_range(count, lo, hi, name):
    if count == 0:
        return 0, 0
    if count % 3:
        raise ValueError(f"{name}模板格数 {count} 不是 3 的倍数，无法按三消分组推荐。")
    groups = count // 3
    low, high = (groups + hi - 1) // hi, groups // lo
    if low > high:
        raise ValueError(f"{name}有 {groups} 组，无法满足每种 {lo}–{hi} 组的设置。")
    return low, high


def limits(level):
    sizes = Counter(t.tile_id for t in level.tiles)
    return {k: {"tiles": sizes[t], "max": min(19, sizes[t] // 3)}
            for k, t in (("a", -10), ("b", -11))}


def _axis(key, ranges, original, sizes):
    kinds = key in ("a", "b")
    title = key.upper() if kinds else key.title()
    mode = ranges.get(key + "_mode", "groups" if kinds else "range")
    cap = sizes[key]["max"] if kinds else (31 if key == "seed" else 500)
    floor = int(kinds and cap > 0)
    if kinds and sizes[key]["tiles"] % 3:
        raise ValueError(f"{title} 牌量不是 3 的倍数，无法推荐。")
    prefix = key + "_kinds" if kinds and mode != "groups" else key
    if mode == "inherit":
        if original is None:
            raise ValueError(f"{title} 无原副本参数可继承。")
        v = getattr(original, prefix)
        # Historic configs can carry a nonzero placeholder for an absent group.
        # Preserve its serialized value for replay; the deal uses zero positions.
        if kinds and cap and not floor <= v <= cap:
            raise ValueError(f"原 {title} 种类 {v} 超出模板支持范围 {floor}–{cap}。")
        return v, v
    if mode == "auto":
        return (100, 100) if key == "luck" else (floor, cap)
    if mode == "groups" and kinds:
        lo, hi = _kind_range(sizes[key]["tiles"], *_bounds(ranges,key,title+" 每种组数",1,100,(1,4)), title)
        if lo > cap:
            raise ValueError(f"{title} 设定组数需要至少 {lo} 种图案，模板最多支持 {cap} 种。")
        return lo, min(hi,cap)
    if mode == "fixed":
        value = int_field(ranges.get(prefix+"_value"),title,floor,cap)
        return value, value
    if mode == "range":
        defaults = (None,None) if kinds or key+"_mode" in ranges else ((100,100) if key=="luck" else (0,31))
        return _bounds(ranges,prefix,title,floor,cap,defaults)
    raise ValueError(f"{title} 配置方式无效。")


MODES = {"quick": (12,5), "smart": (64,8), "deep": (224,12)}


class SearchPlan:
    """Lazy, bounded sampling. Only materialize the budget, never a multi-million grid."""
    def __init__(self, board, ranges, entropy, original=None, mode="quick", budget=None, reviews=None):
        if not isinstance(mode, str) or mode not in MODES:
            raise ValueError("未知搜索方式。")
        if any(not isinstance(k, str) or k.partition("_")[0] not in ("a","b","seed","luck")
               or "_" not in k for k in ranges):
            raise ValueError("存在未知搜索参数，请检查 ranges 字段。")
        size = limits(board)
        for key in ("a", "b", "seed", "luck"):
            how = ranges.get(key+"_mode", "groups" if key in ("a","b") else "range")
            prefix = key + "_kinds" if key in ("a","b") and how != "groups" else key
            allowed = {prefix+"_value"} if how=="fixed" else (
                {prefix+"_min",prefix+"_max"} if how in ("groups","range") else set())
            if any(k.startswith(key+"_") and k!=key+"_mode" and k not in allowed for k in ranges):
                raise ValueError(f"{key} 参数字段与配置方式不一致。")
        self.bounds = {k:_axis(k, ranges, original, size) for k in ("a","seed","luck","b")}
        self.mode, self.seed = mode, entropy
        self.luck_collapsed = False
        self.requested = self.bounds.copy()
        self.total = self.cardinality()
        lo, hi = self.bounds["luck"]
        if not getattr(board,"towers",()) and lo != hi:
            value = max(lo, min(100, hi))
            self.bounds["luck"] = (value,value)
            self.luck_collapsed = True
        self.unique = self.cardinality()
        n, m = MODES[mode]
        n = int_field(budget, "候选预算", 1, 500, n)
        m = int_field(reviews, "复核数量", 1, 20, min(n,m))
        if m > n:
            raise ValueError("复核数量不能超过候选预算。")
        self.count = min(n,self.unique)
        self.reviews = min(m,self.count)
        self.screen_trials = 160 if mode == "quick" else 48
        self.refine = 0 if mode=="quick" or self.reviews==self.count else min(self.count, self.reviews*2)
        self.initial = self.count if not self.refine or self.count==self.unique else max(1,self.count*2//3)

    def cardinality(self):
        n = 1
        for lo,hi in self.bounds.values():
            n *= hi-lo+1
        return n

    @property
    def units(self):
        return self.count+self.refine+self.reviews

    def decode(self, index):
        values = []
        for lo,hi in self.bounds.values():
            index, offset = divmod(index,hi-lo+1)
            values.append(lo+offset)
        return Parameters(*values)

    def explore(self):
        rng = random.Random(self.seed)
        a, seed, luck, b = self.bounds.values()
        if self.mode == "quick":
            # Preserve the original stream and order for existing callers.
            found = [Parameters(a[0],rng.randint(*seed),luck[1],b[0]),
                     Parameters(a[1],rng.randint(*seed),luck[0],b[1]),
                     Parameters(sum(a)//2,rng.randint(*seed),sum(luck)//2,sum(b)//2)]
            seen = set(found)
            for _ in range(self.count*4):
                if len(seen)>=self.count:
                    break
                p = Parameters(rng.randint(*a),rng.randint(*seed),rng.randint(*luck),rng.randint(*b))
                if p not in seen:
                    found.append(p)
                    seen.add(p)
            found = list(dict.fromkeys(found))[:self.count]
        else:
            if self.initial == self.unique:
                return [self.decode(i) for i in range(self.unique)]
            pairs = [(x,y) for x in range(a[0],a[1]+1) for y in range(b[0],b[1]+1)]
            rng.shuffle(pairs)
            corners = [tuple(x) for x in zip(a,b)] + [(sum(a)//2,sum(b)//2),(a[0],b[1]),(a[1],b[0])]
            pairs = list(dict.fromkeys(corners+pairs))
            seeds = list(range(seed[0],seed[1]+1))
            rng.shuffle(seeds)
            found = []
            for i,(x,y) in enumerate(pairs[:self.initial]):
                v = luck[0]+(luck[1]-luck[0])*i//max(1,min(self.initial,len(pairs))-1)
                found.append(Parameters(x,seeds[i%len(seeds)],v,y))
        return self.fill(found,self.initial,rng)

    def fill(self, found, n, rng):
        seen = set(found)
        if len(found)<n:
            for index in rng.sample(range(self.unique), n):
                p = self.decode(index)
                if p not in seen:
                    found.append(p)
                    if len(found)==n:
                        break
        return found

    def follow(self, explored, ordered):
        rng = random.Random(self.seed ^ 0xD33F)
        a,seed,luck,b = self.bounds.values()
        found = list(explored)
        seen = set(found)
        local_limit = self.initial + (self.count-self.initial)*3//4
        for da,db in ((0,0),(-1,0),(1,0),(0,1),(0,-1),(-2,0),(2,0),(0,-2),(0,2),(-1,1),(1,-1)):
            for center in ordered[:max(3,self.reviews)]:
                if len(found)>=local_limit:
                    break
                x,y = center.a_kinds+da,center.b_kinds+db
                if not a[0]<=x<=a[1] or not b[0]<=y<=b[1]:
                    continue
                seeds=list(range(seed[0],seed[1]+1))
                rng.shuffle(seeds)
                for k in seeds:
                    v = rng.randint(*luck) if not da and not db else center.luck
                    p=Parameters(x,k,v,y)
                    if p not in seen:
                        seen.add(p)
                        found.append(p)
                        break
        return self.fill(found,self.count,rng)[len(explored):]


def options(level, ranges, entropy, limit=12):
    return SearchPlan(level,ranges,entropy,budget=limit).explore()
