"""Unity LevelSave IO. Tile indices identify source records, including unknown fields."""
from hashlib import sha256

from codec.wire import int32, parse_fields, scalar

TILE = {1: 'x', 2: 'y', 3: 'z', 4: 'tile_id'}
TOWER = {1: 'x', 2: 'y', 3: 'direction'}


def varint(value):
    value &= (1 << 64) - 1
    out = bytearray()
    while value > 127:
        out.append((value & 127) | 128)
        value >>= 7
    out.append(value)
    return bytes(out)


def integer(number, value):
    if type(value) is not int or not -(1 << 31) <= value < (1 << 31):
        raise ValueError('模板字段需要 int32 整数')
    return varint(number << 3) + varint(value)


def message(number, payload):
    return varint(number << 3 | 2) + varint(len(payload)) + payload


def _template_id(fields):
    name = scalar(fields, 2, 2, required=True).decode('utf-8')
    if not name.strip():
        raise ValueError('缺少模板 ID')
    return name


def decode_id(raw):
    """Read only the top-level ID of an already validated history snapshot."""
    return _template_id(parse_fields(raw))


def content_digest(raw):
    """Compare delivered boards by absolute layout and attributes, independent of ID and record order."""
    fields = parse_fields(raw)

    def extensions(items, known):
        # Keep the relative order of repeated values of an unknown protobuf field.
        return b''.join(f.raw for f in sorted(items, key=lambda f: f.number) if f.number not in known)

    content = [integer(4, int32(fields, 4, default=17)), integer(5, int32(fields, 5, default=19)),
               extensions(fields, (2, 4, 5, 6, 7))]
    for tag, names in ((6, TILE), (7, TOWER)):
        records = []
        for field in fields:
            if field.number != tag:
                continue
            row = parse_fields(field.value)
            data = b''.join(integer(n, int32(row, n, default=0)) for n in names)
            known = names
            if tag == 6 and int32(row, 4) in (-10,-11) and int32(row, 5, default=-1) == -1:
                known = (*names, 5)
            records.append(message(tag, data + extensions(row, known)))
        content.extend(sorted(records))
    return sha256(b''.join(content)).digest()


def _tile_protection(fields, tile_id):
    """Only plain fixed faces may move or be cropped by mode D."""
    has_attributes = any(f.number not in TILE and
                         (f.number != 5 or int32(fields, 5) != -1) for f in fields)
    return tile_id not in (-10, -11) or has_attributes, 1000 <= tile_id <= 9999 and not has_attributes


def decode(raw):
    fields = parse_fields(raw)
    board = dict(template_id=_template_id(fields), tiles=[], towers=[], width=int32(fields, 4, default=17),
                 height=int32(fields, 5, default=19))
    for f in fields:
        if f.number not in (6, 7):
            continue
        if f.wire_type != 2:
            raise ValueError('牌或塔的数据格式错误')
        is_tile = f.number == 6
        items = board['tiles' if is_tile else 'towers']
        row = parse_fields(f.value)
        record = {key: int32(row, n, required=n in (1, 2, 4), default=0)
                  for n, key in (TILE if is_tile else TOWER).items()}
        if is_tile:
            record['protected'], fixed_face = _tile_protection(row, record['tile_id'])
            if fixed_face:
                record['cropRemovable'] = True
        else:
            if record['direction'] not in range(4):
                raise ValueError('塔方向须为 0 到 3')
            if any(field.number not in TOWER for field in row):
                record['protected'] = True
        items.append(dict(record, index=len(items)))
    if not board['tiles'] or len(board['tiles']) > 4000:
        raise ValueError('模板须包含 1–4000 张牌')
    return board


def _records(items, originals, names, tag, crop):
    seen = set()
    for item in items:
        index = item.get('index')
        old = []
        if index is not None and index != -1:
            if type(index) is not int or not 0 <= index < len(originals) or index in seen:
                raise ValueError('来源牌或塔的索引无效或重复')
            seen.add(index)
            old = parse_fields(originals[index])
        if old:
            if tag == 6:
                source_id = int32(old, 4)
                protected, fixed_face = _tile_protection(old, source_id)
                if crop and fixed_face:
                    if item['tile_id'] != source_id:
                        raise ValueError('固定牌面的来源索引需要保留原始牌面编号')
                    updates = {n: integer(n, item[key]) for n, key in TILE.items() if n != 4
                               and int32(old, n, default=0) != item[key]}
                    # Preserve scalar presence, ordering and non-coordinate wire bytes.
                    # Older, unchanged snapshots used canonical encoding before the
                    # editor exposed cropRemovable; keep their issued bytes stable.
                    if updates or item.get('cropRemovable'):
                        present = {f.number for f in old}
                        data = b''.join(updates.get(f.number, f.raw) for f in old)
                        data += b''.join(raw for n, raw in updates.items() if n not in present)
                        yield message(tag, data)
                        continue
            else:
                protected = any(f.number not in names for f in old)
            if protected and any(int32(old,n,default=0) != item[key] for n,key in names.items()):
                if tag == 7:
                    raise ValueError('来源塔头含扩展字段，需要保留原始位置和方向')
                raise ValueError('含特殊属性的原始牌需要保留其位置和类型')
        data = b''.join(integer(n,item[key]) for n,key in names.items())
        data += b''.join(f.raw for f in old if f.number not in names)
        yield message(tag, data)
    if tag in (6, 7):
        for i, original in enumerate(originals):
            if i in seen:
                continue
            fields = parse_fields(original)
            if tag == 7:
                if any(f.number > 3 for f in fields):
                    raise ValueError('塔包含扩展字段，当前改法未保留此塔')
                continue
            protected, fixed_face = _tile_protection(fields, int32(fields, 4))
            if protected and not (crop and fixed_face):
                raise ValueError('模板包含特殊牌或扩展字段，当前改法未保留此牌')


def encode(board, name, source_raw=None, *, crop=False):
    if not isinstance(name,str) or not name.strip():
        raise ValueError('缺少模板 ID')
    source = parse_fields(source_raw) if source_raw else []
    tiles = sorted(board['tiles'], key=lambda t:(t['z'],t['y'],t['x']))
    out = [f.raw for f in source if f.number not in (2,6,7)] if source_raw else [
        integer(4,17),integer(5,19)]
    out.append(message(2, name.encode()))
    out.extend(_records(tiles, [f.value for f in source if f.number==6], TILE, 6, crop))
    out.extend(_records(board['towers'], [f.value for f in source if f.number==7], TOWER, 7, crop))
    return b''.join(out)
