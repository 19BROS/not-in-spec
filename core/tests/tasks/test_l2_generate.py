"""L2 generation: sampling one claim per section, writer checks, NLI self-check, reuse."""

import json
from collections.abc import Sequence
from dataclasses import replace

import httpx2
import pytest

from notinspec.adapters.canonical import content_hash
from notinspec.chunking import Document, chunk_document
from notinspec.claims import ExtractedClaim, GroundedClaim
from notinspec.claims.store import MemoryCallLog
from notinspec.inventory import Inventory, Source, Symbol
from notinspec.jev import Budget, JevClient, JevNli
from notinspec.jev.nli import V0
from notinspec.nli import ARGMAX, NliScores
from notinspec.tasks import GenerationContext, GenerationResult
from notinspec.tasks.generation import OPERATOR_VERSIONS
from notinspec.tasks.l2 import (
    ClaimPrompt,
    ClaimQuestion,
    WriterSkip,
    check_question,
    generate_l2,
    premise,
    sample,
    select_claims,
)
from notinspec.tasks.serialization import dumps, loads

SECTIONS = ("Alpha", "Beta", "Gamma", "Delta")
CHUNKS = chunk_document(
    Document("docs.md", "".join(f"# {s}\nThe {s}Pool keeps connections.\n\n" for s in SECTIONS)),
    project="pkg",
)
INVENTORY = Inventory(
    tuple(
        Symbol(f"pkg.{s}Pool", "class", (Source("signature", c.section_id),))
        for s, c in zip(SECTIONS, CHUNKS, strict=True)
    )
)
CONTEXT = GenerationContext("pkg", "latest", content_hash("snapshot"))


def claim(section: int, n: int) -> GroundedClaim:
    chunk = CHUNKS[section]
    text = f"The {SECTIONS[section]}Pool keeps {n} connections open."
    return GroundedClaim(
        ExtractedClaim(chunk.id, "qwen", f"c{n}", text, f"keeps {n}", "fact", "r", "h", "qwen"),
        1,
        "kept",
        (0, 5),
        1,
        1,
        "p",
        (0, 5),
        None,
        (),
    )


CLAIMS = tuple(claim(s, n) for s in range(4) for n in (1, 2, 3))


class Writer:
    """Asks nothing: a good question per claim, unless told otherwise."""

    name = "fake-v1"

    def __init__(self, bad: Sequence[str] = (), fail: bool = False) -> None:
        self.bad = set(bad)  # claim texts to skip
        self.fail = fail
        self.calls: list[ClaimPrompt] = []

    def write(self, prompt: ClaimPrompt) -> ClaimQuestion | WriterSkip:
        if self.fail:
            raise AssertionError("the writer must not be called")
        self.calls.append(prompt)
        if prompt.claim in self.bad:
            return WriterSkip("no clear question")
        count = prompt.claim.split(" keeps ")[1].split()[0]
        return ClaimQuestion(
            f"How many connections does it hold ({prompt.breadcrumb})?",
            f"{count} connections",
            ("How many are kept?", "What is the number of kept connections?"),
        )


class Nli:
    model_id = "stub"
    revision = "0"
    decision_rule = ARGMAX

    def __init__(self, neutral: Sequence[str] = ()) -> None:
        self.neutral = set(neutral)  # hypotheses (claims) scored neutral
        self.batches: list[int] = []

    def score(self, pairs: Sequence[tuple[str, str]]) -> list[NliScores]:
        self.batches.append(len(pairs))
        return [
            NliScores(0.1, 0.8, 0.1) if h in self.neutral else NliScores(0.9, 0.05, 0.05)
            for _, h in pairs
        ]


def generate(writer: Writer, nli: Nli, cap: int = 10, existing=()):  # type: ignore[no-untyped-def]
    return generate_l2(
        CLAIMS,
        INVENTORY,
        CHUNKS,
        context=CONTEXT,
        writer=writer,
        nli=nli,
        cap=cap,
        existing=existing,
    )


Q = ClaimQuestion(
    "In what unit is timeout given?",
    "seconds",
    ("Which unit does timeout use?", "Timeout is measured in what?"),
)
CLAIM = "The timeout value is given in seconds."
CITATION = "The timeout is given in seconds."


def test_check_passes() -> None:
    assert check_question(Q, CLAIM, CITATION, CITATION) is None


