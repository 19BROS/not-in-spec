"""Calibration of the docs score (docs/SCORING_PLAN.md §4.2, §5.2, §6.1): pure functions.

A model's calibration on a project is its history of PR effects: one `CalibrationStep` per
main run that touched its items, each treated as a PR against the main run before it. The run
(SCRUM-120) reads the steps from `score_point`; these functions only compute:

- the window's median and spread (§5.2): `calibration_stats`;
- the calibrated z of a PR from 20 steps on (§5.2): `calibrated_z`;
- the mean correlation of the models' z over shared steps, for `score_run` (§6.1): `rho`;
- the reference set for new items from the window's main runs instead of the base run (§4.2):
  `window_reference`, passed to `score_model` like the base run's.

Every constant is a starting value of the plan (§11); a change bumps `SCORING_VERSION`.
"""

import itertools
import math
import statistics
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from notinspec.scoring.model import ReferenceItem
from notinspec.scoring.score import RHO

CALIBRATED_FROM = 20  # §5.2: steps a model needs before its z is calibrated
WINDOW = 30  # §5.2: the latest steps the calibration is computed from
MAD_SCALE = 1.4826  # §5.2: s = 1.4826 · MAD, a standard deviation for normal noise
SHARED_FROM = CALIBRATED_FROM  # §6.1: shared steps a pair of models needs for its correlation


@dataclass(frozen=True)
class CalibrationStep:
    """One step of one model (plan §5.2): a main run that touched at least one of its items,
    scored as a PR against the main run before it. Steps without an `e` are not steps.

    `run_id` is the main run, so the steps of two models on the same project can be matched.
    """

    run_id: int
    e: float
    se: float

    def __post_init__(self) -> None:
        _check_effect(self.e, self.se)


def _check_effect(e: float, se: float) -> None:
    """A NaN or infinite effect would turn every z it reaches into NaN, so it is refused."""
    if not math.isfinite(e) or not math.isfinite(se):
        raise ValueError(f"e and se must be finite, got e={e}, se={se}")
    if se < 0:
        raise ValueError(f"se must not be negative, got {se}")


@dataclass(frozen=True)
class Calibration:
    """A model's calibration from its latest steps (plan §5.2)."""

    m: float  # median of e over the window
    s: float  # 1.4826 · MAD of e over the window
    steps: int  # steps in the window (at most 30)


def calibration_stats(steps: Sequence[CalibrationStep]) -> Calibration | None:
    """`m = median(e)`, `s = 1.4826 · MAD(e)` over the latest 30 steps (§5.2).

    `steps` are one model's steps, oldest first. No step gives None.
    """
    window = [step.e for step in steps[-WINDOW:]]
    if not window:
        return None
    m = statistics.median(window)
    mad = statistics.median(abs(e - m) for e in window)
    return Calibration(m=m, s=MAD_SCALE * mad, steps=len(window))


def calibrated_z(e: float, se: float, steps: Sequence[CalibrationStep]) -> float | None:
    """The calibrated z of a PR effect `e` with uncertainty `se` (§5.2).

    ```
    z = (e − m) / sqrt(s² + SE²)
    ```

    `m` and `s` from `calibration_stats(steps)`. None with fewer than 20 steps: the model is
    not calibrated yet and keeps its base-mode z. Also None when `s` and `se` are both 0.
    """
    _check_effect(e, se)
    calibration = calibration_stats(steps)
    if calibration is None or len(steps) < CALIBRATED_FROM:
        return None
    return _z(e, se, calibration)


def _z(e: float, se: float, calibration: Calibration) -> float | None:
    spread = math.sqrt(calibration.s**2 + se**2)
    return (e - calibration.m) / spread if spread > 0 else None


def _step_zs(steps: Sequence[CalibrationStep]) -> dict[int, float]:
    """The z of each step of the window against the window's own calibration, by main run."""
    window = steps[-WINDOW:]
    calibration = calibration_stats(window)
    if calibration is None:
        return {}
    zs = {step.run_id: _z(step.e, step.se, calibration) for step in window}
    return {run_id: z for run_id, z in zs.items() if z is not None}


def _correlation(a: Mapping[int, float], b: Mapping[int, float]) -> float | None:
    """Pearson correlation over the shared steps, or None with too few or a constant side."""
    shared = sorted(a.keys() & b.keys())
    if len(shared) < SHARED_FROM:
        return None
    try:
        return statistics.correlation([a[r] for r in shared], [b[r] for r in shared])
    except statistics.StatisticsError:  # a model with the same z on every shared step
        return None


def rho(steps: Mapping[str, Sequence[CalibrationStep]]) -> float:
    """`ρ̄`: the mean pairwise correlation of the models' z over shared steps (§6.1).

    `steps` are the steps of each model in the score, oldest first. A pair counts when the
    models share enough steps (matched by `run_id`); pairs without shared history are left
    out, so a new model gets the mean of the other pairs. With no such pair, 0.5.

    Each step's z is against the model's own window: `(e_t − m) / sqrt(s² + SE_t²)`. A pair
    needs 20 shared steps within both windows. The mean is kept within [0, 1]: below 0 would
    count the models as more than independent witnesses.
    """
    zs = [_step_zs(model_steps) for _, model_steps in sorted(steps.items())]
    pairs = [_correlation(a, b) for a, b in itertools.combinations(zs, 2)]
    found = [r for r in pairs if r is not None]
    if not found:
        return RHO
    return min(max(statistics.fmean(found), 0.0), 1.0)


def window_reference(runs: Sequence[Mapping[str, ReferenceItem]]) -> list[ReferenceItem]:
    """The reference set of a calibrated model (§4.2): its items over the window's main runs.

    `runs` are the main runs of the model's calibration window, each its items in mode `gold`
    by item id. Each item becomes one reference item with its answers of all those runs, so an
    item asked in many runs counts once in the expectation's cell, not once per run. Its
    level, operator and chance are those of the latest run that has it.
    """
    pooled: dict[str, ReferenceItem] = {}
    for run in runs:
        for item_id, item in run.items():
            before = pooled.get(item_id)
            if before is not None:
                item = ReferenceItem(
                    item.level,
                    item.operator,
                    before.correct + item.correct,
                    before.answers + item.answers,
                    item.chance,
                )
            pooled[item_id] = item
    return [pooled[item_id] for item_id in sorted(pooled)]
