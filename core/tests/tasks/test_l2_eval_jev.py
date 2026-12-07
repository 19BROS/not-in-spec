"""L2 evaluation on jev (SPEC §6.10, SCRUM-103): jev-grade, a `correct` grade confirmed by jev NLI.

jev is never called (SPEC §13): the client runs on a mock transport, and the golden test replays
the answers jev gave in `experiments/nli` runs 013 and 014 through the core code.
"""

import json
from collections import Counter
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import httpx2
import pytest

from notinspec.claims.store import MemoryCallLog
from notinspec.inventory import Source
from notinspec.jev import Budget, CostCapReached, JevClient, JevError, JevNli, RecordedJev
from notinspec.jev.grade import GRADE
from notinspec.jev.grade import QUESTION as GRADE_QUESTION
from notinspec.jev.nli import QUESTION as NLI_QUESTION
from notinspec.jev.nli import V0, v0_state
from notinspec.jev.recorded import recording
from notinspec.nli import NliModel, NliScores
from notinspec.runner import Completion
from notinspec.tasks import ClaimReference, Subject, TaskText
from notinspec.tasks import TestItem as Item
from notinspec.tasks.l2 import premise
from notinspec.tasks.l2_eval import (
    L2_EVAL_VERSION,
    L2Answer,
    evaluate_l2,
    jev_of,
    uses_jev_grade,
)
from notinspec.verify.comprehension import evaluate_comprehension

ROOT = Path(__file__).parents[3]
RUNS = ROOT / "experiments/nli/runs"
JEV_ANSWERED = "typesafe/jev-1.14-20261014"
CLAIM = "The timeout value is given in seconds."
QUESTION = "In what unit is the timeout value given?"


def item(claim: str = CLAIM, question: str = QUESTION) -> Item:
    return Item(
        project="pkg",
        chunk_id="c",
        chunk_ids=("c",),
        level="L2",
        question_kind="claim",
        reference=ClaimReference(Subject("pkg.Timeout"), claim),
        sources=(Source("claim", "s", "c/qwen/c1"),),
        wording=TaskText(question, ("Paraphrase one?", "Paraphrase two?"), "w", answer="x"),
        input_snapshot_hash="h",
        docs_version="latest",
    )


def _choice(choice: str, labels: tuple[str, ...]) -> dict[str, Any]:
    p = {label: 0.0 for label in labels} | {choice: 0.9}
    p = {label: v or 0.05 for label, v in p.items()}
    return {"type": "choice", "choice": choice, "confidence": 0.9, "probabilities": p}


class Proxy:
    """jev on a mock transport: the grade and the confirmation of each answer, by answer text."""

    def __init__(self, grades: dict[str, str], nli: dict[str, str]) -> None:
        self.grades, self.nli = grades, nli
        self.bodies: list[dict[str, Any]] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content)
        self.bodies.append(body)
        ((name, spec),) = body["questions"].items()
        if name == GRADE_QUESTION:
            answer = body["state"].split("\n\nAnswer:\n", 1)[1].split("\n\nReference claim:")[0]
            given = _choice(self.grades[answer], ("correct", "wrong", "unclear"))
        else:
            answer = body["state"].split(" A: ", 1)[1].split("\n\nHypothesis:")[0]
            given = _choice(self.nli[answer], ("entailment", "neutral", "contradiction"))
        raw = {"model": JEV_ANSWERED, "answers": {name: given}}
        return httpx2.Response(200, json=raw, headers={"x-litellm-response-cost": "0.00002"})


def jev_nli(
    transport: httpx2.BaseTransport | Callable[[httpx2.Request], httpx2.Response],
    budget: Budget | None = None,
) -> tuple[JevNli, MemoryCallLog]:
    if not isinstance(transport, httpx2.BaseTransport):
        transport = httpx2.MockTransport(transport)
    calls = MemoryCallLog()
    client = JevClient("k", transport=transport, sleep=lambda seconds: None)
    return JevNli(client, run_id="run", calls=calls, budget=budget or Budget(1.0)), calls


