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

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from notinspec.scoring.model import ReferenceItem

CALIBRATED_FROM = 20  # §5.2: steps a model needs before its z is calibrated
WINDOW = 30  # §5.2: the latest steps the calibration is computed from
MAD_SCALE = 1.4826  # §5.2: s = 1.4826 · MAD, a standard deviation for normal noise


@dataclass(frozen=True)
class CalibrationStep:
    """One step of one model (plan §5.2): a main run that touched at least one of its items,
    scored as a PR against the main run before it. Steps without an `e` are not steps.

    `run_id` is the main run, so the steps of two models on the same project can be matched.
    """

    run_id: int
    e: float
    se: float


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
    raise NotImplementedError


def calibrated_z(e: float, se: float, steps: Sequence[CalibrationStep]) -> float | None:
    """The calibrated z of a PR effect `e` with uncertainty `se` (§5.2).

    ```
    z = (e − m) / sqrt(s² + SE²)
    ```

    `m` and `s` from `calibration_stats(steps)`. None with fewer than 20 steps: the model is
    not calibrated yet and keeps its base-mode z.
    """
    raise NotImplementedError


def rho(steps: Mapping[str, Sequence[CalibrationStep]]) -> float:
    """`ρ̄`: the mean pairwise correlation of the models' z over shared steps (§6.1).

    `steps` are the steps of each model in the score, oldest first. A pair counts when the
    models share enough steps (matched by `run_id`); pairs without shared history are left
    out, so a new model gets the mean of the other pairs. With no such pair, 0.5.
    """
    raise NotImplementedError


def window_reference(runs: Sequence[Mapping[str, ReferenceItem]]) -> list[ReferenceItem]:
    """The reference set of a calibrated model (§4.2): its items over the window's main runs.

    `runs` are the main runs of the model's calibration window, each its items in mode `gold`
    by item id. Each item becomes one reference item with its answers of all those runs, so an
    item asked in many runs counts once in the expectation's cell, not once per run.
    """
    raise NotImplementedError
