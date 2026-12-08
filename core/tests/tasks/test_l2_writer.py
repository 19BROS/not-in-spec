"""The L2 question writer on an OpenAI-compatible provider, through ModelClient.

The good path replays a real FIIT recording (`fixtures/fiit-l2-writer.json`, see its README);
these tests cover the request and the failure paths with hand-made provider bodies.
"""

import json
from collections import Counter
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from notinspec.claims import MemoryCallLog
from notinspec.runner import ModelClient
from notinspec.runner.fake import FakeProvider
from notinspec.runner.provider import (
    ChatRequest,
    Completion,
    ModelUnavailable,
    ProviderError,
    QuotaExhausted,
    RateLimited,
)
from notinspec.tasks.l2 import ClaimPrompt, WriterSkip, check_question
from notinspec.tasks.l2_writer import L2_WRITER_MODEL, SCHEMA, LlmClaimQuestionWriter

FIXTURES = Path(__file__).parent / "fixtures"

PROMPT = ClaimPrompt(
    "chunk-1",
    "The timeout value is given in seconds.",
    "The timeout is given in seconds.",
    "urllib3 > Utilities > Timeout",
    "urllib3 > Utilities > Timeout: The timeout is given in seconds. It can be None.",
)


def body(content: str | None, refusal: str | None = None) -> dict[str, Any]:
    message: dict[str, Any] = {"role": "assistant", "content": content}
    if refusal is not None:
        message["refusal"] = refusal
    return {
        "model": L2_WRITER_MODEL,
        "choices": [{"index": 0, "message": message, "finish_reason": "stop"}],
    }


def writer_with(response: dict[str, Any]) -> tuple[LlmClaimQuestionWriter, MemoryCallLog]:
    request = LlmClaimQuestionWriter.request(PROMPT)
    provider = FakeProvider({(request.model, request.prompt_hash()): response})
    calls = MemoryCallLog()
    return LlmClaimQuestionWriter(ModelClient(provider), run_id="r", calls=calls), calls


def test_request_shape() -> None:
    request = LlmClaimQuestionWriter.request(PROMPT)
    assert request.model == "qwen3.8-flash-next"
    assert request.thinking is False
    assert request.temperature == 0.0
    assert request.response_schema is not None
    text = "\n".join(m.content for m in request.messages)
    assert PROMPT.claim in text and PROMPT.citation in text and PROMPT.breadcrumb in text
    assert PROMPT.premise in text  # the docs text around the claim, to see what the claim omits
    assert PROMPT.chunk_id not in text


def test_schema_is_a_whole_question_or_a_skip() -> None:
    """A schema-guided answer can't leave out what `parse_question` needs (review of #101)."""
    assert list(SCHEMA) == ["anyOf"]
    shapes = SCHEMA["anyOf"]
    assert [set(s["required"]) for s in shapes] == [
        {"question", "answer", "paraphrases", "other_answers"},
        {"skip"},
    ]
    for shape in shapes:
        assert set(shape["properties"]) == set(shape["required"])
        assert shape["additionalProperties"] is False


def test_parses_question() -> None:
    content = (
        '{"question": "In what unit is the timeout value given?", "answer": "seconds",'
        ' "paraphrases": ["Which unit does the timeout use?", "Timeout is measured in what?"],'
        ' "other_answers": ["milliseconds"]}'
    )
    writer, calls = writer_with(body(content))
    q = writer.write(PROMPT)
    assert not isinstance(q, WriterSkip)
    assert q.other_answers == ("milliseconds",)
    assert (q.answer, len(q.paraphrases)) == ("seconds", 2)
    (call,) = calls.calls
    assert (call.role, call.chunk_id, call.extractor) == ("task-writer", "chunk-1", writer.name)
    assert call.response is not None and call.error is None


def test_writer_says_skip() -> None:
    writer, _ = writer_with(body('{"skip": "no single fact"}'))
    assert writer.write(PROMPT) == WriterSkip("no single fact")


def test_writer_malformed() -> None:
    writer, calls = writer_with(body("Sure! Here is a question: what unit?"))
    assert writer.write(PROMPT) == WriterSkip("malformed-output")
    assert len(calls.calls) == 1


def test_writer_wrong_shape() -> None:
    writer, _ = writer_with(body('{"question": "Q?", "answer": "seconds", "paraphrases": ["a"]}'))
    assert writer.write(PROMPT) == WriterSkip("malformed-output")


