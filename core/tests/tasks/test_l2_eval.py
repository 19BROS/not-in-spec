"""evaluate_l2: "Q: … A: …" against the claim, by NLI, in one batch."""

from collections.abc import Sequence

import pytest

from notinspec.inventory import Source
from notinspec.nli import ARGMAX, NliScores
from notinspec.tasks import ClaimReference, Subject, TaskText
from notinspec.tasks import TestItem as Item
from notinspec.tasks.l2_eval import L2_EVAL_VERSION, L2Answer, evaluate_l2

CLAIM = "The timeout value is given in seconds."
ITEM = Item(
    project="pkg",
    chunk_id="c",
    chunk_ids=("c",),
    level="L2",
    question_kind="claim",
    reference=ClaimReference(Subject("pkg.Timeout"), CLAIM),
    sources=(Source("claim", "s", "c/qwen/c1"),),
    wording=TaskText(
        "In what unit is the timeout value given?",
        ("Which unit does the timeout use?", "Timeout is measured in what?"),
        "w",
        answer="seconds",
    ),
    input_snapshot_hash="h",
    docs_version="latest",
)
ENT, NEU, CON = NliScores(0.9, 0.05, 0.05), NliScores(0.1, 0.8, 0.1), NliScores(0.05, 0.05, 0.9)


class Nli:
    model_id = "stub"
    revision = "0"
    decision_rule = ARGMAX

    def __init__(self, scores: Sequence[NliScores]) -> None:
        self.scores = list(scores)
        self.calls: list[list[tuple[str, str]]] = []

    def score(self, pairs: Sequence[tuple[str, str]]) -> list[NliScores]:
        self.calls.append(list(pairs))
        return self.scores[: len(pairs)]


def answer(text: str, question: str | None = None) -> L2Answer:
    return L2Answer(ITEM, question or ITEM.wording.text, text)


def test_outcomes() -> None:
    nli = Nli([ENT, CON, NEU])
    results = evaluate_l2([answer("seconds"), answer("milliseconds"), answer("it depends")], nli)
    assert [r.outcome for r in results] == ["correct", "wrong", "unclear"]
    assert nli.calls[0][0] == (f"Q: {ITEM.wording.text} A: seconds", CLAIM)
    assert results[0].item_id == ITEM.id
    assert results[0].eval_version == L2_EVAL_VERSION
    assert results[0].nli is not None and results[0].nli.model_id == "stub"


def test_uses_question_sent() -> None:
    nli = Nli([ENT])
    paraphrase = ITEM.wording.paraphrases[1]
    (result,) = evaluate_l2([answer("seconds", paraphrase)], nli)
    assert result.premise == f"Q: {paraphrase} A: seconds"


def test_empty_answer() -> None:
    nli = Nli([ENT])
    results = evaluate_l2([answer("   "), answer("seconds")], nli)
    assert [r.outcome for r in results] == ["invalid-format", "correct"]
    assert results[0].premise is None and results[0].scores is None
    assert len(nli.calls[0]) == 1


def test_only_empty_answers_call_no_nli() -> None:
    nli = Nli([])
    assert [r.outcome for r in evaluate_l2([answer("")], nli)] == ["invalid-format"]
    assert nli.calls == []


def test_truncated_kept() -> None:
    nli = Nli([NliScores(0.9, 0.05, 0.05, truncated=True)])
    (result,) = evaluate_l2([answer("seconds " * 600)], nli)
    assert result.scores is not None and result.scores.truncated is True


def test_one_batch() -> None:
    nli = Nli([ENT] * 5)
    evaluate_l2([answer(f"seconds {i}") for i in range(5)], nli)
    assert [len(c) for c in nli.calls] == [5]


def test_not_l2_rejected() -> None:
    from dataclasses import replace

    from notinspec.tasks import ExistsReference

    l0 = replace(
        ITEM,
        level="L0",
        question_kind="exists",
        reference=ExistsReference(Subject("pkg.Timeout"), True),
        sources=(Source("signature", "s"),),
        wording=TaskText("Does it exist?", ("Is it there?", "Exists?")),
    )
    with pytest.raises(ValueError):
        evaluate_l2([L2Answer(l0, "Does it exist?", "yes")], Nli([ENT]))


@pytest.mark.slow
def test_real_nli_seconds() -> None:
    """The real model: needs notinspec[nli] and the pinned model in the HF cache."""
    pytest.importorskip("transformers")
    hub = pytest.importorskip("huggingface_hub")
    from notinspec.nli import MODEL_ID, REVISION, TransformersNli
    from notinspec.nli.bench import FILES

    cached = (hub.try_to_load_from_cache(MODEL_ID, f, revision=REVISION) for f in FILES)
    if not all(isinstance(path, str) for path in cached):
        pytest.skip("pinned NLI model not in the HF cache")
    (result,) = evaluate_l2([answer("seconds")], TransformersNli())
    assert result.outcome == "correct"
