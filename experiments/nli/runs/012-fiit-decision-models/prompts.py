# ruff: noqa: E501  (one-off analysis scripts and data strings)
"""Run 012, part 3: prompt variants for jev-openrouter (summary.md, "Prompt variants").

The 223 human pairs (local-block premise) are split in half, stratified by gold label and section
(own / other): variants are compared on `dev`, and the chosen one is checked on `test`, which no
choice looked at. The 67 E3 pairs (a correct claim with one number, version or identifier changed)
from beyond-pairs.json are a second check. V0 runs twice, to show how much jev's own noise moves
the numbers. Grounding is binary (SPEC §6.4: entailment keeps, the rest drops), so "kept" is the metric.

usage (from experiments/nli, FIIT_API_KEY set): python runs/012-fiit-decision-models/prompts.py
Writes prompts-jev-openrouter.jsonl (every response) and prompts-split.json.
"""

import json
import os
import random
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx2

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))
from run import CHOICES, INSTRUCTIONS, Budget, human_pairs  # noqa: E402

URL = "https://litellm.blockfinlab.xyz/v1/decisions"
MODEL = "jev-openrouter"
COST_CAP = 0.10

DESCRIBED = [
    {"value": "entailment", "description": (
        "The premise states the hypothesis or it follows directly from the premise. Every name, "
        "number, version and value in the hypothesis matches the premise.")},
    {"value": "neutral", "description": (
        "The premise does not say whether the hypothesis is true: it is about something the premise "
        "does not mention, or adds details the premise does not give, even if it is probably true.")},
    {"value": "contradiction", "description": (
        "The premise says something that cannot be true together with the hypothesis: another "
        "value, name, number, version or behaviour.")},
]  # fmt: skip
STRICT = (
    "You check a claim (the hypothesis) against an excerpt of software documentation (the premise). "
    "Use only the premise, never your own knowledge of the software. Answer entailment only if the "
    "premise states the hypothesis or it follows directly from it, and every identifier, number, "
    "version and default in the hypothesis matches the premise. Answer contradiction if the premise "
    "states something that cannot be true together with the hypothesis. Otherwise answer neutral."
)
PREDICATE = (
    "Does the premise alone support the hypothesis: is it stated in the premise or does it follow "
    "directly from it? Use only the premise, not your own knowledge."
)
# invented library, so no example leaks a test pair
EXAMPLES = """Examples:

Premise:
fastq > Guide > Queues:

A Queue holds at most maxsize items. The default maxsize is 100. put() blocks while the queue is full.
Hypothesis:
The default maxsize of a fastq Queue is 100.
Answer: entailment

Hypothesis:
fastq's Queue.put() drops the oldest item when the queue is full.
Answer: contradiction

Hypothesis:
fastq's Queue is thread-safe.
Answer: neutral

Hypothesis:
A fastq Queue holds at most maxlen items.
Answer: neutral

Now the real pair.

"""


def body(variant: str, premise: str, hypothesis: str) -> dict:
    text = f"Premise:\n{premise}\n\nHypothesis:\n{hypothesis}"
    question = {"type": "choice", "instructions": INSTRUCTIONS, "choices": CHOICES}
    if variant == "V1-descriptions":
        question["choices"] = DESCRIBED
    elif variant == "V2-strict":
        question["instructions"] = STRICT
    elif variant == "V3-predicate":
        question = {"type": "predicate", "instructions": PREDICATE}
    elif variant == "V4-examples":
        text = EXAMPLES + text
    elif variant == "V5-strict+descriptions":
        question = {"type": "choice", "instructions": STRICT, "choices": DESCRIBED}
    return {"model": MODEL, "input": text, "questions": [question]}


VARIANTS = ["V0-baseline", "V0-baseline-again", "V1-descriptions", "V2-strict", "V3-predicate",
            "V4-examples", "V5-strict+descriptions"]  # fmt: skip


def split(pairs: list[dict]) -> list[dict]:
    rng = random.Random(12)
    groups: dict[tuple, list[dict]] = {}
    for p in pairs:
        groups.setdefault((p["gold"], p["cross"]), []).append(p)
    for group in groups.values():
        rng.shuffle(group)
        for i, p in enumerate(group):
            p["part"] = "dev" if i % 2 == 0 else "test"
    return pairs


def items() -> list[dict]:
    human = split(human_pairs())
    e3 = [
        p
        for p in json.loads((HERE / "beyond-pairs.json").read_text(encoding="utf-8"))
        if p["exp"] == "E3"
    ]
    # E3 premises in beyond-pairs.json are the local block (the human pair's premise), see beyond.py
    out = [{"part": p["part"], "premise": p["premise"], "hypothesis": p["hypothesis"], "gold": p["gold"],
            "cross": p["cross"]} for p in human]  # fmt: skip
    out += [{"part": "E3", "premise": p["premise"], "hypothesis": p["hypothesis"], "gold": "not entailment",
             "kind": p["kind"]} for p in e3]  # fmt: skip
    return out


def main() -> None:
    pairs = items()
    (HERE / "prompts-split.json").write_text(
        json.dumps(pairs, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    tasks = [(v, i) for v in (sys.argv[1:] or VARIANTS) for i in range(len(pairs))]
    if limit := int(os.environ.get("LIMIT", "0")):
        tasks = tasks[:limit]
    out = HERE / f"prompts-{MODEL}.jsonl"
    budget, lock = Budget(COST_CAP), threading.Lock()
    http = httpx2.Client(
        timeout=120, headers={"Authorization": f"Bearer {os.environ['FIIT_API_KEY']}"}
    )

    def one(task: tuple[str, int]) -> None:
        variant, i = task
        result: dict = {"status": None}
        for attempt in range(5):
            if budget.exceeded:
                result = {"status": None, "error": "cost cap"}
                break
            start = time.perf_counter()
            try:
                r = http.post(URL, json=body(variant, pairs[i]["premise"], pairs[i]["hypothesis"]))
            except httpx2.TransportError as e:
                result = {"status": None, "error": str(e)}
            else:
                cost = float(r.headers.get("x-litellm-response-cost") or 0)
                budget.add(cost)
                result = {
                    "status": r.status_code,
                    "seconds": time.perf_counter() - start,
                    "cost": cost,
                }
                if r.status_code == 200:
                    result["body"] = r.json()
                    break
                result["error"] = r.text[:300]
                if r.status_code not in (408, 429, 500, 502, 503, 504):
                    break
            time.sleep(2**attempt)
        with lock, out.open("a", encoding="utf-8") as f:
            f.write(
                json.dumps({"variant": variant, "i": i, **pairs[i], **result}, ensure_ascii=False)
                + "\n"
            )

    start = time.perf_counter()
    with ThreadPoolExecutor(4) as pool:
        for n, _ in enumerate(pool.map(one, tasks), 1):
            if n % 290 == 0:
                print(
                    f"{n}/{len(tasks)}, {budget.spent:.4f} $, {time.perf_counter() - start:.0f}s",
                    flush=True,
                )
    print(
        f"done: {len(tasks)} requests, {budget.spent:.4f} $, {time.perf_counter() - start:.0f}s",
        flush=True,
    )


if __name__ == "__main__":
    main()
