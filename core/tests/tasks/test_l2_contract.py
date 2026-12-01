"""The test-item contract for L2: claim reference, claim source, open prompt, schema 3."""

import json
from dataclasses import replace

import pytest

from notinspec.inventory import Source, Symbol
from notinspec.inventory.objects import SOURCE_CONFIDENCE, SOURCE_PRIORITY
from notinspec.tasks import (
    ClaimReference,
    GenerationResult,
    Subject,
    TaskText,
    dumps,
    loads,
)
from notinspec.tasks import (
    TestItem as Item,
)
from notinspec.tasks.generation import OPERATOR_VERSIONS, GenerationContext
from notinspec.tasks.models import LEVEL_OF_KIND

# one fact, and `total` is marked as code, so the identifier rules find the subject
CLAIM = "Setting `total` to False disables retries."
CLAIM_REF = "c-retry/qwen3.8-flash-next/c3"


def l2_item(**changes: object) -> Item:
    item = Item(
        project="urllib3",
        chunk_id="c-retry",
        chunk_ids=("c-retry",),
        level="L2",
        question_kind="claim",
        reference=ClaimReference(Subject("urllib3.util.Retry", "total"), CLAIM),
        sources=(Source("claim", section_id="s-retry", pointer=CLAIM_REF),),
        wording=TaskText(
            "What happens when Retry's total is set to False?",
            ("What does total=False do in Retry?", "Effect of passing False as total to Retry?"),
            "llm-qwen3.8-flash-next-v1",
            answer="disables retries",
        ),
        input_snapshot_hash="h",
        docs_version="latest",
        generator_version=4,
        operator_version=OPERATOR_VERSIONS["L2"],
    )
    return replace(item, **changes) if changes else item


def test_claim_reference_roundtrip() -> None:
    item = l2_item()
    result = GenerationResult((item,), ())
    again = loads(dumps(result))
    assert again.items == result.items
    assert again.items[0].id == item.id


def test_l2_identity_ignores_wording() -> None:
    other = TaskText(
        "What does Retry do when total is False?",
        ("a different paraphrase", "and another one"),
        "llm-qwen3.8-flash-next-v1",
        answer="disables retries",
    )
    assert l2_item(wording=other).id == l2_item().id


def test_l2_identity_ignores_claim_ref() -> None:
    # the same claim extracted again gets another local_id, or comes from another extractor
    again = Source("claim", section_id="s-retry", pointer="c-retry/gemma4-26b-a4b-hpc/c4")
    assert l2_item(sources=(again,)).id == l2_item().id


def test_claim_ref_roundtrip() -> None:
    (item,) = loads(dumps(GenerationResult((l2_item(),), ()))).items
    assert item.sources[0].pointer == CLAIM_REF


def test_l2_needs_answer() -> None:
    wording = replace(l2_item().wording, answer=None)
    with pytest.raises(ValueError):
        l2_item(wording=wording)


def test_claim_kind_needs_l2() -> None:
    with pytest.raises(ValueError):
        l2_item(level="L1")


def test_claim_source_is_low_and_not_merged() -> None:
    assert SOURCE_CONFIDENCE["claim"] == "low"
    assert "claim" not in SOURCE_PRIORITY


def test_inventory_rejects_claim_source() -> None:
    with pytest.raises(ValueError, match="claim"):
        Symbol("urllib3.util.Retry", "class", (Source("claim", section_id="s-retry"),))


def test_item_sorts_claim_source_last() -> None:
    claim = Source("claim", section_id="a")
    changelog = Source("changelog", section_id="z")
    assert l2_item(sources=(claim, changelog)).sources == (changelog, claim)


def test_operator_version_per_level() -> None:
    assert set(OPERATOR_VERSIONS) == set(LEVEL_OF_KIND.values())
    context = GenerationContext("urllib3", "latest", "h")
    assert context.version_for("L2") == OPERATOR_VERSIONS["L2"]


def test_l2_prompt_is_open() -> None:
    prompt = l2_item().model_prompt()
    assert prompt.answer_format == "open"
    assert prompt.text == l2_item().wording.text


def test_schema_2_rejected() -> None:
    with pytest.raises(ValueError, match="unsupported task schema version"):
        loads(json.dumps({"schema_version": 2, "items": [], "skipped": []}))
