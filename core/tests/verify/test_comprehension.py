"""L2 through the executor: prompt, `Evaluation` of every NLI outcome, none and gold (SCRUM-83)."""

from collections.abc import Sequence

import httpx2
import pytest

from notinspec.chunking import Document, chunk_document
from notinspec.claims.store import MemoryCallLog
from notinspec.inventory import Source
from notinspec.jev import Budget, CostCapReached, JevClient, JevNli
from notinspec.nli import ARGMAX, NliScores
from notinspec.pipeline import comprehension_items, evaluate
from notinspec.results import MemoryResultStore, ModelRun, RunResults, dumps, loads
from notinspec.runner import ChatRequest, Completion, ModelClient
from notinspec.tasks import ClaimReference, ExistsReference, Subject, TaskText
from notinspec.tasks import TestItem as Item
from notinspec.tasks.l2_eval import L2_EVAL_VERSION
from notinspec.verify.comprehension import comprehension_prompt, evaluate_comprehension

CHUNKS = chunk_document(
    Document("api.md", "# Timeout\n\nThe timeout value is given in seconds."), project="sample"
)
CLAIM = "The timeout value is given in seconds."
QUESTION = "In what unit is the timeout value given?"
ITEM = Item(
    project="sample",
    chunk_id=CHUNKS[0].id,
    chunk_ids=(CHUNKS[0].id,),
    level="L2",
    question_kind="claim",
    reference=ClaimReference(Subject("sample.Timeout"), CLAIM),
    sources=(Source("claim", CHUNKS[0].section_id, "c/qwen/c1"),),
    wording=TaskText(
        QUESTION, ("Which unit does it use?", "It is measured in what?"), "w", answer="seconds"
    ),
    input_snapshot_hash="h",
    docs_version="latest",
)
ENT, NEU, CON = NliScores(0.9, 0.05, 0.05), NliScores(0.1, 0.8, 0.1), NliScores(0.05, 0.05, 0.9)


class Nli:
    model_id = "stub"
    revision = "0"
    decision_rule = ARGMAX

    def __init__(self, by_answer: dict[str, NliScores]) -> None:
        self.by_answer = by_answer
        self.pairs: list[tuple[str, str]] = []

    def score(self, pairs: Sequence[tuple[str, str]]) -> list[NliScores]:
        self.pairs += pairs
        return [self.by_answer[premise.rsplit(" A: ", 1)[1]] for premise, _ in pairs]


def completion(text: str | None, finish: str = "stop", refusal: str | None = None) -> Completion:
    return Completion(text, refusal, finish, "sample/qwen", {})


@pytest.mark.parametrize(
    ("scores", "category", "score"),
    [(ENT, "success", 1.0), (CON, "wrong-answer", 0.0), (NEU, "unclear", 0.0)],
)
def test_outcome_of_nli(scores: NliScores, category: str, score: float) -> None:
    nli = Nli({"seconds": scores})
    grade = evaluate_comprehension(ITEM, nli, completion(" seconds\n"), None)
    assert (grade.category, grade.score) == (category, score)
    assert (grade.evaluator, grade.version) == ("l2-nli", L2_EVAL_VERSION)
    # the question is part of the premise, so a short answer can entail the claim
    assert nli.pairs == [(f"Q: {QUESTION} A: seconds", CLAIM)]
    assert grade.detail["premise"] == nli.pairs[0][0]
    assert grade.detail["scores"]["entailment"] == scores.entailment
    assert grade.detail["nli"]["model_id"] == "stub"


@pytest.mark.parametrize(
    "answer",
    [
        completion(None),
        completion("  \n"),
        completion("It is given in", "length"),
        completion("seconds", "content_filter"),
        completion(None, refusal="I can't help with that."),
    ],
)
def test_unusable_answer_never_reaches_nli(answer: Completion) -> None:
    nli = Nli({})
    grade = evaluate_comprehension(ITEM, nli, answer, None)
    assert (grade.category, grade.score) == ("invalid-format", 0.0)
    assert grade.detail["reason"]
    assert nli.pairs == []


def test_prompt_has_the_question_and_no_answer() -> None:
    text = comprehension_prompt(ITEM, 0, None)
    assert QUESTION in text and "Project: sample" in text
    assert "seconds" not in text
    assert "Which unit does it use?" in comprehension_prompt(ITEM, 1, None)


def test_only_l2_items() -> None:
    (execution,) = comprehension_items((ITEM,), CHUNKS, Nli({}))
    assert (execution.info.level, execution.info.reference) == ("L2", CLAIM)
    l0 = Item(
        project="sample",
        chunk_id=CHUNKS[0].id,
        chunk_ids=(CHUNKS[0].id,),
        level="L0",
        question_kind="exists",
        reference=ExistsReference(Subject("sample.Timeout"), True),
        sources=(Source("signature", CHUNKS[0].section_id),),
        wording=TaskText("Does it exist?", ("Is it there?", "Is it real?")),
        input_snapshot_hash="h",
        docs_version="latest",
    )
    with pytest.raises(ValueError, match="not an L2 item"):
        evaluate_comprehension(l0, Nli({}), completion("yes"), None)


