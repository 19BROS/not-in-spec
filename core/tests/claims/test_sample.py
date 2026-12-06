"""sample_chunks: a fixed sample of the chunks with prose (the live demo's claims limit)."""

from dataclasses import replace
from pathlib import Path

import pytest

from notinspec.chunking import Chunk, prose_sentences
from notinspec.claims import sample_chunks
from notinspec.config import load_config
from notinspec.ingestion import ingest


@pytest.fixture
def chunks(fixture_project: Path, tmp_path: Path) -> list[Chunk]:
    all_chunks = list(ingest(load_config(fixture_project), output=tmp_path / "out").chunks)
    assert len(all_chunks) > 8
    return all_chunks


def _without_prose(chunk: Chunk) -> Chunk:
    return replace(chunk, blocks=tuple(b for b in chunk.blocks if b.kind == "heading"))


def test_the_sample_is_a_subset_in_input_order(chunks: list[Chunk]) -> None:
    sample = sample_chunks(chunks, 5)
    assert len(sample) == 5
    positions = [chunks.index(c) for c in sample]
    assert positions == sorted(positions)
    assert sample_chunks(list(reversed(chunks)), 5) == list(reversed(sample))  # same chunks


def test_an_edited_text_keeps_the_sample(chunks: list[Chunk]) -> None:
    edited = [
        replace(c, content_hash=f"edited-{c.content_hash}", text=c.text + "\n\nNew line.")
        for c in chunks
    ]
    assert [c.id for c in sample_chunks(edited, 5)] == [c.id for c in sample_chunks(chunks, 5)]


def test_a_limit_above_the_chunk_count_takes_every_chunk_with_prose(chunks: list[Chunk]) -> None:
    chunks[2] = _without_prose(chunks[2])
    assert sample_chunks(chunks, len(chunks) + 10) == chunks[:2] + chunks[3:]


def test_chunks_without_prose_are_left_out(chunks: list[Chunk]) -> None:
    first = sample_chunks(chunks, 3)
    # the chunks the hash ranks first lose their prose: the sample takes the next ones
    changed = [_without_prose(c) if c in first else c for c in chunks]
    sample = sample_chunks(changed, 3)
    assert len(sample) == 3 and not {c.id for c in sample} & {c.id for c in first}
    assert all(prose_sentences(c) for c in sample)


def test_the_limit_must_be_positive(chunks: list[Chunk]) -> None:
    with pytest.raises(ValueError, match="at least 1"):
        sample_chunks(chunks, 0)


def test_chunks_always_asked_join_the_sample_in_input_order(chunks: list[Chunk]) -> None:
    sample = sample_chunks(chunks, 3)
    outside = [c for c in chunks if c not in sample and prose_sentences(c)][-1]
    with_changed = sample_chunks(chunks, 3, always={outside.id, "not-a-chunk"})
    assert with_changed == [c for c in chunks if c in sample or c == outside]
    assert sample_chunks(chunks, 3, always={sample[0].id}) == sample  # already in it
    assert sample_chunks(chunks, 3, always=()) == sample


def test_a_chunk_without_prose_is_not_asked_even_when_always(chunks: list[Chunk]) -> None:
    sample = sample_chunks(chunks, 3)
    i, outside = next((i, c) for i, c in enumerate(chunks) if c not in sample)
    chunks[i] = _without_prose(outside)
    assert sample_chunks(chunks, 3, always={outside.id}) == sample
