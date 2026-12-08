"""Item groups of a PR run against its baseline, for the docs score (SPEC §7.1, SCRUM-112).

Pure: no DB, no LLM. `notinspec.db.score_groups` reads both runs and calls `score_groups`;
the outcomes and reference items are `notinspec.scoring`'s, and `run_score` turns the groups
into the PR's base-mode docs score (`notinspec.db.hosted_score` stores it), `verdict` into the
run's verdict.
docs/SCORING_PLAN.md §3.2 defines the groups; per model, over the `gold` answers only (§3.1):

- **untouched**: the same request as in the baseline. Left out of the score, counted.
- **part A** (stable, touched): the item (its identity key) is in the baseline with counted
  answers for this model, its request changed, and its docs changed (one of its sections was
  added, changed or removed). `before_*` come from the baseline.
- **request changed**: as part A, but none of the item's sections changed, so the request
  changed for another reason (a deploy changed the prompt template or a parameter). Our own
  change is not the PR's effect: left out of the score, counted.
- **part B** (new or replacement): the baseline has no counted answer for the item and model,
  and the item's docs changed (one of its sections was added, changed or removed).
- **removed**: an item of the baseline that this run does not ask. Only a count, never scored;
  a warning above 20 % of the baseline's items (SCORING_PLAN §3.2).

**Answers.** An item × model has k result rows (paraphrases, then repeats; k = 1 before
repeated answers land). A row counts as an answer when it was evaluated and its category is not
`unclear` (an L2 answer NLI could not decide; the judge decides those later). Rows with no
answer (provider error) or not evaluated (no evaluator) are left out: they say nothing about
the docs. `correct` is the sum of the counted rows' scores (L1's partial score included),
`answers` their count. An item × model with no counted answer in this run is `unanswered`.

**Untouched.** The rows are compared slot by slot (paraphrase, repeat) on their prompt hash,
over the slots that have one in both runs: untouched when there is at least one such slot and
all of them are equal. Comparing shared slots only keeps an unchanged item untouched while k
grows from 1 to 3 (the new slots have no baseline row yet). A row without a prompt hash (no
request was sent) is never compared.

**The per-level cap.** A hosted run with `NOTINSPEC_EVALUATION_ITEMS_PER_LEVEL` regenerates
every item and caps each level (`pipeline.capped`, in identity-key order), so an edit anywhere
in a level can shift which items the cap keeps: unrelated items would look removed or new.
With `changed_sections` given, an item whose sections all stayed the same is never removed or
new: a baseline item this run does not ask is `dropped`, and an item without a counted
baseline answer is `unpaired`. Both are counted and left out of the score. An operator version
bump (every item of an operator gets a new identity key) ends there too. Without
`changed_sections` (unknown), every such item is removed or new, as the plan says, and every
item with a changed request is part A.

**Mode.** Only `gold` is scored, where an item's context is its own sections. `retrieved`
will need another rule for part A (its context is not the item's sections).

`ItemOutcome` and `ReferenceItem` are the contract of `notinspec.scoring`. Their `operator` is
the item's operator for L3 and its question kind for L0–L2.
"""

from collections import defaultdict
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Literal

from notinspec.config import FAIL_BELOW_SCORE
from notinspec.scoring import (
    CALIBRATED_FROM,
    CalibrationStep,
    ItemOutcome,
    Level,
    ModelScore,
    ReferenceItem,
    RunScore,
    calibrated_z,
    level_weights,
    score_model,
    score_run,
)
from notinspec.scoring.score import RHO

SCORED_MODES = ("gold",)  # SCORING_PLAN §3.1: `retrieved` joins once the worker runs it
REMOVED_WARNING = 0.2  # share of the baseline's items (SCORING_PLAN §3.2, §11)
CHANCE = {"exists": 0.5, "choice": 0.25}  # L0 yes / no, L0 one of 4 options; else 0


def chance(question_kind: str | None) -> float:
    """The chance of guessing the answer (SCORING_PLAN §4.1)."""
    return CHANCE.get(question_kind or "", 0.0)


# --- input ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class GroupItem:
    """A test item of a run. `operator`: the item's operator, or its question kind when it
    has none (L0–L2), so the expectation cells of SCORING_PLAN §4.2 are kinds of tasks.
    `sections`: the section IDs of its gold context; None when one of its chunks is unknown,
    which counts as changed."""

    item_id: str  # identity key
    level: Level
    operator: str
    chance: float
    sections: frozenset[str] | None = None


