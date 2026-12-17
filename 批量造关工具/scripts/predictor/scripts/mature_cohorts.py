"""Eligibility and non-overlapping level bands for mature-player models."""

MIN_MATURE_LEVEL = 200


def maturity_band(level):
    for upper, name in ((249, "200–249"), (499, "250–499"), (999, "500–999"),
                        (2000, "1,000–2,000"), (3000, "2,001–3,000")):
        if level <= upper:
            return name
    return "3,001+"