def test_none_and_gold_through_the_executor() -> None:
    class Provider:
        def complete(self, request: ChatRequest) -> Completion:
            gold = "Reference documentation:" in request.messages[1].content
            text = "seconds" if gold else "I am not sure"
            return Completion(text, None, "stop", request.model, {"content": text})

    store, calls = MemoryResultStore(), MemoryCallLog()
    nli = Nli({"seconds": ENT, "I am not sure": NEU})
    results = evaluate(
        "run",
        "sample",
        "2026-11-30T10:00:00+00:00",
        "0.0.0",
        comprehension_items((ITEM,), CHUNKS, nli),
        (ModelRun("sample/qwen", "groq", {"max_tokens": 40}),),
        clients={"groq": ModelClient(Provider())},
        results=store,
        calls=calls,
    )
    assert {r.mode: r.category for r in results.results} == {"none": "unclear", "gold": "success"}
    assert len(calls.calls) == len(nli.pairs) == 2
    assert {s.level: s.availability for s in results.levels}["L2"] == "available"
    cells = {c.mode: c.tally for c in results.cells}
    assert cells["none"].categories == {"unclear": 1} and cells["none"].success_rate == 0.0
    assert cells["gold"].success_rate == 1.0
    assert loads(dumps(results)) == results  # NLI scores and versions survive the export


def test_each_answer_is_graded_against_the_wording_it_was_asked() -> None:
    """Review of #210: with k answers in gold, every paraphrase asked is the question of its
    own premise. Answer 0 keeps the task text, so its grade (and a cached jev grade) is as
    before."""
    nli = Nli({"seconds": ENT, "?": NEU})
    results = evaluate(
        "run",
        "sample",
        "2026-12-04T10:00:00+00:00",
        "0.0.0",
        comprehension_items((ITEM,), CHUNKS, nli),
        (ModelRun("sample/qwen", "groq", {"max_tokens": 40}),),
        clients={"groq": ModelClient(_Answers())},
        results=MemoryResultStore(),
        calls=MemoryCallLog(),
        answers_per_item={"gold": 3},
    )
    asked = (QUESTION, *ITEM.wording.paraphrases)
    premises = {(r.mode, r.paraphrase): r.detail["premise"] for r in results.results}
    assert premises == {
        ("none", 0): f"Q: {QUESTION} A: ?",
        **{("gold", n): f"Q: {asked[n]} A: seconds" for n in range(3)},
    }
    assert [q for q, _ in nli.pairs] == [premises[key] for key in premises]


def test_the_premise_of_a_paraphrase_has_the_paraphrase() -> None:
    nli = Nli({"seconds": ENT})
    for n, question in enumerate((QUESTION, *ITEM.wording.paraphrases)):
        grade = evaluate_comprehension(ITEM, nli, completion("seconds"), None, n)
        assert grade.detail["premise"] == f"Q: {question} A: seconds"


class _Answers:
    """The executor's model under test: "seconds" in gold mode, nothing useful without docs."""

    def complete(self, request: ChatRequest) -> Completion:
        text = "seconds" if "Reference documentation:" in request.messages[1].content else "?"
        return Completion(text, None, "stop", request.model, {"content": text})


def _evaluate_on_jev(
    proxy: httpx2.MockTransport, budget: Budget
) -> tuple[RunResults, MemoryCallLog]:
    calls = MemoryCallLog()
    jev = JevClient("k", transport=proxy, sleep=lambda seconds: None)
    nli = JevNli(jev, run_id="run", calls=calls, budget=budget)
    store = MemoryResultStore()
    results = evaluate(
        "run",
        "sample",
        "2026-12-04T10:00:00+00:00",
        "0.0.0",
        comprehension_items((ITEM,), CHUNKS, nli),
        (ModelRun("sample/qwen", "groq", {"max_tokens": 40}),),
        clients={"groq": ModelClient(_Answers())},
        results=store,
        calls=calls,
    )
    return results, calls


def test_jev_down_pauses_l2_evaluation_and_stores_no_result() -> None:
    """Review of #141, point 1: a jev that does not answer pauses the run like NLI off; the
    item is never stored as `not-evaluated`, so a later pass evaluates it."""
    proxy = httpx2.MockTransport(lambda request: httpx2.Response(503, text="down"))
    results, calls = _evaluate_on_jev(proxy, Budget(1.0))
    (model,) = results.models
    assert model.state == "stopped"
    assert model.reason == (
        "L2 evaluation waits for jev (the NLI on the FIIT proxy), which did not answer"
    )
    assert results.results == ()
    decisions = [c for c in calls.calls if c.role == "decision"]
    assert len(decisions) == 6 and all(c.error for c in decisions)  # every attempt is logged


def test_a_spent_jev_budget_ends_the_run_with_an_error() -> None:
    """The budget is per run and in memory, so a pause would only wait for the deadline: the
    run ends, and the error names the cap. Nothing is sent and nothing is stored."""
    budget = Budget(0.0001)
    budget.charge(0.0001)
    sent: list[httpx2.Request] = []
    proxy = httpx2.MockTransport(lambda request: sent.append(request) or httpx2.Response(500))
    with pytest.raises(CostCapReached, match="NOTINSPEC_JEV_COST_CAP_USD"):
        _evaluate_on_jev(proxy, budget)
    assert sent == []
