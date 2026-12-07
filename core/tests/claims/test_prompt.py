from dataclasses import replace

import pytest

from notinspec.chunking import Chunk
from notinspec.claims import (
    DEFAULT_EXTRACTORS,
    GEMMA_EXTRACTOR,
    GROQ_EXTRACTORS,
    HAIKU_EXTRACTOR,
    LUNA_EXTRACTOR,
    SYSTEM_PROMPT,
    ExtractorSpec,
    build_request,
    claims_schema,
    extractor_for,
    render_sections,
)


def test_sections_have_project_ids_locations_and_whole_chunks(guide_chunks: list[Chunk]) -> None:
    first, second = guide_chunks[:2]
    text = render_sections([first, second])
    assert text.startswith("Project: fixturelib\n\n")
    assert (
        f'<section id="s1" location="{first.breadcrumb}">\n{first.text.strip()}\n</section>' in text
    )
    assert f'<section id="s2" location="{second.breadcrumb}">\n{second.text.strip()}\n' in text


def test_a_quote_in_the_location_is_escaped(guide_chunks: list[Chunk]) -> None:
    chunk = replace(guide_chunks[0], breadcrumb='fixturelib > Say "hi"')
    assert 'location="fixturelib > Say &quot;hi&quot;"' in render_sections([chunk])


def test_the_rules_are_the_same_system_message_for_every_request(
    guide_chunks: list[Chunk],
) -> None:
    spec = ExtractorSpec("a", "acme/model", max_tokens=100)
    one, many = build_request(guide_chunks[:1], spec), build_request(guide_chunks, spec)
    assert [m.role for m in one.messages] == ["system", "user"]
    assert one.messages[0] == many.messages[0] and one.messages[0].content == SYSTEM_PROMPT
    # the chunks are only in the user message, so a prefix cache covers all the rules
    assert all(c.text.strip() not in SYSTEM_PROMPT for c in guide_chunks)


def test_request(guide_chunks: list[Chunk]) -> None:
    spec = ExtractorSpec("a", "acme/model", max_tokens=100)
    request = build_request(guide_chunks[:3], spec)
    assert request.model == "acme/model"
    assert request.temperature == 0.0
    assert request.max_tokens == 100
    assert request.response_schema == claims_schema(("s1", "s2", "s3"))
    section = request.response_schema["properties"]["sections"]["items"]
    assert section["properties"]["id"]["enum"] == ["s1", "s2", "s3"]
    assert request.prompt_hash() == build_request(guide_chunks[:3], spec).prompt_hash()
    assert request.prompt_hash() != build_request(guide_chunks[:2], spec).prompt_hash()


def test_no_chunks() -> None:
    with pytest.raises(ValueError):
        render_sections([])


def test_unknown_prompt_version(guide_chunks: list[Chunk]) -> None:
    with pytest.raises(ValueError, match="prompt version 99"):
        build_request(guide_chunks[:1], ExtractorSpec("a", "m", prompt_version=99))


def test_extractors_from_model_ids() -> None:
    assert extractor_for("qwen3.8-flash-next") == DEFAULT_EXTRACTORS[0]
    assert extractor_for("gpt-6-luna-fiit") == DEFAULT_EXTRACTORS[1] == LUNA_EXTRACTOR
    assert extractor_for("claude-haiku-5.5-fiit") == HAIKU_EXTRACTOR  # no credit, not a default
    # `enable_thinking` is for vLLM and llama.cpp only
    assert HAIKU_EXTRACTOR.thinking is None and LUNA_EXTRACTOR.thinking is None
    assert extractor_for("gemma4-26b-a4b-hpc") == GEMMA_EXTRACTOR  # recorded, not a default
    assert all(s.max_tokens == 8192 for s in DEFAULT_EXTRACTORS)
    assert DEFAULT_EXTRACTORS[0].thinking is False and GEMMA_EXTRACTOR.thinking is False
    assert extractor_for("openai/gpt-oss-20b") == GROQ_EXTRACTORS[1]
    assert extractor_for("qwen/qwen3.8-27b") == GROQ_EXTRACTORS[0]
    assert extractor_for("acme/other") == ExtractorSpec("acme/other", "acme/other")
