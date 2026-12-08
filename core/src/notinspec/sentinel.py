"""Sentinel items: model drift at the provider (docs/SCORING_PLAN.md §8.2). Pure.

With `calibration: on`, every main run asks each model 20 fixed untouched items again, without
reuse. On unchanged docs their result should not move; a significant drop means the model
behind the name changed, and an alert goes out. The model is not moved back to base mode on its
own (SCORING_PLAN §13: still open).

- `choose`: which items, fixed across runs: the candidates with the smallest hash of their
  identity key, so the same items come back while they exist;
- `sentinel_z`: this run's share of correct answers against the model's earlier ones, like a
  calibrated z: `(x − m) / sqrt(s² + SE²)` with the median and 1.4826 · MAD of the latest 30.
"""

import hashlib
import math
from collections.abc import Iterable, Sequence

from notinspec.scoring import WINDOW, CalibrationStep, calibration_stats

SENTINEL_ITEMS = 20  # §8.2: per model and main run
HISTORY_FROM = 5  # earlier sentinel points a model needs before its z counts
ALERT_Z = -3.0  # §8.2: an alert below it


def choose(candidates: Iterable[str], count: int = SENTINEL_ITEMS) -> list[str]:
    """The `count` candidates (identity keys) with the smallest sha256: fixed across runs."""
    return sorted(set(candidates), key=lambda key: hashlib.sha256(key.encode()).hexdigest())[:count]


def sentinel_z(history: Sequence[float], correct: float, items: int) -> float | None:
    """The z of this run's sentinel result (`correct` of `items`) against the model's earlier
    shares (`history`, oldest first). None with fewer than 5 earlier points or no item.

    The run's own uncertainty, with pseudo-counts as for an item (SCORING_PLAN §4.1),
    `p̃ = (x + 1) / (n + 2)`, `SE² = p̃ (1 − p̃) / n`, widens the denominator.
    """
    if items < 1 or len(history) < HISTORY_FROM:
        return None
    stats = calibration_stats(
        [CalibrationStep(n, share, 0.0) for n, share in enumerate(history[-WINDOW:])]
    )
    if stats is None:
        return None
    smoothed = (correct + 1) / (items + 2)
    se2 = smoothed * (1 - smoothed) / items
    spread = math.sqrt(stats.s**2 + se2)
    return (correct / items - stats.m) / spread


def alerts(z: float | None) -> bool:
    return z is not None and z < ALERT_Z
