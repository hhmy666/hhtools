"""Estimate the cost of a charged life loss from mature online entitlement counts."""

from collections import defaultdict

from mature_cohorts import mature_rows, maturity_band


def fit_life_rates(rows, excluded, family):
    by_band = defaultdict(lambda: [0.0, 0.0])
    for row in mature_rows(rows):
        if family(row) in excluded:
            continue
        counts = by_band[maturity_band(int(row["level_index"]))]
        n = int(row["n"])
        counts[0] += n * float(row["normal_life"])
        counts[1] += n * float(row["unlimited_life"])
    normal = sum(row[0] for row in by_band.values())
    unlimited = sum(row[1] for row in by_band.values())
    if normal + unlimited <= 0:
        raise ValueError("No mature, family-isolated life debit observations")
    return {**{name: u / (n + u) for name, (n, u) in by_band.items() if n + u > 0},
            "pooled": unlimited / (normal + unlimited)}


def reprice_life(row, rates):
    stats = row["models"]["slot_budget"]
    band = maturity_band(int(row["level_index"]))
    # The event still occurs at the same point. Only its expected debit changes.
    debit_reduction = stats["mean_life_cost"] * .5 * rates.get(band, rates["pooled"])
    revised = {**stats,
               "mean_life_cost": stats["mean_life_cost"] - debit_reduction,
               "simulated_mean_cost": stats["simulated_mean_cost"] - debit_reduction}
    return {**row, "models": {**row["models"], "slot_budget": revised}}
