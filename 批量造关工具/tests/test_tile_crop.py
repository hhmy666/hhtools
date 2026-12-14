import copy
import math
import random
import sys
import unittest
from itertools import product
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from board_codec import decode, encode, integer, message
from engine import VECTORS, _hits, _rect, validate
import pure_crop
from tile_crop import _groups, _rigid_solution, center, dimensions, fit_errors, is_centered, max_width, optimize, projection_dimensions, tower_cut_budget


def board(points=(), towers=(), canvas=(17, 19)):
    tiles = [dict(x=x, y=y, z=z, tile_id=-10) for x, y, z in points]
    heads = []
    for x, y, height, direction in towers:
        heads.append(dict(x=x, y=y, direction=direction, index=len(heads)))
        tiles.extend(dict(x=x, y=y, z=z, tile_id=-11) for z in range(height))
    for i, t in enumerate(tiles):
        t['index'] = i
    return dict(tiles=tiles, towers=heads, width=canvas[0], height=canvas[1])


def intersections(anchors, directions, sizes):
    """Identify individual intersecting source faces using the engine's physical rectangles."""
    conflicts = set()
    for client, step in [(True, .2), (False, 16 / 85), (None, .2)]:
        faces = []
        for i, ((x, y), d, n) in enumerate(zip(anchors, directions, sizes)):
            vx, vy = (0, 0) if d is None else VECTORS[d]
            for k in range(n if d is not None else 1):
                px, py = x+k*vx*step, y+k*vy*step
                rect = (px, py, px+2, py+2) if client is None else _rect(px, py, client=client)
                faces.append((i, k, rect))
        for ii, (a, ka, rect) in enumerate(faces):
            for b, kb, other in faces[ii+1:]:
                if a != b and (directions[a] is not None or directions[b] is not None) and _hits(rect, other):
                    conflicts.add((a, ka, b, kb, client))
    return conflicts


