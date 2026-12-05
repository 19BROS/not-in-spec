"""Snapshot-local source resolution for leave-one-out gold context; no model calls."""

import pytest

from notinspec.chunking import Document, chunk_document
from notinspec.examples import extract_examples
from notinspec.pipeline import GoldContext


def test_source_id_removes_only_the_selected_block_and_preserves_surrounding_text():
    chunks = chunk_document(
        Document(
            "guide.md",
            "# Guide\n\nFirst example:\n\n```python\nconnect('host')\n```\n\n"
            "This explanation stays.\n\nSecond example:\n\n```python\nclose()\n```\n",
        ),
        project="sample",
        soft_limit=12,
    )
    first, second = extract_examples(chunks)
    context = GoldContext(chunks)
    ids = (first.chunk_id,)
    whole = context.render(ids)
    gold = context.render(ids, leave_out_id=first.id)
    assert first.code.strip() in whole and first.code.strip() not in gold
    assert second.code.strip() in gold
    assert "First example:" in gold and "This explanation stays." in gold
    assert gold == context.render(ids, leave_out=first)
    assert context.render(ids) == whole


def test_equal_code_in_another_example_is_not_removed_by_text_matching():
    chunks = chunk_document(
        Document("guide.md", "# API\n```python\ncall()\n```\n\nAgain:\n```python\ncall()\n```"),
        project="sample",
    )
    first, second = extract_examples(chunks)
    assert first.id != second.id
    gold = GoldContext(chunks).render((first.chunk_id,), leave_out_id=first.id)
    assert gold.count("call()") == 1
    assert "Again:" in gold


def test_unknown_or_out_of_context_source_id_fails_instead_of_leaking_example():
    chunks = chunk_document(
        Document("guide.md", "# One\n```python\none()\n```\n\n# Two\n```python\ntwo()\n```"),
        project="sample",
    )
    first, second = extract_examples(chunks)
    context = GoldContext(chunks)
    with pytest.raises(ValueError, match="missing from this snapshot"):
        context.render((first.chunk_id,), leave_out_id="unknown")
    with pytest.raises(ValueError, match="outside the gold context"):
        context.render((first.chunk_id,), leave_out_id=second.id)
    with pytest.raises(ValueError, match="either"):
        context.render((first.chunk_id,), leave_out=first, leave_out_id=first.id)


def test_source_id_resolves_current_code_after_snapshot_edit():
    def snapshot(code):
        return chunk_document(
            Document("guide.md", f"# API\n```python\n{code}\n```"), project="sample"
        )

    before = snapshot("old()")
    after = snapshot("new()\nextra()")
    source = extract_examples(before)[0]
    current = extract_examples(after)[0]
    assert source.id == current.id and source.content_hash != current.content_hash
    gold = GoldContext(after).render((current.chunk_id,), leave_out_id=source.id)
    assert "new()" not in gold and "extra()" not in gold
