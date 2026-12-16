"""Interpret config_level and pasted columns without guessing unmatched pairs."""

from __future__ import annotations

import csv
import re
from collections import Counter
from dataclasses import dataclass, replace
from typing import Iterable

ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,126}\Z")
PARAMETER = re.compile(r"(?<![\w.\-])(\d{1,10})\s*\|\s*(\d{1,10})\s*\|\s*(\d{1,10})\s*\|\s*(\d{1,10})(?![\w.\-])")
RULE = re.compile(r"^[|\s:-]+$")
HEADERS = {"模板", "模板 id", "模板id", "参数", "关卡参数", "副本参数", "templateid", "duppara", "duppara1"}


@dataclass(frozen=True)
class Parameters:
    a_kinds: int
    seed: int
    luck: int
    b_kinds: int

    def __post_init__(self):
        if not (0 <= self.a_kinds <= 500 and 0 <= self.b_kinds <= 500
                and 0 <= self.seed <= 2_147_483_647 and 0 <= self.luck <= 2_147_483_647):
            raise ValueError("副本参数超出范围：图案种类数 0–500，Seed 0–2147483647，幸运值须为非负整数。")

    def __str__(self):
        return f"{self.a_kinds}|{self.seed}|{self.luck}|{self.b_kinds}"


@dataclass(frozen=True)
class Entry:
    template_id: str
    duplicate: int
    parameters: Parameters | None
    level_id: str | None = None
    strategy_id: int | None = None
    seed_group: int | None = None
    level_index: int | None = None
    fuuu: int | None = None


def clean_id(token: str) -> str:
    token = token.strip().strip("`").strip()
    if token.endswith("_m.bytes"):
        token = token[:-8]
    if not ID.fullmatch(token) or token in {".", ".."}:
        raise ValueError("模板 ID 只能使用字母、数字、点、下划线和短横线。")
    return token


def _normalize_header(cell: str) -> str:
    return re.sub(r"[\s_]+", "", cell.strip().lstrip("\ufeff").lower())


def _config_entries(text: str) -> list[Entry] | None:
    for delimiter in ("\t", ",", ";", "|"):
        records = iter(csv.reader(text.splitlines(), delimiter=delimiter))
        for header in records:
            names = [_normalize_header(cell) for cell in header]
            if "templateid" not in names or not any(
                name == "levelid" or re.fullmatch(r"duppara\d+", name) for name in names
            ):
                continue
            template_index = names.index("templateid")
            indexes = [(int(name[7:]), i) for i, name in enumerate(names)
                       if re.fullmatch(r"duppara[1-9]\d*", name)]
            out = []
            for row in records:
                def cell(i):
                    return row[i].strip() if i < len(row) else ""

                token = cell(template_index)
                if not token or token.lower() == "string" or token in {"模板 id", "模板ID", "模板id", "模板"}:
                    continue
                template_id = clean_id(token)
                level_id = (cell(names.index("levelid")) or None) if "levelid" in names else None
                extras = {}
                for col, key in (("strategygroupid", "strategy_id"), ("randomseedgroupid", "seed_group"), ("levelindex", "level_index")):
                    value = cell(names.index(col)) if col in names else ""
                    if value:
                        if not value.isdecimal() or (key == "level_index" and not 1 <= int(value) <= 1000000):
                            raise ValueError(f"{template_id} 的 {col} 无效，请核对配置。")
                        extras[key] = int(value)
                configured = []
                for duplicate, index in sorted(indexes):
                    value = cell(index).strip("`")
                    if not value:
                        continue
                    match = PARAMETER.fullmatch(value)
                    if not match:
                        raise ValueError(f"{template_id} 的副本 {duplicate} 参数无效，应为 A|Seed|幸运值|B。")
                    configured.append(Entry(template_id, duplicate, Parameters(*map(int, match.groups())), level_id, **extras))
                out.extend(configured or [Entry(template_id, 1, None, level_id, **extras)])
            if not out:
                raise ValueError("配置表中没有可用的 TemplateId。")
            return out
    return None


