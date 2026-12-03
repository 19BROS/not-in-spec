# ruff: noqa: E501  (one-off analysis scripts and data strings)
"""Run 012: the FIIT proxy's decision models (decision-local, jev-openrouter) as NLI.

Same pairs as our NLI: 223 human-labelled pairs (runs 006/007, local-block premise, the premise
the core uses) and the 719 reference pairs of 19BROS/NLI-inference (DeBERTa wanli fp32 scores).
One request per pair to LiteLLM's /v1/decisions with a 3-way `choice` question. Every response
is appended to responses-<model>.jsonl. A hard cost cap stops the run (x-litellm-response-cost).

usage (from experiments/nli, FIIT_API_KEY set):
    python runs/012-fiit-decision-models/run.py [model ...]
"""

import csv
import json
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx2

HERE = Path(__file__).parent
NLI = HERE.parent.parent
URL = "https://litellm.blockfinlab.xyz/v1/decisions"
COST_CAP = 1.0  # USD per model; expected ~0.02 for jev, 0 for decision-local
THREADS = 4
INSTRUCTIONS = (
    "Natural language inference. Does the premise entail the hypothesis (the hypothesis "
    "follows from the premise alone), contradict it (they cannot both be true), or neither "
    "(neutral)?"
)
CHOICES = [{"value": v} for v in ("entailment", "neutral", "contradiction")]

csv.field_size_limit(10**9)


def human_pairs() -> list[dict]:
    f = NLI / "runs/007-block-premise-new-models/results"
    f = (
        f
        / "MoritzLaurer__DeBERTa-v3-large-mnli-fever-anli-ling-wanli__ctx-breadcrumb__prem-local-block.csv"
    )
    rows = {}
    for r in csv.DictReader(open(f, encoding="utf-8")):
        rows.setdefault((r["section"], r["extractor"], r["claim_id"]), r)
    out = []
    for name in ("labels-human.csv", "labels-human-cross.csv"):
        for h in csv.DictReader(open(NLI / name, encoding="utf-8")):
            r = rows[(h["section"], h["extractor"], h["claim_id"])]
            out.append({
                "set": "human", "premise": r["premise"], "hypothesis": r["hypothesis"],
                "gold": h["gold"], "wanli": r["label"], "section": h["section"],
                "cross": name == "labels-human-cross.csv",
            })  # fmt: skip
    return out


def reference_pairs() -> list[dict]:
    path = NLI.parent.parent.parent / "NLI-inference/nli_server/data/reference.json"
    data = json.loads(path.read_text(encoding="utf-8"))["pairs"]
    labels = ("entailment", "neutral", "contradiction")
    return [
        {"set": "reference", "premise": p["premise"], "hypothesis": p["hypothesis"],
         "gold": None, "wanli": max(labels, key=lambda label: p[label])}
        for p in data
    ]  # fmt: skip


class Budget:
    def __init__(self, cap: float) -> None:
        self.cap, self.spent, self.lock = cap, 0.0, threading.Lock()

    def add(self, cost: float) -> None:
        with self.lock:
            self.spent += cost

    @property
    def exceeded(self) -> bool:
        return self.spent > self.cap


def ask(http: httpx2.Client, model: str, pair: dict, budget: Budget) -> dict:
    body = {
        "model": model,
        "input": f"Premise:\n{pair['premise']}\n\nHypothesis:\n{pair['hypothesis']}",
        "questions": [{"type": "choice", "instructions": INSTRUCTIONS, "choices": CHOICES}],
    }
    for attempt in range(5):
        if budget.exceeded:  # checked before every request: nothing is sent past the cap
            return {"status": None, "error": f"cost cap {budget.cap} $ reached"}
        start = time.perf_counter()
        try:
            r = http.post(URL, json=body)
        except httpx2.TransportError as e:
            error = str(e)
        else:
            seconds = time.perf_counter() - start
            cost = float(r.headers.get("x-litellm-response-cost") or 0)
            budget.add(cost)
            if r.status_code == 200:
                return {"status": 200, "seconds": seconds, "cost": cost, "body": r.json()}
            error = f"HTTP {r.status_code}: {r.text[:300]}"
            if r.status_code not in (408, 429, 500, 502, 503, 504):
                return {"status": r.status_code, "seconds": seconds, "cost": cost, "error": error}
        time.sleep(2**attempt)
    return {"status": None, "error": error}


def run(model: str) -> None:
    pairs = human_pairs() + reference_pairs()
    # determinism: the first 40 human pairs once more, at the end
    pairs += [dict(p, set="repeat") for p in pairs[:40]]
    if limit := int(os.environ.get("LIMIT", "0")):
        pairs = pairs[:limit]
    budget = Budget(COST_CAP)
    out = HERE / f"responses-{model}.jsonl"
    lock = threading.Lock()
    http = httpx2.Client(
        timeout=300, headers={"Authorization": f"Bearer {os.environ['FIIT_API_KEY']}"}
    )

    def one(i: int) -> None:
        result = ask(http, model, pairs[i], budget)
        with lock, out.open("a", encoding="utf-8") as f:
            f.write(
                json.dumps({"i": i, "model": model, **pairs[i], **result}, ensure_ascii=False)
                + "\n"
            )

    start = time.perf_counter()
    with ThreadPoolExecutor(THREADS) as pool:
        for n, _ in enumerate(pool.map(one, range(len(pairs))), 1):
            if n % 100 == 0:
                print(
                    f"{model}: {n}/{len(pairs)}, {budget.spent:.4f} $, {time.perf_counter() - start:.0f}s",
                    flush=True,
                )
    wall = time.perf_counter() - start
    (HERE / f"wall-{model}.json").write_text(
        json.dumps({"pairs": len(pairs), "threads": THREADS, "seconds": wall, "cost": budget.spent})
    )
    print(f"{model}: done, {len(pairs)} pairs in {wall:.0f}s, {budget.spent:.4f} $", flush=True)


if __name__ == "__main__":
    for m in sys.argv[1:] or ["decision-local", "jev-openrouter"]:
        run(m)
