"""Aggregate de-identified replay timing and prop decisions by visible context.

The output includes only aggregate counts and quantiles. Source rows and user
identifiers are never copied into the simulator directory.
"""

from __future__ import annotations

import argparse
import csv
import json
import re
from statistics import median
from collections import Counter, defaultdict
from pathlib import Path
from tempfile import NamedTemporaryFile
if __package__:
    from .mature_cohorts import mature_level_range
else:
    from mature_cohorts import mature_level_range

TARGET = r"[0-9]{1,9}(?:_[0-9]{1,9})?"
STEP = re.compile(rf"([0-9]{{1,15}})#([0-9]{{1,9}})(?::{TARGET}(?:-{TARGET})*)?\Z")
PATTERN_SUFFIX = re.compile(r"_[0-9]+")
# UserActionRecorder writes runtime asset IDs, not the bot's enum.
PROPS = frozenset({502, 503, 505, 506, 507, 508, 509, 510, 511, 512, 513, 514, 515, 516, 517})
AUTOMATIC_SPACE = frozenset({601, 708, 801})
REVIVAL_ACTIONS = frozenset({507, 509, 510, 511, 512, 513, 514})
QUANTILES = (.10, .25, .50, .75, .90, .95, .99)


def normalize_replay(replay: str | None) -> str:
    """Identity-only key for deduplication and readers that only count assets."""
    if not replay or "_" not in replay:
        return replay or ""
    return "|".join(PATTERN_SUFFIX.sub("", part) if STEP.fullmatch(part) else part
                    for part in replay.split("|"))


def replay_targets(action):
    """Read each validated target as (TileNum, optional TileId)."""
    token = action.partition(":")[2]
    if not token:
        return ()
    result = []
    for target in token.split("-"):
        number, _, pattern = target.partition("_")
        result.append((int(number), int(pattern) if pattern else None))
    return tuple(result)


def count(row, name):
    try:
        return max(0, int(row.get(name, "") or 0))
    except (ValueError, TypeError):
        return 0


def surface_bin(value):
    return -1 if value is None else 0 if value <= 8 else 1 if value <= 15 else 2


def timing_quantiles(histogram):
    total = sum(histogram.values())
    targets = [max(1, round(q * total)) for q in QUANTILES]
    output = []
    running = 0
    for milliseconds, frequency in sorted(histogram.items()):
        running += frequency
        while len(output) < len(targets) and running >= targets[len(output)]:
            output.append(milliseconds)
    return output


def collect_foreground_timing(buckets, actions, seconds, won):
    # The recorder runs in background while the reported level clock pauses.
    # Use only traces whose intervals can fit within the foreground total.
    if not seconds or not actions or actions[0][1] != 1 or not actions[0][0]:
        return
    recorded = sum(interval for interval, _ in actions)
    remaining = seconds * 1000 - recorded
    if remaining < -999 or any(interval >= 120_000 for interval, _ in actions):
        return
    buckets["first_click"][actions[0][0]] += 1
    buckets["end_win" if won else "end_fail"][max(0, remaining)] += 1
    for interval, asset in actions[1:]:
        if interval and asset in PROPS:
            buckets["revive" if asset in REVIVAL_ACTIONS else "tool"][interval] += 1


def collect_first_attempt_timing(timing, actions, bag, surface):
    click_index = -1
    previous_action = None
    for interval, action in actions:
        if action == 1 and previous_action == 1 and 0 < interval < 120_000:
            previous_bag = int(bag[click_index])
            change = int(bag[click_index + 1]) - previous_bag
            if change in (-2, 1):
                key = previous_bag, -1, change == -2
                timing[key][interval] += 1
                if surface:
                    timing[(previous_bag, surface_bin(surface[click_index]), change == -2)][interval] += 1
        click_index += action == 1
        previous_action = action


