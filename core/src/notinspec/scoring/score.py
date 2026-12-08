"""Base-mode docs score (docs/SCORING_PLAN.md §4–§6): pure functions over numbers.

- item values and noise (§4.1): `corrected`, `item_variance`;
- expectation of a new item (§4.2): `expectation`, from the model's reference set;
- level weights (§4.3): `level_weights`, over the reference sets of all models;
- PR effect, `SE` and base-mode z of one model (§4.4, §5.1): `score_model`;
- one docs score per PR with the single-model guard (§6): `score_run`.

Every constant is a starting value of the plan (§11); a change bumps `SCORING_VERSION`.
"""

import math
import statistics
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from notinspec.scoring.model import ItemOutcome, ModelScore, ReferenceItem, RunScore

SCORING_VERSION = 1  # `run_score.scoring_version`
SHRINKAGE = 20  # §4.2: items a cell needs before its own mean outweighs the level's
RHO = 0.5  # §6.1: mean correlation of the models' z in base mode or without shared history
GUARD_Z = -3.5  # §6.2: any model below caps the score under the fail threshold
GUARD_CAP = 4  # §6.2: the guard's cap; a fail threshold below 5 lowers it to one less
HARD_MODELS = 2  # §6.2: models with a z needed for a hard fail
WEIGHT_FLOOR = 0.05  # §4.3: a level every model solves keeps a weight, so a drop there shows

_NORMAL = statistics.NormalDist()


def _check(correct: float, answers: int, chance: float) -> None:
    if answers < 1:
        raise ValueError(f"answers must be at least 1, got {answers}")
    if not 0 <= correct <= answers:
        raise ValueError(f"correct must be within 0..{answers}, got {correct}")
    if not 0 <= chance < 1:
        raise ValueError(f"chance must be within [0, 1), got {chance}")


def corrected(correct: float, answers: int, chance: float) -> float:
    """`p' = (p − c) / (1 − c)` with `p = correct / answers` (§4.1); below chance is negative."""
    _check(correct, answers, chance)
    return (correct / answers - chance) / (1 - chance)


def item_variance(correct: float, answers: int, chance: float) -> float:
    """Noise of one item from its own answers (§4.1).

    `p̃ = (x + 1) / (k + 2)`, `σ² = p̃ (1 − p̃) / k / (1 − c)²`: the pseudo-counts keep 3 of 3
    from claiming zero noise.
    """
    _check(correct, answers, chance)
    smoothed = (correct + 1) / (answers + 2)
    return smoothed * (1 - smoothed) / answers / (1 - chance) ** 2


def _reference_value(item: ReferenceItem) -> float:
    return corrected(item.correct, item.answers, item.chance)


def _shrink(n: int, cell: float, level: float) -> float:
    return (n * cell + SHRINKAGE * level) / (n + SHRINKAGE)


def _spread(values: Sequence[float]) -> float:
    return statistics.pvariance(values) if len(values) > 1 else 0.0


@dataclass(frozen=True)
class Expectation:
    """What a model usually achieves on items like a new one (§4.2), and how much it varies."""

    mean: float  # shrunk mean p' of the cell
    spread: float  # τ²_cell, shrunk the same way


def expectation(
    level: str, operator: str | None, reference: Sequence[ReferenceItem]
) -> Expectation | None:
    """Expectation for a new item of `level` and `operator` from one model's reference set (§4.2).

    The cell (level × operator) is shrunk toward the level: `(n · p_cell + 20 · p_level) /
    (n + 20)`, and its spread `τ²` the same way. A level the reference set lacks falls back to
    the whole reference set; an empty reference set gives None (the item cannot be scored).
    """
    pool = [item for item in reference if item.level == level] or list(reference)
    if not pool:
        return None
    pool_values = [_reference_value(item) for item in pool]
    cell_values = [
        _reference_value(item) for item in pool if item.level == level and item.operator == operator
    ]
    n = len(cell_values)
    cell_mean = statistics.fmean(cell_values) if cell_values else 0.0
    return Expectation(
        mean=_shrink(n, cell_mean, statistics.fmean(pool_values)),
        spread=_shrink(n, _spread(cell_values), _spread(pool_values)),
    )


def level_weights(reference: Mapping[str, Sequence[ReferenceItem]]) -> dict[str, float]:
    """Weight per level from the reference sets of all models (§4.3), summing to 1.

    `w_L ∝ max(1 − mean p'_L, 0.05)`, the mean over the items of all models at level L, so
    harder levels weigh more, and a level every model solves still weighs something: a drop
    there must show. Only levels with reference items get a weight.
    """
    values: dict[str, list[float]] = {}
    for items in reference.values():
        for item in items:
            values.setdefault(item.level, []).append(_reference_value(item))
    raw = {
        level: max(1 - statistics.fmean(vals), WEIGHT_FLOOR)
        for level, vals in sorted(values.items())
    }
    total = sum(raw.values())
    return {level: weight / total for level, weight in raw.items()}


