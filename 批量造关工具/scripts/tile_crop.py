"""Mode D geometry in the client's half-tile grid."""

from collections import defaultdict
from dataclasses import dataclass, replace
from itertools import product
import math

from engine import VECTORS, _hits, _rect
from tower_packing import SCALE, aligned_corners, best_pack, down_end_units, paired_flanks, side_line

DOWN_TOWER_LIMIT = 16
FRAME_INTERVALS = (12, 14)
DOWN = 2


def _down_room(y, count):
    """Remaining fifths, one per extra tile or SCALE per row of translation."""
    return DOWN_TOWER_LIMIT * SCALE - down_end_units(y, count)


class ManualCropRequired(ValueError):
    """Keep the original records for a human decision before cropping."""


@dataclass
class Group:
    source: tuple
    anchor: tuple
    count: int
    direction: int | None
    levels: tuple
    required: int  # Minimum retained prefix to keep every protected record.

    def visible_edge(self, axis, extreme):
        """Extreme projected anchor in integer fifths of a grid interval."""
        base = self.anchor[axis] * SCALE
        step = VECTORS[self.direction][axis] if self.direction is not None else 0
        return extreme(base, base + step * (self.count - 1))


def _xy(record):
    return record['x'], record['y']


def _pinned_tile(tile):
    return tile.get('protected') and not tile.get('cropRemovable')


def _groups(board):
    heads = {_xy(h): h for h in board['towers']}
    stacks = defaultdict(list)
    for tile in board['tiles']:
        stacks[_xy(tile)].append(tile)
    if len(heads) != len(board['towers']):
        raise ValueError('同一坐标存在重复塔头')
    if not stacks:
        raise ValueError('模板缺少牌')

    groups = []
    for source, tiles in stacks.items():
        anchor = source
        head = heads.get(source)
        if head is None:
            required = len(tiles) if any(_pinned_tile(t) for t in tiles) else 0
            groups.append(Group(source, anchor, len(tiles), None, (), required))
            continue
        layers = sorted(tiles, key=lambda tile: tile['z'])
        levels = tuple(t['z'] for t in layers)
        if len(set(levels)) != len(layers):
            raise ValueError('同座塔内存在重复层')
        required = max((i for i, t in enumerate(layers, 1) if _pinned_tile(t)), default=0)
        if head.get('protected'):
            required = max(2, required)
        direction = head['direction']
        groups.append(Group(source, anchor, len(tiles), direction, levels, required))
    return groups


def _empty_head_errors(board, groups):
    # A head without tiles has no visible footprint, but is still a source record.
    anchors = {g.anchor for g in groups if g.direction is not None}
    return [f'塔头 ({h["x"]}, {h["y"]}) 没有塔牌，请在该坐标补齐至少两张牌'
            for h in board['towers'] if _xy(h) not in anchors]


def _dimensions(groups):
    return tuple(max(g.anchor[a] for g in groups) - min(g.anchor[a] for g in groups) + 2
                 for a in (0, 1))


def dimensions(board):
    """Client width and base height, counting the 2×2 face once per anchor."""
    return _dimensions(_groups(board))


def _projection_dimensions(groups):
    # The anchor span excludes the last face. Each face covers two intervals.
    return tuple((max(g.visible_edge(axis, max) for g in groups)
                  - min(g.visible_edge(axis, min) for g in groups) + 2 * SCALE) / SCALE
                 for axis in (0, 1))


def projection_dimensions(board):
    return _projection_dimensions(_groups(board))


# coreplay_view.prefab, before device-specific safe-area adjustments (Unity units).
REFERENCE_BOARD_SIZE = (10.5, 14.56)
REFERENCE_TARGET_COLUMNS = 14
MAX_CONFIG_COLUMNS = 2 ** 31 - 1


def scaled_columns(width, target_columns):
    base = min(18, max(14, width))
    if width > 14 or target_columns <= width:
        return base
    return max(width, round(base * width / target_columns))


def max_width(target_columns=None):
    target = REFERENCE_TARGET_COLUMNS if target_columns is None else target_columns
    if type(target) is not int or not 3 <= target <= MAX_CONFIG_COLUMNS:
        raise ValueError('目标列数须为至少 3 的整数，配置为 0 时客户端关闭放大')
    return max(w for w in range(2, FRAME_INTERVALS[0] + 1)
               if scaled_columns(w, target) < REFERENCE_TARGET_COLUMNS)


def reference_scale(board, target_columns=None):
    """Client TileScaleFactor on its standard board, including height fallback."""
    groups = _groups(board)
    width, height = _dimensions(groups)
    base = min(18, max(14, width))
    target = REFERENCE_TARGET_COLUMNS if target_columns is None else target_columns
    columns = scaled_columns(width, target)
    down_end = max((down_end_units(g.anchor[1], g.count) / SCALE for g in groups if g.direction == DOWN), default=0)
    available_width, available_height = REFERENCE_BOARD_SIZE

    def grid_width(cols):
        grid = available_width / cols
        needed = max(min(20, max(16, height)) * grid + 0.32, down_end * grid)
        return grid * min(1.0, available_height / needed)

    return dict(columns=columns, factor=grid_width(columns) / grid_width(base))


