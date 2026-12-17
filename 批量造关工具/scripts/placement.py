"""塔占比修改工具 tower_reducer 的分层补牌搜索，独立使用批量造关的棋盘和任务生命周期。"""
from contextvars import ContextVar
from collections import Counter, defaultdict
from dataclasses import dataclass, field, replace
from hashlib import sha256
from typing import Dict, Optional, Tuple
from time import monotonic

_checkpoint = ContextVar('batch_checkpoint', default=None)


def check_cancelled():
    checkpoint = _checkpoint.get()
    if checkpoint:
        checkpoint()



def footprint(point):
    x, y = point
    return frozenset(((x, y), (x + 1, y), (x, y + 1), (x + 1, y + 1)))


def overlap_area(left, right):
    return max(0, 2 - abs(left[0] - right[0])) * max(0, 2 - abs(left[1] - right[1]))


def overlap_profile(point, adjacent_layer):
    return tuple(sorted((area for other in adjacent_layer
                         for area in (overlap_area(point, other),) if area), reverse=True))


def within_bounds(point, board, safe_bounds=(2, 14, 2, 16)):
    x, y = point
    lo_x, hi_x, lo_y, hi_y = safe_bounds
    return lo_x <= x <= hi_x and lo_y <= y <= hi_y and 0 <= x <= board[0]-2 and 0 <= y <= board[1]-2


def symmetry_orbit(point, axes, symmetries=()):
    """Close the actual source symmetry group using frozen min+max axes."""
    points = {point}
    for name in symmetries:
        if name == 'horizontal':
            points |= {(axes[0]-x, y) for x, y in tuple(points)}
        elif name == 'vertical':
            points |= {(x, axes[1]-y) for x, y in tuple(points)}
        elif name == 'rotation':
            points |= {(axes[0]-x, axes[1]-y) for x, y in tuple(points)}
        else:
            raise ValueError('unknown symmetry: '+str(name))
    return tuple(sorted(points))


VECTORS = ((0,-1),(-1,0),(0,1),(1,0))
SHIFTS = (16/85, 0.2)
EDITOR_BODY_HEIGHT = 2 * 203.81146 / 181.77777
EDITOR_PIVOT_Y = .554
CLIENT_BODY_HEIGHT = 2 * 1.8 / 1.48


def rectangle(x,y,count=1,direction=0,shift=0):
    dx,dy=VECTORS[direction]
    end_x=x+dx*shift*(count-1)
    end_y=y+dy*shift*(count-1)
    height,pivot=(EDITOR_BODY_HEIGHT,EDITOR_PIVOT_Y) if shift==SHIFTS[0] else (CLIENT_BODY_HEIGHT,.5) if shift==SHIFTS[1] else (2,.5)
    # Unity's pivot Y points upward; editor coordinates point downward.
    top=1-height*(1-pivot); bottom=1+height*pivot
    return (min(x,end_x),min(y,end_y)+top,max(x,end_x)+2,max(y,end_y)+bottom)


def separated(a,b,gap=0):
    return a[2]+gap<=b[0]+1e-9 or b[2]+gap<=a[0]+1e-9 or a[3]+gap<=b[1]+1e-9 or b[3]+gap<=a[1]+1e-9


@dataclass(frozen=True)
class PlacementOptions:
    strategy: str = 'top_first'
    max_tiles_per_layer: int = 20
    max_added_layers: int = 2
    seed: int = 0
    min_added_layers: int = 0


@dataclass(frozen=True)
class Placement:
    x: int
    y: int
    z: int
    profile: Tuple[int, ...]
    orbit: Tuple[Tuple[int, int], ...]
    tile_index: Optional[int] = None
    overlaps: Tuple[Tuple[Tuple[int, int], int], ...] = ()


@dataclass
class PlacementState:
    board: Tuple[int, int]
    layers: Dict[int, list]
    towers: Dict[int, list]
    axes: Tuple[int, int] = (0, 0)
    symmetry: Tuple[str, ...] = ()
    layer_profiles: dict = field(default_factory=dict)
    single_profile: Optional[Tuple[int, ...]] = None
    stacking_unit: Optional[int] = None
    rejected: dict = field(default_factory=dict)
    added_points: dict = field(default_factory=dict)
    flexible_profiles: bool = False
    tower_envelopes: tuple = ()
    relaxed_profiles: bool = False
    inherited_full_cover: tuple = ()


def _surface_symmetry(layers, axes):
    """Recognize visible top and projected outline independently of hidden Z.

    These are preferences only. A source can have a regular visible formation
    while a buried layer intentionally lacks the matching tile.
    """
    top = set(layers[max(layers)])
    outline = set().union(*(set(points) for points in layers.values()))
    names = ('horizontal', 'vertical', 'rotation')
    detected = tuple(name for name in names if
        (any(len(symmetry_orbit(p, axes, (name,))) > 1 for p in top) and
         set().union(*(set(symmetry_orbit(p, axes, (name,))) for p in top)) == top)
        or set().union(*(set(symmetry_orbit(p, axes, (name,))) for p in outline)) == outline)
    # A single row's half-turn and left/right mirror induce the same visible
    # permutation. Combining them invents an unrelated vertical constraint.
    chosen, seen = [], set()
    for name in detected:
        permutation=tuple(tuple(p for p in symmetry_orbit(point,axes,(name,)) if p != point)
                          for point in sorted(top))
        if permutation not in seen:
            chosen.append(name)
            seen.add(permutation)
    return tuple(chosen)


@dataclass(frozen=True)
class LayerCapacity:
    layer: int
    existing: int
    remaining_limit: int
    candidate_orbits: int
    max_feasible: int
    profiles: tuple
    side: str
    rejected: tuple


class SearchLimit(Exception):
    """The bounded search is inconclusive, not proof of geometric failure."""


@dataclass
class SearchBudget:
    remaining: int = 100000
    deadline: Optional[float] = None

    def use(self):
        check_cancelled()
        if self.deadline is not None and monotonic() >= self.deadline:
            raise SearchLimit('placement search time budget exhausted')
        self.remaining -= 1
        if self.remaining < 0:
            raise SearchLimit('placement search state budget exhausted')


