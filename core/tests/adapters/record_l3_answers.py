"""Records real Groq answers to hand-written L3 tasks (SCRUM-81).

Calls the real model, so it is never run by pytest or CI (SPEC §13); the tests replay the
recording through `FakeProvider`. Needs GROQ_API_KEY. Run from the repository root:

    uv run python core/tests/adapters/record_l3_answers.py TASKS.json NEW-RECORDING.json

A wording is `[style, text]`, or `[style, text, max_tokens]` to cut the answer short.

The destination must not exist: raw responses are append-only, so a new recording goes to a new
file and an old one is never overwritten.
"""

import json
import sys
from pathlib import Path

from notinspec.runner import (
    GROQ,
    ChatRequest,
    Message,
    ModelClient,
    OpenAICompatProvider,
    RecordingProvider,
)


def l3_requests(tasks: dict[str, object]) -> list[ChatRequest]:
    """One request per task wording, in the file's order."""
    styles = tasks["styles"]
    assert isinstance(styles, dict)
    out = []
    for task in tasks["tasks"]:  # type: ignore[attr-defined]
        for style, text, *limit in task["wordings"]:
            system = " ".join(part for part in (tasks["system"], styles[style]) if part)
            messages = (Message("system", system), Message("user", text))
            max_tokens = limit[0] if limit else None
            out.append(ChatRequest(str(tasks["model"]), messages, max_tokens=max_tokens))
    return out


def main(tasks_file: Path, destination: Path) -> None:
    if destination.exists():
        raise SystemExit(f"{destination} exists; raw responses are never overwritten")
    tasks = json.loads(tasks_file.read_text(encoding="utf-8"))
    recorder = RecordingProvider(OpenAICompatProvider.from_env(GROQ))
    client = ModelClient(recorder, limits=GROQ.limiters(), max_wait=600.0)
    try:
        for number, request in enumerate(l3_requests(tasks), 1):
            completion = client.ask("record-l3-answers", request)
            print(number, completion.finish_reason, len(completion.content or ""), flush=True)
    finally:
        recorder.save(destination)


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]))