def exhaustive_count(source, target=None):
    """Enumerate retained records, not crop windows, in every supported placement."""
    heads = {(h['x'], h['y']): h['direction'] for h in source['towers']}
    stacks = {}
    for tile in source['tiles']:
        stacks.setdefault((tile['x'], tile['y']), []).append(tile)
    points = list(stacks)
    directions = [heads.get(p) for p in points]
    sizes = [len(v) for v in stacks.values()]
    before = intersections(points, directions, sizes)
    choices = [[0, *range(2, n+1)] if p in heads else [0, n] for p, n in zip(points, sizes)]
    lengths = sorted(product(*choices), key=sum, reverse=True)
    best = 0
    def transformed(indices, angle, move=True, local=True):
        pivot = complex(*[(min(points[i][a] for i in indices) + max(points[i][a] for i in indices)) / 2
                          for a in (0,1)]) if local else 0
        spin = 1j ** (angle//90)
        positions = [pivot + (complex(*points[i])-pivot)*spin if move else complex(*points[i])
                     for i in indices]
        # All members use the same rounding displacement.
        for round_x, round_y in product((math.floor, math.ceil), repeat=2):
            yield {i: ((round_x(z.real), round_y(z.imag)),
                       (directions[i]-angle//90)%4 if directions[i] is not None else None)
                   for i, z in zip(indices, positions)}

    all_indices = list(range(len(points)))
    configs = [('none', dict(enumerate(zip(points, directions))))]
    for angle in (90, -90, 180):
        configs.append(('board', next(transformed(all_indices, angle, local=False))))
    ordinary = [i for i in all_indices if directions[i] is None]
    towers = [i for i in all_indices if directions[i] is not None]
    if towers:
        normals = [v for a in (0,90,-90,180) for v in transformed(ordinary, a)] if ordinary else [{}]
        variants = [v for a in (0,90,-90,180) for move in ([False,True] if ordinary else [False])
                    for v in transformed(towers, a, move)]
        configs.extend(('local', n | t) for n, t in product(normals, variants))
    seen = set()
    for scope, config in configs:
        anchors, dirs = zip(*(config[i] for i in all_indices))
        signature = scope, anchors, dirs
        if signature in seen:
            continue
        seen.add(signature)
        forbidden = intersections(anchors, dirs, sizes) - before
        invalid_faces = set()
        if scope == 'local':
            for i in towers:
                for k in range(sizes[i]):
                    for client, step in ((False,16/85), (True,.2)):
                        def face(p, d):
                            vx, vy = VECTORS[d]
                            return _rect(p[0]+k*vx*step, p[1]+k*vy*step, client=client)
                        old = face(points[i], directions[i])
                        new = face(anchors[i], dirs[i])
                        if any(new[a]<min(old[a], 0)-1e-8 or new[a+2]>max(old[a+2], edge+1)+1e-8
                               for a,edge in enumerate((source['width'], source['height']))):
                            invalid_faces.add((i,k))
        for counts in lengths:
            if sum(counts) <= best:
                break
            kept = [i for i,n in enumerate(counts) if n]
            pos = {anchors[i] for i in kept}
            if len(pos) != len(kept):
                continue
            xs, ys = zip(*pos)
            if max(xs)-min(xs)+2 > max_width(target):
                continue
            outer = [(5*anchors[i][axis], 5*anchors[i][axis] +
                      (VECTORS[dirs[i]][axis] if dirs[i] is not None else 0)*(counts[i]-1))
                     for axis in (0,1) for i in kept]
            edges = [outer[:len(kept)], outer[len(kept):]]
            if any(max(max(pair) for pair in v) - min(min(pair) for pair in v) + 10 > span
                   for v, span in zip(edges, (60,70))):
                continue
            if max(xs)-min(xs) >= source['width'] or max(ys)-min(ys) >= source['height']:
                continue
            if scope in ('none', 'board'):
                preferred = min(points[i][1] for i in kept) - min(ys) if scope == 'board' else 0
                dy = max(-min(ys), min(preferred, source['height']-1-max(ys)))
            else:
                if min(xs)<0 or min(ys)<0 or max(xs)>=source['width'] or max(ys)>=source['height']:
                    continue
                dy = 0
            if any(dirs[i] == 2 and (anchors[i][1]+dy+1)*5+counts[i]-1 > 80 for i in kept):
                continue
            if any(counts[i]>k for i,k in invalid_faces):
                continue
            if any(counts[a]>ka and counts[b]>kb for a, ka, b, kb, client in forbidden):
                continue
            best = sum(counts)
            break
    return best


class TileCropTests(unittest.TestCase):
    def test_pure_crop_clips_tower_faces_at_the_fixed_frame(self):
        source = board([(2,5,0),(3,5,0),(13,5,0),(14,5,0),(8,16,0)],
                       [(12,8,9,3),(2,9,5,3),(13,14,9,2),(13,10,2,3)])
        clipped,report = pure_crop.clip(source)
        self.assertEqual([(h['x'],h['y'],h['direction']) for h in clipped['towers']],[(12,8,3),(13,14,2)])
        self.assertEqual([g.count for g in _groups(clipped) if g.direction is not None],[6,6])
        self.assertEqual([(t['x'],t['y']) for t in clipped['tiles'][:2]],[(3,5),(13,5)])
        self.assertEqual(report['clipRemoved'],len(source['tiles'])-14)
        self.assertEqual(report['removedTowers'],2)
        self.assertFalse(pure_crop.frame_errors(clipped))
        self.assertEqual(projection_dimensions(clipped),(12,12))

    def test_pure_alignment_moves_an_anchor_by_one_without_adding_structure_issues(self):
        source = board([(4,5,0),(12,5,0),(5,11,0),(12,11,0)])
        aligned,moves = pure_crop.align(source,None)
        self.assertEqual(moves,1)
        self.assertEqual([t['index'] for t in aligned['tiles']],[t['index'] for t in source['tiles']])
        self.assertTrue(any(a!=b for a,b in zip(aligned['tiles'],source['tiles'])))
        self.assertTrue(all(abs(a['x']-b['x'])+abs(a['y']-b['y'])<=1 for a,b in zip(aligned['tiles'],source['tiles'])))
        self.assertFalse(pure_crop.frame_errors(aligned))
        self.assertFalse(pure_crop.issues(aligned))

    def test_two_by_two_faces_use_all_layers_but_only_base_anchors(self):
        for d in range(4):
            with self.subTest(d=d):
                b = board(towers=[(8, 9, 60, d)])
                self.assertEqual(dimensions(b), (2, 2))
                self.assertEqual(bool(fit_errors(b)), d != 0)
                self.assertEqual(projection_dimensions(b), (2, 13.8) if d in (0,2) else (13.8, 2))
        b = board([(0, 0, 0), (12, 14, 8)])
        self.assertEqual(dimensions(b), (14, 16))
        self.assertTrue(fit_errors(b))
        b['tiles'][1].update(x=10,y=12)
        self.assertEqual(dimensions(b), (12, 14))
        self.assertEqual(optimize(b)[0], b)

    def test_strict_target_column_limit_and_integer_validation(self):
        b = board([(4, 1, 0), (16, 15, 1)])
        self.assertTrue(fit_errors(b, 15))
        self.assertEqual(max_width(14), 12)
        self.assertTrue(fit_errors(b, 14))
        cropped, report = optimize(b, 14)
        self.assertEqual((len(cropped['tiles']), report['targetColumns']), (1, 14))
        self.assertEqual(fit_errors(cropped, 14), [])
        self.assertEqual(dimensions(optimize(b, 12)[0]), (2, 2))
        for bad in (0, 1, 2, False, '15', 15.5):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, '目标列数'):
                optimize(b, bad)

    def test_clockwise_rotation_keeps_all_attributes_and_legal_anchors(self):
        b = board([(0, 8, 5)], [(12, 8, 4, 2)])
        src = copy.deepcopy(b)
        cropped, report = optimize(b)
        self.assertEqual(report['rotation'], 90)
        self.assertEqual(report['removed'], 0)
        self.assertEqual(cropped['towers'][0]['direction'], 1)
        self.assertEqual(dimensions(cropped), (2, 14))
        for t, original in zip(cropped['tiles'], b['tiles']):
            self.assertTrue(0 <= t['x'] < b['width'] and 0 <= t['y'] < b['height'])
            self.assertEqual((t['index'], t['tile_id'], t['z']),
                             (original['index'], original['tile_id'], original['z']))
        self.assertEqual(b, src)

    def test_movable_window_keeps_off_center_density_and_prefers_original_axis(self):
        b = board([(0, 0, 0), (16, 5, 0), (16, 6, 1), (16, 7, 2)])
        cropped, r = optimize(b)
        self.assertEqual([t['index'] for t in cropped['tiles']], [1, 2, 3])
        self.assertEqual((r['rotation'], r['removed']), (0, 1))
        self.assertEqual(optimize(b), (cropped, r))

    def test_rotation_retains_top_left_and_only_shifts_to_fit_canvas(self):
        for y, expected_y in [(1, 1), (12, 6)]:
            with self.subTest(y=y):
                b = board([(1, y, 0), (13, y, 0), (4, y+1, 1)])
                cropped, r = optimize(b)
                self.assertEqual((r['rotation'], r['removed']), (90, 0))
                self.assertEqual([(t['x'], t['y']) for t in cropped['tiles']],
                                 [(2, expected_y), (2, expected_y+12), (1, expected_y+3)])
                self.assertFalse(is_centered(cropped))

    def test_down_tower_base_at_y14_has_five_free_steps(self):
        exact = board([(x,3,0) for x in (3,8,13)], [(3,14,6,2)])
        self.assertEqual(projection_dimensions(exact), (12,14))
        self.assertEqual(fit_errors(exact), [])
        self.assertEqual(pure_crop.frame_errors(exact), [])
        over = board([(x,4,0) for x in (3,8,13)], [(3,14,7,2)])
        self.assertEqual(projection_dimensions(over), (12,13.2))
        self.assertIn('16.2', fit_errors(over)[0])
        self.assertTrue(pure_crop.frame_errors(over))

    def test_only_down_tower_prefix_is_trimmed_at_absolute_sixteenth_row(self):
        b = board(towers=[(3, 14, 7, 2), (9, 14, 7, 3)])
        b['towers'][0]['protected'] = True
        b['tiles'][4]['protected'] = True
        self.assertIn('16.2', fit_errors(b)[0])
        cropped, r = optimize(b)
        self.assertEqual(r['after'], [9.2, 3])
        self.assertEqual((r['removed'], r['trimmedTowerTiles'], r['shortenedTowers'], r['removedTowers']),
                         (1, 1, 1, 0))
        self.assertEqual([t['z'] for t in cropped['tiles'] if t['x'] == 3], list(range(6)))
        self.assertEqual(cropped['towers'], b['towers'])
        self.assertEqual(fit_errors(cropped), [])
        b['tiles'][6]['protected'] = True
        with self.assertRaisesRegex(ValueError, '特殊牌|扩展字段'):
            optimize(b)

    def test_tower_can_move_independently_of_locked_neighbor(self):
        b = board(towers=[(0, 8, 4, 0), (10, 15, 4, 2)])
        b['towers'][0]['protected'] = True
        cropped, r = optimize(b)
        self.assertEqual(cropped['towers'][0], b['towers'][0])
        self.assertEqual((len(cropped['tiles']), len(cropped['towers']), r['removed']), (8, 2, 0))
        self.assertEqual(fit_errors(cropped), [])
        self.assert_preserves_overlaps(b, cropped)

    def test_rotation_avoids_shortening_downward_tower(self):
        b = board(towers=[(3, 14, 7, 2)])
        cropped, r = optimize(b)
        self.assertEqual((r['rotationScope'], r['towerRotation'], r['removed']), ('towerDirections', 90, 0))
        self.assertEqual(cropped['towers'][0]['direction'], 1)
        self.assertEqual(fit_errors(cropped), [])

    def test_rotated_downward_end_uses_final_head_coordinate(self):
        # Original x=2 becomes rotated y=2, then the original top (14) is restored.
        b = board([(14, 14, 0)], [(2, 14, 8, 3)], canvas=(17, 30))
        cropped, r = optimize(b)
        self.assertEqual((r['rotation'], r['removed']), (-90, 0))
        self.assertEqual(cropped['towers'][0]['direction'], 0)
        self.assertEqual(fit_errors(cropped), [])

    def test_singleton_source_tower_is_removed_and_cannot_become_normal(self):
        b = board([(4, 4, 0)], [(6, 6, 1, 1)])
        cropped, r = optimize(b)
        self.assertEqual((r['removedTowers'], r['removed']), (1, 1))
        self.assertEqual(cropped['tiles'], b['tiles'][:1])
        with self.assertRaises(ValueError):
            optimize(board(towers=[(6, 6, 1, 1)]))

    def test_protected_extreme_records_cannot_be_deleted_or_rotated_apart(self):
        b = board([(0, 0, 0), (15, 0, 0)])
        for tile in b['tiles']:
            tile['protected'] = True
        with self.assertRaisesRegex(ValueError, '特殊牌|扩展字段'):
            optimize(b)

    def test_protected_tower_and_tile_extensions_survive_crop_roundtrip(self):
        head = integer(1, 1) + integer(2, 8) + integer(3, 1)
        opaque = message(17, b'opaque')
        b = board([(16, 8, 6)], [(1, 8, 5, 1), (9, 8, 4, 3)])
        for record in b['tiles'] + b['towers']:
            del record['index']
        raw = encode(b, 'source').replace(message(7, head), message(7, head + opaque))
        tile = integer(1, 1) + integer(2, 8) + integer(3, 4) + integer(4, -11)
        raw = raw.replace(message(6, tile), message(6, tile + opaque)) + message(18, b'top')
        source = decode(raw)
        cropped, r = optimize(source)
        self.assertEqual(r['removed'], 1)
        data = encode(cropped, 'result', raw)
        self.assertIn(message(7, head + opaque), data)
        self.assertIn(message(6, tile + opaque), data)
        self.assertIn(message(18, b'top'), data)
        self.assertEqual(dimensions(decode(data)), (10, 2))

    def test_negative_coordinates_and_small_canvas_remain_placeable(self):
        b = board([(-90, -100, 0), (-78, -98, 1)], canvas=(5, 14))
        cropped, r = optimize(b)
        self.assertEqual((r['rotation'], r['removed']), (90, 0))
        for t in cropped['tiles']:
            self.assertTrue(0 <= t['x'] < 5 and 0 <= t['y'] < 14)
        cropped, r = optimize(board([(0, 0, 0), (6, 9, 1)], canvas=(5, 5)))
        self.assertEqual((r['rotation'], r['removed']), (0, 1))

    def test_seeded_boards_match_independent_exhaustive_search(self):
        rng = random.Random(20261210)
        for i in range(60):
            locations = rng.sample([(x, y) for x in range(-2, 20) for y in range(-2, 22)], 5)
            b = board([(x, y, j % 3) for j, (x, y) in enumerate(locations[:3])],
                      [(x, y, rng.randint(2, 6), rng.randrange(4)) for x, y in locations[3:]],
                      canvas=(rng.randint(9, 19), rng.randint(10, 23)))
            target = rng.choice([None, 14, 12, 13])
            expected = exhaustive_count(b, target)
            with self.subTest(board=i):
                cropped, r = optimize(b, target)
                rigid, _ = _rigid_solution(_groups(b), (b['width'], b['height']), max_width(target), len(b['tiles']))
                self.assertEqual(rigid, expected)
                self.assertGreaterEqual(len(cropped['tiles']), rigid)
                self.assert_preserves_overlaps(b, cropped)
                self.assertEqual(optimize(b, target), (cropped, r))
                self.assertEqual(tuple(r['after']), projection_dimensions(cropped))
                self.assertEqual(fit_errors(cropped, target), [])

    def test_center_keeps_downward_end_inside_sixteenth_row(self):
        b = board(towers=[(8, 1, 61, 2)])
        centered, shift = center(b)
        self.assertEqual(shift, (0, 2))
        self.assertEqual(fit_errors(centered), [])
        self.assertTrue(is_centered(centered))

    def test_center_uses_d_projection_moves_every_record_and_is_idempotent(self):
        # A 27-layer rightward tower extends 5.2 points in D. At 16/85 the
        # nearest integer would be -2; the D preview requires -3 here.
        b = board([(8, 8, 3)], [(8, 7, 27, 3)])
        source = copy.deepcopy(b)
        moved, shift = center(b)
        self.assertEqual(shift, (-3, 1))
        self.assertFalse(is_centered(b))
        self.assertTrue(is_centered(moved))
        self.assertEqual(center(moved), (moved, (0, 0)))
        self.assertEqual(dimensions(moved), dimensions(b))
        for key in ('tiles', 'towers'):
            expected = [dict(t, x=t['x'] - 3, y=t['y'] + 1) for t in b[key]]
            self.assertEqual(moved[key], expected)
        self.assertEqual(source, b)

    def test_center_half_point_tie_keeps_current_coordinate(self):
        b = board([(8, 9, 0), (9, 10, 2)])
        self.assertEqual(center(b), (b, (0, 0)))

    def test_center_respects_historical_margin_and_clamps_the_other_axis_separately(self):
        b = board([(0, 2, 0), (14, 2, 1)])
        moved, shift = center(b)
        self.assertEqual(shift, (0, 7))
        self.assertTrue(is_centered(moved))
        self.assertEqual([t['x'] for t in moved['tiles']], [0, 14])

    def test_center_checks_full_client_tower_body_against_physical_board(self):
        # The rightmost projected anchor is legal at +1, but adding the 2×2
        # face would cross the physical right edge. Only zero is legal in X.
        b = board(towers=[(0, 9, 74, 3)])
        self.assertEqual(center(b)[1], (0, 0))
        impossible = board(towers=[(0, 9, 120, 3)])
        self.assertFalse(is_centered(impossible))
        with self.assertRaisesRegex(ValueError, '安全边界'):
            center(impossible)

    def test_center_explains_locked_records_only_if_shift_is_needed(self):
        for key in ('tiles', 'towers'):
            b = board(towers=[(5, 5, 2, 3)])
            b[key][0]['protected'] = True
            self.assertFalse(is_centered(b))
            with self.assertRaisesRegex(ValueError, '保留原始位置'):
                center(b)
        b = board([(8, 9, 0)])
        b['tiles'][0]['protected'] = True
        self.assertTrue(is_centered(b))
        self.assertEqual(center(b), (b, (0, 0)))

    def test_turning_a_tower_at_left_margin_chooses_inward_direction(self):
        src = board(towers=[(0, 14, 8, 2)])
        cropped, report = optimize(src)
        self.assertEqual((report['rotationScope'], report['towerRotation'], report['removed']),
                         ('towerDirections', -90, 0))
        self.assertEqual(cropped['towers'][0]['direction'], 3)
        self.assertFalse(any('展开越界' in w for w in validate(cropped, src, check_groups=False)))

    def test_projection_limits_include_every_outward_prefix_in_fifths(self):
        for direction, cap in [(0, 61), (1, 51), (2, 61), (3, 51)]:
            with self.subTest(direction=direction):
                src = board(towers=[(7, 1, cap+2, direction)])
                src['towers'][0]['protected'] = True
                cropped, r = optimize(src)
                self.assertEqual(len(cropped['tiles']), cap)
                self.assertEqual(r['trimmedTowerTiles'], 2)
                self.assertEqual(fit_errors(cropped), [])

        # Each tower on its own fits. The sixth interval of their combined
        # outward expansion is forbidden, irrespective of how it is divided.
        src = board(towers=[(3, 5, 6, 1), (12, 5, 6, 3)])
        for head in src['towers']:
            head['protected'] = True
        cropped, r = optimize(src)
        self.assertEqual((len(cropped['tiles']), r['trimmedTowerTiles']), (7, 5))
        self.assertEqual(projection_dimensions(cropped), (12, 2))

    def test_turning_or_moving_a_tower_saves_the_whole_prefix(self):
        src = board([(2, 5, 1)], [(12, 5, 7, 3), (9, 10, 2, 3)])
        src['tiles'][0]['protected'] = True
        src['towers'][1]['protected'] = True
        cropped, r = optimize(src)
        self.assertEqual(cropped['towers'][1], src['towers'][1])
        self.assertEqual(cropped['tiles'][0], src['tiles'][0])
        self.assertEqual((r['removed'], len(cropped['towers'])), (0, 2))
        self.assert_preserves_overlaps(src, cropped)
        self.assertEqual(fit_errors(cropped), [])

    def test_region_rotations_keep_unselected_records_fixed_and_every_layer(self):
        cases = [('normal', [(10, 12), (10, 11), (2, 12)], [(13, 3), (12, 3)]),
                 ('towers', [(10, 15), (7, 15), (4, 15)], [(16, 7), (6, 12)])]
        for scope, normals, heads in cases:
            with self.subTest(scope=scope):
                src = board([(*p, z) for p in normals for z in (0, 3)],
                            [(*p, 5, 2) for p in heads])
                for t in src['tiles']:
                    if ((t['x'], t['y']) in normals) != (scope == 'normal'):
                        t['protected'] = True
                cropped, r = optimize(src)
                self.assertEqual((r['rotationScope'], r['removed']), (scope, 0))
                self.assertEqual(fit_errors(cropped), [])
                if scope == 'normal':
                    self.assertEqual(cropped['towers'], src['towers'])
                else:
                    self.assertTrue(all(h['direction'] == (2-r['towerRotation']//90)%4
                                        for h in cropped['towers']))
                for old, new in zip(src['tiles'], cropped['tiles']):
                    self.assertEqual((old['index'], old['z'], old['tile_id']),
                                     (new['index'], new['z'], new['tile_id']))
                    if old.get('protected'):
                        self.assertEqual(new, old)

    def test_protected_tower_tile_preserves_direction_and_position(self):
        src = board(towers=[(7, 14, 7, 2)])
        src['tiles'][3]['protected'] = True
        cropped, r = optimize(src)
        self.assertEqual(cropped['towers'], src['towers'])
        self.assertEqual(cropped['tiles'], src['tiles'][:6])
        self.assertEqual(r['rotationScope'], 'none')

    def test_original_intersections_do_not_permit_new_intersecting_faces(self):
        # The source already has a normal face overlapping the head. Turning the
        # tower toward it can add contacts at deeper levels, including after a trim.
        src = board([(6, 13, 0), (12, 14, 1)], [(7, 14, 8, 2), (9, 15, 5, 2)])
        for target in (14, 13):
            cropped, r = optimize(src, target)
            self.assertGreaterEqual(len(cropped['tiles']), exhaustive_count(src, target))
            self.assert_preserves_overlaps(src, cropped)

    def assert_preserves_overlaps(self, src, cropped):
        source_points = {t['index']: (t['x'], t['y']) for t in src['tiles']}
        old_heads = {(h['x'], h['y']): h for h in src['towers']}
        new_heads = {h['index']: h for h in cropped['towers']}
        old_pos, new_pos, old_dirs, new_dirs, sizes = [], [], [], [], []
        for p in sorted(set(source_points.values())):
            records = [t for t in cropped['tiles'] if source_points[t['index']] == p]
            if not records:
                continue
            positions = {(t['x'], t['y']) for t in records}
            self.assertEqual(len(positions), 1)
            old_pos.append(p)
            new_pos.append(positions.pop())
            head = old_heads.get(p)
            old_dirs.append(head['direction'] if head else None)
            new_dirs.append(new_heads[head['index']]['direction'] if head else None)
            sizes.append(len(records))
        self.assertEqual(len(set(new_pos)), len(new_pos))
        self.assertLessEqual(intersections(new_pos, new_dirs, sizes),
                             intersections(old_pos, old_dirs, sizes))

    def test_independent_tower_packing_matches_small_board_enumeration(self):
        from tower_packing import best_pack

        canvas, frame = (6, 6), (5, 6)
        src = board([(0, 3, 0), (3, 2, 0), (3, 2, 1)],
                    [(1, 0, 3, 1), (5, 5, 4, 2)], canvas)
        src['tiles'][0]['protected'] = True
        groups = _groups(src)
        normals = [g for g in groups if g.direction is None]
        towers = [g for g in groups if g.direction is not None]

        def placements(tower):
            yield None
            for n, x, y, d in product(range(2, tower.count+1), range(6), range(6), range(4)):
                if d == 2 and y+1+(n-1)/5 > 6:
                    continue
                shapes = [_rect(x, y, n, d, client) for client in (True, False)]
                if any(min(rect[:2]) < -1e-8 or max(rect[2:]) > 7+1e-8 for rect in shapes):
                    continue
                vx, vy = VECTORS[d]
                yield (n, shapes, [(x, y), (x+vx*(n-1)/5, y+vy*(n-1)/5)], x)

        expected = 0
        for pair in product(*(placements(g) for g in towers)):
            kept = [p for p in pair if p]
            if len(kept) == 2 and any(_hits(a, b) for a,b in zip(kept[0][1], kept[1][1])):
                continue
            for keep_optional in (False, True):
                retained = normals if keep_optional else normals[:1]
                if any(_hits(_rect(*g.anchor, client=client), p[1][i]) for g in retained
                       for p in kept for i,client in enumerate((True, False))):
                    continue
                anchors = [g.anchor[0] for g in retained] + [p[3] for p in kept]
                if max(anchors)-min(anchors)+2 > 4:
                    continue
                points = [g.anchor for g in retained] + [pt for p in kept for pt in p[2]]
                if all(max(v)-min(v)+2 <= cap+1e-8 for v,cap in zip(zip(*points),frame)):
                    expected = max(expected, sum(g.count for g in retained)+sum(p[0] for p in kept))
        angle, retained, placed = best_pack([(0, normals)], towers, canvas, frame, 4, 6, 0)
        self.assertEqual(sum(g.count for g in retained)+sum(p[3] for p in placed), expected)
        self.assertIsNone(best_pack([(0, normals)], towers, canvas, frame, 4, 6, expected))

    def test_xkd055_staggered_towers_keep_mirror_and_all_tiles(self):
        # Source coordinates of xkd055, with the three repeated layer patterns.
        bottom = [(4,2),(12,2),(6,4),(10,4),(8,6),(6,8),(10,8),(4,10),(12,10)]
        odd = [(5,3),(11,3),(7,5),(9,5),(7,7),(9,7),(5,9),(11,9)]
        even = bottom+[(8,4),(6,6),(10,6),(8,8)]
        points = [(x,y,z) for z,layer in enumerate([bottom,odd,even,odd,even,odd,even]) for x,y in layer]
        source = board(points,[(3,13,9,2),(7,12,9,2),(9,12,9,2),(13,13,9,2)])
        cropped,report = optimize(source)
        self.assertEqual([(h['x'],h['y'],h['direction']) for h in cropped['towers']],
                         [(5,13,1),(7,12,2),(9,12,2),(11,13,3)])
        self.assertEqual(cropped['tiles'][:len(points)],source['tiles'][:len(points)])
        self.assertEqual(len(cropped['tiles']),108)
        self.assertEqual(report['removed'],0)
        self.assertEqual(fit_errors(cropped),[])
        self.assert_preserves_overlaps(source,cropped)

    def test_mirrored_tower_banks_with_two_depths(self):
        from tower_packing import paired_flanks

        canvas = (8,8)
        src = board([(3,y,0) for y in range(1,6)],
                    [(0,1,2,2),(0,5,2,0),(6,1,3,2),(6,5,3,0)], canvas)
        groups = _groups(src)
        normals = [g for g in groups if g.direction is None]
        towers = [g for g in groups if g.direction is not None]
        def solve(towers):
            return paired_flanks([(0,normals)], towers, canvas, canvas, 8, 16, len(src['tiles']),extra=tower_cut_budget(len(src['tiles'])))
        _, retained, plan = solve(towers)
        self.assertEqual(retained, normals)
        pairs = sorted((p[0],p[1],n,d) for _,p,d,n in plan)
        left_top,left_bottom,right_top,right_bottom = pairs
        self.assertLess(left_top[0], 3)
        self.assertGreater(right_top[0], 3)
        self.assertEqual(left_top[1], right_top[1])
        self.assertEqual(left_bottom[1], right_bottom[1])
        for top,bottom,depth in [(left_top,left_bottom,2),(right_top,right_bottom,3)]:
            self.assertEqual((top[0],top[2],bottom[2]), (bottom[0],depth,depth))
            self.assertEqual((2,1,0,3)[top[3]], bottom[3])
        self.assertIsNone(solve(towers[:-1]))

    def test_exterior_tower_rows(self):
        for name, count, depths in [('n2049',72,[17,17]), ('hr0143',120,[6,8,10,8,6]),
                                     ('zm0045plus',100,[11,13,13])]:
            with self.subTest(name=name):
                path = Path.home()/f'tileleveltemplate/Template/{name}_m.bytes'
                if not path.is_file():
                    self.skipTest(f'本机未安装 {name} 模板')
                raw = path.read_bytes()
                src = decode(raw)
                cropped, report = optimize(src)
                self.assertEqual(report['rotationScope'], 'towerLine')
                self.assert_preserves_overlaps(src, cropped)
                groups = _groups(decode(encode(cropped, name+'row',raw)))
                line = sorted((g for g in groups if g.direction is not None),key=lambda g:g.anchor[1])
                normals = [g for g in groups if g.direction is None]
                xs, ys = zip(*(g.anchor for g in line))
                self.assertEqual(len(set(xs)), 1)
                self.assertEqual(len(set(b-a for a,b in zip(ys,ys[1:]))),1)
                self.assertEqual([g.count for g in line],depths)
                self.assertEqual(len(cropped['tiles']),count)
                self.assertEqual(fit_errors(cropped),[])
                tips = [5*g.anchor[1] + VECTORS[g.direction][1]*(g.count-1) for g in line]
                edges = [5*y for y in ys]+tips
                self.assertLessEqual(abs(min(edges)+max(edges)-5*(min(g.anchor[1] for g in normals)+max(g.anchor[1] for g in normals))),5)
                if name == 'n2049':
                    self.assertEqual([g.direction for g in line], [0,2])
                if name == 'zm0045plus':
                    self.assertLessEqual(xs[0]+2,min(g.anchor[0] for g in normals))
                if name == 'hr0143':
                    self.assertEqual(len({g.direction for g in line}),1)

    def test_real_region_rotation_and_dense_crop_roundtrip(self):
        for name, count, retained, size in [('n6226', 102, 102, (10,13.6)),
                                             ('n2049', 78, 72, (11,14)),
                                             ('hr0203', 114, 110, (12,14)),
                                             ('fixedzm0015plus', 105, 101, (12,14)),
                                             ('mxd0001', 108, 99, (12,14))]:
            with self.subTest(name=name):
                path = Path.home() / f'tileleveltemplate/Template/{name}_m.bytes'
                if not path.is_file():
                    self.skipTest(f'本机未安装 {name} 模板')
                raw = path.read_bytes()
                src = decode(raw)
                cropped, r = optimize(src)
                self.assertEqual((len(src['tiles']), len(cropped['tiles'])), (count, retained))
                self.assertEqual(r['removed'], count-retained)
                self.assertEqual((r['shortenedTowers'], r['removedTowers']), (0, 0))
                self.assertEqual(len(cropped['towers']), len(src['towers']))
                if name == 'n6226':
                    self.assertEqual(len(r['towerMoves']), 5)
                    for move in r['towerMoves']:
                        x, y = move['source']
                        self.assertEqual(move['anchor'], [x, y-1])
                        self.assertEqual(move['direction'], move['fromDirection'])
                    self.assertEqual(r['normalRotation'], 0)
                if name == 'n2049':
                    heads = {(h['x'], h['y']) for h in src['towers']}
                    points = [(t['x'], t['y']) for t in src['tiles'] if (t['x'], t['y']) not in heads]
                    # Independent upper bound before introducing any towers.
                    upper = max(sum(x <= px <= x+w-2 and y <= py <= y+h-2 for px,py in points)
                                for w,h in [(12,14), (14,12)] for x,_ in points for _,y in points)
                    self.assertEqual(upper + 2*17, retained)
                self.assertFalse(any('展开越界' in w for w in validate(cropped, src, check_groups=False)))
                self.assert_preserves_overlaps(src, cropped)
                reread = decode(encode(cropped, name + 'crop', raw))
                self.assertEqual(projection_dimensions(reread), size)
                self.assertEqual(fit_errors(reread), [])
                towers = sorted((g.anchor, g.count, g.direction) for g in _groups(reread)
                                if g.direction is not None)
                if name == 'mxd0001':
                    self.assertEqual(r['rotationScope'], 'pairedFlanks')
                    self.assertEqual(r['towerBanks'], [dict(count=2, depth=6), dict(count=4, depth=7)])
                    upper, lower = sorted({anchor[1] for anchor, _, _ in towers})
                    columns = sorted({anchor[0] for anchor, _, _ in towers})
                    self.assertEqual(len(columns), 3)
                    for i, x in enumerate(columns):
                        pair = [(p[1], h, d) for p,h,d in towers if p[0] == x]
                        (y1,h1,d1),(y2,h2,d2) = pair
                        self.assertEqual((y1,y2), (upper,lower))
                        self.assertEqual((h1,h2), (6,6) if i == 0 else (7,7))
                        self.assertEqual(d2, (2,1,0,3)[d1])
                if name == 'fixedzm0015plus':
                    self.assertEqual(towers, [((x,15),6,d) for x,d in
                                              [(3,0),(6,1),(8,0),(10,3),(13,0)]])
                centered, shift = center(cropped)
                self.assertTrue(is_centered(centered))
                self.assertEqual(projection_dimensions(decode(encode(centered, 'centered', raw))), size)
