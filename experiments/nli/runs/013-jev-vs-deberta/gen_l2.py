# ruff: noqa: E501  (one-off experiment scripts)
"""Run 013, data for D and E: L2 items from urllib3 run 009 and answers of two FIIT models.

1. items: core's `generate_l2` with the production writer (FIIT qwen3.8-flash-next, thinking
   off), at most CAP items (one per section). The NLI self-check is replaced by a pass-all model
   that records its pairs: D scores those pairs with both real models later, so no question is
   dropped by either model before D and E see it.
2. answers: every item asked to FIIT gemma4-26b-a4b-hpc and qwen3.8-flash-next (thinking off),
   modes none and gold, with core's executor messages (same prompt as a real run).

No NLI here. Writes out/l2-items.json (GenerationResult), out/l2-selfcheck-pairs.jsonl,
out/l2-answers.jsonl, and appends every LLM call to llm-calls.jsonl. Resumable.

usage: <venv>/python gen_l2.py [items|answers]
"""

import json
import sys
import threading
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor

from common import HERE, OUT, ROOT, RUN009, load_env, read_jsonl

from notinspec.chunking import chunk_blocks
from notinspec.claims import JsonlCallLog, load_grounded_claims
from notinspec.inventory import build_inventory
from notinspec.nli import NliScores
from notinspec.pipeline import comprehension_items
from notinspec.runner import ModelClient
from notinspec.runner.openai_compat import FIIT, OpenAICompatProvider
from notinspec.runner.provider import ChatRequest, ProviderError
from notinspec.sphinx import read_sphinx_xml
from notinspec.tasks.generation import GenerationContext
from notinspec.tasks.l2 import generate_l2
from notinspec.tasks.l2_writer import LlmClaimQuestionWriter
from notinspec.tasks.serialization import load, save

CAP = 90
ITEMS = OUT / "l2-items.json"
SELFCHECK = OUT / "l2-selfcheck-pairs.jsonl"
ANSWERS = OUT / "l2-answers.jsonl"
MODELS = ("gemma4-26b-a4b-hpc", "qwen3.8-flash-next")
MODES = ("none", "gold")


class PassNli:
    """Says entailment to everything and keeps the pairs (the self-check runs later, in D)."""

    model_id, revision = "pass-all", "0"

    def __init__(self) -> None:
        self.pairs: list[tuple[str, str]] = []

    def score(self, pairs: Sequence[tuple[str, str]]) -> list[NliScores]:
        self.pairs.extend(pairs)
        return [NliScores(1.0, 0.0, 0.0) for _ in pairs]


def inputs():
    xml = read_sphinx_xml(ROOT / "core/examples/sphinx/urllib3/xml")
    chunks = tuple(c for d in xml.documents for c in chunk_blocks(d, project="urllib3"))
    inventory = build_inventory(chunks).inventory
    claims = load_grounded_claims(RUN009 / "claims.json")
    return chunks, inventory, claims


def client() -> ModelClient:
    load_env()
    return ModelClient(OpenAICompatProvider.from_env(FIIT), limits=FIIT.limiters())


def items() -> None:
    if ITEMS.exists():
        raise SystemExit(f"{ITEMS} exists")
    chunks, inventory, claims = inputs()
    calls = JsonlCallLog(HERE / "llm-calls.jsonl")
    writer = LlmClaimQuestionWriter(client(), run_id="run013-l2-writer", calls=calls)
    nli = PassNli()
    context = GenerationContext("urllib3", "run009", "run013")
    result = generate_l2(
        claims, inventory, chunks, context=context, writer=writer, nli=nli, cap=CAP
    )
    save(ITEMS, result)
    with SELFCHECK.open("w", encoding="utf-8", newline="\n") as f:
        for premise, hypothesis in nli.pairs:
            f.write(
                json.dumps({"premise": premise, "hypothesis": hypothesis}, ensure_ascii=False)
                + "\n"
            )
    print(
        f"{len(result.items)} items, {len(nli.pairs)} self-check pairs, skipped {len(result.skipped)}, stopped {result.stopped}"
    )


def answers() -> None:
    chunks, _, _ = inputs()
    gen = load(ITEMS)
    exec_items = comprehension_items(gen.items, chunks, PassNli())
    done = (
        {(r["item"], r["model"], r["mode"]) for r in read_jsonl(ANSWERS) if not r["error"]}
        if ANSWERS.exists()
        else set()
    )
    c = client()
    lock = threading.Lock()

    def run_model(model: str) -> None:
        for it in exec_items:
            for mode in MODES:
                key = (it.info.id, model, mode)
                if key in done:
                    continue
                messages = it.messages(mode, 0, None, project="urllib3")
                request = ChatRequest(
                    model, messages, temperature=0.0, max_tokens=1024, thinking=False
                )
                try:
                    comp = c.ask("run013-l2-answers", request)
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
                out = {"item": it.info.id, "model": model, "mode": mode, **row}
                with lock, ANSWERS.open("a", encoding="utf-8", newline="\n") as f:
                    f.write(json.dumps(out, ensure_ascii=False) + "\n")
                with (
                    lock,
                    (HERE / "llm-calls-answers.jsonl").open(
                        "a", encoding="utf-8", newline="\n"
                    ) as f,
                ):
                    f.write(
                        json.dumps(
                            {
                                **{k: out[k] for k in ("item", "model", "mode")},
                                "request": [m.__dict__ for m in messages],
                                "raw": raw,
                            },
                            ensure_ascii=False,
                        )
                        + "\n"
                    )
                print(
                    f"{model} {mode} {it.info.id}: {(row['content'] or row['error'] or '')[:80]!r}",
                    flush=True,
                )

    with ThreadPoolExecutor(len(MODELS)) as pool:
        list(pool.map(run_model, MODELS))


if __name__ == "__main__":
    stage = sys.argv[1] if len(sys.argv) > 1 else "items"
    {"items": items, "answers": answers}[stage]()
