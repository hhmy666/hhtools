"""Eligibility and non-overlapping level bands for mature-player models."""

MIN_MATURE_LEVEL = 200


def mature_level_range(low, high):
    return max(MIN_MATURE_LEVEL, low), high


def mature_rows(rows, audit=None):
    for row in rows:
        try:
            level = int(row["level_index"])
        except (TypeError, ValueError, KeyError) as exc:
            raise ValueError("Core model data must specify a valid level_index") from exc
        if level >= MIN_MATURE_LEVEL:
            yield row
        elif audit is not None:
            audit["tutorial"] += 1


def maturity_band(level):
    for upper, name in ((249, "200–249"), (499, "250–499"), (999, "500–999"),
                        (2000, "1,000–2,000"), (3000, "2,001–3,000")):
        if level <= upper:
            return name
    return "3,001+"
