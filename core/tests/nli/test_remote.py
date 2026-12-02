"""RemoteNli against a mocked GPU server: the wire format, retries and refusals (SPEC §6.4)."""

import json
from typing import Any

import httpx2
import pytest

from notinspec.nli import MODEL_ID, REVISION, NliScores, NliUnavailable, RemoteNli, load_nli
from notinspec.nli import remote as remote_module
from notinspec.runner import OpenAICompatProvider, ProviderConfig

URL = "https://nli.test/v1"
CONFIG = ProviderConfig("nli", URL, "NLI_API_KEY", 0, 0, False)


def answer(scores: list[dict[str, Any]], **content: Any) -> dict[str, Any]:
    body = {"model_id": MODEL_ID, "revision": REVISION, "dtype": "float16", "device": "cuda"}
    return {
        "id": "nli-1",
        "object": "chat.completion",
        "model": "nli-deberta-v3-large",
        "choices": [
            {
                "index": 0,
                "message": {
                    "role": "assistant",
                    "content": json.dumps(body | content | {"scores": scores}),
                },
                "finish_reason": "stop",
            }
        ],
    }


def server(requests: list[httpx2.Request], **content: Any) -> httpx2.MockTransport:
    """Entailment = 1 / premise length, so the order of the answers is visible."""

    def handle(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        pairs = json.loads(json.loads(request.content)["messages"][0]["content"])["pairs"]
        scores = [
            {
                "entailment": 1 / len(p["premise"]),
                "neutral": 0.0,
                "contradiction": 0.0,
                "truncated": False,
            }
            for p in pairs
        ]
        return httpx2.Response(200, json=answer(scores, **content))

    return httpx2.MockTransport(handle)


def nli(transport: httpx2.MockTransport, **kwargs: Any) -> RemoteNli:
    return RemoteNli(OpenAICompatProvider(CONFIG, "key", transport=transport), **kwargs)


def test_pairs_go_as_json_in_a_chat_request_and_scores_come_back_in_order() -> None:
    requests: list[httpx2.Request] = []
    model = nli(server(requests), request_pairs=2)
    pairs = [("a", "h1"), ("bb", "h2"), ("cccc", "h3")]
    assert model.score(pairs) == [NliScores(1.0, 0, 0), NliScores(0.5, 0, 0), NliScores(0.25, 0, 0)]
    assert [r.url.path for r in requests] == ["/v1/chat/completions"] * 2  # 2 + 1 pairs
    assert requests[0].headers["authorization"] == "Bearer key"
    body = json.loads(requests[0].content)
    assert body["model"] == "nli-deberta-v3-large"
    assert body["temperature"] == 0.0
    assert json.loads(body["messages"][0]["content"]) == {
        "pairs": [{"premise": "a", "hypothesis": "h1"}, {"premise": "bb", "hypothesis": "h2"}]
    }
    assert (model.model_id, model.revision) == (MODEL_ID, REVISION)
    assert model.server == {"dtype": "float16", "device": "cuda"}
    assert model.score([]) == []


def test_another_model_or_revision_is_refused() -> None:
    with pytest.raises(NliUnavailable, match="not " + MODEL_ID):
        nli(server([], revision="0" * 40)).score([("p", "h")])
    with pytest.raises(NliUnavailable, match="not " + MODEL_ID):
        nli(server([], model_id="cross-encoder/nli-deberta-v3-base")).score([("p", "h")])


@pytest.mark.parametrize(
    "content",
    ["not json", json.dumps({"model_id": MODEL_ID, "revision": REVISION}), json.dumps([1])],
)
def test_an_unexpected_answer_is_an_error(content: str) -> None:
    def handle(request: httpx2.Request) -> httpx2.Response:
        body = answer([])
        body["choices"][0]["message"]["content"] = content
        return httpx2.Response(200, json=body)

    with pytest.raises(NliUnavailable, match="unexpected answer"):
        nli(httpx2.MockTransport(handle)).score([("p", "h")])


def test_a_wrong_number_of_scores_is_an_error() -> None:
    def handle(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json=answer([]))

    with pytest.raises(NliUnavailable, match="0 scores for 1 pairs"):
        nli(httpx2.MockTransport(handle)).score([("p", "h")])


def test_a_server_error_is_retried_then_fails() -> None:
    calls, pauses = [], []

    def handle(request: httpx2.Request) -> httpx2.Response:
        calls.append(request)
        if len(calls) < 3:
            return httpx2.Response(503, json={"error": {"message": "busy", "type": "server_error"}})
        return server([]).handle_request(request)

    assert nli(httpx2.MockTransport(handle), sleep=pauses.append).score([("p", "h")])
    assert (len(calls), pauses) == (3, [2.0, 4.0])

    def down(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("refused")

    with pytest.raises(NliUnavailable, match="3 attempts"):
        nli(httpx2.MockTransport(down), sleep=pauses.append).score([("p", "h")])


def test_a_rejected_request_is_not_retried() -> None:
    calls = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        calls.append(request)
        error = {"message": "invalid or missing API key", "code": "invalid_api_key"}
        return httpx2.Response(401, json={"error": error})

    with pytest.raises(NliUnavailable, match="401"):
        nli(httpx2.MockTransport(handle)).score([("p", "h")])
    assert len(calls) == 1


def test_load_nli_picks_the_server_when_its_url_is_set(monkeypatch: pytest.MonkeyPatch) -> None:
    loaded = []
    monkeypatch.setattr(RemoteNli, "load", lambda self: loaded.append(self))
    monkeypatch.setenv("NLI_BASE_URL", URL + "/")
    monkeypatch.setenv("NLI_API_KEY", "key")
    monkeypatch.setenv("NLI_MODEL", "openai/nli")  # an alias on a LiteLLM proxy
    model = load_nli()
    assert isinstance(model, RemoteNli)
    assert loaded == [model]
    assert model.model == "openai/nli"

    monkeypatch.delenv("NLI_API_KEY")
    with pytest.raises(NliUnavailable, match="NLI_API_KEY is not set"):
        load_nli()


def test_load_nli_without_the_url_is_the_local_model(monkeypatch: pytest.MonkeyPatch) -> None:
    class Local:
        def load(self) -> None:
            self.loaded = True

    monkeypatch.delenv("NLI_BASE_URL", raising=False)
    monkeypatch.setattr(remote_module, "TransformersNli", Local)
    model = load_nli()
    assert isinstance(model, Local) and model.loaded