@pytest.mark.parametrize(
    ("question", "answer"),
    [
        ("In what unit is timeout given, Seconds or ms?", "seconds"),
        ("What does `Timeout` control here?", "timeout"),
    ],
)
def test_leak_case_and_markup(question: str, answer: str) -> None:
    q = replace(Q, question=question, answer=answer)
    assert check_question(q, CLAIM, CITATION, CITATION) == "writer-leak-answer"


def test_leak_in_paraphrase() -> None:
    q = replace(Q, paraphrases=("Is it seconds?", "Which unit?"))
    assert check_question(q, CLAIM, CITATION, CITATION) == "writer-leak-answer"


def test_leak_citation() -> None:
    q = replace(Q, answer="value", question=f"True or not: {CITATION}")
    assert check_question(q, "The timeout value is given in seconds.", CITATION, CITATION) == (
        "writer-leak-citation"
    )


def test_answer_must_be_in_claim() -> None:
    q = replace(Q, answer="milliseconds")
    assert check_question(q, CLAIM, CITATION, CITATION) == "writer-answer-not-in-claim"


def test_premise() -> None:
    assert premise("In what unit?", "seconds") == "Q: In what unit? A: seconds"


def test_sample_one_list_per_section() -> None:
    candidates, _ = select_claims(CLAIMS, INVENTORY, CHUNKS, project="pkg")
    sections = sample(candidates)
    assert len(sections) == 4
    assert all(len(s) == 3 for s in sections)
    assert all(len({c.chunks[0].section_id for c in s}) == 1 for s in sections)
    assert [s[0].chunks[0].section_id for s in sections] == sorted(
        (c.section_id for c in CHUNKS), key=content_hash
    )
    assert all([c.item_id for c in s] == sorted(c.item_id for c in s) for s in sections)


def test_cap_and_spread() -> None:
    first = generate(Writer(), Nli(), cap=3)
    assert len(first.items) == 3
    assert len({i.sources[0].section_id for i in first.items}) == 3
    assert generate(Writer(), Nli(), cap=3) == first
    item = first.items[0]
    assert item.level == "L2"
    assert item.wording.writer == "fake-v1"
    assert item.wording.answer is not None
    assert item.wording.answer in item.reference.claim  # type: ignore[union-attr]


def test_self_check_drops_partial() -> None:
    candidates, _ = select_claims(CLAIMS, INVENTORY, CHUNKS, project="pkg")
    queue = next(q for q in sample(candidates) if q[0].chunks[0] == CHUNKS[0])
    first, second, third = (c.reference.claim for c in queue)  # ordered by item ID, a hash
    result = generate(Writer(), Nli(neutral=[first, second]))
    reasons = [s.reason for s in result.skipped]
    assert reasons.count("writer-self-check-neutral") == 2
    # the section still gets its item, from its third candidate
    assert len(result.items) == 4
    assert third in {i.reference.claim for i in result.items}  # type: ignore[union-attr]


def test_section_exhausted() -> None:
    texts = [claim(1, n).claim.text for n in (1, 2, 3)]
    writer = Writer(bad=texts)
    result = generate(writer, Nli())
    assert len(result.items) == 3
    assert sum(p.claim in texts for p in writer.calls) == 3
    assert [s.reason for s in result.skipped].count("writer-skip: no clear question") == 3


def test_self_check_batched_per_round() -> None:
    nli = Nli()
    generate(Writer(), nli, cap=4)
    assert nli.batches == [4 * 3]  # each question and its two paraphrases


def test_reuse_skips_writer() -> None:
    first = generate(Writer(), Nli(), cap=4)
    again = generate(Writer(fail=True), Nli(), cap=4, existing=first.items)
    assert again.items == first.items


def test_frozen_item_wins_over_an_earlier_candidate_of_its_section() -> None:
    """The writer skipped the first claim, so the second one was frozen. Next time the writer
    could write the first one, but the frozen item must stay (review of #101)."""
    candidates, _ = select_claims(CLAIMS, INVENTORY, CHUNKS, project="pkg")
    firsts = [queue[0].reference.claim for queue in sample(candidates)]
    run1 = generate(Writer(bad=firsts), Nli())
    assert len(run1.items) == 4
    assert not {i.reference.claim for i in run1.items} & set(firsts)  # type: ignore[union-attr]
    run2 = generate(Writer(fail=True), Nli(), existing=run1.items)
    assert run2.items == run1.items