def _allowed(state, z, signature):
    if state.relaxed_profiles:
        return (bool(signature) or z<=min(0,min(state.layers))) and not (set(signature)-{1,2})
    if state.flexible_profiles:
        units=set(signature)
        reference=({n for n in state.single_profile} if state.single_profile is not None
                   else {n for p in state.layer_profiles.get(z,()) for n in p})
        return bool(signature) and not (units-{1,2}) and (units.issubset(reference) if reference else len(units)==1)
    if state.single_profile is not None:
        return signature == state.single_profile
    return signature in state.layer_profiles.get(z, ())


def _inherited_units(state, z):
    """Overlap unit of the immediate lower layer, including newly placed Tiles.

    Quarter corners remain the same style regardless of how many supports are
    contacted. A lowest layer without its own supports uses the source unit,
    if one was established; absent evidence imposes no invented style.
    """
    lower = state.layers.get(z-1, ())
    supports = state.layers.get(z-2, ())
    units = {area for point in lower for area in overlap_profile(point, supports) if area in (1,2)}
    if not units and state.stacking_unit in (1,2):
        units = {state.stacking_unit}
    return units


def _upper_valid(state, target, added, partial=False):
    """Only affected original upper Tiles are revalidated; no history rewrite."""
    lower = state.layers.get(target, []) + list(added)
    for point in state.layers.get(target + 1, []):
        check_cancelled()
        if any(overlap_area(point, new) for new in added):
            signature = overlap_profile(point, lower)
            allowed = _allowed(state, target+1, signature)
            inherited=(point[0],point[1],target+1) in state.inherited_full_cover
            if inherited:
                allowed=bool(signature) and not (set(signature)-{1,2,4})
            if partial and not allowed:
                profiles = (state.single_profile,) if state.single_profile else state.layer_profiles.get(target+1, ())
                # More disjoint lower Tiles can add overlaps, never change an
                # already present overlap area. Permit only completable prefixes.
                allowed = any(not (Counter(signature)-Counter(p)) for p in profiles)
            if not signature or (4 in signature and not inherited) or not allowed:
                return False
    return True


def enumerate_legal_positions(state, target_layer, profile=None, *, provisional=False):
    """One representative Placement per complete orbit; diagnostics on state.

    ``profile`` is one exact overlap signature, or None to enumerate all legal
    signatures. The representative's orbit contains every destination point.
    """
    check_cancelled()
    rejected = Counter()
    candidates, seen = [], set()
    below = target_layer < min(state.layers)
    if target_layer > 0 and not state.layers.get(target_layer-1) and not below and not provisional:
        state.rejected = {'missing_immediate_lower': 1}
        return []
    bottom = target_layer == min(0, min(state.layers)) or below
    adjacent = state.layers.get(target_layer + (1 if bottom else -1), [])
    occupied = state.layers.get(target_layer, [])
    inherited = (_inherited_units(state, target_layer) if not bottom and target_layer > max(state.layers)
                 else {state.stacking_unit} if below and state.stacking_unit in (1,2) else set())
    for y in range(2, 17):
        check_cancelled()
        for x in range(2, 15):
            orbit = symmetry_orbit((x, y), state.axes, state.symmetry)
            if orbit in seen:
                continue
            seen.add(orbit)
            reason = None
            signatures = []
            for point in orbit:
                if not (2 <= point[0] <= 14 and 2 <= point[1] <= 16):
                    reason = 'safe_bounds'
                elif not within_bounds(point, state.board):
                    reason = 'board_bounds'
                elif any(overlap_area(point, other) for other in state.towers.get(target_layer, [])):
                    reason = 'tower_collision'
                elif any(not separated(rectangle(*point,shift=shift),rectangle(*tower,shift=shift))
                         for tower in state.tower_envelopes for shift in (0,)+SHIFTS):
                    reason = 'tower_unfolded_collision'
                elif any(overlap_area(point, other) for other in occupied):
                    reason = 'same_layer_collision'
                if reason:
                    break
                signature = overlap_profile(point, adjacent)
                if not signature and not (state.relaxed_profiles and (bottom or provisional)):
                    reason = 'unsupported'
                elif 4 in signature or any(overlap_area(point, other) == 4
                                          for z in (target_layer-1, target_layer+1)
                                          for other in state.towers.get(z, [])):
                    reason = 'full_cover'
                elif profile is not None and signature != profile:
                    reason = 'profile_mismatch'
                elif state.single_profile is not None and not (provisional and not signature) and not _allowed(state, target_layer, signature):
                    reason = 'profile_mismatch'
                elif not bottom and target_layer in state.layer_profiles and not (provisional and not signature) and not _allowed(state, target_layer, signature):
                    reason = 'profile_mismatch'
                elif inherited and not state.relaxed_profiles and not set(signature).issubset(inherited):
                    reason = 'inherited_style_mismatch'
                signatures.append(signature)
                if reason:
                    break
            if not reason and any(overlap_area(a, b) for i, a in enumerate(orbit) for b in orbit[:i]):
                reason = 'orbit_collision'
            if not reason and not state.relaxed_profiles and len(set(signatures)) != 1:
                reason = 'orbit_profile_mismatch'
            if not reason and (bottom or state.flexible_profiles) and not _upper_valid(state, target_layer, orbit, partial=True):
                reason = 'upper_profile_mismatch'
            if not reason and state.flexible_profiles and any(overlap_area(point, other)==4
                    for point in orbit for other in state.layers.get(target_layer+1,())):
                reason = 'full_cover'
            if reason:
                rejected[reason] += 1
                continue
            px, py = orbit[0]
            overlaps = tuple((other, overlap_area((px, py), other)) for other in adjacent
                             if overlap_area((px, py), other))
            candidates.append(Placement(px, py, target_layer, signatures[0], orbit, overlaps=overlaps))
    state.rejected = dict(rejected)
    return sorted(candidates, key=lambda p: (len(p.orbit), p.profile, p.orbit))


