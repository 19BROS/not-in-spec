"""L2 in `notinspec.pipeline`: the docs and grounded claims of urllib3, fake writer, NLI, model."""

from collections import Counter
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

import pytest

from notinspec import pipeline
from notinspec.chunking import Chunk
from notinspec.claims import GroundedClaim, load_grounded_claims
from notinspec.claims.store import MemoryCallLog
from notinspec.config import load_config
from notinspec.ingestion import Ingestion, ingest
from notinspec.jev import CostCapReached, JevError
from notinspec.nli import ARGMAX, NliScores
from notinspec.pipeline import (
    GENERATORS,
    PRESENTERS,
    GenerationInput,
    Profile,
    cross_check,
    evaluate,
    execution_items,
    generation_input,
    l2_generator,
    l2_presenter,
    plan_items,
    run_pipeline,
)
from notinspec.results import MemoryResultStore, ModelRun, RunResults
from notinspec.runner import ChatRequest, Completion, ModelClient
from notinspec.tasks.l2 import PROVIDER_ERROR, ClaimPrompt, ClaimQuestion, WriterSkip

URLLIB3 = Path(__file__).parents[1] / "examples" / "sphinx" / "urllib3" / "notinspec.yaml"
FIXTURES = Path(__file__).parent / "crosscheck" / "fixtures"
ENT, NEU = NliScores(0.9, 0.05, 0.05), NliScores(0.1, 0.8, 0.1)


@pytest.fixture(scope="module")
def urllib3(tmp_path_factory: pytest.TempPathFactory) -> Ingestion:
    return ingest(load_config(URLLIB3), output=tmp_path_factory.mktemp("ingest"))


@pytest.fixture(scope="module")
def claims() -> tuple[GroundedClaim, ...]:
    """Real claims of run 009, from several sections."""
    names = ("run009-claims.json", "run009-k2-claims.json")
    return tuple(c for name in names for c in load_grounded_claims(FIXTURES / name))


def given(ingestion: Ingestion, existing: Sequence = ()) -> GenerationInput:  # type: ignore[type-arg]
    return generation_input(
        ingestion.inventory,
        ingestion.conflicts,
        ingestion.chunks,
        ingestion.project,
        ingestion.input_hash,
        existing,
    )


class Writer:
    name = "fake-v1"

    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.calls = 0

    def write(self, prompt: ClaimPrompt) -> ClaimQuestion | WriterSkip:
        self.calls += 1
        if self.error is not None:
            raise self.error
        return ClaimQuestion("Which fact is it?", prompt.claim, ("Name the fact.", "What is it?"))


class Nli:
    """Entailment unless the model says it does not know."""

    model_id = "stub"
    revision = "0"
    decision_rule = ARGMAX

    def score(self, pairs: Sequence[tuple[str, str]]) -> list[NliScores]:
        return [NEU if premise.endswith("no idea") else ENT for premise, _ in pairs]


class Model:
    def complete(self, request: ChatRequest) -> Completion:
        gold = "Reference documentation:" in request.messages[1].content
        text = "as the docs say" if gold else "no idea"
        return Completion(text, None, "stop", request.model, {"content": text})


def test_l2_from_claims_to_results(urllib3: Ingestion, claims: tuple[GroundedClaim, ...]) -> None:
    writer, nli = Writer(), Nli()
    profile = Profile(levels=("L0", "L2"), per_level=3)
    plan, results = run_pipeline(
        urllib3,
        "run",
        "2026-12-01T10:00:00+00:00",
        "0.0.0",
        (ModelRun("sample/qwen", "groq", {"max_tokens": 40}),),
        clients={"groq": ModelClient(Model())},
        results=MemoryResultStore(),
        calls=MemoryCallLog(),
        profile=profile,
        generators={**GENERATORS, "L2": l2_generator(claims, writer, nli, cap=profile.per_level)},
        presenters={**PRESENTERS, "L2": l2_presenter(nli)},
    )
    l2 = [i for i in plan.items if i.level == "L2"]
    assert len(l2) == len({i.sources[0].section_id for i in l2}) == 3
    assert writer.calls == 3  # the cap stops the writer, nothing is written and thrown away
    states = {s.level: s.availability for s in results.levels}
    assert (states["L0"], states["L2"]) == ("available", "available")
    tallies = {c.mode: c.tally for c in results.cells if c.level == "L2"}
    assert tallies["none"].categories == {"unclear": 3}
    assert tallies["gold"].categories == {"success": 3}


