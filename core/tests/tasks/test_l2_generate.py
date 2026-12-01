"""L2 generation: sampling one claim per section, writer checks, NLI self-check, reuse."""

from collections.abc import Sequence
from dataclasses import replace

import pytest

from notinspec.adapters.canonical import content_hash
from notinspec.chunking import Document, chunk_document
from notinspec.claims import ExtractedClaim, GroundedClaim
from notinspec.inventory import Inventory, Source, Symbol
from notinspec.nli import NliScores
from notinspec.tasks import GenerationContext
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
    assert nli.batches == [4]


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