def test_frozen_item_of_another_section_is_not_pushed_out_by_the_cap() -> None:
    candidates, _ = select_claims(CLAIMS, INVENTORY, CHUNKS, project="pkg")
    first, *rest = sample(candidates)
    run1 = generate(Writer(bad=[c.reference.claim for c in first]), Nli(), cap=3)
    assert {i.chunk_id for i in run1.items} == {q[0].chunks[0].id for q in rest}
    # now the first section would work, but all three places are taken
    run2 = generate(Writer(fail=True), Nli(), cap=3, existing=run1.items)
    assert run2.items == run1.items
    # with a free place it gets an item, and the frozen ones stay
    run3 = generate(Writer(), Nli(), cap=4, existing=run1.items)
    assert set(run1.items) < set(run3.items) and len(run3.items) == 4


def test_frozen_item_is_kept_behind_the_replacements() -> None:
    """New claims of the section can sort before the frozen one and fill its first places."""
    many = tuple(claim(0, n) for n in range(1, 9))
    candidates, _ = select_claims(many, INVENTORY, CHUNKS, project="pkg")
    last = max(candidates, key=lambda c: c.item_id)

    def run(claims, writer, existing=()):  # type: ignore[no-untyped-def]
        return generate_l2(
            claims, INVENTORY, CHUNKS, context=CONTEXT, writer=writer, nli=Nli(), cap=4,
            existing=existing,
        )  # fmt: skip

    run1 = run((last.claim,), Writer())
    assert [i.id for i in run1.items] == [last.item_id]
    assert last.item_id not in {c.item_id for c in sample(candidates)[0]}
    assert run(many, Writer(fail=True), run1.items).items == run1.items


def test_fewer_places_than_frozen_items_is_deterministic() -> None:
    run1 = generate(Writer(), Nli())
    expected = generate(Writer(fail=True), Nli(), cap=2, existing=run1.items)
    assert len(expected.items) == 2 and set(expected.items) < set(run1.items)
    again = generate(Writer(fail=True), Nli(), cap=2, existing=run1.items[::-1])
    assert again.items == expected.items


@pytest.mark.parametrize(
    ("question", "answer", "leaks"),
    [
        ("What does the pointer hold?", "int", False),  # review of #101
        ("Is the value printed?", "int", False),
        ("Is it an int or a string?", "int", True),
        # `_` separates words: the name gives the answer away
        ("What is `sslobject_class` an alias of?", "SSLObject", True),
        ("What does `from_int()` accept?", "int", True),
        ("Which headers are sent?", "header", True),
        ("Which classes are there?", "class", True),
    ],
)
def test_leak_is_a_whole_word(question: str, answer: str, leaks: bool) -> None:
    q = ClaimQuestion(question, answer, ("Which one is it?", "Name it."))
    expected = "writer-leak-answer" if leaks else None
    assert check_question(q, f"It is {answer}.", "cited elsewhere", "docs") == expected


@pytest.mark.parametrize(
    ("claim", "answer", "premise", "other", "dropped"),
    [
        # the claim names one of several right answers of the docs
        ("It provides `status`.", "status", "It provides status, data, headers.", ("data",), True),
        ("It accepts None.", "None", "It accepts an int or None.", ("None", "int"), True),
        # the claim has them all, so the NLI sees them too
        ("It takes an int or None.", "int or None", "It takes an int or None.", ("int",), False),
        # made up by the writer: not in the docs text
        ("It provides `status`.", "status", "It provides status.", ("reason",), False),
        # a whole word, not a part of one
        ("It takes a pointer.", "pointer", "It takes a pointer or an int.", ("int",), True),
        ("It provides `status`.", "status", "It gives status as an integer.", ("int",), False),
        ("It provides `status`.", "status", "It provides status, data.", (), False),
        ("It provides `status`.", "status", "It provides status, data.", (" ",), False),
    ],
)
def test_other_answers_of_the_docs(
    claim: str, answer: str, premise: str, other: tuple[str, ...], dropped: bool
) -> None:
    q = ClaimQuestion("What is it?", answer, ("Which one?", "Name it."), other)
    expected = "writer-other-answers" if dropped else None
    assert check_question(q, claim, "cited elsewhere", premise) == expected


def test_writer_gets_the_docs_text_of_the_claim() -> None:
    """The premise of the grounding shows what a claim leaves out of its sentence."""
    writer = Writer()
    generate(writer, Nli())
    assert {p.premise for p in writer.calls} == {"p"}