def test_frozen_items_need_no_writer(urllib3: Ingestion, claims: tuple[GroundedClaim, ...]) -> None:
    profile = Profile(levels=("L2",), per_level=3)
    first = plan_items(
        given(urllib3), profile, generators={"L2": l2_generator(claims, Writer(), Nli(), cap=3)}
    )
    writer = Writer(AssertionError("the writer must not be called"))
    again = plan_items(
        given(urllib3, first.items),
        profile,
        generators={"L2": l2_generator(claims, writer, Nli(), cap=3)},
    )
    assert again == first
    assert writer.calls == 0


def test_gold_l2_grades_the_question_sent_for_each_paraphrase(
    urllib3: Ingestion, claims: tuple[GroundedClaim, ...]
) -> None:
    nli = Nli()
    plan = plan_items(
        given(urllib3),
        Profile(levels=("L2",)),
        generators={"L2": l2_generator(claims, Writer(), nli, cap=1)},
    )
    items, levels = execution_items(plan, urllib3.chunks, presenters={"L2": l2_presenter(nli)})
    asked = []

    class RecordingModel(Model):
        def complete(self, request: ChatRequest) -> Completion:
            asked.append(request.messages[1].content)
            return super().complete(request)

    done = evaluate(
        "gold-paraphrases",
        "urllib3",
        "2026-12-01T10:00:00+00:00",
        "0.0.0",
        items,
        (ModelRun("sample/qwen", "groq", {}),),
        clients={"groq": ModelClient(RecordingModel())},
        results=MemoryResultStore(),
        calls=MemoryCallLog(),
        levels=levels,
        modes=("gold",),
        answers_per_item={"gold": 3},
    )

    questions = ("Which fact is it?", "Name the fact.", "What is it?")
    assert len(asked) == len(questions)
    grades = {result.paraphrase: result.detail["premise"] for result in done.results}
    assert set(grades) == {0, 1, 2}
    for paraphrase, (prompt, question) in enumerate(zip(asked, questions, strict=True)):
        assert question in prompt
        assert grades[paraphrase] == f"Q: {question} A: as the docs say"


def test_run_without_claims_says_so(urllib3: Ingestion) -> None:
    writer = Writer()
    plan = plan_items(
        given(urllib3),
        Profile(levels=("L2",)),
        generators={"L2": l2_generator(None, writer, Nli(), cap=3)},
    )
    state = next(s for s in plan.levels if s.level == "L2")
    assert (state.availability, state.reason) == ("skipped", "This run has no grounded claims")
    assert (plan.items, writer.calls) == ((), 0)


def test_no_usable_claim_is_no_items(urllib3: Ingestion, claims: tuple[GroundedClaim, ...]) -> None:
    unusable = [replace(c, status="nli_neutral") for c in claims[:5]]
    for given_claims in ([], unusable):
        plan = plan_items(
            given(urllib3),
            Profile(levels=("L2",)),
            generators={"L2": l2_generator(given_claims, Writer(), Nli(), cap=None)},
        )
        state = next(s for s in plan.levels if s.level == "L2")
        assert (state.availability, state.reason) == (
            "no-items",
            "No claim of this documentation gives a question",
        )


def test_l2_failure_does_not_stop_l0(urllib3: Ingestion, claims: tuple[GroundedClaim, ...]) -> None:
    broken = l2_generator(claims, Writer(RuntimeError("no key")), Nli(), cap=2)
    plan = plan_items(
        given(urllib3),
        Profile(levels=("L0", "L2"), per_level=2),
        generators={**GENERATORS, "L2": broken},
    )
    states = {s.level: (s.availability, s.reason) for s in plan.levels}
    assert states["L0"] == ("available", None)
    assert states["L2"] == ("failed", "L2 generation failed: RuntimeError: no key")
    assert {i.level for i in plan.items} == {"L0"}


class FailingNli(Nli):
    def __init__(self, error: Exception) -> None:
        self.error = error

    def score(self, pairs: Sequence[tuple[str, str]]) -> list[NliScores]:
        raise self.error


