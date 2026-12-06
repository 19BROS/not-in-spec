"""NLI scores reused across runs (`nli.cache`, SCRUM-105): no real model, no jev."""

import json
from collections.abc import Sequence
from pathlib import Path

import httpx2
import pytest

from notinspec.claims.store import MemoryCallLog
from notinspec.jev import Budget, JevClient, JevError, JevNli, JevStated, LocalNliSource
from notinspec.jev.nli import QUESTION
from notinspec.nli import (
    ARGMAX,
    STATED,
    CachedNli,
    CachedNliSource,
    JsonlNliStore,
    MemoryNliStore,
    NliKey,
    NliScores,
    NliVersion,
    TransformersNli,
    cached_nli,
    nli_reuse,
)
from notinspec.nli.cache import SLICE, CachedSectionNli

PAIR = ("The pool keeps idle connections.", "Idle connections are kept by the pool.")
OTHER = ("The pool is closed.", "The pool is open.")


class Counting:
    """A fake NLI model that counts the pairs it is asked; fails while `fail` is set."""

    decision_rule = ARGMAX

    def __init__(
        self, model_id: str = "fake/nli", version: str | None = "v1", answered: str | None = None
    ) -> None:
        self.model_id = model_id
        self.revision = "r" * 40
        if version is not None:
            self.score_version = version
        self.answered = answered
        self.asked: list[tuple[str, str]] = []
        self.fail = False

    def score(self, pairs: Sequence[tuple[str, str]]) -> list[NliScores]:
        if self.fail:
            raise RuntimeError("NLI is down")
        self.asked.extend(pairs)
        return [
            NliScores(0.8, 0.1, 0.1, truncated=len(p) > 40, answered_model=self.answered)
            for p, _ in pairs
        ]


def test_a_second_run_asks_only_new_pairs() -> None:
    store = MemoryNliStore()
    first_model = Counting()
    first = cached_nli(first_model, store, "run-1")
    assert isinstance(first, CachedNli)
    scores = first.score([PAIR, OTHER, PAIR])
    assert first_model.asked == [PAIR, OTHER]  # each distinct pair once
    assert scores[0] == scores[2] and nli_reuse(first) == (2, 0)

    second_model = Counting()
    second = cached_nli(second_model, store, "run-2")
    new = ("A new sentence.", "A new claim.")
    assert second.score([OTHER, new, PAIR]) == [scores[1], *Counting().score([new]), scores[0]]
    assert second_model.asked == [new]
    assert nli_reuse(second) == (1, 2)
    assert NliVersion.of(second) == NliVersion("fake/nli", "r" * 40, "argmax")


@pytest.mark.parametrize(
    "other",
    [
        Counting(model_id="other/nli"),  # another model
        Counting(version="v2"),  # another revision or question wording
    ],
)
def test_another_model_or_version_is_a_miss(other: Counting) -> None:
    store = MemoryNliStore()
    cached_nli(Counting(), store, "run-1").score([PAIR])
    cached_nli(other, store, "run-2").score([PAIR])
    assert other.asked == [PAIR]


def test_another_decision_rule_is_a_miss() -> None:
    store = MemoryNliStore()
    cached_nli(Counting(), store, "run-1").score([PAIR])
    stated = Counting()
    stated.decision_rule = STATED  # type: ignore[assignment]
    cached_nli(stated, store, "run-2").score([PAIR])
    assert stated.asked == [PAIR]


def test_a_failure_is_never_stored() -> None:
    store = MemoryNliStore()
    model = Counting()
    model.fail = True
    nli = cached_nli(model, store, "run-1")
    with pytest.raises(RuntimeError, match="down"):
        nli.score([PAIR])
    assert store.items == {} and nli_reuse(nli) == (0, 0)
    model.fail = False
    nli.score([PAIR])  # asked again
    assert model.asked == [PAIR] and len(store.items) == 1


def test_a_failing_slice_keeps_the_slices_before_it() -> None:
    """One failing pair (jev's proxy down, the budget spent) must not throw away the scores
    already paid for: each slice is stored as it returns, and the error still propagates."""

    class FailsOnSecondSlice(Counting):
        def __init__(self) -> None:
            super().__init__()
            self.calls = 0

        def score(self, pairs: Sequence[tuple[str, str]]) -> list[NliScores]:
            self.calls += 1
            if self.calls == 2:
                raise JevError("HTTP 503: the proxy is down")
            return super().score(pairs)

    pairs = [(f"Premise {i}.", f"Hypothesis {i}.") for i in range(SLICE + 10)]
    store = MemoryNliStore()
    model = FailsOnSecondSlice()
    nli = cached_nli(model, store, "run-1")
    with pytest.raises(JevError, match="503"):
        nli.score(pairs)
    assert model.asked == pairs[:SLICE]  # the first slice came back
    assert len(store.items) == SLICE and nli_reuse(nli) == (SLICE, 0)

    rerun_model = Counting()
    rerun = cached_nli(rerun_model, store, "run-2")
    assert len(rerun.score(pairs)) == len(pairs)
    assert rerun_model.asked == pairs[SLICE:]  # only the rest
    assert nli_reuse(rerun) == (10, SLICE)


def test_a_model_without_a_score_version_is_not_cached() -> None:
    model = Counting(version=None)
    assert cached_nli(model, MemoryNliStore(), "run-1") is model
    assert nli_reuse(model) is None