def test_correct_needs_the_confirmation_wrong_and_unclear_stay() -> None:
    proxy = Proxy(
        {"seconds": "correct", "in ms": "correct", "minutes": "wrong", "no idea": "unclear"},
        {"seconds": "entailment", "in ms": "neutral"},
    )
    nli, calls = jev_nli(proxy)
    texts = ["seconds", "in ms", "minutes", "no idea", "  "]
    results = evaluate_l2([L2Answer(item(), QUESTION, t) for t in texts], nli)
    assert [r.outcome for r in results] == [
        "correct",
        "unclear",
        "wrong",
        "unclear",
        "invalid-format",
    ]
    # four grades, and a confirmation for the two `correct` grades only
    grades = [b for b in proxy.bodies if GRADE_QUESTION in b["questions"]]
    confirmations = [b for b in proxy.bodies if NLI_QUESTION in b["questions"]]
    assert len(grades) == 4 and len(confirmations) == 2
    # run 014's question and state, on /v1/systemone
    first = next(b for b in grades if "\nseconds\n" in b["state"])
    assert first == {
        "model": "jev-openrouter",
        "state": f"Question:\n{QUESTION}\n\nAnswer:\nseconds\n\nReference claim:\n{CLAIM}",
        "questions": {"grade": GRADE},
    }
    assert {b["state"] for b in confirmations} == {
        v0_state(premise(QUESTION, t), CLAIM) for t in ("seconds", "in ms")
    }
    correct, unconfirmed, wrong, unclear, invalid = results
    assert correct.grade is not None and correct.grade.choice == "correct"
    assert correct.grade.answered_model == JEV_ANSWERED
    assert correct.grade.probabilities["correct"] == 0.9
    assert correct.scores is not None and correct.scores.answered_model == JEV_ANSWERED
    assert correct.nli is not None and correct.nli.model_id == "jev-openrouter/nli-v0"
    assert unconfirmed.grade is not None and unconfirmed.grade.choice == "correct"
    assert unconfirmed.scores is not None and unconfirmed.scores.neutral == 0.9
    # no confirmation is asked for `wrong` and `unclear`
    assert wrong.grade is not None and (wrong.scores, wrong.nli) == (None, None)
    assert unclear.grade is not None and unclear.grade.choice == "unclear"
    assert (invalid.grade, invalid.premise) == (None, None)
    assert {r.eval_version for r in results} == {L2_EVAL_VERSION} == {2}
    # every request in the run's call log, role `decision`, named by its question
    assert Counter((c.role, c.extractor) for c in calls.calls) == {
        ("decision", "grade"): 4,
        ("decision", "nli"): 2,
    }


def test_an_unreadable_grade_is_an_error_never_a_grade() -> None:
    def proxy(request: httpx2.Request) -> httpx2.Response:
        answer = {"type": "choice", "choice": "maybe", "probabilities": {"maybe": 1.0}}
        raw = {"model": JEV_ANSWERED, "answers": {GRADE_QUESTION: answer}}
        return httpx2.Response(200, json=raw, headers={"x-litellm-response-cost": "0.00002"})

    nli, calls = jev_nli(proxy)
    with pytest.raises(JevError, match="no grade choice"):
        evaluate_l2([L2Answer(item(), QUESTION, "seconds")], nli)
    (call,) = calls.calls
    assert call.error is not None and call.error.startswith("unusable answer")


def test_the_executor_records_the_grade() -> None:
    proxy = Proxy({"seconds": "correct", "minutes": "wrong"}, {"seconds": "entailment"})
    nli, _ = jev_nli(proxy)
    completion = Completion("seconds", None, "stop", "m", {})
    graded = evaluate_comprehension(item(), nli, completion, None)
    assert (graded.evaluator, graded.version, graded.category) == ("l2-jev-grade", 2, "success")
    assert graded.detail["grade"]["choice"] == "correct"
    assert graded.detail["grade"]["answered_model"] == JEV_ANSWERED
    assert graded.detail["scores"]["entailment"] == 0.9  # the confirmation
    wrong = evaluate_comprehension(item(), nli, Completion("minutes", None, "stop", "m", {}), None)
    assert (wrong.category, wrong.detail["scores"], wrong.detail["nli"]) == (
        "wrong-answer",
        None,
        None,
    )
    empty = evaluate_comprehension(item(), nli, Completion("", None, "stop", "m", {}), None)
    assert (empty.evaluator, empty.category) == ("l2-jev-grade", "invalid-format")


class Wrapped:
    """A wrapper like the `CachedNli` of #153: the model it wraps in `inner`, every NLI call
    forwarded and counted."""

    def __init__(self, inner: NliModel) -> None:
        self.inner = inner
        self.model_id = inner.model_id
        self.scored: list[tuple[str, str]] = []

    @property
    def revision(self) -> str:
        return self.inner.revision

    @property
    def decision_rule(self) -> Any:
        return self.inner.decision_rule

    def score(self, pairs: Sequence[tuple[str, str]]) -> list[NliScores]:
        self.scored.extend(pairs)
        return self.inner.score(pairs)


def test_a_wrapped_jev_nli_still_grades_and_confirms_through_the_wrapper() -> None:
    """The worker wraps the run's NLI (`CachedNli`, #153): jev-grade stays on, at any depth, and
    the confirmation of a `correct` grade goes through the wrapper, so it can be cached."""
    proxy = Proxy({"seconds": "correct", "minutes": "wrong"}, {"seconds": "entailment"})
    jev, _ = jev_nli(proxy)
    outer = Wrapped(jev)
    nli = Wrapped(outer)  # two layers: the unwrap loops
    assert jev_of(nli) is jev and uses_jev_grade(nli)
    completion = Completion("seconds", None, "stop", "m", {})
    graded = evaluate_comprehension(item(), nli, completion, None)
    assert (graded.evaluator, graded.category) == ("l2-jev-grade", "success")
    assert graded.detail["grade"]["choice"] == "correct"
    assert graded.detail["nli"]["model_id"] == "jev-openrouter/nli-v0"
    wrong = evaluate_comprehension(item(), nli, Completion("minutes", None, "stop", "m", {}), None)
    assert (wrong.evaluator, wrong.category) == ("l2-jev-grade", "wrong-answer")
    # the grades go to jev directly, the one confirmation through both wrappers
    confirmed = [(premise(QUESTION, "seconds"), CLAIM)]
    assert nli.scored == outer.scored == confirmed
    asked = [next(iter(b["questions"])) for b in proxy.bodies]
    assert asked == [GRADE_QUESTION, NLI_QUESTION, GRADE_QUESTION]