def test_operator_version_of_the_context() -> None:
    """A new operator version makes new items; the old ones are not reused (SPEC §10)."""
    v1 = generate(Writer(), Nli())
    assert {i.operator_version for i in v1.items} == {OPERATOR_VERSIONS["L2"]}

    def run(version: int, writer: Writer, existing=()):  # type: ignore[no-untyped-def]
        return generate_l2(
            CLAIMS, INVENTORY, CHUNKS, context=replace(CONTEXT, operator_version=version),
            writer=writer, nli=Nli(), cap=10, existing=existing,
        )  # fmt: skip

    writer = Writer()
    newer = OPERATOR_VERSIONS["L2"] + 1
    v2 = run(newer, writer, v1.items)
    assert {i.operator_version for i in v2.items} == {newer}
    assert not {i.id for i in v1.items} & {i.id for i in v2.items}
    assert len(writer.calls) == len(v2.items) == 4
    # the same version again: reused, also by its explicit number
    assert run(newer, Writer(fail=True), (*v1.items, *v2.items)).items == v2.items
    same = run(OPERATOR_VERSIONS["L2"], Writer(fail=True), v1.items)
    assert same.items == v1.items


def test_operator_version_is_checked_before_anything_else() -> None:
    context = replace(CONTEXT, operator_version=1)
    object.__setattr__(context, "operator_version", 0)  # below the minimum of every level
    with pytest.raises(ValueError, match="L2 operator_version"):
        generate_l2(
            (), INVENTORY, CHUNKS, context=context, writer=Writer(fail=True), nli=Nli(), cap=1
        )


class StoppingWriter(Writer):
    """Like `Writer`, until the provider is out of quota at the given call."""

    def __init__(self, stop_at: int) -> None:
        super().__init__()
        self.stop_at = stop_at

    def write(self, prompt: ClaimPrompt) -> ClaimQuestion | WriterSkip:
        if len(self.calls) + 1 == self.stop_at:
            self.calls.append(prompt)
            return WriterSkip("provider-error", "quota-exhausted")
        assert len(self.calls) < self.stop_at, "asked again after the stop"
        return super().write(prompt)


@pytest.mark.parametrize("stop_at", [1, 3])
def test_writer_stop_ends_the_run_and_keeps_what_is_written(stop_at: int) -> None:
    writer = StoppingWriter(stop_at)
    result = generate(writer, Nli())
    assert len(writer.calls) == stop_at
    assert len(result.items) == stop_at - 1  # the questions before it are checked and kept
    assert result.stopped == "quota-exhausted"
    assert [s.reason for s in result.skipped] == ["writer-skip: provider-error"]

    # the next run goes on: the same items, and the sections that are left
    rest = Writer()
    again = generate(rest, Nli(), existing=result.items)
    assert again.stopped is None
    assert len(again.items) == len(SECTIONS)
    assert len(rest.calls) == len(SECTIONS) - len(result.items)
    assert {i.id for i in result.items} <= {i.id for i in again.items}


def test_writer_stop_in_a_replacement_round() -> None:
    """The second round stops: the items of the first one stay."""
    candidates, _ = select_claims(CLAIMS, INVENTORY, CHUNKS, project="pkg")
    first = [section[0].reference.claim for section in sample(candidates)]
    writer = StoppingWriter(len(SECTIONS) + 1)
    writer.bad = set(first[:2])
    result = generate(writer, Nli())
    assert len(writer.calls) == len(SECTIONS) + 1
    assert len(result.items) == len(SECTIONS) - 2
    assert result.stopped == "quota-exhausted"


class VariantNli(Nli):
    """Neutral for one wording of the claims in `bad`, entailment for the rest."""

    def __init__(self, wording: str, bad: Sequence[str]) -> None:
        super().__init__()
        self.wording = wording
        self.bad = set(bad)
        self.pairs: list[tuple[str, str]] = []

    def score(self, pairs: Sequence[tuple[str, str]]) -> list[NliScores]:
        self.pairs += pairs
        return [
            NliScores(0.1, 0.8, 0.1)
            if claim in self.bad and text.startswith(f"Q: {self.wording} A: ")
            else NliScores(0.9, 0.05, 0.05)
            for text, claim in pairs
        ]


