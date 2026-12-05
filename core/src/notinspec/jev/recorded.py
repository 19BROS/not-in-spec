"""Recorded jev answers, so tests and CI never call jev (SPEC §13, AGENTS.md).

`RecordedJev` is an HTTP transport for `JevClient` that answers `/v1/systemone` from recordings,
so the real client runs in tests: the body it sends, its cost reading, its call log. jev answers
every question of a request on its own, so a recording is one answer to one question about one
state, and a request is answered question by question. A question nobody recorded is an error
(LookupError), never a guess.

A recording file is a JSON list of {"state", "question", "answer", "model", "cost_usd",
"source"}: the question's spec as sent (its name is not part of the key), the answer as jev gave
it, the model that answered, the cost (a request of several questions: its cost split evenly),
and where it was recorded. `from_call_log` turns the `decision` calls of an `llm-calls.jsonl`
(a run on the real jev) into recordings.
"""

import json
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

import httpx2

from notinspec.jev.client import JEV, JevClient, JevConfig

type Key = tuple[str, str]  # (canonical state, canonical question spec)


def _canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def recording(
    state: object, question: object, answer: dict[str, Any], model: str, cost_usd: float,
    source: str,
) -> dict[str, Any]:  # fmt: skip
    return {
        "state": state,
        "question": question,
        "answer": answer,
        "model": model,
        "cost_usd": cost_usd,
        "source": source,
    }


def save(path: Path, entries: Iterable[dict[str, Any]]) -> None:
    """A JSON list, one recording per line, sorted and deduplicated by key (a later entry
    wins), so the file is stable and a diff shows the recordings that changed."""
    unique = {(_canonical(e["state"]), _canonical(e["question"])): e for e in entries}
    lines = ",\n".join(json.dumps(unique[k], ensure_ascii=False) for k in sorted(unique))
    path.write_text(f"[\n{lines}\n]\n", encoding="utf-8", newline="\n")


def from_call_log(path: Path, source: str) -> list[dict[str, Any]]:
    """Recordings of every answered `decision` call of a JSONL call log."""
    entries = []
    for line in path.read_text(encoding="utf-8").splitlines():
        call = json.loads(line)
        response = call.get("response")
        if call.get("role") != "decision" or call.get("error") or not response:
            continue
        questions: dict[str, Any] = call["request"]["questions"]
        cost = (call.get("cost_usd") or 0.0) / max(len(questions), 1)
        for name, spec in questions.items():
            answer = response["answers"][name]
            entries.append(
                recording(call["request"]["state"], spec, answer, response["model"], cost, source)
            )
    return entries


class RecordedJev:
    """The transport: `JevClient(..., transport=httpx2.MockTransport(recorded))`, or `client()`."""

    def __init__(self, entries: Sequence[dict[str, Any]]) -> None:
        self._entries = {(_canonical(e["state"]), _canonical(e["question"])): e for e in entries}
        self.requests: list[dict[str, Any]] = []

    @classmethod
    def load(cls, *paths: Path) -> "RecordedJev":
        entries: list[dict[str, Any]] = []
        for path in paths:
            entries += json.loads(path.read_text(encoding="utf-8"))
        return cls(entries)

    def client(self, config: JevConfig = JEV) -> JevClient:
        return JevClient("recorded", config, transport=httpx2.MockTransport(self))

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        if request.url.path != "/v1/systemone":
            raise LookupError(f"jev is asked on /v1/systemone, not {request.url.path}")
        body = json.loads(request.content)
        self.requests.append(body)
        state = _canonical(body["state"])
        answers, models, cost = {}, set(), 0.0
        for name, spec in body["questions"].items():
            entry = self._entries.get((state, _canonical(spec)))
            if entry is None:
                raise LookupError(
                    f"no recorded jev answer to {name!r} about {str(body['state'])[:80]!r}"
                )
            answers[name] = entry["answer"]
            models.add(entry["model"])
            cost += entry["cost_usd"]
        if len(models) != 1:
            raise LookupError(f"recorded answers of one request from several models: {models}")
        raw = {"model": models.pop(), "answers": answers, "usage": {"cost": cost}}
        return httpx2.Response(200, json=raw, headers={"x-litellm-response-cost": repr(cost)})
