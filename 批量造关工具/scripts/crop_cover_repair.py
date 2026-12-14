"""Repair a crop revision locally without changing the source template."""
from collections import Counter

import board_codec
from cover_repair.audit import audit_layout, group_errors
from cover_repair.geometry import analyze
from cover_repair.search import search_repair


def _wire_order(tile):
    return tile['z'], tile['y'], tile['x']


def repair(board, name, source_raw):
    raw = board_codec.encode(board, name, source_raw, crop=True)
    original = analyze(board_codec.decode(raw))
    if not original['issues']:
        return dict(status='unchanged', reason='未发现全遮盖，无需修复。')

    result = search_repair(original)
    if result['status'] != 'repaired':
        counts = Counter(t['tile_id'] for t in original['tiles'])
        errors = group_errors(len(original['tiles']), counts)
        if errors:
            result['reason'] += '；原有问题仍需解决：' + '；'.join(errors)
        return result

    # Verify the serialized revision against its own record IDs first. The
    # codec preserves opaque fields and rejects edits to protected records.
    planned = sorted(result.pop('tiles'), key=_wire_order)
    try:
        encoded = board_codec.encode(dict(original, tiles=planned), name, raw, crop=True)
        repaired = board_codec.decode(encoded)
        indexed = [dict(t, index=p['index']) for t, p in zip(repaired['tiles'], planned, strict=True)]
        audit = audit_layout(original, indexed)
        if not audit['valid']:
            raise ValueError('；'.join(audit['errors']))
    except ValueError as exc:
        return dict(status='unrepairable', reason=f'最终低扰动核验未通过，原模板已保留：{exc}')

    # The editor expects source IDs, including None for tiles added by hand.
    current_tiles = sorted(board['tiles'], key=_wire_order)
    for tile, plan in zip(repaired['tiles'], planned, strict=True):
        origin = plan['index']
        tile['index'] = None if origin is None else current_tiles[origin].get('index')
    for head, current in zip(repaired['towers'], board['towers'], strict=True):
        head['index'] = current.get('index')
    return dict(result, board=repaired, content=board_codec.content_digest(encoded))