@pytest.mark.parametrize(
    "wording", ["How many are kept?", "What is the number of kept connections?"]
)
def test_self_check_covers_every_paraphrase(wording: str) -> None:
    """The evaluator can get an answer to a paraphrase: the writer's own answer must entail the
    claim with each wording, or the next claim of the section is used (review of #101)."""
    candidates, _ = select_claims(CLAIMS, INVENTORY, CHUNKS, project="pkg")
    queue = next(q for q in sample(candidates) if q[0].chunks[0] == CHUNKS[0])
    first, second = (c.reference.claim for c in queue[:2])
    nli = VariantNli(wording, [first])
    result = generate(Writer(), nli)
    claims = {i.reference.claim for i in result.items}  # type: ignore[union-attr]
    assert first not in claims and second in claims and len(result.items) == 4
    assert [s.reason for s in result.skipped].count("writer-self-check-paraphrase-neutral") == 1
    # every wording of every written question was checked against its claim
    assert len(nli.pairs) == 3 * 5
    for item in result.items:
        texts = (item.wording.text, *item.wording.paraphrases)
        claim_text = item.reference.claim  # type: ignore[union-attr]
        assert all((premise(t, item.wording.answer or ""), claim_text) in nli.pairs for t in texts)


def test_item_records_the_nli_of_its_self_check() -> None:
    """Review of #141, point 2: the wording says which NLI checked it (SCRUM-103)."""
    result = generate(Writer(), Nli(), cap=2)
    assert {i.wording.self_check for i in result.items} == {"stub@0 argmax"}


def test_self_check_on_jev() -> None:
    """NLI_PROVIDER=jev: the self-check asks jev's V0 question, logs every request (role
    `decision`) and records the model that answered on the item."""
    bodies: list[dict[str, object]] = []

    def proxy(request: httpx2.Request) -> httpx2.Response:
        bodies.append(json.loads(request.content))
        p = {"entailment": 0.97, "neutral": 0.02, "contradiction": 0.01}
        answer = {"type": "choice", "choice": "entailment", "confidence": 0.95, "probabilities": p}
        raw = {"model": "typesafe/jev-1.14-20261014", "answers": {"nli": answer}}
        return httpx2.Response(200, json=raw, headers={"x-litellm-response-cost": "0.00002"})

    calls = MemoryCallLog()
    client = JevClient("k", transport=httpx2.MockTransport(proxy), sleep=lambda s: None)
    nli = JevNli(client, run_id="run", calls=calls, budget=Budget(1.0))
    result = generate(Writer(), nli, cap=2)  # type: ignore[arg-type]
    assert len(result.items) == 2 and len(bodies) == 2 * 3
    assert all(b["questions"] == {"nli": V0} for b in bodies)
    assert {i.wording.self_check for i in result.items} == {
        "jev-openrouter/nli-v0@typesafe/jev-1.14-20261014 argmax"
    }
    assert {(c.role, c.extractor) for c in calls.calls} == {("decision", "nli")}


def test_wording_without_self_check_still_loads() -> None:
    """Items exported or stored before `self_check` existed load with None."""
    (item,) = generate(Writer(), Nli(), cap=1).items
    data = json.loads(dumps(GenerationResult((item,), ())))
    del data["items"][0]["wording"]["self_check"]
    (old,) = loads(json.dumps(data)).items
    assert old.wording.self_check is None and old.id == item.id
    assert loads(dumps(GenerationResult((item,), ()))).items == (item,)


def prose(section: int) -> GroundedClaim:
    """A claim that names no identifier, so its subject is the project."""
    base = claim(section, 9)
    text = "It keeps 9 connections open."
    return replace(base, claim=replace(base.claim, local_id="p9", text=text, citation=text))


def test_a_dropped_api_claim_gives_its_place_to_the_next_api_section() -> None:
    """Review of #191: a section with an API claim never falls back to a project claim."""
    claims = tuple(c for s in range(4) for c in (claim(s, 1), prose(s)))
    first = sample(select_claims(claims, INVENTORY, CHUNKS, project="pkg")[0])[0][0]
    result = generate_l2(
        claims,
        INVENTORY,
        CHUNKS,
        context=CONTEXT,
        writer=Writer(bad=[first.reference.claim]),
        nli=Nli(),
        cap=3,
    )
    subjects = [item.reference.subject.symbol for item in result.items]
    assert len(subjects) == 3
    assert "pkg" not in subjects
    assert first.reference.subject.symbol not in subjects