def fit_errors(board, target_columns=None):
    """Check the complete visible footprint, then the active client constraints."""
    limit = max_width(target_columns)
    target = REFERENCE_TARGET_COLUMNS if target_columns is None else target_columns
    groups = _groups(board)
    width, _ = _dimensions(groups)
    visible = _projection_dimensions(groups)
    errors = _empty_head_errors(board, groups)
    if any(size > cap for size, cap in zip(visible, FRAME_INTERVALS)):
        errors.append(f'整副牌外沿占 {visible[0]:g} × {visible[1]:g} 个间隔，允许最多 12 × 14 个间隔（含展开的塔）')
    if scaled_columns(width, target) >= 14:
        errors.append(f'实际宽度 {width} 列，按目标列数 {target} 牌面不会放大，请将宽度收至 {limit} 列以内')
    for g in groups:
        if g.direction == DOWN:
            end = down_end_units(g.anchor[1], g.count)
            if end > DOWN_TOWER_LIMIT * SCALE:
                errors.append(f'向下塔 {g.anchor} 共 {g.count} 张，末端 {end / SCALE:g} 行，超过 {DOWN_TOWER_LIMIT} 行')
    return errors


def _protected_footprint(groups):
    locked = [replace(g, count=g.required) for g in groups if g.required]
    return _projection_dimensions(locked) if locked else ()


def manual_review(board, target_columns=None, *, reason, pending=True):
    groups = _groups(board)
    visible = _projection_dimensions(groups)
    records = []
    for kind, items in [('tile', board['tiles']), ('tower', board['towers'])]:
        for item in items:
            if not (item.get('protected') and not item.get('cropRemovable')):
                continue
            record = {key: item[key] for key in ('index','x','y','z','tile_id','direction') if key in item}
            records.append(dict(record, kind=kind))
    down_towers = []
    for g in groups:
        if g.direction == DOWN:
            end = down_end_units(g.anchor[1], g.count) / SCALE
            if end > DOWN_TOWER_LIMIT:
                down_towers.append(dict(x=g.anchor[0], y=g.anchor[1], end=end, limit=DOWN_TOWER_LIMIT,
                                        excess=round(end - DOWN_TOWER_LIMIT, 1)))
    return dict(pending=pending, reason=reason,
                messages=fit_errors(board, target_columns), dimensions=list(visible), limits=list(FRAME_INTERVALS),
                excess=[max(0, round(size - limit, 1)) for size, limit in zip(visible, FRAME_INTERVALS)],
                targetWidthLimit=max_width(target_columns), protectedRecords=records,
                protectedDimensions=list(_protected_footprint(groups)), downTowers=down_towers)


