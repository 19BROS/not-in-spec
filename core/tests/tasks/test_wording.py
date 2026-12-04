"""Parser unit tests, not provider recordings; no model client or network access."""

import json

import pytest

from notinspec.tasks.wording import parse_wording


def response(**extra):
    return json.dumps(
        {"text": "Main task", "paraphrases": ["First variant", "Second variant"]} | extra
    )


def test_accepts_structured_wording_but_caller_controls_writer_identity():
    text = parse_wording(response(), writer="test-writer-v1")
    assert text.text == "Main task"
    assert text.paraphrases == ("First variant", "Second variant")
    assert text.writer == "test-writer-v1" and text.answer is None
    assert parse_wording(f"```json\n{response()}\n```", writer=text.writer) == text


@pytest.mark.parametrize("field", ["reference", "answer", "writer", "operator", "id"])
def test_model_cannot_supply_reference_answer_or_item_metadata(field):
    with pytest.raises(ValueError, match="only"):
        parse_wording(response(**{field: "injected"}), writer="test")


@pytest.mark.parametrize(
    "raw",
    [
        None,
        "not JSON",
        "[]",
        "{}",
        '{"text": "missing variants"}',
        response(text=1),
        response(paraphrases="not an array"),
        response(paraphrases=["one", 2]),
        response(paraphrases=["only one"]),
        response(paraphrases=["a", "b", "c", "d"]),
        response(text="  "),
        response(paraphrases=[" ", "second"]),
        response(paraphrases=["same", " same "]),
        response(paraphrases=["Main task", "other"]),
        '{"text":"first","text":"second","paraphrases":["a","b"]}',
    ],
)
def test_rejects_bad_schema_and_non_distinct_wording(raw):
    with pytest.raises(ValueError):
        parse_wording(raw, writer="test")


def test_optional_third_paraphrase_and_whitespace_normalization():
    wording = parse_wording(response(text=" task ", paraphrases=[" a ", " b ", " c "]), writer="v1")
    assert wording.text == "task" and wording.paraphrases == ("a", "b", "c")
