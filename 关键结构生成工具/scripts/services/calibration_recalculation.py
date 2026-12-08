"""Recalculation bookkeeping, separate from player simulation and scoring."""
from __future__ import annotations

from collections.abc import Mapping, Sequence

from puzzle_core.errors import InputValidationError
from services.parameter_recommendation_service import DupParam


def manual_search_upper(reference: DupParam, lower: DupParam, maximum: int,
                        *, automatic_upper: DupParam | None = None) -> DupParam:
    """An explicit cap overrides the automatic deduction, within source limits."""
    minimum = max(lower.a, lower.b)
    upper = max(reference.a, reference.b)
    if type(maximum) is not int or not minimum <= maximum <= upper:
        raise InputValidationError(f"最高参数必须是 {minimum}–{upper} 之间的整数（上限取原关卡配置）")
    automatic_upper = automatic_upper or reference
    # A single maximum edits the dominant component; it must not undo the
    # other component's independently configured structure deduction.
    a = reference.a if reference.a >= reference.b else automatic_upper.a
    b = reference.b if reference.b >= reference.a else automatic_upper.b
    return DupParam(min(a, maximum), reference.seed, reference.luck, min(b, maximum))


def used_seeds_by_duplicate(row: Mapping, additional: Mapping | None = None) -> dict[str, list[str]]:
    """Include completed and dispatched rollouts, including cancelled attempts."""
    result = {}
    for duplicate in row.get("duplicates", []):
        index = str(duplicate["duplicate_index"])
        evidence = duplicate.get("search_evidence") or {}
        seeds = set(map(str, (additional or {}).get(index, [])))
        for field in ("player_seed_history", "player_attempted_seeds", "player_simulated_seeds"):
            seeds.update(map(str, evidence.get(field) or []))
        result[index] = sorted(seeds, key=lambda value: (len(value), value))
    return result


def fresh_seed_values(used: Sequence[str], *, duplicate_index: int) -> list[str]:
    values = [str(seed) for seed in range(32) if str(seed) not in set(used)]
    if not values:
        raise InputValidationError(
            f"副本 {duplicate_index} 的 Seed 0–31 已全部实跑或提交过，本次没有未使用的 Seed；"
            "已保留原结果，不会重复模拟。"
        )
    return values
