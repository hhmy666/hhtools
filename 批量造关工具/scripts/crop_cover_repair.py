"""Run the shared low-disturbance repair on the current crop revision."""
from functools import cache
from pathlib import Path
import sys

import board_codec


@cache
def repair_engine():
    sibling = Path(__file__).resolve().parents[2] / '全遮盖识别工具'
    if not (sibling / 'covercheck' / 'repair.py').is_file():
        raise ValueError('找不到同一项目下的「全遮盖识别工具」，无法运行自动修复。')
    sys.path.append(str(sibling))
    from covercheck.engine import analyze_bytes
    from covercheck.repair import auto_repair
    return analyze_bytes,auto_repair


def repair(board, name, source_raw):
    analyze,auto_repair = repair_engine()
    raw = board_codec.encode(board,name,source_raw,crop=True)
    if not analyze(raw)['issues']:
        return dict(status='unchanged',reason='未发现全遮盖，无需修复。')
    result = auto_repair(raw)
    if result['status']!='repaired':
        return result

    # The shared repair refers to indices in the current serialized revision.
    # Translate them back to the original source IDs used by the batch editor.
    current_tiles = sorted(board['tiles'],key=lambda t:(t['z'],t['y'],t['x']))
    repaired = board_codec.decode(result['raw'])
    for tile,origin in zip(repaired['tiles'],result['origin_indices'],strict=True):
        tile['index'] = None if origin is None else current_tiles[origin].get('index')
    for head,current in zip(repaired['towers'],board['towers'],strict=True):
        head['index'] = current.get('index')
    return dict(result,board=repaired,content=board_codec.content_digest(result['raw']))