def _center_shift(board, *, center_visible=True):
    """Choose the closest legal integer shift to the center or to the current position."""
    groups = _groups(board)
    canvas = board.get('width', 17), board.get('height', 19)
    # Include the last face and both sprite pivots when checking physical bounds.
    envelopes = [_rect(*g.anchor, g.count, g.direction, client)
                 for g in groups if g.direction is not None for client in (False, True)]
    shifts = []
    for axis, (capacity, safe_end) in enumerate(zip(canvas, (14, 16))):
        first = min(g.anchor[axis] for g in groups)
        last = max(g.anchor[axis] for g in groups)
        # Existing margin anchors may keep their distance from the edge.
        # The 2×2 physical footprint itself has no historical exception.
        low = max(-32, -first, min(0, 2 - first))
        high = min(32, capacity - 2 - last, max(0, safe_end - last))
        for rect in envelopes:
            low = max(low, math.ceil(-rect[axis] - 1e-9))
            high = min(high, math.floor(capacity - rect[axis + 2] + 1e-9))
        if axis == 1:
            for group in groups:
                if group.direction == DOWN:
                    high = min(high, _down_room(group.anchor[1], group.count) // SCALE)
        if low > high:
            raise ValueError('当前模板的牌面、展开塔体和安全边界没有共同的整体平移范围')

        if not center_visible:
            shifts.append(max(low, min(0, high)))
            continue
        # Rendered board width is capacity+1, the face width is two. Thus
        # aligning the outer face centers is equivalent to aligning the anchor
        # extrema with (capacity-1)/2. D uses its own exact 1/5-step view.
        first_visible = min(g.visible_edge(axis, min) for g in groups)
        last_visible = max(g.visible_edge(axis, max) for g in groups)
        desired = (capacity - 1) * SCALE - first_visible - last_visible
        shift = min(range(low, high + 1), key=lambda d: (abs(2 * SCALE * d - desired), abs(d), d))
        shifts.append(shift)
    return tuple(shifts)


def is_centered(board):
    """True when a zero shift is already the closest safe, whole-board placement."""
    try:
        return _center_shift(board) == (0, 0)
    except ValueError:
        return False


def center(board):
    """Return a uniformly translated board and (dx, dy); ties favor no movement."""
    dx, dy = _center_shift(board)
    if not (dx or dy):
        return board, (0, 0)
    if any(_pinned_tile(t) for t in board['tiles']) or any(h.get('protected') for h in board['towers']):
        raise ValueError('居中需要移动含特殊属性的牌或扩展字段塔头，须保留原始位置')
    moved = dict(board)
    for key in ('tiles', 'towers'):
        moved[key] = [dict(t, x=t['x'] + dx, y=t['y'] + dy) for t in board[key]]
    return moved, (dx, dy)


def _axis_shift(first, last, capacity, preferred):
    """Clamp the preferred shift to positions with all anchors on the canvas."""
    return max(-first, min(preferred, capacity - 1 - last))


def _projection_cap(group):
    if group.direction is None:
        return group.count
    axis = 0 if VECTORS[group.direction][0] else 1
    return min(group.count, 1 + SCALE * (FRAME_INTERVALS[axis] - 2))


def _keep_count(group, dy):
    if group.direction is None:
        return group.count
    count = _projection_cap(group)
    if group.direction == DOWN:
        count = min(count, 1 + _down_room(group.anchor[1] + dy, 1))
    return count if count >= 2 else 0


def _turn(point, angle):
    x, y = point
    if angle == 90:
        return -y, x
    if angle == -90:
        return y, -x
    if angle == 180:
        return -x, -y
    return point


def _region_options(selected, tower_region):
    """Rotate a region about its source bounds, trying both nearest integer pivots."""
    center2 = tuple(min(g.source[a] for g in selected) + max(g.source[a] for g in selected)
                    for a in (0, 1))
    seen = {tuple((g.anchor, g.direction) for g in selected)}
    for heads_fixed in ((True, False) if tower_region else (False,)):
        for angle in (90, -90, 180):
            offsets = [(0, 0)]
            if not heads_fixed:
                rx, ry = _turn(center2, angle)
                hx, hy = (center2[0]-rx)/2, (center2[1]-ry)/2
                offsets = [(dx, dy) for dx in sorted({math.floor(hx), math.ceil(hx)})
                           for dy in sorted({math.floor(hy), math.ceil(hy)})]
            for dx, dy in offsets:
                changes = {}
                for g in selected:
                    x, y = g.source if heads_fixed else _turn(g.source, angle)
                    direction = (g.direction-angle//90)%4 if tower_region else None
                    changes[g.source] = replace(g, anchor=(x+dx,y+dy), direction=direction)
                state = tuple((g.anchor, g.direction) for g in changes.values())
                if state not in seen:
                    seen.add(state)
                    yield angle, heads_fixed, changes


def _placements(original):
    """Prefer unchanged placement, then one small operation before combining regions."""
    yield 'none', 0, 0, False, original
    normals = [g for g in original if g.direction is None]
    towers = [g for g in original if g.direction is not None]
    ns = list(_region_options(normals, False)) if normals and towers else []
    ts = list(_region_options(towers, True)) if towers else []

    def apply(changes):
        return [changes.get(g.source, g) for g in original]

    for ta, heads_fixed, change in ts:
        if heads_fixed:
            yield 'towerDirections', 0, ta, True, apply(change)
    for na, _, change in ns:
        yield 'normal', na, 0, False, apply(change)
    for ta, heads_fixed, change in ts:
        if normals and not heads_fixed:
            yield 'towers', 0, ta, False, apply(change)
    for angle in (90, -90, 180):
        groups = [replace(g, anchor=_turn(g.source, angle),
                          direction=(g.direction-angle//90)%4 if g.direction is not None else None)
                  for g in original]
        yield 'board', angle, angle, False, groups
    for na, _, normal_change in ns:
        for ta, heads_fixed, tower_change in ts:
            yield 'regions', na, ta, heads_fixed, apply(normal_change | tower_change)


def _face_rects(g, count, client):
    vx, vy = VECTORS[g.direction] if g.direction is not None else (0, 0)
    step = 16 / 85 if client is False else .2
    x, y = g.anchor
    faces = []
    for depth in range(count if g.direction is not None else 1):
        px, py = x + vx*depth*step, y + vy*depth*step
        face = (px, py, px+2, py+2) if client is None else _rect(px, py, client=client)
        faces.append(face)
    return faces


def _regional_canvas_caps(original, groups, canvas):
    """Stop a moved tower at the first face that worsens an existing physical margin."""
    caps = {}
    for old, g in zip(original, groups):
        if g.direction is None or (g.anchor == old.anchor and g.direction == old.direction):
            continue
        cap = _projection_cap(g)
        for client in (True, False):
            before = _face_rects(old, cap, client)
            after = _face_rects(g, cap, client)
            for depth, (first, last) in enumerate(zip(before, after)):
                if any(last[a] < min(0, first[a]) - 1e-8 or
                       last[a+2] > max(canvas[a]+1, first[a+2]) + 1e-8 for a in (0, 1)):
                    cap = depth
                    break
        caps[g.source] = cap if cap >= 2 else 0
    return caps


def _conflicts(original, groups, checkpoint=None):
    """Forbidden prefix pairs by source identity. Existing overlaps survive only at their old depths."""
    rules = []
    towers = [i for i, g in enumerate(groups) if g.direction is not None]
    faces = {}
    caps = [_projection_cap(g) for g in groups]
    def geometry(before, i, client):
        key = before, i, client
        if key not in faces:
            faces[key] = _face_rects((original if before else groups)[i], caps[i], client)
        return faces[key]

    for i in towers:
        if checkpoint:
            checkpoint()
        a = groups[i]
        for j, b in enumerate(groups):
            if i == j or (b.direction is not None and j < i):
                continue
            if a.anchor == b.anchor:
                rules.append((a.source, 1, b.source, 1))
                continue
            delta = tuple(u - v for u, v in zip(a.anchor, b.anchor))
            old_delta = tuple(u - v for u, v in zip(a.source, b.source))
            # Axis inversion preserves all intersections between rectangular faces.
            if any(delta == _turn(old_delta, ang) and
                   all(g.direction is None or g.direction == (old.direction - ang // 90) % 4
                       for g, old in ((a, original[i]), (b, original[j])))
                   for ang in (0, 180)):
                continue
            limits = {}
            for client in (True, False, None):
                # The client body also encloses the 2×2 gameplay face (None).
                body = client is not False
                if not _hits(_rect(*a.anchor, caps[i], a.direction, body),
                             _rect(*b.anchor, caps[j] if b.direction is not None else 1,
                                   b.direction or 0, body)):
                    continue
                new_b = geometry(False, j, client)
                old_a, old_b = geometry(True, i, client), geometry(True, j, client)
                for ia, rect in enumerate(geometry(False, i, client), 1):
                    for ib, other in enumerate(new_b[:limits.get(ia, len(new_b))], 1):
                        if _hits(rect, other) and not _hits(old_a[ia-1], old_b[ib-1]):
                            limits[ia] = ib
                            break
            # Longer prefixes imply all earlier faces, so discard dominated constraints.
            lowest = b.count + 1
            for ia, ib in sorted(limits.items()):
                if ib < lowest:
                    rules.append((a.source, ia, b.source, ib))
                    lowest = ib
    return rules


def _projection_conflicts(groups, checkpoint=None):
    """Forbid precisely those prefix pairs whose two outer edges span too far.

    In fifths of a grid interval, a facing pair contributes the head distance,
    a full face and one unit per extra layer pointing away from the other head.
    The whole set fits iff each pair of edges, including each single tower, fits.
    """
    rules = []
    towers = [i for i, g in enumerate(groups) if g.direction is not None]
    steps = [VECTORS[g.direction] if g.direction is not None else (0, 0) for g in groups]
    caps = [_projection_cap(g) for g in groups]
    for i in towers:
        if checkpoint:
            checkpoint()
        for j, b in enumerate(groups):
            if i == j or (b.direction is not None and j < i):
                continue
            a = groups[i]
            if any(abs(u-v)+2 > lim for u,v,lim in zip(a.anchor, b.anchor, FRAME_INTERVALS)):
                continue  # The anchor window already excludes this pair.
            for axis, extent in enumerate(FRAME_INTERVALS):
                for left, right in ((i,j), (j,i)):
                    base = groups[right].anchor[axis] - groups[left].anchor[axis] + 2
                    budget = (extent - base) * SCALE
                    nl = caps[left] if steps[left][axis] < 0 else 1
                    nr = caps[right] if steps[right][axis] > 0 else 1
                    if nl + nr - 2 <= budget:
                        continue
                    for ln in range(max(1, budget+3-nr), min(nl, budget+2)+1):
                        rn = budget+3-ln
                        rules.append((groups[left].source, ln, groups[right].source, rn))
    return rules


def _safe_prefixes(kept, rules, best_count, edge_ok, checkpoint=None):
    """Resolve each new intersection by retaining a shorter prefix on either side."""
    groups = {g.source: g for g, n in kept}
    counts = {g.source: n for g, n in kept}
    relevant = [(a, na, b, nb) for a, na, b, nb in rules
                if counts.get(a, 0) >= na and counts.get(b, 0) >= nb]
    best = None

    def choose(total, start):
        nonlocal best_count, best
        if checkpoint:
            checkpoint()
        if total <= best_count:
            return
        for k in range(start, len(relevant)):
            a, na, b, nb = relevant[k]
            if counts[a] < na or counts[b] < nb:
                continue
            options = []
            for loc, limit in ((a, na-1), (b, nb-1)):
                g = groups[loc]
                allowed = limit if g.direction is not None and limit >= 2 else 0
                if allowed >= g.required:
                    options.append((counts[loc] - allowed, loc, allowed))
            for loss, loc, limit in sorted(options):
                counts[loc] -= loss
                choose(total - loss, k + 1)
                counts[loc] += loss
            return
        result = [(g, counts[g.source]) for g, n in kept if counts[g.source]]
        if result and edge_ok(result):
            best_count = total
            best = result
    choose(sum(counts.values()), 0)
    return best


def _avoid_board_edges(kept, shift, canvas):
    """Make only the translation required to fit the rotated tower bodies, when feasible."""
    bounds = [[-min(g.anchor[a] for g, n in kept),
               canvas[a] - 1 - max(g.anchor[a] for g, n in kept)] for a in (0, 1)]
    for g, n in kept:
        if g.direction is None:
            continue
        for client in (True, False):
            rect = _rect(*g.anchor, n, g.direction, client)
            for axis, (low, high) in enumerate(bounds):
                bounds[axis] = [max(low, math.ceil(-rect[axis] - 1e-8)),
                                min(high, math.floor(canvas[axis] + 1 - rect[axis+2] + 1e-8))]
        if g.direction == DOWN:
            bounds[1][1] = min(bounds[1][1], _down_room(g.anchor[1], n) // SCALE)
    return tuple(max(low, min(d, high)) if low <= high else d
                 for d, (low, high) in zip(shift, bounds))


def _best_orientation(groups, scope, angle, canvas, width_limit, best_count, rules, canvas_caps, checkpoint=None):
    """Check all tight crop windows. A whole turn restores the kept source top-left."""
    whole = scope == 'board'
    offsets = {(g.source[0] - g.anchor[0], g.source[1] - g.anchor[1])
               for g in groups if g.required}
    if not whole and scope != 'none':
        offsets.add((0, 0))
    if len(offsets) > 1:
        return None
    fixed = next(iter(offsets), None)
    required_count = sum(bool(g.required) for g in groups)
    if fixed is not None:
        groups = [g for g in groups if all(0 <= g.anchor[a] + fixed[a] < canvas[a] for a in (0, 1))]
        if sum(bool(g.required) for g in groups) != required_count:
            return None

    total = sum(g.count for g in groups)
    if total <= best_count or not groups:
        return None
    x_span = min(width_limit - 2, FRAME_INTERVALS[0] - 2, canvas[0] - 1)
    y_span = min(FRAME_INTERVALS[1] - 2, canvas[1] - 1)
    # A counter-clockwise turn gets its source top from the rotated left edge.
    sign = -1 if whole and angle == -90 else 1
    columns = defaultdict(list)
    for group in groups:
        columns[sign * group.anchor[0]].append(group)

    def evaluate(box, right, top, bottom):
        preferred = (-bottom if angle == 180 else -right) - top if whole else 0
        dy = fixed[1] if fixed is not None else _axis_shift(top, bottom, canvas[1], preferred)
        kept = []
        locked = 0
        for g in box:
            count = min(_keep_count(g, dy), canvas_caps.get(g.source, g.count))
            if count < g.required:
                return None
            if count:
                locked += bool(g.required)
                kept.append((g, count))
        count = sum(n for g, n in kept)
        if count <= best_count or locked != required_count:
            return None
        def defines_edges(items):
            return (any(sign * g.anchor[0] == right for g, n in items)
                    and any(g.anchor[1] == top for g, n in items)
                    and any(g.anchor[1] == bottom for g, n in items))

        if rules:
            kept = _safe_prefixes(kept, rules, best_count, defines_edges, checkpoint)
            if not kept:
                return None
            count = sum(n for g, n in kept)
        elif not defines_edges(kept):
            return None
        left = min(g.anchor[0] for g, n in kept)
        last = max(g.anchor[0] for g, n in kept)
        preferred = min(g.source[0] for g, n in kept) - left if whole else 0
        dx = fixed[0] if fixed is not None else _axis_shift(left, last, canvas[0], preferred)
        shift = _avoid_board_edges(kept, (dx, dy), canvas) if whole and fixed is None else (dx, dy)
        return count, kept, shift

    left, right = min(columns), max(columns)
    top = min(g.anchor[1] for g in groups)
    bottom = max(g.anchor[1] for g in groups)
    best = None
    if right - left <= x_span and bottom - top <= y_span:
        best = evaluate(groups, right, top, bottom)
        if best:
            best_count = best[0]
            if best_count == total:
                return best

    for right in sorted(columns):
        if checkpoint:
            checkpoint()
        rows = defaultdict(list)
        for x in range(right - x_span, right + 1):
            for g in columns.get(x, ()):
                rows[g.anchor[1]].append(g)
        row_sizes = {y: sum(g.count for g in row) for y, row in rows.items()}
        for top in sorted(rows):
            ends = [y for y in range(top, top + y_span + 1) if y in rows]
            bound = sum(row_sizes[y] for y in ends)
            # Longest first gives a useful bound before checking shorter boxes.
            for bottom in reversed(ends):
                if bound <= best_count:
                    break
                box = (g for y in ends if y <= bottom for g in rows[y])
                candidate = evaluate(box, right, top, bottom)
                if candidate:
                    best = candidate
                    best_count = best[0]
                    if best_count == total:
                        return best
                bound -= row_sizes[bottom]
    return best


def _tower_row_shift(original, canvas, width_limit, checkpoint=None):
    towers = [g for g in original if g.direction is not None]
    normals = [g for g in original if g.direction is None]
    if not normals or not towers or any(g.required for g in towers):
        return None
    if (_dimensions(normals)[0] > width_limit or
            any(not (0 <= g.anchor[0] < canvas[0] and 0 <= g.anchor[1] < canvas[1]) for g in normals) or
            any(n > cap for n, cap in zip(_projection_dimensions(normals), FRAME_INTERVALS))):
        return None
    # Try nearby translations first, retaining the relative shape of each region.
    xs = [g.anchor[0] for g in normals]
    ys = [g.anchor[1] for g in normals]
    tx, ty = zip(*(g.anchor for g in towers))
    offsets = [(dx,dy) for dx in range(max(0,max(xs)-width_limit+2)-min(tx),
                                        min(canvas[0]-1,min(xs)+width_limit-2)-max(tx)+1)
               for dy in range(max(0,max(ys)-FRAME_INTERVALS[1]+2)-min(ty),
                               min(canvas[1]-1,min(ys)+FRAME_INTERVALS[1]-2)-max(ty)+1)]
    for dx,dy in sorted(offsets,key=lambda s:abs(s[0])+abs(s[1])):
        if checkpoint:
            checkpoint()
        if not (dx or dy):
            continue
        moved = [replace(g,anchor=(g.anchor[0]+dx,g.anchor[1]+dy)) if g.direction is not None else g
                 for g in original]
        if (_dimensions(moved)[0] > width_limit or any(n>cap for n,cap in zip(_projection_dimensions(moved),FRAME_INTERVALS))
                or any(_keep_count(g,0)!=g.count for g in moved)):
            continue
        caps=_regional_canvas_caps(original,moved,canvas)
        if all(caps.get(g.source,g.count)==g.count for g in moved) and not _conflicts(original,moved,checkpoint):
            return [(g,g.count) for g in moved]
    return None


def _mirror_staggered_towers(original, canvas, width_limit, checkpoint=None):
    """Keep a mirrored exterior tower group on its original staggered rows."""
    normals = [g for g in original if g.direction is None]
    towers = {g.anchor:g for g in original if g.direction is not None}
    if not normals or len(towers)<2 or any(g.count<2 for g in towers.values()):
        return None

    def fits(before, after):
        if (_dimensions(after)[0]>width_limit
                or any(v>cap for v,cap in zip(_projection_dimensions(after),FRAME_INTERVALS))
                or any(_keep_count(g,0)!=g.count for g in after if g.direction is not None)):
            return False
        caps = _regional_canvas_caps(before,after,canvas)
        return all(caps.get(g.source,g.count)==g.count for g in after) and not _conflicts(before,after,checkpoint)

    for axis in (0,1):
        cross = 1-axis
        rows = {g.anchor[cross] for g in towers.values()}
        edges = [g.anchor[cross] for g in normals]
        edge_center = (min(edges)+max(edges))/2
        if len(rows)<2 or not (min(rows)>edge_center or max(rows)<edge_center):
            continue
        inward = -1 if min(rows)>edge_center else 1
        coordinates = [g.anchor[axis] for g in normals]
        axis_sum = min(coordinates)+max(coordinates)
        def point(anchor, along):
            return (along,anchor[1]) if axis==0 else (anchor[0],along)
        def mirror(anchor):
            return point(anchor,axis_sum-anchor[axis])
        reflected = (0,3,2,1) if axis==0 else (2,1,0,3)
        plan = dict(towers)
        pairs = []
        for g in towers.values():
            partner = towers.get(mirror(g.anchor))
            if not partner or (g.levels,reflected[g.direction])!=(partner.levels,partner.direction):
                break
            if 2*g.anchor[axis]<axis_sum:
                pairs.append((g,partner))
        else:
            if not pairs:
                continue
            pairs.sort(key=lambda pair:-pair[0].anchor[axis])
            fixed = normals+[g for g in towers.values() if 2*g.anchor[axis]==axis_sum]
            outward = 1 if axis==0 else 0
            budget = 2048
            row_places = {}

            def place(i, before, placed, shifts, turn):
                nonlocal budget
                if i==len(pairs):
                    return True
                left,right = pairs[i]
                row = left.anchor[cross]
                row_already_placed = row in row_places
                directions = (left.direction,) if not turn else dict.fromkeys(
                    (left.direction,outward,reflected[outward],(left.direction+2)%4))
                cross_options = (row_places[row],) if row in row_places else range(row,row+inward*(shifts+1),inward)
                for direction in directions:
                    for along,cross_pos in product(range(max(0,left.anchor[axis]),min(canvas[axis],(axis_sum+1)//2)),cross_options):
                        if budget==0:
                            return False
                        budget -= 1
                        if checkpoint:
                            checkpoint()
                        if not 0<=cross_pos<canvas[cross] or any(
                            (row-prev)*(cross_pos-next_row)<=0 for prev,next_row in row_places.items() if prev!=row):
                            continue
                        if cross_pos!=row and any(g.anchor[cross]==row for g in fixed if g.direction is not None):
                            continue
                        anchor = (along,cross_pos) if axis==0 else (cross_pos,along)
                        other = mirror(anchor)
                        if not 0<=other[axis]<canvas[axis]:
                            continue
                        a = replace(left,anchor=anchor,direction=direction)
                        b = replace(right,anchor=other,direction=reflected[direction])
                        if any(g.required and g!=moved for g,moved in ((left,a),(right,b))):
                            continue
                        old,new = before+[left,right],placed+[a,b]
                        if not fits(old,new):
                            continue
                        row_places[row] = cross_pos
                        if place(i+1,old,new,shifts,turn):
                            plan[left.source],plan[right.source] = a,b
                            return True
                        if not row_already_placed:
                            del row_places[row]
                return False

            for shifts,turn in ((0,False),(1,False),(0,True),(2,False),(2,True)):
                row_places.clear()
                if place(0,fixed,fixed,shifts,turn):
                    return [(plan.get(g.source,g),g.count) for g in original]
    return None


def _movable_tower_layout(original, canvas, width_limit, incumbent, rigid, checkpoint=None, *, extra):
    towers=[g for g in original if g.direction is not None]
    if not towers:
        return None,None
    normals=[g for g in original if g.direction is None]
    layouts=[(0,normals)]
    if normals:
        seen={tuple(g.anchor for g in normals)}
        for angle,_,changes in _region_options(normals,False):
            groups=list(changes.values())
            shifts=[_axis_shift(min(g.anchor[a] for g in groups),max(g.anchor[a] for g in groups),
                                canvas[a],0) for a in (0,1)]
            groups=[replace(g,anchor=(g.anchor[0]+shifts[0],g.anchor[1]+shifts[1])) for g in groups]
            state=tuple(g.anchor for g in groups)
            if state not in seen and all(not g.required or g.anchor==g.source for g in groups):
                seen.add(state)
                layouts.append((angle,groups))
    # No orientation can fit a longer prefix inside the frame. Bound the
    # search up front while keeping full source lengths for the cut report.
    full = {g.source: g for g in towers}
    eligible = []
    for g in towers:
        limit = _keep_count(g, 0) if g.required else min(g.count, 1 + SCALE * (max(FRAME_INTERVALS) - 2))
        if limit < g.required:
            return None,None
        if limit >= 2:
            eligible.append(replace(g, count=limit))
    if not eligible:
        return None,None
    plan=best_pack(layouts,eligible,canvas,FRAME_INTERVALS,width_limit,DOWN_TOWER_LIMIT,incumbent,checkpoint)
    optimum = incumbent if plan is None else sum(g.count for g in plan[1]) + sum(n for _,_,_,n in plan[2])
    if not optimum:
        return None,None
    full_rigid_row = rigid and sum(n for g,n in rigid[4] if g.direction is not None)==sum(g.count for g in towers)
    if full_rigid_row and not plan:
        return None,None

    def placement(layout, kind):
        if not layout:
            return None
        angle,normals,placed=layout
        kept=[(g,g.count) for g in normals]
        kept.extend((replace(full[g.source],anchor=anchor,direction=direction),count) for g,anchor,direction,count in placed)
        return kind,angle,0,False,kept,(0,0)

    unrestricted = placement(plan,'individual')
    if plan and _already_mirrored_row(towers,plan[2]):
        return unrestricted,unrestricted
    # A quarter turn can put the non-tower region flush against the board.
    # One interval of clearance lets a neighbouring tower unfold at that edge.
    line_layouts = list(layouts)
    for angle, groups in layouts:
        if groups and not any(g.required for g in groups):
            for axis in (0, 1):
                edge = [g.anchor[axis] for g in groups]
                for delta in (1, -1):
                    if (min(edge) if delta == 1 else max(edge)) != (0 if delta == 1 else canvas[axis]-1):
                        continue
                    moved = [replace(g, anchor=(g.anchor[0]+(delta if axis==0 else 0),
                                                g.anchor[1]+(delta if axis==1 else 0))) for g in groups]
                    line_layouts.append((angle, moved))
    aligned = side_line(line_layouts,eligible,canvas,FRAME_INTERVALS,width_limit,DOWN_TOWER_LIMIT,optimum,checkpoint,extra=extra)
    scope = 'towerLine' if aligned else 'individual'
    if not aligned and len(eligible)==len(towers) and all(t.count==full[t.source].count for t in eligible):
        aligned = paired_flanks(line_layouts,eligible,canvas,FRAME_INTERVALS,width_limit,DOWN_TOWER_LIMIT,optimum,checkpoint,extra=extra)
        if aligned:
            scope = 'pairedFlanks'
    if aligned and full_rigid_row:
        retained = sum(g.count for g in aligned[1]) + sum(n for _,_,_,n in aligned[2])
        if retained < incumbent:
            aligned = None

    return placement(aligned,scope) or unrestricted,unrestricted


def _already_mirrored_row(towers, placed):
    if len(placed)!=len(towers) or not any(len({g.source[a] for g in towers})==1 for a in (0,1)):
        return False
    for axis in (0,1):
        if len({pos[1-axis] for _,pos,_,_ in placed})!=1:
            continue
        row = sorted((pos[axis],direction,count) for _,pos,direction,count in placed)
        center = row[0][0]+row[-1][0]
        mirror = (0,3,2,1) if axis==0 else (2,1,0,3)
        if row==[(center-coordinate,mirror[direction],count) for coordinate,direction,count in reversed(row)]:
            return True
    return False


def _rigid_solution(original, canvas, width_limit, total, checkpoint=None):
    best_count = 0
    winner = None
    locked_heads = {g.source for g in original if g.direction is not None and g.required}
    for scope, na, ta, heads_fixed, groups in _placements(original):
        if checkpoint:
            checkpoint()
        if any(g.source in locked_heads and g.direction != old.direction
               for g, old in zip(groups, original)):
            continue
        rules = _projection_conflicts(groups, checkpoint)
        if scope != 'none':
            rules.extend(_conflicts(original, groups, checkpoint))
        canvas_caps = _regional_canvas_caps(original, groups, canvas) if scope not in ('board', 'none') else {}
        solution = _best_orientation(groups, scope, na, canvas, width_limit, best_count, rules, canvas_caps, checkpoint)
        if solution:
            best_count, kept, shift = solution
            winner = scope, na, ta, heads_fixed, kept, shift
            if best_count == total:
                break
    return best_count, winner


def optimize(board, target_columns=None, *, checkpoint=None, alternatives=None):
    """Crop to the client frame, keeping exterior tower rows together where feasible."""
    width_limit = max_width(target_columns)
    canvas = board.get('width', 17), board.get('height', 19)
    if min(canvas) < 1:
        raise ValueError('画板宽高须为正数')
    original = _groups(board)
    if _empty_head_errors(board, original):
        raise ManualCropRequired('原模板有塔头缺少塔牌，已保留原始塔头')
    if any(size > limit for size, limit in zip(_protected_footprint(original), FRAME_INTERVALS)):
        raise ManualCropRequired('仅保留特殊牌及含扩展字段的塔，外沿仍超出 12 × 14 个间隔')
    total = len(board['tiles'])
    best_count, winner = _rigid_solution(original, canvas, width_limit, total, checkpoint)
    if (best_count < total and not any(g.required for g in original)
            and all(g.direction is None or g.count >= 2 for g in original)
            and _dimensions(original)[0] <= width_limit
            and all(n <= cap for n, cap in zip(_projection_dimensions(original), FRAME_INTERVALS))):
        # Rigid search sizes downward prefixes at their existing head row.
        # An intact region can sometimes fit by moving the whole board slightly.
        try:
            shift = _center_shift(board, center_visible=False)
        except ValueError:
            shift = None
        if shift is not None:
            winner = 'none', 0, 0, False, [(g, g.count) for g in original], shift
            best_count = total
    if best_count < total:
        shifted = (_mirror_staggered_towers(original,canvas,width_limit,checkpoint)
                   or _tower_row_shift(original,canvas,width_limit,checkpoint))
        if shifted:
            winner = 'individual',0,0,False,shifted,(0,0)
        else:
            extra = tower_cut_budget(total)
            aligned,unrestricted = _movable_tower_layout(original,canvas,width_limit,best_count,winner,checkpoint,extra=extra)
            if alternatives is not None and aligned and aligned!=unrestricted:
                baseline = unrestricted or winner
                if baseline:
                    alternatives.append(_render_placement(board,original,baseline,target_columns))
            winner = aligned or winner
    if winner is None:
        if any(g.required for g in original):
            raise ManualCropRequired('保留特殊牌或扩展字段的原始位置、方向后，无法满足宽高与向下塔限制')
        raise ManualCropRequired('没有能同时满足尺寸、向下塔和塔牌数量要求的自动裁减结果')

    return _render_placement(board,original,winner,target_columns)


def tower_cut_budget(tile_count):
    return (tile_count+19)//20


def aligned_corner_option(board, target_columns, minimum, accept, checkpoint=None):
    original = _groups(board)
    normals = [g for g in original if g.direction is None]
    towers = [g for g in original if g.direction is not None and g.count>=2]
    if len(normals)+len(towers)!=len(original):
        return None

    def render(plan):
        angle,retained,placed = plan
        kept = [(g,g.count) for g in retained]+[(replace(g,anchor=p,direction=d),n) for g,p,d,n in placed]
        return _render_placement(board,original,('towerCorners',angle,0,False,kept,(0,0)),target_columns)

    plan = aligned_corners(normals,towers,(board.get('width',17),board.get('height',19)),FRAME_INTERVALS,
                           max_width(target_columns),DOWN_TOWER_LIMIT,minimum,
                           lambda keep,placed:accept(*render((0,keep,placed))),checkpoint)
    return render(plan) if plan else None


def _render_placement(board, original, winner, target_columns):
    scope, na, ta, heads_fixed, kept, (dx, dy) = winner
    directions = {g.source: g.direction for g, count in kept if g.direction is not None}
    positions = {g.source: (g.anchor[0] + dx, g.anchor[1] + dy) for g, count in kept}
    top_z = {g.source: g.levels[count - 1] for g, count in kept if g.direction is not None}

    def retained(records, is_head):
        result = []
        for record in records:
            source = _xy(record)
            position = positions.get(source)
            if position is None or (not is_head and source in top_z and record['z'] > top_z[source]):
                continue
            row = dict(record, x=position[0], y=position[1])
            if is_head:
                row['direction'] = directions[source]
            result.append(row)
        return result

    cropped = dict(board, tiles=retained(board['tiles'], False), towers=retained(board['towers'], True))
    trims = [g.count - count for g, count in kept if g.count > count]
    report = dict(
        before=list(projection_dimensions(board)), after=list(projection_dimensions(cropped)),
        targetColumns=target_columns, rotation=na if scope == 'board' else 0, rotationScope=scope,
        normalRotation=na, towerRotation=ta, towerDirectionOnly=heads_fixed,
        removed=len(board['tiles'])-len(cropped['tiles']),
        removedTowers=len(board['towers']) - len(cropped['towers']),
        shortenedTowers=len(trims), trimmedTowerTiles=sum(trims),
    )
    if scope == 'none' and (dx or dy):
        report['boardShift'] = [dx, dy]
    if scope == 'pairedFlanks':
        depths = sorted(count for g,count in kept if g.direction is not None)
        report['towerBanks'] = [dict(depth=depth, count=depths.count(depth)) for depth in sorted(set(depths))]
    if scope in ('individual', 'towerLine', 'pairedFlanks', 'towerCorners'):
        source_dirs = {g.source:g.direction for g in original}
        report['towerMoves'] = [dict(source=list(g.source),anchor=list(g.anchor),
                                     fromDirection=source_dirs[g.source],direction=g.direction)
                                for g,count in kept if g.direction is not None and
                                (g.anchor!=g.source or g.direction!=source_dirs[g.source])]
    return cropped, report