def test_jev_down_in_the_self_check_fails_only_l2(
    urllib3: Ingestion, claims: tuple[GroundedClaim, ...]
) -> None:
    """A jev that did not answer (after its retries) fails L2; the other levels go on."""
    down = l2_generator(claims, Writer(), FailingNli(JevError("jev gave no answer")), cap=2)
    plan = plan_items(
        given(urllib3),
        Profile(levels=("L0", "L2"), per_level=2),
        generators={**GENERATORS, "L2": down},
    )
    states = {s.level: (s.availability, s.reason) for s in plan.levels}
    assert states["L0"] == ("available", None)
    assert states["L2"] == ("failed", "L2 generation failed: JevError: jev gave no answer")


def test_a_spent_jev_budget_in_the_self_check_fails_only_l2(
    urllib3: Ingestion, claims: tuple[GroundedClaim, ...]
) -> None:
    """L0, L1 and L3 never call jev, so they are still built; L2's reason names the cap."""
    spent = FailingNli(CostCapReached("jev cost cap of 1 $ for this run reached"))
    plan = plan_items(
        given(urllib3),
        Profile(levels=("L0", "L1", "L2", "L3"), per_level=2),
        generators={**GENERATORS, "L2": l2_generator(claims, Writer(), spent, cap=2)},
    )
    states = {s.level: (s.availability, s.reason) for s in plan.levels}
    assert states["L2"] == (
        "failed",
        "L2 generation stopped: jev cost cap of 1 $ for this run reached",
    )
    assert {level: states[level][0] for level in ("L0", "L1", "L3")} == dict.fromkeys(
        ("L0", "L1", "L3"), "available"
    )
    assert {i.level for i in plan.items} == {"L0", "L1", "L3"}


def test_without_a_cap_every_section_with_a_claim_gets_an_item(
    urllib3: Ingestion, claims: tuple[GroundedClaim, ...]
) -> None:
    plan = plan_items(
        given(urllib3),
        Profile(levels=("L2",)),
        generators={"L2": l2_generator(claims, Writer(), Nli(), cap=None)},
    )
    assert len(plan.items) == len({i.sources[0].section_id for i in plan.items}) > 3


class FlakyWriter(Writer):
    """Answers `good` times, then the provider is down."""

    def __init__(self, good: int) -> None:
        super().__init__()
        self.good = good

    def write(self, prompt: ClaimPrompt) -> ClaimQuestion | WriterSkip:
        if self.calls >= self.good:
            self.calls += 1
            return WriterSkip(PROVIDER_ERROR)
        return super().write(prompt)


def test_writer_outage_stops_the_calls_and_is_a_failure(
    urllib3: Ingestion, claims: tuple[GroundedClaim, ...]
) -> None:
    writer = FlakyWriter(good=0)
    plan = plan_items(
        given(urllib3),
        Profile(levels=("L2",)),
        generators={"L2": l2_generator(claims, writer, Nli(), cap=5)},
    )
    state = next(s for s in plan.levels if s.level == "L2")
    assert state.availability == "failed"  # not "no claim gives a question"
    assert state.reason is not None and "question writer" in state.reason
    assert writer.calls == 3


def test_writer_outage_keeps_the_items_written_before_it(
    urllib3: Ingestion, claims: tuple[GroundedClaim, ...]
) -> None:
    writer = FlakyWriter(good=2)
    plan = plan_items(
        given(urllib3),
        Profile(levels=("L2",)),
        generators={"L2": l2_generator(claims, writer, Nli(), cap=5)},
    )
    assert len(plan.items) == 2
    assert next(s for s in plan.levels if s.level == "L2").availability == "available"
    assert writer.calls == 2 + 3