def _choose_orbits(candidates, count, budget, accept=None):
    """Stable first exact packing, with subset-sum DP and conflict-mask caching.

    Packing is NP-hard in general. Each visited state consumes a finite shared
    budget; exhaustion is exposed as search_limit, never capacity=0. The fixed
    safety region provides at most 195 candidate anchors regardless of options.
    """
    check_cancelled()
    if count == 0:
        return []
    if count < 0 or not candidates:
        return None
    cells = [frozenset().union(*(footprint(p) for p in c.orbit)) for c in candidates]
    sizes = [len(c.orbit) for c in candidates]
    conflicts = [sum(1 << j for j, other in enumerate(cells) if cell & other) for cell in cells]
    failed = set()

    def search(mask, remaining, chosen):
        budget.use()
        if remaining == 0:
            accepted = accept is None or accept(chosen)
            check_cancelled()
            return chosen if accepted else None
        key = (mask, remaining)
        if not mask or (accept is None and key in failed):
            return None
        reachable = 1
        union = set()
        for i in range(len(candidates)):
            if mask >> i & 1:
                reachable |= reachable << sizes[i]
                union.update(cells[i])
        if not reachable >> remaining & 1 or len(union)//4 < remaining:
            return None
        while mask:
            bit = mask & -mask
            i = bit.bit_length()-1
            mask ^= bit
            if sizes[i] > remaining:
                continue
            result = search(mask & ~conflicts[i], remaining-sizes[i], chosen+[candidates[i]])
            if result is not None:
                return result
        if accept is None:
            failed.add(key)
        return None

    return search((1 << len(candidates))-1, count, [])


def _random_key(seed, value):
    # Hash ordering makes the PRNG definition explicit and Python-version stable.
    return sha256((str(seed)+':'+repr(value)).encode('ascii')).digest()


def _append(state, z, choice, destinations):
    for candidate in choice:
        for x, y in candidate.orbit:
            adjacent = state.layers.get(z-1, []) if z-1 in state.layers else state.layers.get(z+1, [])
            overlaps = tuple((other, overlap_area((x,y), other)) for other in adjacent if overlap_area((x,y), other))
            destinations.append(replace(candidate, x=x, y=y, overlaps=overlaps))
            state.layers.setdefault(z, []).append((x,y))
            state.added_points.setdefault(z, []).append((x,y))


