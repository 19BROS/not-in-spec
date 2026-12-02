"""Parsing rules of the extractor's answer. Inputs are answer strings, not recordings."""

import json
from typing import Any

import pytest

from notinspec.claims import RawClaim, parse_answer

C1 = {"claim": "A  timeout is\nin seconds.", "citation": "in seconds", "type": "fact"}
ONE = ("s1",)
TWO = ("s1", "s2")


def _answer(*sections: tuple[Any, list[Any]]) -> str:
    return json.dumps({"sections": [{"id": sid, "claims": claims} for sid, claims in sections]})


def test_valid_answer() -> None:
    parsed = parse_answer(_answer(("s1", [C1])), ONE)
    assert parsed["s1"].cause is None
    assert parsed["s1"].claims == (
        RawClaim("#1", "A timeout is in seconds.", "in seconds", "fact"),
    )


def test_each_section_gets_its_own_claims_numbered_from_one() -> None:
    parsed = parse_answer(_answer(("s1", [C1, C1]), ("s2", [C1])), TWO)
    assert [c.local_id for c in parsed["s1"].claims] == ["#1", "#2"]
    assert [c.local_id for c in parsed["s2"].claims] == ["#1"]


def test_an_empty_list_is_a_valid_answer() -> None:
    parsed = parse_answer(_answer(("s1", []), ("s2", [C1])), TWO)
    assert parsed["s1"].cause is None and parsed["s1"].claims == ()


def test_a_section_missing_from_the_answer_fails_it() -> None:
    parsed = parse_answer(_answer(("s1", [C1])), TWO)
    assert parsed["s1"].cause is None
    assert parsed["s2"].cause == "malformed-output"
    assert parsed["s2"].detail == "missing from the answer"


def test_a_section_not_in_the_request_is_skipped_with_a_problem_on_the_first() -> None:
    parsed = parse_answer(_answer(("s2", [C1]), ("s9", [C1, C1]), (None, [C1])), TWO)
    assert parsed["s2"].claims and parsed["s2"].problems == ()
    assert parsed["s1"].cause == "malformed-output"  # it is missing
    assert parsed["s1"].problems == (
        "section 's9' is not in the request: 2 claims skipped",
        "section None is not in the request: 1 claims skipped",
    )


def test_a_section_answered_twice_keeps_the_first() -> None:
    parsed = parse_answer(_answer(("s1", [C1]), ("s1", [C1, C1])), ONE)
    assert len(parsed["s1"].claims) == 1
    assert parsed["s1"].problems == ("section answered again: 2 claims skipped",)


def test_a_section_without_a_claims_list() -> None:
    parsed = parse_answer('{"sections": [{"id": "s1"}, {"id": "s2", "claims": []}]}', TWO)
    assert parsed["s1"].cause == "malformed-output"
    assert parsed["s1"].problems == ("section entry 1: no `claims` list",)
    assert parsed["s2"].cause is None


def test_one_fence_is_stripped() -> None:
    assert parse_answer(f"```json\n{_answer(('s1', [C1]))}\n```", ONE)["s1"].cause is None
    assert parse_answer(f"```json\r\n{_answer(('s1', [C1]))}\r\n```", ONE)["s1"].cause is None


@pytest.mark.parametrize("content", ["Here are the claims: c1", '{"claims": []}', "   ", None])
def test_not_the_schema_fails_every_section(content: str | None) -> None:
    parsed = parse_answer(content, TWO)
    assert {p.cause for p in parsed.values()} == {"malformed-output"}


def test_cut_off_answer_is_truncated_even_when_its_json_parses() -> None:
    # run 008: qwen stopped at 2048 completion tokens on `Retry`, and the JSON still parsed
    for content in ('{"sections": [{"id": "s1"', _answer(("s1", [C1])), None):
        parsed = parse_answer(content, TWO, finish_reason="length")
        assert {p.cause for p in parsed.values()} == {"truncated"}
    assert parse_answer(_answer(("s1", [C1])), ONE, finish_reason="stop")["s1"].cause is None


def test_refusal() -> None:
    parsed = parse_answer(None, ONE, refusal="I can't help with that.")
    assert parsed["s1"].cause == "refusal" and "help" in parsed["s1"].detail


def test_groq_schema_failure() -> None:
    limit = "max completion tokens reached before generating a valid document"
    parsed = parse_answer(limit, ONE, finish_reason="json_validate_failed")["s1"]
    assert parsed.cause == "truncated"
    assert parsed.detail.startswith("json_validate_failed: max completion")
    empty = parse_answer("", ONE, finish_reason="json_validate_failed")["s1"]
    assert (empty.cause, empty.detail) == ("malformed-output", "json_validate_failed: empty")


def test_invalid_claims_are_skipped_with_a_problem() -> None:
    claims = [
        C1,
        {"claim": "", "citation": "x", "type": "fact"},
        {"claim": "x", "citation": "x", "type": "opinion"},
        "c4",
        {"claim": "Renamed.", "citation": "Renamed", "type": "CHANGE", "id": "c1", "x": 1},
    ]
    parsed = parse_answer(_answer(("s1", claims)), ONE)["s1"]
    assert parsed.cause is None
    assert [c.local_id for c in parsed.claims] == ["#1", "#5"]  # the place, not the model's id
    assert parsed.claims[1].type == "change"
    assert parsed.problems == (
        "claim 2: missing or empty `claim`",
        "claim 3: unknown type 'opinion'",
        "claim 4: not an object",
    )


def test_citation_is_kept_as_returned() -> None:
    parsed = parse_answer(_answer(("s1", [{**C1, "citation": "  `timeout`  in\nseconds "}])), ONE)
    assert parsed["s1"].claims[0].citation == "`timeout`  in\nseconds"


def test_an_id_with_spaces_is_matched() -> None:
    assert parse_answer(_answer((" s1 ", [C1])), ONE)["s1"].claims


def test_a_request_needs_a_section() -> None:
    with pytest.raises(ValueError):
        parse_answer(_answer(), ())