def test_run_without_nli_pauses_before_l2_and_goes_on_later(
    urllib3: Ingestion, claims: tuple[GroundedClaim, ...]
) -> None:
    """Claims were turned off after the run had L2 items (review of #105)."""
    profile = Profile(levels=("L0", "L2"), per_level=2)
    generators = {**GENERATORS, "L2": l2_generator(claims, Writer(), Nli(), cap=2)}
    plan = plan_items(given(urllib3), profile, generators=generators)
    store, asked = MemoryResultStore(), []

    class Counting(Model):
        def complete(self, request: ChatRequest) -> Completion:
            asked.append(request)
            return super().complete(request)

    def run(nli: Nli | None) -> RunResults:
        items, levels = execution_items(
            plan, urllib3.chunks, presenters={**PRESENTERS, "L2": l2_presenter(nli)}
        )
        return evaluate(
            "run",
            "urllib3",
            "2026-12-01T10:00:00+00:00",
            "0.0.0",
            items,
            (ModelRun("sample/qwen", "groq", {}),),
            clients={"groq": ModelClient(Counting())},
            results=store,
            calls=MemoryCallLog(),
            levels=levels,
        )

    paused = run(None)
    assert {r.level for r in paused.results} == {"L0"}  # the levels before L2 are finished
    assert len(paused.results) == len(asked) == 4
    assert paused.models[0].state == "stopped"
    assert paused.models[0].reason == "L2 needs the NLI model, and it is off on this server"
    assert {i.level for i in paused.items} == {"L0", "L2"}  # nothing is dropped

    done = run(Nli())
    assert done.models[0].state == "done"
    assert len([r for r in done.results if r.level == "L2"]) == 4
    hashes = [request.prompt_hash() for request in asked]
    assert len(hashes) > 4 and len(hashes) == len(set(hashes))  # nothing was asked twice

    # every answer is stored: the run can finish without NLI
    assert run(None).models[0].state == "done"


def test_partial_writer_outage_is_in_the_log(
    urllib3: Ingestion, claims: tuple[GroundedClaim, ...], caplog: pytest.LogCaptureFixture
) -> None:
    generate = l2_generator(claims, FlakyWriter(good=2), Nli(), cap=5)
    result = generate(given(urllib3))
    skipped = sum(s.reason == f"writer-skip: {PROVIDER_ERROR}" for s in result.skipped)
    assert len(result.items) == 2 and skipped > 3  # also the claims it did not ask any more
    assert f"{skipped} claims skipped, 2 items" in caplog.text


def test_writer_stop_is_in_the_log(
    urllib3: Ingestion, claims: tuple[GroundedClaim, ...], caplog: pytest.LogCaptureFixture
) -> None:
    """Out of quota, the claims that are left are not asked and not in `skipped` (#101)."""

    class Stopping(FlakyWriter):
        def write(self, prompt: ClaimPrompt) -> ClaimQuestion | WriterSkip:
            answer = super().write(prompt)
            if isinstance(answer, WriterSkip):
                return WriterSkip(answer.reason, "quota-exhausted")
            return answer

    writer = Stopping(good=2)
    result = l2_generator(claims, writer, Nli(), cap=5)(given(urllib3))
    assert (len(result.items), writer.calls) == (2, 3)
    assert "stopped (quota-exhausted), the claims left were not asked, 2 items" in caplog.text
    assert "claims skipped" not in caplog.text  # it would be 1, however many are left


def test_without_the_run_inputs_l2_says_where_it_runs(urllib3: Ingestion) -> None:
    plan = plan_items(given(urllib3), Profile(levels=("L2",)))
    state = next(s for s in plan.levels if s.level == "L2")
    assert (state.availability, state.reason) == (
        "not-implemented",
        "L2 runs only in the hosted worker for now",
    )


# --- cross-checks of a run (#160): findings, and K5a's result for L2 --------------------------


def test_cross_check_finds_k2_and_runs_k5a(
    urllib3: Ingestion, claims: tuple[GroundedClaim, ...]
) -> None:
    checks = cross_check(given(urllib3), claims, Nli())
    assert checks.failed == ()
    # the fake NLI entails everything: no NLI contradiction, but K2's checks by code still find
    # the narrower class of is_connection_dropped() and the two Timeout type mismatches
    assert Counter((f.check, f.kind) for f in checks.findings) == {
        ("K2", "type-mismatch"): 2,
        ("K2", "narrower-class"): 1,
    }
    keys = [f.key for f in checks.findings]
    assert keys == sorted(set(keys))
    assert checks.k5a is not None
    assert {c.status for c in checks.k5a.claims} == {"kept", "merged"}  # entailed both ways


