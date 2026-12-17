"""Interpret config_level and pasted columns without guessing unmatched pairs."""

from __future__ import annotations


import re

from dataclasses import dataclass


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
