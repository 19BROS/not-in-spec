"""Docs index over time and slow drift (docs/SCORING_PLAN.md §7, §8.1): pure functions.

The index is a **chained index**, like a price index with a changing basket: each step
compares only what is present on both sides, so new items, removed items, an added model or a
replaced one never make it jump. CUSUM over the combined Z of merged PRs catches many small
drops that each pass the build; it only warns.
"""

import math
import statistics
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass

from notinspec.scoring.model import ReferenceItem
from notinspec.scoring.score import corrected

INDEX_START = 100.0  # I at the project's first scored main run
MIN_FACTOR = 0.01  # a step never takes the index to 0 or below
CUSUM_K = 0.5  # §8.1: allowance per PR
CUSUM_H = 5.0  # §8.1: alert when C falls below −h


@dataclass(frozen=True)
class IndexStep:
    """One model's step of the index at a main run t (§7)."""

    model: str
    share: float  # touched items / all items of the model at t
    e: float  # the model's PR effect at t
    mean_before: float  # p̄_{t−1}: the model's weighted mean p' over all items at t − 1


def mean_value(items: Sequence[ReferenceItem], weights: Mapping[str, float]) -> float:
    """`p̄`: a model's mean `p'` over all its items, each weighted by its level (§7).

    A level without a weight weighs like the mean level. No items (or zero weight) gives 0.
    """
    fallback = statistics.fmean(weights.values()) if weights else 1.0
    pairs = [
        (weights.get(item.level, fallback), corrected(item.correct, item.answers, item.chance))
        for item in items
    ]
    total = sum(w for w, _ in pairs)
    return sum(w * p for w, p in pairs) / total if total > 0 else 0.0


def index_return(step: IndexStep) -> float:
    """`r_t = share_t · e_t / p̄_{t−1}`; 0 when the model had nothing to lose (`p̄ ≤ 0`)."""
    if step.mean_before <= 0:
        return 0.0
    return step.share * step.e / step.mean_before


def _factor(step: IndexStep) -> float:
    return max(1 + index_return(step), MIN_FACTOR)


def model_index_step(previous: float, step: IndexStep) -> float:
    """`I_t = I_{t−1} · (1 + r_t)` for one model."""
    return previous * _factor(step)


def docs_index_step(
    previous: float, steps: Sequence[IndexStep], models_before: Collection[str]
) -> float:
    """The combined index at t: the previous one times the geometric mean of `(1 + r_t)`.

    Only models present at both `t − 1` (`models_before`) and `t` (`steps`) count, so adding
    or removing a model never moves the index. With no such model it stays where it was.
    """
    factors = [_factor(step) for step in steps if step.model in models_before]
    if not factors:
        return previous
    return previous * math.exp(statistics.fmean(math.log(f) for f in factors))


def cusum_step(previous: float, z: float) -> tuple[float, bool]:
    """One step of the CUSUM over the combined Z of merged PRs (§8.1).

    `C_t = min(0, C_{t−1} + Z_t + 0.5)`; when `C_t < −5` it alerts and starts again at 0.
    Returns the new `C` and whether it alerted.
    """
    value = min(0.0, previous + z + CUSUM_K)
    if value < -CUSUM_H:
        return 0.0, True
    return value, False