@dataclass(frozen=True)
class Answer:
    """One result row (item × model × mode × paraphrase × repeat)."""

    item_id: str
    model: str
    mode: str
    paraphrase: int
    repeat: int
    prompt_hash: str | None  # None: no request was sent
    status: str  # evaluated, not-evaluated, no-answer
    score: float | None = None  # [0, 1], set when evaluated
    category: str | None = None

    @property
    def counted(self) -> bool:
        return self.status == "evaluated" and self.score is not None and self.category != "unclear"


@dataclass(frozen=True)
class RunAnswers:
    """What a run asked (`items`) and its result rows (`answers`, any mode)."""

    items: Sequence[GroupItem]
    answers: Sequence[Answer]


# --- output ------------------------------------------------------------------------------


@dataclass(frozen=True)
class ModelGroups:
    model: str
    outcomes: tuple[ItemOutcome, ...]  # parts A and B, by item ID
    references: tuple[ReferenceItem, ...]  # every counted gold item of the baseline
    untouched: int
    unpaired: int  # no counted baseline answer, docs unchanged: out of the score
    unanswered: int  # no counted answer in this run
    request_changed: int  # request changed, docs unchanged (our own change): out of the score

    @property
    def part_a(self) -> int:
        return sum(o.part == "A" for o in self.outcomes)

    @property
    def part_b(self) -> int:
        return sum(o.part == "B" for o in self.outcomes)


@dataclass(frozen=True)
class ScoreGroups:
    models: tuple[ModelGroups, ...]  # every model with a scored answer row in this run
    baseline_items: int
    removed: int  # baseline items not asked now whose docs changed
    dropped: int  # baseline items not asked now whose docs did not change (the cap)

    @property
    def removed_warning(self) -> bool:
        return self.removed > REMOVED_WARNING * self.baseline_items


# --- grouping ------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Tally:
    correct: float
    answers: int
    hashes: dict[tuple[int, int], str]  # slot → prompt hash


def _tallies(run: RunAnswers) -> dict[tuple[str, str], _Tally]:
    """(item, model) → its scored rows, aggregated."""
    rows: dict[tuple[str, str], list[Answer]] = defaultdict(list)
    for answer in run.answers:
        if answer.mode in SCORED_MODES:
            rows[answer.item_id, answer.model].append(answer)
    out: dict[tuple[str, str], _Tally] = {}
    for key, found in rows.items():
        counted = [a for a in found if a.counted]
        out[key] = _Tally(
            sum(a.score or 0.0 for a in counted),
            len(counted),
            {(a.paraphrase, a.repeat): a.prompt_hash for a in found if a.prompt_hash is not None},
        )
    return out


def _same_request(before: _Tally, after: _Tally) -> bool:
    shared = before.hashes.keys() & after.hashes.keys()
    return bool(shared) and all(before.hashes[s] == after.hashes[s] for s in shared)


def _changed(item: GroupItem, changed_sections: frozenset[str] | None) -> bool:
    if changed_sections is None or item.sections is None:
        return True
    return not item.sections or bool(item.sections & changed_sections)


def score_groups(
    before: RunAnswers,
    after: RunAnswers,
    *,
    changed_sections: Collection[str] | None = None,
) -> ScoreGroups:
    """Split the PR run's items (`after`) into groups against its baseline (`before`).

    `changed_sections`: the sections added, changed or removed between the two runs' docs
    (`section_diff.changed_sections`); None when unknown.
    """
    changed = frozenset(changed_sections) if changed_sections is not None else None
    old = _tallies(before)
    new = _tallies(after)
    items = _unique(after.items)
    baseline = _unique(before.items)
    groups = [
        _model_groups(model, items, baseline, old, new, changed)
        for model in sorted({model for _, model in new})
    ]
    gone = [item for key, item in baseline.items() if key not in items]
    removed = sum(_changed(item, changed) for item in gone)
    return ScoreGroups(tuple(groups), len(baseline), removed, len(gone) - removed)


def _model_groups(
    model: str,
    items: dict[str, GroupItem],
    baseline: dict[str, GroupItem],
    old: dict[tuple[str, str], _Tally],
    new: dict[tuple[str, str], _Tally],
    changed: frozenset[str] | None,
) -> ModelGroups:
    outcomes: list[ItemOutcome] = []
    untouched = unpaired = unanswered = request_changed = 0
    for key in sorted(items):
        item = items[key]
        before, after = old.get((key, model)), new.get((key, model))
        if before is not None and after is not None and _same_request(before, after):
            untouched += 1
            continue
        if after is None or after.answers == 0:
            unanswered += 1
            continue
        if before is not None and before.answers > 0:
            if _changed(item, changed):
                outcomes.append(_outcome(item, "A", after, before))
            else:
                request_changed += 1
        elif _changed(item, changed):
            outcomes.append(_outcome(item, "B", after))
        else:
            unpaired += 1
    references = _references(model, baseline, old)
    return ModelGroups(
        model, tuple(outcomes), references, untouched, unpaired, unanswered, request_changed
    )


