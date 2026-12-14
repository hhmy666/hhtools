"""Projected tile geometry for low-disturbance repair.

Use integer fifths for Mode D. Edge contact does not block a full cover.
"""
from collections import defaultdict

from engine import CROP_SCALE, VECTORS


def _geometry(analysis):
    levels = defaultdict(list)
    for tile in analysis["tiles"]:
        if tile["tower_index"] is not None:
            levels[tile["tower_index"]].append(tile["z"])
    depths = {(tower, z): i for tower, zs in levels.items() for i, z in enumerate(sorted(zs))}
    result = []
    for tile in analysis["tiles"]:
        tower = tile["tower_index"]
        vx, vy = VECTORS[analysis["towers"][tower]["direction"]] if tower is not None else (0, 0)
        depth = depths.get((tower, tile["z"]), 0)
        result.append((tile, tile["x"] * CROP_SCALE + vx * depth,
                       tile["y"] * CROP_SCALE + vy * depth))
    return result


def _overlaps(left, right):
    return abs(left[1] - right[1]) < 2*CROP_SCALE and abs(left[2] - right[2]) < 2*CROP_SCALE


def _location(tile):
    return "({},{})第{}层（Z={}）".format(tile["x"], tile["y"], tile["z"] + 1, tile["z"])


def _unsupported(geometry):
    by_z = defaultdict(list)
    for item in geometry:
        by_z[item[0]["z"]].append(item)
    return [item[0] for item in geometry if item[0]["z"] > 0
            and not any(_overlaps(item, below) for below in by_z[item[0]["z"] - 1])]


def _new_unsupported(geometry, original):
    """Existing unsupported source identities may stay at exactly the same pose."""
    baseline = {tile['index']: tile for tile in _unsupported(_geometry(original))}
    return [tile for tile in _unsupported(geometry)
            if tile.get('index') not in baseline or any(
                tile[key] != baseline[tile['index']][key] for key in ('x', 'y', 'z', 'tile_id'))]


def _covered(item, higher):
    """Exact rectangle-union coverage, using projected crop faces."""
    left, right, bottom, top = item[1] - CROP_SCALE, item[1] + CROP_SCALE, item[2] - CROP_SCALE, item[2] + CROP_SCALE
    rectangles = [(max(left, other[1] - CROP_SCALE), min(right, other[1] + CROP_SCALE),
                   max(bottom, other[2] - CROP_SCALE), min(top, other[2] + CROP_SCALE))
                  for other in higher if _overlaps(item, other)]
    if not rectangles:
        return False
    edges = sorted({left, right} | {x for rect in rectangles for x in rect[:2]})
    for x0, x1 in zip(edges, edges[1:]):
        intervals = sorted((rect[2], rect[3]) for rect in rectangles if rect[0] < x1 and rect[1] > x0)
        end = bottom
        for y0, y1 in intervals:
            if y0 > end:
                break
            end = max(end, y1)
        if end < top:
            return False
    return True


def _visible_signature(item, geometry):
    """Canonical exact visible regions of one face, in projected fifths."""
    left, right, bottom, top = item[1] - CROP_SCALE, item[1] + CROP_SCALE, item[2] - CROP_SCALE, item[2] + CROP_SCALE
    rectangles = [(max(left, other[1] - CROP_SCALE), min(right, other[1] + CROP_SCALE),
                   max(bottom, other[2] - CROP_SCALE), min(top, other[2] + CROP_SCALE))
                  for other in geometry if other[0]["z"] > item[0]["z"] and _overlaps(item, other)]
    edges = sorted({left, right} | {x for rect in rectangles for x in rect[:2]})
    result = []
    for x0, x1 in zip(edges, edges[1:]):
        intervals = sorted((rect[2], rect[3]) for rect in rectangles if rect[0] < x1 and rect[1] > x0)
        exposed, end = [], bottom
        for y0, y1 in intervals:
            if y0 > end:
                exposed.append((end, y0))
            end = max(end, y1)
        if end < top:
            exposed.append((end, top))
        exposed = tuple(exposed)
        if result and result[-1][2] == exposed:
            result[-1] = (result[-1][0], x1, exposed)
        else:
            result.append((x0, x1, exposed))
    return tuple(result)


def cover_pairs(geometry):
    """Compare consecutive occupied ordinary layers at each coordinate."""
    groups = defaultdict(lambda: defaultdict(list))
    for item in geometry:
        tile = item[0]
        if tile['tower_index'] is None:
            groups[tile['x'], tile['y']][tile['z']].append(item)
    for _, layers in sorted(groups.items()):
        levels = sorted(layers)
        for low, high in zip(levels, levels[1:]):
            if high > low + 1 and any(low < other[0]['z'] < high and _overlaps(layers[low][0], other)
                                      for other in geometry):
                continue
            for lower in layers[low]:
                for upper in layers[high]:
                    yield dict(lower_index=lower[0]['index'], upper_index=upper[0]['index'])


def analyze(board):
    """Attach membership to a newly decoded revision, preserving record IDs."""
    by_xy = {}
    for tower in board['towers']:
        by_xy.setdefault((tower['x'], tower['y']), tower['index'])
    for tile in board['tiles']:
        tile['tower_index'] = by_xy.get((tile['x'], tile['y']))
    board['issues'] = list(cover_pairs(_geometry(board)))
    return board