def _search_all_layers(state, needed, options, budget, *, levels=None, bottom_levels=(), bottom_target=None,
                       flexible_profiles=True):
    """Backtrack complete symmetry orbits across every original and new layer.

    The old staged result remains the incumbent. Contact count may differ
    within a uniform quarter/half overlap unit; it is not a reason to discard
    an otherwise supported centre Tile or skip original intermediate layers.
    """
    state=replace(state,flexible_profiles=flexible_profiles,layers={z:list(ps) for z,ps in state.layers.items()},
                  added_points={})
    original=set(state.layers)
    top=max(original)
    levels=list(levels) if levels is not None else sorted(original)+list(range(top+1,top+min(options.max_added_layers,needed)+1))
    best=([],(),0)
    limited=False
    if bottom_target is not None and state.relaxed_profiles:
        # Optimistic subset sums ignore collisions and future support, so they
        # can prove impossible orbit parity without rejecting a feasible split.
        # This avoids spending an entire branch budget on an odd half after a
        # central repair has already consumed the only singleton orbit.
        reachable={True:1,False:1}
        for level in levels:
            side=level in bottom_levels
            for candidate in enumerate_legal_positions(state,level,provisional=True):
                reachable[side] |= reachable[side] << len(candidate.orbit)
        if not (reachable[True] >> bottom_target & 1 and
                reachable[False] >> (needed-bottom_target) & 1):
            return best

    def finish(current, destinations, reports):
        added_layers = len(set(current.layers) - original)
        if added_layers < options.min_added_layers:
            return None
        if not _supported_layout(current, ()):
            return None
        final=[]
        for p in destinations:
            adjacent=current.layers.get(p.z-1 if p.z>min(0,min(current.layers)) else p.z+1,())
            profile=overlap_profile((p.x,p.y),adjacent)
            if not _allowed(current,p.z,profile):
                return None
            final.append(replace(p,profile=profile,overlaps=tuple((q,overlap_area((p.x,p.y),q)) for q in adjacent if overlap_area((p.x,p.y),q))))
        return final,tuple(reports),added_layers

    def visit(index,current,destinations,reports,remaining):
        nonlocal best,limited
        budget.use()
        if options.min_added_layers:
            missing_layers = options.min_added_layers - len(set(current.layers) - original)
            if missing_layers > 0 and (remaining < missing_layers
                    or sum(level not in current.layers for level in levels[index:]) < missing_layers):
                return None
        bottom_count=sum(p.z in bottom_levels for p in destinations)
        if bottom_target is not None and (bottom_count>bottom_target or
                bottom_count+remaining<bottom_target):
            return None
        if bottom_target is not None:
            bottom_capacity=sum(max(0,options.max_tiles_per_layer-len(current.layers.get(level,())))
                                for level in levels[index:] if level in bottom_levels)
            top_capacity=sum(max(0,options.max_tiles_per_layer-len(current.layers.get(level,())))
                             for level in levels[index:] if level not in bottom_levels)
            if bottom_target-bottom_count>bottom_capacity or remaining-(bottom_target-bottom_count)>top_capacity:
                return None
        if not remaining:
            if bottom_target is not None and bottom_count!=bottom_target:
                return None
            return finish(current,destinations,reports)
        if len(destinations)>len(best[0]) and _supported_layout(current, ()):
            best=(destinations,tuple(reports),len(set(current.layers)-original))
        if index==len(levels):
            return None
        if remaining>sum(max(0,options.max_tiles_per_layer-len(current.layers.get(z,()))) for z in levels[index:]):
            return None
        z=levels[index]
        # Empty new levels terminate construction; never jump a missing support.
        if z>top and z-1 not in current.layers:
            return visit(index+1,current,destinations,reports,remaining)
        maximum=min(remaining,max(0,options.max_tiles_per_layer-len(current.layers.get(z,()))))
        if bottom_target is not None:
            maximum=min(maximum,bottom_target-bottom_count if z in bottom_levels else remaining-(bottom_target-bottom_count))
        candidates=enumerate_legal_positions(current,z)
        rejected=tuple(sorted(current.rejected.items()))
        # Vary equivalent placements between batch candidates, keeping the requested end order.
        candidates.sort(key=lambda p:_random_key(options.seed,('all_layers',z,p.profile,p.orbit)))
        if current.relaxed_profiles:
            gaps=[point for level,points in current.layers.items() if level>z
                  for point in points if not overlap_profile(point,current.layers.get(level-1,()))]
            if gaps:
                # Lower support chains must be grown towards source gaps,
                # rather than filling unrelated edges first and discovering
                # several closed layers later that a centre cannot be reached.
                candidates.sort(key=lambda p:min(abs(x-u)+abs(y-v)
                    for x,y in p.orbit for u,v in gaps))
        unsupported_upper=[point for point in current.layers.get(z+1,())
                           if not overlap_profile(point,current.layers.get(z,()))]
        if unsupported_upper:
            # Repair existing consumers before spending slots on decoration.
            # Closing a layer with an unsupported upper Tile cannot succeed;
            # prune that branch before enumerating its packing combinations.
            if any(not any(overlap_area(point,q) for p in candidates for q in p.orbit)
                   for point in unsupported_upper):
                return None
            candidates.sort(key=lambda p:-sum(any(overlap_area(point,q) for q in p.orbit)
                                              for point in unsupported_upper))
        groups={}
        for p in candidates:
            groups.setdefault(() if state.relaxed_profiles else tuple(sorted(set(p.profile))),[]).append(p)
        future=sum(max(0,options.max_tiles_per_layer-len(current.layers.get(level,()))) for level in levels[index+1:])
        minimum=max(0,remaining-future)
        def supports_upper(updated):
            # Once this layer is closed, later layers cannot repair an upper
            # source Tile that still has no immediate lower support.
            return all((profile:=overlap_profile(p,updated.layers.get(z,()))) and
                       (4 not in profile or (*p,z+1) in updated.inherited_full_cover)
                       for p in updated.layers.get(z+1,()))
        counts=list(range(maximum,minimum-1,-1))
        if z in original and len(levels)>1:
            # Convex occupancy cost is an ordering preference, never a ban on
            # the denser packing required by an exact feasible solution.
            peers=[level for level in levels[index:] if level in original and
                   (bottom_target is None or (level in bottom_levels)==(z in bottom_levels))]
            target=(sum(len(current.layers.get(level,())) for level in peers)+remaining)/max(1,len(peers))
            counts.sort(key=lambda n:(abs(len(current.layers.get(z,()))+n-target),
                _random_key(options.seed,('count',z,n)) if options.strategy=='seeded_random' else -n))
        for count in counts:
            if not count:
                answer=visit(index+1,current,destinations,reports,remaining) if supports_upper(current) else None
                if answer is not None:
                    return answer
                continue
            for group in groups.values():
                answer=None
                def accept(chosen):
                    nonlocal answer
                    points=[point for p in chosen for point in p.orbit]
                    if not _upper_valid(current,z,points):
                        return False
                    updated=replace(current,layers={level:list(ps) for level,ps in current.layers.items()},
                                    added_points={level:list(ps) for level,ps in current.added_points.items()})
                    placed=list(destinations)
                    _append(updated,z,chosen,placed)
                    if not supports_upper(updated):
                        return False
                    report=LayerCapacity(z,len(current.layers.get(z,())),max(0,options.max_tiles_per_layer-len(current.layers.get(z,()))),len(candidates),count,
                        tuple(sorted({p.profile for p in chosen})),'bottom' if z in bottom_levels or z<0 else 'top',rejected)
                    answer=visit(index+1,updated,placed,reports+[report],remaining-count)
                    return answer is not None
                local=SearchBudget(min(4000,budget.remaining),budget.deadline)
                available=local.remaining
                try:
                    _choose_orbits(group,count,local,accept)
                    if answer is not None:
                        return answer
                except SearchLimit:
                    limited=True
                finally:
                    budget.remaining-=available-local.remaining
                budget.use()
        return None
    try:
        result=visit(0,state,[],[],needed)
        if result is not None:
            return result
        if limited:
            raise SearchLimit('some all-layer packing branches remain unvisited')
        return best
    except SearchLimit as exc:
        exc.best=best
        raise


def _supported_layout(state, destinations):
    layers={z:list(ps) for z,ps in state.layers.items()}
    for p in destinations:
        layers.setdefault(p.z,[]).append((p.x,p.y))
    ground=min(0,min(layers))
    return all(z==ground or (bool(profile) and
               (4 not in profile or (*point,z) in state.inherited_full_cover))
               for z,points in layers.items() for point in points
               for profile in (overlap_profile(point,layers.get(z-1,())),))


def _end_bands(state):
    """Sparse contiguous ends stop at a dense core; a plateau stays one band.

    The occupancy peak is evidence of this template's core, not a fixed two
    layer assumption. An end already at that peak consists of its outer layer.
    """
    levels=sorted(state.layers)
    peak=max(len(state.layers[z]) for z in levels)
    def band(ordered):
        result=[]
        for z in ordered:
            if result and len(state.layers[z])>=peak:
                break
            result.append(z)
        return tuple(result)
    bottom,top=band(levels),band(list(reversed(levels)))
    # With no central plateau the two sparse runs can meet. Give each original
    # layer a single side, keeping both ends available on two-layer templates.
    middle=(levels[0]+levels[-1])/2
    overlap=set(bottom)&set(top)
    if len(levels)>1 and overlap:
        bottom=tuple(z for z in bottom if z not in overlap or z<=middle)
        top=tuple(z for z in top if z not in overlap or z>middle)
    return bottom,top