def test_k5a_result_reaches_l2(urllib3: Ingestion, claims: tuple[GroundedClaim, ...]) -> None:
    checks = cross_check(given(urllib3), claims, Nli())
    assert checks.k5a is not None
    result = l2_generator(claims, Writer(), Nli(), cap=None, k5a=checks.k5a)(given(urllib3))
    dropped = {c.ref for c in checks.k5a.claims if c.status != "kept"}
    skipped = {s.symbol for s in result.skipped if s.reason == "k5a-not-kept"}
    assert skipped and skipped <= dropped
    without = l2_generator(claims, Writer(), Nli(), cap=None)(given(urllib3))
    assert not any(s.reason == "k5a-not-kept" for s in without.skipped)


def test_a_failing_check_fails_only_itself(
    urllib3: Ingestion,
    claims: tuple[GroundedClaim, ...],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    def boom(*args: object) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr(pipeline, "check_claims_against_signatures", boom)
    checks = cross_check(given(urllib3), claims, Nli())
    assert checks.failed == ("K2 failed: RuntimeError: boom",)
    assert "cross-check K2 failed" in caplog.text
    assert checks.k5a is not None  # K5a still ran, and so did the type check
    assert Counter((f.check, f.kind) for f in checks.findings) == {("K2", "type-mismatch"): 2}

    monkeypatch.setattr(pipeline, "check_claims_within_chunks", boom)
    checks = cross_check(given(urllib3), claims, Nli())
    assert checks.k5a is None  # L2 then takes every kept claim
    assert len(checks.failed) == 2


def test_without_claims_or_nli_only_the_type_check_runs(
    urllib3: Ingestion, claims: tuple[GroundedClaim, ...]
) -> None:
    for run_claims, nli in ((None, Nli()), (claims, None)):
        checks = cross_check(given(urllib3), run_claims, nli)
        assert checks.k5a is None and checks.failed == ()
        assert {(f.check, f.kind) for f in checks.findings} == {("K2", "type-mismatch")}


def _k1_k4_given() -> GenerationInput:
    """Hand-made docs (as in crosscheck/test_k1.py and test_k4.py): wrong calls of `acme.Pool`
    and calls of names a version directive says were removed."""
    from notinspec.chunking import Block, Document, SignatureParameter, chunk_document
    from notinspec.inventory import Change, Source, build_inventory

    def page(path: str, text: str) -> list[Chunk]:
        return chunk_document(Document(path, text), project="acme")

    p = SignatureParameter
    api = page("api/pool.md", "# Pool\n\nAPI text.\n")[0]
    api = replace(
        api,
        blocks=api.blocks
        + (
            Block(
                "signature",
                1,
                1,
                1,
                name="acme.Pool",
                objtype="py:class",
                parameters=(
                    p("host"),
                    p("port", default="80"),
                    p("*"),
                    p("timeout", default="None"),
                ),
            ),
        ),
    )
    code = 'import acme\nacme.Pool("h", retries=3)\nacme.Pool("h", 80, 1)\nacme.contrib.old(1)\n'
    guide = page("guide.md", f"# Guide\n\nUse the pool.\n\n```python\n{code}```\n")
    chunks = [api, *guide]
    inventory = build_inventory([api]).inventory
    removed = Change("acme.contrib", "removed", "2.0.0", (Source("signature", api.section_id),))
    inventory = replace(inventory, changes=(removed,))  # what K1/K4 take by default
    return generation_input(inventory, (), chunks, "acme", "0" * 64)


def test_cross_check_runs_k1_and_k4_on_the_examples(monkeypatch: pytest.MonkeyPatch) -> None:
    checks = cross_check(_k1_k4_given(), None, None)
    assert checks.failed == ()
    assert sorted((f.check, f.kind, f.confidence) for f in checks.findings) == [
        ("K1", "too-many-positional", "high"),
        ("K1", "unknown-parameter", "high"),
        ("K4", "removed-symbol", "high"),
    ]

    def boom(*args: object) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr(pipeline, "check_calls_against_signatures", boom)
    checks = cross_check(_k1_k4_given(), None, None)
    assert checks.failed == ("K1 failed: RuntimeError: boom",)
    assert [f.check for f in checks.findings] == ["K4"]  # K4 still ran