def test_a_wrapper_around_the_local_model_is_not_jev() -> None:
    class Local:  # the bottom of the chain has no `inner`
        model_id = "local"

    nli = Wrapped(Wrapped(Local()))  # type: ignore[arg-type]
    assert jev_of(nli) is None and not uses_jev_grade(nli)


def test_a_spent_budget_stops_before_the_grade() -> None:
    budget = Budget(0.0001)
    budget.charge(0.0001)
    sent: list[httpx2.Request] = []
    nli, _ = jev_nli(lambda r: sent.append(r) or httpx2.Response(500), budget)
    with pytest.raises(CostCapReached):
        evaluate_l2([L2Answer(item(), QUESTION, "seconds")], nli)
    assert sent == []


# --- golden: run 014's 1 000 labelled answers and run 013's 192, replayed -----------------------


def _rows(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def _systemone(answer: dict[str, Any]) -> dict[str, Any]:
    """A `/v1/decisions` choice answer (runs 013–014) in `/v1/systemone`'s shape."""
    probabilities = {p["value"]: p["probability"] for p in answer["probabilities"]}
    return {
        "type": "choice",
        "choice": answer["choice"],
        "confidence": answer.get("confidence"),
        "probabilities": probabilities,
    }


def _recordings(path: Path, task: str, question: dict[str, Any]) -> list[dict[str, Any]]:
    """The first answer of every (premise, hypothesis) a run asked jev, as `RecordedJev` entries
    keyed by the state and question the core sends."""
    entries: dict[str, dict[str, Any]] = {}
    for r in _rows(path):
        if r["task"] != task or r["repeat"] != 0 or r["status"] != 200:
            continue
        if question is GRADE:  # run 014's `input`: its premise, then the claim
            state = f"{r['premise']}\n\nReference claim:\n{r['hypothesis']}"
        else:
            state = v0_state(r["premise"], r["hypothesis"])
        (answer,) = r["body"]["answers"]
        entries.setdefault(state, recording(
            state, question, _systemone(answer), r["body"]["model"], r["cost"], f"{path.name}"
        ))  # fmt: skip
    return list(entries.values())


def _replay(sheet: Path, labels: Path, *sources: tuple[Path, str, dict[str, Any]]) -> Counter[str]:
    entries = [e for path, task, q in sources for e in _recordings(path, task, q)]
    recorded = RecordedJev(entries)
    rows = _rows(sheet)
    gold: dict[str, str] = json.loads(labels.read_text(encoding="utf-8"))["labels"]
    nli, _ = jev_nli(httpx2.MockTransport(recorded))
    answers = [L2Answer(item(r["claim"], r["question"]), r["question"], r["answer"]) for r in rows]
    # a state the core builds unlike the run did has no recording: LookupError, not a guess
    results = evaluate_l2(answers, nli)
    tally: Counter[str] = Counter()
    for r, result in zip(rows, results, strict=True):
        truth = gold[r["id"]]
        tally["answers"] += 1
        tally["right"] += result.outcome == truth
        tally["false correct"] += result.outcome == "correct" and truth != "correct"
        tally[f"{truth}->{result.outcome}"] += 1
    return tally


@pytest.mark.skipif(not RUNS.is_dir(), reason="experiments/nli is not in this checkout")
def test_run_014_and_013_replayed() -> None:
    """Run 014 amendment 2 measured 847/1 000 right with 2 false `correct`, and 162/192 with 1 on
    run 013's held-out set (run 017's table). The core reproduces them from the recordings."""
    r14, r13 = RUNS / "014-larger-eval", RUNS / "013-jev-vs-deberta"
    big = _replay(
        r14 / "labels/e-sheet.jsonl",
        r14 / "labels/e.json",
        (r14 / "responses-jev-e-grade.jsonl", "e-grade", GRADE),
        (r14 / "responses-jev-e.jsonl", "e", V0),
    )
    held_out = _replay(
        r13 / "labels/e-sheet.jsonl",
        r13 / "labels/e.json",
        (r14 / "responses-jev-e013-grade.jsonl", "e013-grade", GRADE),
        (r13 / "responses-jev-e.jsonl", "e", V0),
    )
    assert big["answers"] == 1000 and held_out["answers"] == 192
    assert big["right"] >= 840 and big["false correct"] <= 3
    assert held_out["false correct"] <= 2
    assert (big["right"], big["false correct"]) == (847, 2)
    assert (held_out["right"], held_out["false correct"]) == (162, 1)