def _repair_support_chains(state, needed, options, budget):
    """Grow supports down to ground before the layer-closing packing search.

    Provisional candidates are enumerated again after their lower supports are
    built. Backtrack across source gaps: the first support for one gap can block
    another. Every final source and added Tile is checked before packing begins.
    """
    start=replace(state,layers={z:list(ps) for z,ps in state.layers.items()},added_points={})
    ground=min(0,min(start.layers))

    def support(current, destinations, z, point):
        budget.use()
        profile=overlap_profile(point,current.layers.get(z-1,()))
        if 4 in profile:
            if (*point,z) in current.inherited_full_cover:
                yield current,destinations
            return
        if z==ground or profile:
            yield current,destinations
            return
        target=z-1
        if target not in state.layers or len(current.layers.get(target,()))>=options.max_tiles_per_layer:
            return
        candidates=enumerate_legal_positions(current,target,provisional=True)
        candidates=[p for p in candidates if any(overlap_area(point,q) for q in p.orbit)]
        candidates=[p for p in candidates if not any(overlap_area(q,upper)==4
            for q in p.orbit for upper in current.layers.get(target+1,()))]
        # A narrow axis-only repair can create a conspicuous one-Tile stem.
        # Prefer complete mirrored groups; singleton candidates remain in the
        # search for exact odd counts or genuinely tight geometry.
        candidates.sort(key=lambda p:(len(p.orbit)==1,len(p.orbit),
            sum(abs(x-point[0])+abs(y-point[1]) for x,y in p.orbit),
            _random_key(options.seed,('repair',target,p.orbit))))
        for candidate in candidates:
            if len(destinations)+len(candidate.orbit)>needed:
                continue
            def support_orbit(index,branch,placed):
                if index==len(candidate.orbit):
                    yield branch,placed
                    return
                for updated,added in support(branch,placed,target,candidate.orbit[index]):
                    yield from support_orbit(index+1,updated,added)
            for branch,placed in support_orbit(0,current,destinations):
                if (len(placed)+len(candidate.orbit)>needed or
                        len(branch.layers.get(target,()))+len(candidate.orbit)>options.max_tiles_per_layer):
                    continue
                legal=next((p for p in enumerate_legal_positions(branch,target)
                            if p.orbit==candidate.orbit),None)
                if legal is not None:
                    branch=replace(branch,layers={level:list(ps) for level,ps in branch.layers.items()},
                        added_points={level:list(ps) for level,ps in branch.added_points.items()})
                    placed=list(placed)
                    _append(branch,target,[legal],placed)
                    yield branch,placed

    source_points=[(z,point) for z,points in sorted(state.layers.items()) for point in points]
    def repair(index,current,placed):
        if index==len(source_points):
            return (current,placed) if _supported_layout(current,()) else None
        z,point=source_points[index]
        for branch,added in support(current,placed,z,point):
            answer=repair(index+1,branch,added)
            if answer is not None:
                return answer
        return None
    return repair(0,start,[])