def _weight(level: str, weights: Mapping[str, float]) -> float:
    """A level without a weight (no reference items) weighs like the mean level."""
    if level in weights:
        return weights[level]
    return statistics.fmean(weights.values()) if weights else 1.0


def _difference(
    item: ItemOutcome, reference: Sequence[ReferenceItem]
) -> tuple[float, float] | None:
    """`(d_i, v_i)` of one touched item (§4.4), or None when it cannot be scored: no answer
    counted (in this run, or in the baseline for part A), or a new item without expectation."""
    if item.answers < 1 or (item.part == "A" and item.before_answers == 0):
        return None
    after = corrected(item.correct, item.answers, item.chance)
    noise = item_variance(item.correct, item.answers, item.chance)
    if item.part == "A":
        if item.before_correct is None or item.before_answers is None:
            raise ValueError(f"part A item {item.item_id} has no baseline")
        before = corrected(item.before_correct, item.before_answers, item.chance)
        before_noise = item_variance(item.before_correct, item.before_answers, item.chance)
        return after - before, noise + before_noise
    expected = expectation(item.level, item.operator, reference)
    if expected is None:
        return None
    return after - expected.mean, noise + expected.spread


def score_model(
    model: str,
    outcomes: Sequence[ItemOutcome],
    reference: Sequence[ReferenceItem],
    weights: Mapping[str, float],
) -> ModelScore:
    """PR effect `e`, its `SE` and the base-mode z of one model (§4.4, §5.1).

    ```
    e  = Σ w_L(i) · d_i / Σ w_L(i)
    SE = sqrt(Σ w_L(i)² · v_i) / Σ w_L(i)
    z  = e / SE
    ```

    `outcomes` are the model's touched items (parts A and B); `reference` is its reference set
    (the base run). `per_level` is `e` within each level, which is the mean `d_i` there. A
    model with no item that can be scored has `e`, `se` and `z` None.
    """
    weighted: list[tuple[float, float, float]] = []  # (w, d, v)
    by_level: dict[str, list[float]] = {}
    count_a = count_b = 0
    for item in outcomes:
        diff = _difference(item, reference)
        if diff is None:
            continue
        d, v = diff
        weighted.append((_weight(item.level, weights), d, v))
        by_level.setdefault(item.level, []).append(d)
        if item.part == "A":
            count_a += 1
        else:
            count_b += 1
    per_level = {level: statistics.fmean(ds) for level, ds in sorted(by_level.items())}
    total = sum(w for w, _, _ in weighted)
    if not weighted or total <= 0:
        return ModelScore(model, "base", None, None, None, per_level, count_a, count_b)
    e = sum(w * d for w, d, _ in weighted) / total
    se = math.sqrt(sum(w * w * v for w, _, v in weighted)) / total
    return ModelScore(model, "base", e, se, e / se, per_level, count_a, count_b)


def score_run(models: Sequence[ModelScore], threshold: int = 5, rho: float = RHO) -> RunScore:
    """One docs score for the PR from the models' z-scores (§6).

    ```
    Z     = Σ z_i / sqrt(n + n(n − 1) · ρ̄)
    score = round(100 · Φ(Z))
    ```

    `rho` is `ρ̄`: 0.5 in base mode, or `calibration.rho` over the models' shared steps.
    Models without a z are left out. **Single-model guard:** when any model has `z < −3.5`,
    the score is capped at 4, or at `threshold − 1` for a threshold below 5, and `capped_by`
    names the lowest such model (also when the score was already below the cap). It fails
    only with at least 2 models with a z.
    """
    if not 0 <= rho <= 1:
        raise ValueError(f"rho must be within [0, 1], got {rho}")
    zs = [(m.model, m.z) for m in models if m.z is not None]
    if not zs:
        return RunScore(tuple(models), None, None, None, False, False)
    n = len(zs)
    combined = sum(z for _, z in zs) / math.sqrt(n + n * (n - 1) * rho)
    score = math.floor(100 * _NORMAL.cdf(combined) + 0.5)
    capped_by = None
    lowest_model, lowest_z = min(zs, key=lambda pair: pair[1])
    if lowest_z < GUARD_Z:
        capped_by = lowest_model
        score = min(score, max(min(GUARD_CAP, threshold - 1), 0))
    hard = n >= HARD_MODELS
    return RunScore(tuple(models), combined, score, capped_by, hard, hard and score < threshold)