def parse_entries(text: str, upload_ids: Iterable[str] = ()) -> list[Entry]:
    text = text.lstrip("\ufeff").replace("\\|", "|").replace("｜", "|")
    uploaded = [clean_id(token) for token in upload_ids]
    configs = _config_entries(text)
    if configs is not None:
        ids = {entry.template_id for entry in configs}
        return configs + [Entry(token, 1, None) for token in uploaded if token not in ids]

    aligned: list[tuple[str, Parameters | None]] = []
    loose: list[Parameters] = []
    for line in text.splitlines():
        line = line.strip()
        if not line or RULE.fullmatch(line) or line.strip("| `").casefold() in HEADERS:
            continue
        matches = list(PARAMETER.finditer(line))
        if not matches and line.strip("| `").count("|") >= 2 and line.strip("| `")[:1].isdecimal():
            raise ValueError("副本参数每组应正好包含四段整数：A|Seed|幸运值|B。")
        values = [Parameters(*map(int, match.groups())) for match in matches]
        tokens = []
        for raw in re.split(r'[\s,，;；|]+', PARAMETER.sub(" ", line)):
            part = raw.strip('"`')
            if not part or part.casefold() in HEADERS:
                continue
            if part.isdecimal() and values:
                raise ValueError("副本参数每组应正好包含四段：A|Seed|幸运值|B。")
            tokens.append(clean_id(part))
        if values and tokens:
            if len(values) != len(tokens):
                raise ValueError("同一行模板和副本参数的数量对不上。")
            aligned.extend(zip(tokens, values))
        elif tokens:
            aligned.extend((token, None) for token in tokens)
        else:
            loose.extend(values)
    ids = {token for token, _ in aligned}
    aligned.extend((token, None) for token in uploaded if token not in ids)
    if not aligned:
        raise ValueError("请输入模板 ID，或上传模板文件。")
    if loose:
        locations = [i for i, (_, params) in enumerate(aligned) if params is None]
        if len(locations) != len(loose):
            raise ValueError(f"有 {len(locations)} 个待配对模板 ID，但有 {len(loose)} 行独立副本参数。请让两列数量一致，或把参数贴在对应模板同一行。")
        for i, value in zip(locations, loose):
            aligned[i] = (aligned[i][0], value)
    counts = Counter()
    out = []
    for token, value in aligned:
        counts[token] += 1
        out.append(Entry(token, counts[token], value))
    return out


def resolve_level_groups(entries: list[Entry], config_text: str) -> list[list[Entry]]:
    """Resolve exact LevelId first; template-only inputs keep recommendation semantics."""
    requested = {entry.template_id for entry in entries if not entry.level_id}
    records = list(csv.reader(config_text.splitlines()))
    header_index = next((i for i, row in enumerate(records)
                         if 'levelid' in [_normalize_header(c) for c in row]
                         and 'templateid' in [_normalize_header(c) for c in row]), None)
    if header_index is None:
        raise ValueError('config_level.csv 缺少 LevelId 或 TemplateId 列，请检查设置中的配置目录。')
    header = records[header_index]
    level_column = [_normalize_header(c) for c in header].index('levelid')
    selected = [row for row in records[header_index + 1:]
                if len(row) > level_column and row[level_column].strip() in requested]
    if not selected:
        return [[entry] for entry in entries]
    import io
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerows([header, *selected])
    configured = _config_entries(output.getvalue())
    by_level = {}
    for entry in configured:
        by_level.setdefault(entry.level_id, []).append(entry)
    result = []
    for entry in entries:
        matches = by_level.get(entry.template_id) if not entry.level_id else None
        if not matches:
            result.append([entry])
        elif entry.parameters is None:
            if any(row.parameters is None for row in matches):
                raise ValueError(f'{entry.template_id} 在 config_level 中没有有效副本参数，请检查配置。')
            result.append(matches)
        else:
            reference = next((row for row in matches if row.duplicate == entry.duplicate), matches[0])
            result.append([replace(reference, duplicate=entry.duplicate, parameters=entry.parameters)])
    return result


def resolve_level_ids(entries: list[Entry], config_text: str) -> list[Entry]:
    return [entry for group in resolve_level_groups(entries, config_text) for entry in group]