def _search_directional(state, needed, options, budget, *, bands=None):
    """Repair source support gaps, then search the original selected ends.

    Logical negative levels are temporary. The caller shifts ordinary Z once,
    leaving retained towers fixed and recording the offset in the saved plan.
    """
    bottom,top=_end_bands(state) if bands is None else bands
    low,high=min(state.layers),max(state.layers)
    if state.relaxed_profiles and not _supported_layout(state,()):
        repair_budget=SearchBudget(min(20000,budget.remaining),budget.deadline)
        available=repair_budget.remaining
        try:
            repaired=_repair_support_chains(state,needed,options,repair_budget)
            if repaired is not None and _supported_layout(repaired[0],()):
                repaired_state,prefix=repaired
                result,offset=_search_directional(repaired_state,needed-len(prefix),options,repair_budget,
                    bands=(bottom,top))
                if len(result[0])+len(prefix)==needed:
                    combined=prefix+list(result[0])
                    final_layers={z:list(ps) for z,ps in state.layers.items()}
                    for p in combined:
                        final_layers.setdefault(p.z,[]).append((p.x,p.y))
                    final=[]
                    for p in combined:
                        adjacent=final_layers.get(p.z-1 if p.z>min(0,min(final_layers)) else p.z+1,())
                        final.append(replace(p,profile=overlap_profile((p.x,p.y),adjacent),
                            overlaps=tuple((q,overlap_area((p.x,p.y),q)) for q in adjacent if overlap_area((p.x,p.y),q))))
                    return (final,result[1],result[2]),offset
        except SearchLimit:
            pass
        finally:
            budget.remaining-=available-repair_budget.remaining
    best=([],(),0)
    best_offset=0
    splits=list(range(needed+1)) if options.strategy=='balanced' else [None]
    if options.strategy=='balanced':
        splits.sort(key=lambda n:(abs(needed-2*n),n>needed//2,n))
    allocations=[(0,0)] if options.min_added_layers == 0 else []
    for total in range(max(1,options.min_added_layers),min(needed,options.max_added_layers)+1):
        check_cancelled()
        if options.strategy=='top_first':
            allocations.append((0,total))
        elif options.strategy=='bottom_first':
            allocations.append((total,0))
        else:
            choices=[(below,total-below) for below in range(total+1)]
            choices.sort(key=lambda pair:(_random_key(options.seed,('extension',pair)) if options.strategy=='seeded_random' else (abs(pair[0]-pair[1]),pair[0])))
            allocations.extend(choices)
    limited=False
    trials=[(below,above,reverse) for below,above in allocations
            for reverse in ((False,True) if options.strategy=='seeded_random' else (False,))]
    for split in splits:
        for below,above,reverse in trials:
            offset=max(0,below-low)
            current=replace(state,towers={z-offset:list(ps) for z,ps in state.towers.items()})
            lower=list(range(low-1,low-below-1,-1))
            upper=list(range(high+1,high+above+1))
            if options.strategy=='top_first':
                levels=list(top)+upper
            elif options.strategy=='bottom_first':
                levels=list(bottom)+lower
            elif options.strategy=='balanced':
                levels=list(top)+list(bottom)+upper+lower
            else:
                # Construct supports before consumers. Seeded orbit ordering
                # randomizes choices across all original layers while this
                # topological order avoids starving a repairable middle layer.
                levels=sorted(state.layers,reverse=reverse)+upper+lower
            levels=list(dict.fromkeys(levels))
            bottom_levels=set(bottom)|set(lower)
            # Reserve a finite branch budget, so an unlucky packing cannot
            # monopolize all alternative allocations under the same limits.
            local=SearchBudget(min(6000 if state.relaxed_profiles else 1200,budget.remaining),budget.deadline)
            available=local.remaining
            try:
                result=_search_all_layers(current,needed,options,local,levels=levels,
                    bottom_levels=bottom_levels,bottom_target=split,
                    flexible_profiles=state.single_profile is None)
                if len(result[0])<needed and state.single_profile is not None:
                    result=_search_all_layers(current,needed,options,local,levels=levels,
                        bottom_levels=bottom_levels,bottom_target=split)
            except SearchLimit as exc:
                result=exc.best
                limited=True
            finally:
                budget.remaining-=available-local.remaining
            if len(result[0])>len(best[0]):
                best,best_offset=result,offset
            if len(result[0])==needed:
                # Count only nonempty newly constructed layers and use the
                # smallest shift actually required by their final minimum.
                actual_offset=max(0,-min([low]+[p.z for p in result[0]]))
                if actual_offset!=offset:
                    continue
                return result,offset
            try:
                budget.use()
            except SearchLimit as exc:
                exc.best=best
                raise
    if limited:
        exc=SearchLimit('some directional packing branches remain unvisited')
        exc.best=best
        raise exc
    if not best[1]:
        reports=[]
        eligible=top if options.strategy=='top_first' else bottom if options.strategy=='bottom_first' else tuple(state.layers)
        for z in eligible:
            candidates=enumerate_legal_positions(state,z)
            reports.append(LayerCapacity(z,len(state.layers[z]),max(0,options.max_tiles_per_layer-len(state.layers[z])),
                len(candidates),0,(),'bottom' if z in bottom else 'top',tuple(sorted(state.rejected.items()))))
        best=(best[0],tuple(reports),best[2])
    return best,best_offset



def reduce_layout(size, layers, stacks, symmetry, needed, options, budget):
    towers = defaultdict(list)
    for x,y,height,_ in stacks:
        for z in range(height):
            towers[z].append((x,y))
    points = [p for layer in layers.values() for p in layer]
    axes = (min(x for x,y in points)+max(x for x,y in points), min(y for x,y in points)+max(y for x,y in points))
    profiles = {z: tuple(sorted({overlap_profile(p, layers.get(z-1, [])) for p in points}))
                for z, points in layers.items() if z-1 in layers}
    all_profiles = {p for ps in profiles.values() for p in ps if p and 4 not in p}
    units = {n for p in all_profiles for n in p}
    state = PlacementState(size, dict(layers), dict(towers), axes, symmetry,
                           profiles, next(iter(all_profiles)) if len(all_profiles)==1 else None,
                           next(iter(units)) if len(units)==1 else None)
    state.tower_envelopes = tuple(stacks)
    state.inherited_full_cover = tuple((x,y,z) for z,ps in layers.items() for x,y in ps if (x,y) in layers.get(z-1,()))
    top_points = layers[max(layers)]
    if not symmetry:
        visible_axes = (min(x for x,y in top_points)+max(x for x,y in top_points),
                        min(y for x,y in top_points)+max(y for x,y in top_points))
        visible = _surface_symmetry(layers, visible_axes)
    else:
        visible = ()
    trials = []
    if visible:
        preferred = replace(state, axes=visible_axes, symmetry=visible)
        trials.append((preferred, 16000))
        if len(units)>1:
            trials.append((replace(preferred, relaxed_profiles=True), 16000))
    trials.extend([(state,10000), (replace(state, relaxed_profiles=True), budget.remaining)])
    incomplete = False
    for attempt,cap in trials:
        available = min(cap,budget.remaining)
        local = SearchBudget(available,budget.deadline)
        try:
            result,offset = _search_directional(attempt,needed,options,local)
            if len(result[0])==needed:
                return [(p.x,p.y,p.z+offset) for p in result[0]], offset
        except SearchLimit:
            incomplete = True
        finally:
            budget.remaining -= available-local.remaining
    if incomplete:
        raise SearchLimit()
    return None


def _tower_clear(point,towers):
    return all(separated(rectangle(*point,shift=shift),rectangle(*tower,shift=shift))
               for tower in towers for shift in (0,)+SHIFTS)


def _styles_valid(layers,added,units,original_layers,side):
    """Overlap unit is style; support count may vary. Preserve mixed history."""
    added_by_z=defaultdict(list)
    for x,y,z in added:
        added_by_z[z].append((x,y))
    direction=1 if side=='bottom' else -1
    for z,points in added_by_z.items():
        check_cancelled()
        adjacent=layers.get(z+direction,())
        profiles=[overlap_profile(p,adjacent) for p in points]
        new_units={area for profile in profiles for area in profile}
        if len(new_units)>1 or 4 in new_units or (units and not new_units.issubset(units)):
            return False
        reference_units={area for p in original_layers.get(z,())
                         for area in overlap_profile(p,original_layers.get(z+direction,())) if area in (1,2)}
        if len(reference_units)==1 and not new_units.issubset(reference_units):
            return False
    for z,points in layers.items():
        check_cancelled()
        lower=layers.get(z-1,())
        if not lower:
            continue
        affected=any(az in (z,z-1) for _,_,az in added)
        if not affected:
            continue
        for x,y,az in added:
            if az==z:
                profile=overlap_profile((x,y),lower)
                if not profile or 4 in profile or (units and not set(profile).issubset(units)):
                    return False
            elif az==z-1:
                for upper in points:
                    check_cancelled()
                    if overlap_area((x,y),upper):
                        profile=overlap_profile(upper,lower)
                        if 4 in profile or (units and not set(profile).issubset(units)):
                            return False
                        before=overlap_profile(upper,original_layers.get(z-1,())) if upper in original_layers.get(z,()) else ()
                        if before and overlap_area((x,y),upper) not in before:
                            return False
    return True


def _candidates(size,layers,z,side,axes,symmetries,towers,units):
    check_cancelled()
    adjacent=layers.get(z+(1 if side=='bottom' else -1),())
    reference_units={area for p in layers.get(z,()) for area in overlap_profile(p,adjacent) if area in (1,2)}
    direction=1 if side=='bottom' else -1
    inherited_units={area for p in adjacent for area in overlap_profile(p,layers.get(z+2*direction,())) if area in (1,2)}
    groups={}
    seen=set()
    for y in range(2,17):
        check_cancelled()
        for x in range(2,15):
            orbit=symmetry_orbit((x,y),axes,symmetries)
            if orbit in seen:
                continue
            seen.add(orbit)
            if any(not within_bounds(p,size) or not _tower_clear(p,towers)
                   or any(overlap_area(p,q) for q in layers.get(z,())) for p in orbit):
                continue
            if any(overlap_area(p,q) for i,p in enumerate(orbit) for q in orbit[:i]):
                continue
            signatures=[overlap_profile(p,adjacent) for p in orbit]
            signature_units=[frozenset(signature) for signature in signatures]
            if len(set(signature_units))!=1:
                continue
            signature=signatures[0]
            chosen_units=signature_units[0]
            if adjacent and (not signature or len(chosen_units)!=1 or 4 in chosen_units
                             or (units and not chosen_units.issubset(units))):
                continue
            if not adjacent and z not in layers:
                continue
            if len(reference_units)==1 and not chosen_units.issubset(reference_units):
                continue
            if len(inherited_units)==1 and not chosen_units.issubset(inherited_units):
                continue
            if any(overlap_area(p,q)==4 for p in orbit for near in (z-1,z+1) for q in layers.get(near,())):
                continue
            groups.setdefault(tuple(chosen_units),[]).append(Placement(*orbit[0],z,signature,orbit))
    return [groups[p] for p in sorted(groups,key=lambda p:(len(p),sum(p),p))]


def _choose_covering(candidates,count,upper,budget,accept):
    """Choose a full support surface, branching on the least-supported upper tile."""
    full=(1<<len(upper))-1
    covers=[sum(1<<i for i,p in enumerate(upper) if any(overlap_area(p,q) for q in c.orbit)) for c in candidates]
    conflicts=[sum(1<<j for j,d in enumerate(candidates)
                   if any(overlap_area(p,q) for p in c.orbit for q in d.orbit)) for c in candidates]
    def visit(mask,left,uncovered,chosen):
        budget.use()
        reachable=1
        for i,c in enumerate(candidates):
            if mask>>i&1: reachable|=reachable<<len(c.orbit)
        if not reachable>>left&1: return None
        if not uncovered:
            if left==0:
                accepted = accept(chosen)
                check_cancelled()
                return chosen if accepted else None
            rest=[c for i,c in enumerate(candidates) if mask>>i&1]
            extra=_choose_orbits(rest,left,budget,lambda tail:accept(chosen+tail))
            return None if extra is None else chosen+extra
        available=[i for i,c in enumerate(candidates) if mask>>i&1 and len(c.orbit)<=left]
        union=0
        for i in available: union|=covers[i]
        if uncovered & ~union: return None
        targets=[[i for i in available if covers[i]>>u&1] for u in range(len(upper)) if uncovered>>u&1]
        choices=min(targets,key=len)
        choices.sort(key=lambda i:(-bin(covers[i]&uncovered).count('1'),len(candidates[i].orbit),i))
        for i in choices:
            result=visit(mask & ~conflicts[i],left-len(candidates[i].orbit),uncovered & ~covers[i],chosen+[candidates[i]])
            if result is not None: return result
        return None
    return visit((1<<len(candidates))-1,count,full,[])


def append_layout(size,layers,symmetries,options,towers,budget,rng):
    points=[p for layer in layers.values() for p in layer]
    axes=(min(p[0] for p in points)+max(p[0] for p in points),min(p[1] for p in points)+max(p[1] for p in points))
    areas={area for z,layer in layers.items() for p in layer for area in overlap_profile(p,layers.get(z-1,())) if area in (1,2)}
    units=areas
    original_layers={z:list(points) for z,points in layers.items()}
    low,high=min(layers),max(layers)
    minimum=options['min_added_layers'] if options['layer_mode']!='auto' else 0
    maximum=min(options['max_added_layers'],options['added_tiles'])
    if minimum>maximum:
        return None
    needed=options['added_tiles']
    # At most 56 non-overlapping 2x2 footprints fit in the fixed 13x15 anchors.
    if needed>56*(maximum+(2 if options['placement_strategy']=='both' and low!=high else 1)):
        return None
    if minimum>budget.remaining or needed>56*(budget.remaining+2):
        raise SearchLimit('requested layout cannot be visited within the state budget')
    result=None
    candidate_cache={}

    def candidates(current,z,side):
        # Different quantity/layer splits often reach the same local surface.
        # Changes on the distant opposite side cannot affect these candidates;
        # the target, both neighbours and inherited-style layer fully determine
        # them. Keep absence distinct from an explicitly present empty layer.
        direction=1 if side=='bottom' else -1
        levels=sorted({z-1,z,z+1,z+2*direction})
        key=(z,side,tuple((level,tuple(current[level]) if level in current else None) for level in levels))
        if key not in candidate_cache:
            candidate_cache[key]=_candidates(size,current,z,side,axes,symmetries,towers,units)
            if rng:
                for group in candidate_cache[key]:
                    rng.shuffle(group)
        return candidate_cache[key]

    def valid_styles(current,placed):
        return all(_styles_valid(current,[p for p in placed if p[2]<=low] if side=='bottom'
                                 else [p for p in placed if p[2]>=high],units,original_layers,side)
                   for side in ('bottom','top'))

    def fill(slots,index,current,placed,remaining):
        nonlocal result
        budget.use()
        if index==len(slots):
            supported=(len(current)==1 or all(any(overlap_area((x,y),p)
                       for near in (z-1,z+1) for p in current.get(near,())) for x,y,z in placed))
            if remaining==0 and supported and valid_styles(current,placed):
                result=placed
                return True
            return False
        z,side,mandatory=slots[index]
        future=sum(s[2] for s in slots[index+1:])
        side_left=side_targets[side]-sum(1 for _,_,az in placed if (az<=low if side=='bottom' else az>=high)) if side_targets else remaining
        maximum_count=min(56,max(0,options['cap']-len(current.get(z,()))),remaining-future,side_left)
        minimum_count=1 if mandatory else 0
        if side_targets and not any(s[1]==side for s in slots[index+1:]):
            minimum_count=max(minimum_count,side_left)
        if maximum_count<minimum_count:
            return False
        groups=candidates(current,z,side)
        counts=list(range(maximum_count,minimum_count-1,-1))
        if future:
            # Exact new layers need real support surfaces. Balanced quantities
            # leave enough cards for each surface before trying dense prefixes.
            counts.sort(key=lambda count:(abs(count*(len(slots)-index)-remaining),-count))
            if not mandatory and (low==high or side=='bottom' and any(s[1]=='bottom' for s in slots[index+1:])):
                counts.remove(0)
                counts.insert(0,0)
        for count in counts:
            if count==0:
                if fill(slots,index+1,current,placed,remaining):
                    return True
                continue
            for group in groups:
                def accept(chosen):
                    additions=[(x,y,z) for candidate in chosen for x,y in candidate.orbit]
                    updated={level:list(ps) for level,ps in current.items()}
                    updated.setdefault(z,[]).extend((x,y) for x,y,_ in additions)
                    combined=placed+additions
                    if not valid_styles(updated,combined):
                        return False
                    return fill(slots,index+1,updated,combined,remaining-count)
                chosen=(_choose_covering(group,count,current[z+1],budget,accept) if side=='bottom' and z<low
                        else _choose_orbits(group,count,budget,accept))
                if chosen is not None:
                    return True
        return False

    parent_budget=budget
    incomplete=False
    def balanced(lowest,highest):
        center=(lowest+highest+1)//2
        for distance in range(highest-lowest+1):
            for n in ((center,) if distance==0 else (center-distance,center+distance)):
                if lowest<=n<=highest: yield n
    def configurations():
        for added_layers in range(minimum,maximum+1):
            if options['placement_strategy']=='both':
                for bottom_layers in balanced(0,added_layers):
                    top_layers=added_layers-bottom_layers
                    if low==high and (not bottom_layers or not top_layers): continue
                    splits=(options['top_tiles'],) if options['split_mode']=='custom' else balanced(1,needed-1)
                    for top_count in splits:
                        parent_budget.use()
                        if top_layers>top_count or bottom_layers>needed-top_count: continue
                        yield bottom_layers,top_layers,{'top':top_count,'bottom':needed-top_count}
            else:
                yield (added_layers,0,None) if options['placement_strategy']=='bottom_first' else (0,added_layers,None)
    # Explore every automatic split shallowly before spending the remaining
    # search on dense branches. Early layer counts must not starve later ones.
    # Cover all permitted layer counts before deepening a dense allocation.
    caps=(300,20000) if minimum<maximum or options['placement_strategy']=='both' else (20000,)
    trials=((cap,configuration) for cap in caps for configuration in configurations())
    for cap,(bottom_layers,top_layers,side_targets) in trials:
        parent_budget.use()
        if bottom_layers+top_layers>parent_budget.remaining:
            raise SearchLimit('layer construction exceeds remaining state budget')
        slots=[]
        if options['placement_strategy'] in ('bottom_first','both'):
            slots=([(low,'bottom',False)] if low!=high or not side_targets else [])+[(low-n,'bottom',True) for n in range(1,bottom_layers+1)]
        if options['placement_strategy'] in ('top_first','both'):
            slots+=([(high,'top',False)] if low!=high or not side_targets else [])+[(high+n,'top',True) for n in range(1,top_layers+1)]
        # An inconclusive dense low-layer trial must not consume every state
        # before a requested larger layer count gets a chance to place exactly.
        budget=SearchBudget(min(cap,parent_budget.remaining),parent_budget.deadline)
        available=budget.remaining
        try:
            if fill(slots,0,layers,[],needed):
                offset=max(0,-min(z for x,y,z in result))
                return [(x,y,z+offset) for x,y,z in result],offset
        except SearchLimit:
            incomplete=True
        finally:
            parent_budget.remaining-=available-budget.remaining
    if incomplete:
        raise SearchLimit('one or more layer-count trials remain inconclusive')
    return None



def solve(size,normal,stacks,syms,r,needed,low,high,cap,rng,checkpoint):
    layers = defaultdict(list)
    for x,y,z in sorted(normal):
        layers[z].append((x,y))
    symmetry = tuple({'x':'horizontal','y':'vertical','center':'rotation'}[s] for s in syms)
    strategy = dict(top='top_first',bottom='bottom_first',both='balanced',random='seeded_random')[r.get('side','top')]
    token = _checkpoint.set(checkpoint)
    try:
        budget = SearchBudget(24000)
        if r['kind']=='append':
            if strategy=='seeded_random':
                strategy = rng.choice(['bottom_first','top_first'])
            options = dict(added_tiles=needed, cap=cap, min_added_layers=low, max_added_layers=high, layer_mode='range',
                           placement_strategy='both' if strategy=='balanced' else strategy,
                           split_mode='custom' if 'bottom' in r else 'auto',top_tiles=needed-r.get('bottom',0))
            return append_layout(size,dict(layers),symmetry,options,stacks,budget,rng)
        options = PlacementOptions(strategy,cap,high,rng.getrandbits(32),low)
        return reduce_layout(size,dict(layers),stacks,symmetry,needed,options,budget)
    except SearchLimit:
        raise ValueError('补牌搜索达到上限，可调整补牌位置或层数后重试') from None
    finally:
        _checkpoint.reset(token)