def test_the_models_that_answered_stay_the_revision_of_a_reused_score() -> None:
    """jev is not pinned: a run whose scores all came from the store still records who answered
    them, not "not answered yet"."""
    store = MemoryNliStore()
    cached_nli(Counting(answered="typesafe/jev-1"), store, "run-1").score([PAIR])
    inner = Counting(answered="typesafe/jev-2")
    inner.revision = "not answered yet"
    second = cached_nli(inner, store, "run-2")
    assert second.revision == "not answered yet"
    (scores,) = second.score([PAIR])
    assert scores.answered_model == "typesafe/jev-1" and second.revision == "typesafe/jev-1"


def test_a_section_model_keeps_its_section_in_the_key() -> None:
    class Sections(Counting):
        def score_sections(self, items: Sequence[tuple[str, str, str]]) -> list[NliScores]:
            return self.score([(f"{s}: {e}", c) for s, e, c in items])

    store = MemoryNliStore()
    model = Sections()
    nli = cached_nli(model, store, "run-1")
    assert isinstance(nli, CachedSectionNli)
    nli.score_sections([("lib > Pool", *PAIR), ("lib > Other", *PAIR)])
    nli.score_sections([("lib > Pool", *PAIR)])
    assert len(model.asked) == 2  # same excerpt and claim, two sections: two keys


def test_the_key_hash_covers_every_field() -> None:
    key = NliKey("m", "v", "argmax", "p", "h")
    assert len({key.hash, NliKey("m", "v", "argmax", "p", "h", section="s").hash}) == 2
    assert key.hash == NliKey("m", "v", "argmax", "p", "h").hash
    assert key.hash != NliKey("m", "v", "argmax", "h", "p").hash


def test_the_jsonl_store_survives_a_restart(tmp_path: Path) -> None:
    path = tmp_path / "nli-store.jsonl"
    first = Counting()
    scores = cached_nli(first, JsonlNliStore(path), "run-1").score([PAIR, OTHER])
    with path.open("a", encoding="utf-8") as f:
        f.write('{"hash": "cut off')  # a crash in the middle of a line
    second = Counting()
    assert cached_nli(second, JsonlNliStore(path), "run-2").score([OTHER, PAIR]) == scores[::-1]
    assert second.asked == []
    entry = json.loads(path.read_text(encoding="utf-8").splitlines()[0])
    assert entry["key"]["premise"] == PAIR[0] and entry["run_id"] == "run-1"


def test_the_local_model_is_keyed_by_its_revision_and_token_limit() -> None:
    assert TransformersNli().score_version == TransformersNli().score_version
    assert TransformersNli(max_length=256).score_version != TransformersNli().score_version
    assert TransformersNli(revision="abc").score_version != TransformersNli().score_version


def test_a_reused_jev_score_costs_no_budget() -> None:
    body = {
        "model": "typesafe/jev-1",
        "answers": {
            QUESTION: {
                "type": "choice",
                "choice": "entailment",
                "probabilities": {"entailment": 0.9, "neutral": 0.1, "contradiction": 0.0},
            }
        },
    }
    sent: list[httpx2.Request] = []

    def server(request: httpx2.Request) -> httpx2.Response:
        sent.append(request)
        return httpx2.Response(200, json=body, headers={"x-litellm-response-cost": "0.0001"})

    client = JevClient("sk-test", transport=httpx2.MockTransport(server), sleep=lambda _: None)
    store = MemoryNliStore()

    calls = MemoryCallLog()

    def run(run_id: str) -> tuple[Budget, list[NliScores], str]:
        budget = Budget(1.0)
        jev = JevNli(client, run_id=run_id, calls=calls, budget=budget)
        nli = cached_nli(jev, store, run_id)
        return budget, nli.score([PAIR]), nli.revision

    budget, first, _ = run("run-1")
    assert len(sent) == 1 and budget.spent_usd == pytest.approx(0.0001)
    budget, second, revision = run("run-2")
    assert len(sent) == 1 and budget.spent_usd == 0.0
    assert second == first and revision == "typesafe/jev-1"
    # the stored score links the raw response in the call log
    (call,) = calls.calls
    assert first[0].prompt_hash == second[0].prompt_hash == call.prompt_hash is not None


def test_the_source_wraps_every_run_and_grounding() -> None:
    store = MemoryNliStore()
    model = Counting()
    source = CachedNliSource(LocalNliSource(model), store)
    assert source.provider == "local"
    source.for_run("run-1", MemoryCallLog()).score([PAIR])
    grounding = source.stated_for_run("run-2", MemoryCallLog())  # no `stated` model: for_run's
    assert isinstance(grounding, CachedNli)
    grounding.score([PAIR])
    assert model.asked == [PAIR]


def test_jev_stated_never_shares_a_key_with_v0() -> None:
    client = JevClient("sk-test", transport=httpx2.MockTransport(lambda _: httpx2.Response(500)))

    def build(cls: type[JevNli]) -> JevNli:
        return cls(client, run_id="run-1", calls=MemoryCallLog(), budget=Budget(1.0))

    v0, stated = build(JevNli), build(JevStated)
    assert v0.score_version.startswith("nli:") and stated.score_version.startswith("stated:")
    assert v0.score_version != stated.score_version
    assert v0.score_version == build(JevNli).score_version  # the same form, the same key
