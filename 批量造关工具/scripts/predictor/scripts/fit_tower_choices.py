"""Fit a small tower-choice correction using corroborated pre-prop replay segments.

A click contributes only when both tower and non-tower choices are available.
A prefix is excluded in full if any click before the first prop or replay end
conflicts with the reconstructed tile identity, tray size, or surface count.
The model contains aggregate counts, corrections and evaluation metrics only.
"""

from __future__ import annotations


import re


BAG_HIGH = 5
TOWER_LOW_MAX = 12
MIN_REPLAY_CLICKS = 8
MIN_FIT_ATTEMPTS = 12
L2_PENALTY = 5.0
VERSION = "old-L-tower-choice-log-offset-v1"


def _family(template):
    template = re.sub(r"^(?:aipuzzle|newv[0-9]+|lesst|not|nt)+", "", template.lower())
    return re.sub(r"(?:v[0-9]+|s[0-9]+)+$", "", template)