def test_writer_must_list_other_answers() -> None:
    """Without the list the check for other right answers would silently be off."""
    writer, _ = writer_with(
        body('{"question": "Q?", "answer": "seconds", "paraphrases": ["a", "b"]}')
    )
    assert writer.write(PROMPT) == WriterSkip("malformed-output")


def test_writer_refusal() -> None:
    writer, _ = writer_with(body(None, refusal="I can't help with that."))
    assert writer.write(PROMPT) == WriterSkip("refusal")


class Broken:
    def complete(self, request: ChatRequest) -> Completion:
        raise ProviderError("boom")


def test_writer_provider_error() -> None:
    calls = MemoryCallLog()
    writer = LlmClaimQuestionWriter(ModelClient(Broken(), max_attempts=1), run_id="r", calls=calls)
    assert writer.write(PROMPT) == WriterSkip("provider-error")
    (call,) = calls.calls
    assert call.response is None and call.error is not None and "boom" in call.error


class Unavailable:
    def __init__(self, error: ProviderError) -> None:
        self.error = error
        self.calls = 0

    def complete(self, request: ChatRequest) -> Completion:
        self.calls += 1
        raise self.error


@pytest.mark.parametrize(
    ("error", "stopped"),
    [
        (QuotaExhausted("daily budget used"), "quota-exhausted"),
        (RateLimited("busy", retry_after=600), "quota-exhausted"),  # the client pauses the model
        (ModelUnavailable("gone"), "model-unavailable"),
    ],
)
def test_writer_says_when_to_stop(error: ProviderError, stopped: str) -> None:
    """The same errors as for the claim extractors: no later call can work."""
    calls = MemoryCallLog()
    client = ModelClient(Unavailable(error))
    writer = LlmClaimQuestionWriter(client, run_id="r", calls=calls)
    assert writer.write(PROMPT) == WriterSkip("provider-error", stopped)
    assert len(calls.calls) == 1 and calls.calls[0].error is not None


def test_writer_replay() -> None:
    """30 real answers of qwen on FIIT (`fixtures/README.md`)."""
    rows = json.loads((FIXTURES / "l2-writer-prompts.json").read_text(encoding="utf-8"))
    prompts = [ClaimPrompt(**row) for row in rows]
    calls = MemoryCallLog()
    client = ModelClient(FakeProvider.load(FIXTURES / "fiit-l2-writer.json"))
    writer = LlmClaimQuestionWriter(client, run_id="r", calls=calls)

    results: dict[str, list[int]] = {}
    for number, prompt in enumerate(prompts, 1):
        q = writer.write(prompt)
        if isinstance(q, WriterSkip):
            # the model's own reason, not a failure of the call or of the parsing
            assert q.reason not in ("malformed-output", "refusal", "provider-error")
            result = "skip"
        else:
            result = check_question(q, prompt.claim, prompt.citation, prompt.premise) or "ok"
        results.setdefault(result, []).append(number)

    assert {k: v for k, v in results.items() if k != "ok"} == {
        "writer-leak-answer": [4, 27],  # `SSLObject` in `sslobject_class`, and the same for sockets
        # `from_float` also takes integer, float, None; `is_retry` also uses control variables;
        # HTTPResponse also has data, headers
        "writer-other-answers": [10, 16, 17],
    }
    assert len(results["ok"]) == 25
    assert Counter(c.role for c in calls.calls) == {"task-writer": 30}
    assert [c.chunk_id for c in calls.calls] == [p.chunk_id for p in prompts]
    assert all(c.response is not None and c.error is None for c in calls.calls)


def test_writer_call_carries_its_price() -> None:
    request = LlmClaimQuestionWriter.request(PROMPT)
    fake = FakeProvider(
        {(request.model, request.prompt_hash()): body('{"skip": "no single fact"}')}
    )

    class Priced:
        def complete(self, request: ChatRequest) -> Completion:
            return replace(fake.complete(request), cost_usd=0.0002)

    calls = MemoryCallLog()
    writer = LlmClaimQuestionWriter(ModelClient(Priced()), run_id="r", calls=calls)  # type: ignore[arg-type]
    writer.write(PROMPT)
    # the same request from another chunk: answered from the cache, charged once
    writer.write(replace(PROMPT, chunk_id="another-chunk-with-the-same-prompt"))
    assert [c.cost_usd for c in calls.calls] == [0.0002, 0.0]
