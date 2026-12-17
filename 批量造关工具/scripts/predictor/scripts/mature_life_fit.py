"""Estimate the cost of a charged life loss from mature online entitlement counts."""


from mature_cohorts import maturity_band


def reprice_life(row, rates):
    stats = row["models"]["slot_budget"]
    band = maturity_band(int(row["level_index"]))
    # The event still occurs at the same point. Only its expected debit changes.
    debit_reduction = stats["mean_life_cost"] * .5 * rates.get(band, rates["pooled"])
    revised = {**stats,
               "mean_life_cost": stats["mean_life_cost"] - debit_reduction,
               "simulated_mean_cost": stats["simulated_mean_cost"] - debit_reduction}
    return {**row, "models": {**row["models"], "slot_budget": revised}}