def fit(paths, level_min=300, level_max=1500):
    level_min, level_max = mature_level_range(level_min, level_max)
    buckets = defaultdict(Counter)
    prop = defaultdict(Counter)
    revive = defaultdict(Counter)
    audit = Counter()
    dates, products, levels = set(), set(), set()
    duration_ratios = []
    foreground = defaultdict(Counter)
    first_attempt_timing = defaultdict(Counter)
    seen = set()
    for path in paths:
        with path.open(encoding="utf-8-sig", newline="") as file:
            for row in csv.DictReader(file):
                audit["input_rows"] += 1
                level = count(row, "level_index")
                if not level_min <= level <= level_max:
                    continue
                raw = normalize_replay(row.get("replay_info"))
                bag = row.get("bag_tile_change_curve") or ""
                surface_text = row.get("surface_normal_tile_change_curve") or ""
                if not raw or not bag.isascii() or not bag.isdecimal():
                    audit["missing_replay_or_bag"] += 1
                    continue
                key = (row.get("product"), row.get("user_id"), row.get("event_time"), row.get("level_id"), raw)
                if key in seen:
                    audit["duplicates"] += 1
                    continue
                seen.add(key)
                parsed = [STEP.fullmatch(s) for s in raw.split("|")]
                if not all(parsed):
                    audit["malformed_replay"] += 1
                    continue
                actions = [(int(x[1]), int(x[2])) for x in parsed]
                click_count = sum(action == 1 for _, action in actions)
                if len(bag) != click_count:
                    audit["bag_misaligned"] += 1
                    continue
                if ("8" in bag or "9" in bag or any(action in AUTOMATIC_SPACE for _, action in actions) or any(count(row, key) for key in ("extra_space_booster_num", "unlimited_ingame_extra_space_time"))):
                    audit["extra_space"] += 1
                    continue
                try:
                    surface = tuple(map(int, surface_text.split("-")))
                except ValueError:
                    surface = ()
                if len(surface) != click_count:
                    surface = ()
                audit["used_rows"] += 1
                seconds = count(row, "level_duration")
                click_seconds = sum(interval for interval, action in actions if action == 1) / 1000
                if seconds and click_seconds and all(interval < 120_000 for interval, _ in actions):
                    ratio = seconds / click_seconds
                    if .25 <= ratio <= 4:
                        duration_ratios.append(ratio)
                dates.add(row.get("event_date") or "")
                products.add(row.get("product") or "")
                levels.add(level)
                attempt = count(row, "level_play_count")
                retry = 0 if attempt <= 1 else 1 if attempt <= 3 else 2
                status = (row.get("level_status") or "").lower()
                if row.get("product") == "tile01g" and attempt == 1 and row.get("level_value_test") == "0":
                    foreground_matches = bool(
                        seconds and actions[0][1] == 1 and sum(t for t, _ in actions) <= seconds * 1000 + 999
                        and all(t < 120_000 for t, _ in actions)
                    )
                    if foreground_matches:
                        collect_first_attempt_timing(first_attempt_timing, actions, bag, surface)
                        audit["android_first_attempt_timed_replays"] += 1
                if row.get("product") == "tile01g" and status in {"pass", "success", "win", "fail", "lose", "failed"}:
                    collect_foreground_timing(foreground, actions, seconds, status in {"pass", "success", "win"})
                if status in ("fail", "lose", "failed") or any(
                    count(row, key) for key in ("level_revive_count","level_space_revive_count","level_time_revive_count")
                ):
                    revive[retry]["opportunities"] += 1
                    if any(count(row, key) for key in ("level_revive_count","level_space_revive_count","level_time_revive_count")):
                        revive[retry]["uses"] += 1
                index = -1
                # After a prop the old board state is no longer a valid input
                # to the next decision; resume conditioning after its first click.
                context_fresh = True
                for action_index, (interval, action) in enumerate(actions):
                    if action != 1:
                        context_fresh = False
                        continue
                    index += 1
                    if index and context_fresh and 0 < interval < 120_000:
                        b = int(bag[index - 1])
                        s = surface_bin(surface[index - 1] if surface else None)
                        # Fixed bins keep memory bounded without distorting the tail.
                        interval = min(119_980, max(1, ((interval + 10) // 20) * 20))
                        buckets[(b, s)][interval] += 1
                        if s != -1:
                            buckets[(b, -1)][interval] += 1
                        audit["timed_clicks"] += 1
                    if action_index + 1 < len(actions):
                        b = int(bag[index])
                        s = surface_bin(surface[index] if surface else None)
                        nxt = actions[action_index + 1][1]
                        if nxt == 1 or nxt in PROPS:
                            for slot in ([(b, s, retry), (b, -1, retry)] if s != -1 else [(b, -1, retry)]):
                                prop[slot]["opportunities"] += 1
                                if nxt in PROPS:
                                    prop[slot]["uses"] += 1
                                    prop[slot][f"asset_{nxt}"] += 1
                    context_fresh = True
    return {
        "version": "replay-tempo-prop-v1",
        "audit": dict(audit),
        "dates": [min(dates - {""}, default=""), max(dates, default="")],
        "products": sorted(products - {""}),
        "levels": [min(levels, default=None), max(levels, default=None)],
        "foreground_time_ratio": median(duration_ratios) if duration_ratios else 1.0,
        "foreground_time_samples": len(duration_ratios),
        "foreground_overhead_ms": [
            {"phase": phase, "quantiles": timing_quantiles(hist), "samples": sum(hist.values())}
            for phase, hist in sorted(foreground.items()) if sum(hist.values()) >= 30
        ],
        "click_intervals_ms": [
            {"bag": b, "surface": surface, "quantiles": timing_quantiles(stats), "clicks": sum(stats.values())}
            for (b, surface), stats in sorted(buckets.items()) if sum(stats.values()) >= 30
        ],
        "prop_trigger": [
            {"bag": b, "surface": surface, "retry": retry, **stats, "uses": stats["uses"]}
            for (b, surface, retry), stats in sorted(prop.items()) if stats["opportunities"] >= 30
        ],
        "revive_accept": [
            {"retry": retry, **stats, "uses": stats["uses"]} for retry, stats in sorted(revive.items())
        ],
        "first_attempt_timing_ms": [
            {"bag": b, "surface": s, "finishes": finishes, "quantiles": timing_quantiles(hist),
             "clicks": sum(hist.values())}
            for (b, s, finishes), hist in sorted(first_attempt_timing.items()) if sum(hist.values()) >= 100
        ],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", nargs="+", type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--min-level", type=int, default=300)
    parser.add_argument("--max-level", type=int, default=1500)
    args = parser.parse_args()
    fitted = fit(args.files, args.min_level, args.max_level)
    if not fitted["click_intervals_ms"]:
        parser.error("no replay timing evidence")
    with NamedTemporaryFile(mode="w", dir=args.output.parent, encoding="utf-8", delete=False) as stream:
        path = Path(stream.name)
        json.dump(fitted, stream, ensure_ascii=False, separators=(",", ":"))
    try:
        path.replace(args.output)
    finally:
        path.unlink(missing_ok=True)
    print(json.dumps({key: fitted[key] for key in ("audit", "dates", "products", "levels")}, ensure_ascii=False))


if __name__ == "__main__":
    main()
