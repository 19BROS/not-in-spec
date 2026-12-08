"""The shapes the docs score is computed over (docs/SCORING_PLAN.md, SPEC §7.1).

The run (Jakub, SCRUM-112) builds `ItemOutcome`s and `ReferenceItem`s from its results; the
functions in `notinspec.scoring.score` turn them into a `ModelScore` per model and one
`RunScore` per PR run. Numbers only: no DB, no LLM.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

type Level = Literal["L0", "L1", "L2", "L3"]
type Part = Literal["A", "B"]
type ScoreMode = Literal["base", "calibrated"]


@dataclass(frozen=True)
class ItemOutcome:
    """One touched item of one model in mode `gold` (plan §3.2, §4.1).

    `correct` is the sum of the scores of the item's `answers` (k) answers in this run, so L1's
    partial score counts as it is. `chance` is the chance of guessing the answer: 0.5 for
    yes / no, 0.25 for 4 options (L0), otherwise 0. Part A (a stable item whose request and docs
    changed) also carries the same numbers from the baseline; part B (new, or a replacement) has
    none.
    An item without a counted answer (`answers` 0, or `before_answers` 0 in part A) is left out
    of the score, like an unanswered one.
    """

    item_id: str
    level: Level
    operator: str | None  # the operator for L3, the question kind for L0–L2
    part: Part
    correct: float
    answers: int
    chance: float
    before_correct: float | None = None
    before_answers: int | None = None


@dataclass(frozen=True)
class ReferenceItem:
    """One item of the reference set of one model: its base run in base mode, mode `gold`.

    Gives the expectation for new items (plan §4.2) and the level weights (§4.3).
    """

    level: Level
    operator: str | None
    correct: float
    answers: int
    chance: float


@dataclass(frozen=True)
class ModelScore:
    """The PR effect of one model and its z-score (plan §4.4, §5)."""

    model: str
    mode: ScoreMode
    e: float | None  # None: the model has no touched item
    se: float | None
    z: float | None
    per_level: Mapping[str, float]  # e per level, for the breakdown
    count_a: int
    count_b: int


@dataclass(frozen=True)
class RunScore:
    """The docs score of one PR run (plan §6)."""

    models: tuple[ModelScore, ...]
    z: float | None
    score: int | None  # None: no model has a z
    capped_by: str | None  # the model that fired the single-model guard
    hard: bool  # at least 2 models have a z
    fails: bool  # score < threshold and hard