def _references(
    model: str, items: dict[str, GroupItem], tallies: dict[tuple[str, str], _Tally]
) -> tuple[ReferenceItem, ...]:
    return tuple(
        ReferenceItem(item.level, item.operator, tally.correct, tally.answers, item.chance)
        for key, item in sorted(items.items())
        if (tally := tallies.get((key, model))) is not None and tally.answers > 0
    )


def reference_items(run: RunAnswers) -> dict[str, dict[str, ReferenceItem]]:
    """Every counted gold item of a run per model, by item ID: one run of a calibration
    window, for `scoring.window_reference` (SCORING_PLAN §4.2)."""
    tallies = _tallies(run)
    items = _unique(run.items)
    out: dict[str, dict[str, ReferenceItem]] = {}
    for (key, model), tally in sorted(tallies.items()):
        item = items.get(key)
        if item is not None and tally.answers > 0:
            out.setdefault(model, {})[key] = ReferenceItem(
                item.level, item.operator, tally.correct, tally.answers, item.chance
            )
    return out


def _outcome(
    item: GroupItem, part: Literal["A", "B"], after: _Tally, before: _Tally | None = None
) -> ItemOutcome:
    return ItemOutcome(
        item.item_id,
        item.level,
        item.operator,
        part,
        after.correct,
        after.answers,
        item.chance,
        before.correct if before is not None else None,
        before.answers if before is not None else None,
    )


def _unique(items: Iterable[GroupItem]) -> dict[str, GroupItem]:
    out: dict[str, GroupItem] = {}
    for item in items:
        if out.setdefault(item.item_id, item) != item:
            raise ValueError(f"two different items with the identity key {item.item_id}")
    return out


# --- the docs score of a PR run ------------------------------------------------------------

# SCORING_PLAN §6.2, §10: until the backtest every score only warns, so a failing score gives
# the verdict `pass` with a warning. Turning hard fails on is this one change.
WARN_ONLY = True


def run_score(
    groups: ScoreGroups,
    threshold: int = FAIL_BELOW_SCORE,
    *,
    history: Mapping[str, Sequence[CalibrationStep]] | None = None,
    window_references: Mapping[str, Sequence[ReferenceItem]] | None = None,
    rho: float = RHO,
) -> RunScore:
    """The docs score of a PR run from its groups (SCORING_PLAN §4–§6).

    The level weights come from the reference items of the run's models (its base run, §4.3:
    until the first scoring version freezes them); each model is scored against its own
    reference set, and the models are combined into one score with `threshold` and `rho`.

    With `calibration: on` the caller gives `history`: each model's steps, oldest first. A
    model with at least 20 steps is calibrated (§5.2): its z is `scoring.calibrated_z`, and
    the expectation of its new items comes from its `window_references`
    (`scoring.window_reference` over its calibration window, §4.2) when it has any. Without
    `history`, every model is in base mode, as with `calibration: off`.
    """
    weights = level_weights({m.model: m.references for m in groups.models})
    scores = []
    for m in groups.models:
        steps = (history or {}).get(m.model, ())
        reference: Sequence[ReferenceItem] = m.references
        if calibrated(steps):
            reference = (window_references or {}).get(m.model) or m.references
        scores.append(_calibrate(score_model(m.model, m.outcomes, reference, weights), steps))
    return score_run(scores, threshold, rho=rho)


def calibrated(steps: Sequence[CalibrationStep]) -> bool:
    """A model is scored against its calibration from 20 steps on (SCORING_PLAN §5.2)."""
    return len(steps) >= CALIBRATED_FROM


def _calibrate(score: ModelScore, steps: Sequence[CalibrationStep]) -> ModelScore:
    """A base-mode score turned calibrated when the model has enough steps; a calibrated model
    without a touched item stays without a z."""
    if not calibrated(steps):
        return score
    z = None
    if score.e is not None and score.se is not None:
        z = calibrated_z(score.e, score.se, steps)
    return replace(score, mode="calibrated", z=z)


def verdict(fails: bool, *, warn_only: bool | None = None) -> Literal["pass", "fail"]:
    """The verdict of a scored PR run from its score's `fails` (below the threshold, with enough
    models): `fail` only when scores may fail (`WARN_ONLY`, unless `warn_only` is given). A
    failing score that only warns is `pass`, and the comment shows the warning."""
    if warn_only is None:
        warn_only = WARN_ONLY
    return "fail" if fails and not warn_only else "pass"
