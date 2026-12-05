# ruff: noqa: E501  (one-off experiment scripts)
"""Run 014, data for D and E: L2 items from three projects and answers of two FIIT models.

Same as run 013's gen_l2.py, on run 011's claims of urllib3 (all), hydra-zen (all) and the trio
sample: core's `generate_l2` with the production writer (FIIT qwen3.8-flash-next, thinking off),
one item per section, at most CAP per project; the NLI self-check replaced by a pass-all model
that records its pairs (D scores them later). Answers by FIIT gemma4-26b-a4b-hpc and
qwen3.8-flash-next (thinking off), modes none and gold, with core's executor messages.

usage: <venv>/python gen_l2.py items | answers [PROJECT ...]
Writes out/l2-items-<project>.json, out/l2-selfcheck-pairs.jsonl, out/l2-answers.jsonl, and
appends every LLM call to llm-calls.jsonl / llm-calls-answers.jsonl. Resumable.
"""

import json
import sys
import threading
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor

from common import HERE, OUT, PROJECTS, load_env, load_project, read_jsonl

from notinspec.claims import JsonlCallLog
from notinspec.nli import NliScores
from notinspec.pipeline import comprehension_items
from notinspec.runner import ModelClient
from notinspec.runner.openai_compat import FIIT, OpenAICompatProvider
from notinspec.runner.provider import ChatRequest, ProviderError
from notinspec.tasks.generation import GenerationContext
from notinspec.tasks.l2 import generate_l2
from notinspec.tasks.l2_writer import LlmClaimQuestionWriter
from notinspec.tasks.serialization import load, save

CAP = 150
SELFCHECK = OUT / "l2-selfcheck-pairs.jsonl"
ANSWERS = OUT / "l2-answers.jsonl"
MODELS = ("gemma4-26b-a4b-hpc", "qwen3.8-flash-next")
MODES = ("none", "gold")
LOCK = threading.Lock()


class PassNli:
    """Says entailment to everything and keeps the pairs (the self-check runs later, in D)."""

    model_id, revision = "pass-all", "0"

    def __init__(self) -> None:
        self.pairs: list[tuple[str, str]] = []

    def score(self, pairs: Sequence[tuple[str, str]]) -> list[NliScores]:
        self.pairs.extend(pairs)
        return [NliScores(1.0, 0.0, 0.0) for _ in pairs]


def client() -> ModelClient:
    load_env()
    return ModelClient(OpenAICompatProvider.from_env(FIIT), limits=FIIT.limiters())


def items() -> None:
    calls = JsonlCallLog(HERE / "llm-calls.jsonl")
    for project in PROJECTS:
        path = OUT / f"l2-items-{project}.json"
        if path.exists():
            print(f"{project}: {path.name} exists, skipped")
            continue
        chunks, inventory, claims = load_project(project)
        writer = LlmClaimQuestionWriter(client(), run_id=f"run014-l2-writer-{project}", calls=calls)
        nli = PassNli()
        context = GenerationContext(project, "run011", "run014")
        result = generate_l2(
            claims, inventory, chunks, context=context, writer=writer, nli=nli, cap=CAP
        )
        save(path, result)
        with SELFCHECK.open("a", encoding="utf-8", newline="\n") as f:
            for premise, hypothesis in nli.pairs:
                f.write(
                    json.dumps(
                        {"project": project, "premise": premise, "hypothesis": hypothesis},
                        ensure_ascii=False,
                    )
                    + "\n"
                )
        print(
            f"{project}: {len(result.items)} items, {len(nli.pairs)} self-check pairs, skipped {len(result.skipped)}, stopped {result.stopped}",
            flush=True,
        )


def answers(only: list[str]) -> None:
    done = (
        {(r["item"], r["model"], r["mode"]) for r in read_jsonl(ANSWERS) if not r["error"]}
        if ANSWERS.exists()
        else set()
    )
    work = []
    for project in only or list(PROJECTS):
        chunks, _, _ = load_project(project)
        gen = load(OUT / f"l2-items-{project}.json")
        for it in comprehension_items(gen.items, chunks, PassNli()):
            work.append((project, it))
    c = client()

    def run_model(model: str) -> None:
        for project, it in work:
            for mode in MODES:
                if (it.info.id, model, mode) in done:
                    continue
                messages = it.messages(mode, 0, None, project=project)
                request = ChatRequest(
                    model, messages, temperature=0.0, max_tokens=1024, thinking=False
                )
                try:
                    comp = c.ask("run014-l2-answers", request)
                    row = {
                        "content": comp.content,
                        "finish_reason": comp.finish_reason,
                        "answered_by": comp.model,
                        "error": None,
                    }
                    raw = comp.raw
                except ProviderError as e:
                    row = {
                        "content": None,
                        "finish_reason": None,
                        "answered_by": None,
                        "error": f"{type(e).__name__}: {e}",
                    }
                    raw = getattr(e, "raw", None)
                out = {"project": project, "item": it.info.id, "model": model, "mode": mode, **row}
                with LOCK:
                    with ANSWERS.open("a", encoding="utf-8", newline="\n") as f:
                        f.write(json.dumps(out, ensure_ascii=False) + "\n")
                    with (HERE / "llm-calls-answers.jsonl").open(
                        "a", encoding="utf-8", newline="\n"
                    ) as f:
                        f.write(
                            json.dumps(
                                {
                                    "item": it.info.id,
                                    "model": model,
                                    "mode": mode,
                                    "request": [m.__dict__ for m in messages],
                                    "raw": raw,
                                },
                                ensure_ascii=False,
                            )
                            + "\n"
                        )
                print(
                    f"{model} {mode} {project} {it.info.id[:12]}: {(row['content'] or row['error'] or '')[:60]!r}",
                    flush=True,
                )

    with ThreadPoolExecutor(len(MODELS)) as pool:
        list(pool.map(run_model, MODELS))


if __name__ == "__main__":
    if sys.argv[1] == "answers":
        answers(sys.argv[2:])
    else:
        items()
