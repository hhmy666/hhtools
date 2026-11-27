"""Parameters and scenario context for inference."""

from dataclasses import dataclass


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
