"""Offline simulator with earlier route preservation and recovery choices."""


import simulation


from trial_tray_recovery import recovery_context


class CombinedBehavior(simulation.Behavior):
    def __init__(self, *args, fitted, **kwargs):
        super().__init__(*args, **kwargs)
        self.aid_rates = {(row["tower"], row["free"]): row["rate"] for row in fitted["aid"]}
        self.revive_factors = {(row["tower"], row["repeated"]): row["factor"] for row in fitted["revive"]}

    def prop_options(self, state, retry, *, first_aid=False):
        weights, opportunities = super().prop_options(state, retry, first_aid=first_aid)
        if first_aid and opportunities and (total := sum(weights)):
            rate = self.aid_rates.get((bool(state.towers), recovery_context(state)))
            if rate is not None:
                return [weight * rate / total for weight in weights], 1
        return weights, opportunities

    def revival_tiles(self, state, revives, rng, *, odds_multiplier=1.0):
        factor = self.revive_factors.get((bool(state.towers), revives > 0), 1.0)
        return super().revival_tiles(state, revives, rng, odds_multiplier=odds_multiplier * factor)
