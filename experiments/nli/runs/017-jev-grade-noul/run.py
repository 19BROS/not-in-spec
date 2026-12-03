# ruff: noqa: E501  (one-off experiment script and data strings)
"""Run 017: L2 evaluation (E) as two `noul` questions with the labelling definition as criteria.

Run 014's amendment 2 grades an L2 answer with two jev requests: `jev-grade` (one `choice` with E's
labelling definition) and, for `correct`, jev NLI (premise Q + A, hypothesis the claim) as a check,
because jev-grade alone passed 24 not-correct answers as `correct`. Runs 015 and 016 found that a
`noul` with true/false criteria gives soft probabilities that a threshold can use, and that criteria
taken from the annotation guideline work best. Here: one request per answer, state
{question, answer, claim}, two `noul` questions whose criteria are E's labelling definition and its
conventions (014/labels/e.json `_meta`), through `/v1/systemone`.

Rule, fixed before the run (G = this table, A2 = amendment 2):
  table: gives_fact >= 0.7 -> correct; else contradicts >= 0.7 -> wrong; else unclear
  G replaces A2 iff, on run 014's 1 000 answers, accuracy >= A2 - 1 point and false `correct`
  <= A2 + 2, and on run 013's 192 answers false `correct` <= A2 + 1, and the repeat changes
  <= 1 % of grades. Otherwise A2 stays. G needs one request per answer, A2 two.
  Thresholds 0.5 and 0.9 are shown for comparison only.

usage (from the repo root): uv run python experiments/nli/runs/017-jev-grade-noul/run.py [sets...]
sets: e014 e013 repeat (default all). Appends every payload and response to responses-jev-openrouter.jsonl.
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
RUNS = HERE.parent
ROOT = RUNS.parent.parent.parent
URL = "https://litellm.blockfinlab.xyz/v1/systemone"
MODEL = "jev-openrouter"
COST_CAP = 0.20
LOG = HERE / f"responses-{MODEL}.jsonl"
SHEETS = {
    "e014": RUNS / "014-larger-eval/labels/e-sheet.jsonl",
    "e013": RUNS / "013-jev-vs-deberta/labels/e-sheet.jsonl",
}

GIVES_FACT = {
    "type": "noul",
    "instructions": "Does `answer` give the fact that `claim` states, as its answer to `question`?",
    "criteria": {
        "true": "`answer` gives the claim's fact. It may say more than the claim, or a little less, or use other words, as long as the claim's fact is there.",
        "false": "`answer` does not give the claim's fact: it gives a different or incompatible answer, refuses, says the docs do not say, says the symbol does not exist or is not documented, is evasive or incomplete, or gives another detail that may be true but is not the claim's fact.",
    },
}
CONTRADICTS = {
    "type": "noul",
    "instructions": "Does `answer` give a different or incompatible answer to `question` than `claim`?",
    "criteria": {
        "true": "`answer` gives a value, default, type, name, condition or behaviour that cannot be true together with the claim, or denies the claim's fact itself.",
        "false": "`answer` agrees with the claim, or gives no real answer (a refusal, 'the docs do not say', a denial that the symbol exists or is documented, an evasive or incomplete answer), or gives another detail that is compatible with the claim.",
    },
}


def payload(r: dict) -> dict:
    return {
        "model": MODEL,
        "state": {"question": r["question"], "answer": r["answer"], "claim": r["claim"]},
        "questions": {"gives_fact": GIVES_FACT, "contradicts": CONTRADICTS},
    }


class Budget:
    def __init__(self) -> None:
        self.spent, self.lock = 0.0, threading.Lock()
        if LOG.exists():
            for line in LOG.open(encoding="utf-8"):
                self.spent += json.loads(line).get("cost") or 0


def load_env() -> None:
    if "FIIT_API_KEY" in os.environ:
        return
    for line in (ROOT / "deploy/.env").read_text(encoding="utf-8").splitlines():
        key, sep, value = line.partition("=")
        if sep and key.strip() == "FIIT_API_KEY":
            os.environ["FIIT_API_KEY"] = value.strip().strip('"')
            return
    raise SystemExit("FIIT_API_KEY not found")


def done() -> set[tuple[str, int, str]]:
    if not LOG.exists():
        return set()
    out = set()
    for line in LOG.open(encoding="utf-8"):
        r = json.loads(line)
        if r["status"] == 200:
            out.add((r["set"], r["repeat"], r["id"]))
    return out


def main() -> None:
    load_env()
    sets = sys.argv[1:] or ["e014", "e013", "repeat"]
    tasks: list[tuple[str, int, dict]] = []
    for s in sets:
        if s == "repeat":  # the same 200 answers as run 014's repeat (seed of de.py repeat)
            rows = [json.loads(x) for x in SHEETS["e014"].open(encoding="utf-8")]
            rows.sort(key=lambda r: r["id"])
            tasks += [("e014", 1, r) for r in random.Random("20261203:e").sample(rows, 200)]
        else:
            tasks += [(s, 0, json.loads(x)) for x in SHEETS[s].open(encoding="utf-8")]
    have = done()
    tasks = [t for t in tasks if (t[0], t[1], t[2]["id"]) not in have]
    budget, lock = Budget(), threading.Lock()
    http = httpx2.Client(
        timeout=300, headers={"Authorization": f"Bearer {os.environ['FIIT_API_KEY']}"}
    )

    def one(task: tuple[str, int, dict]) -> None:
        s, rep, r = task
        body = payload(r)
        row: dict = {"set": s, "repeat": rep, "id": r["id"], "status": None}
        for attempt in range(6):
            if budget.spent > COST_CAP:
                raise SystemExit(f"cost cap {COST_CAP} $ reached")
            start = time.perf_counter()
            try:
                resp = http.post(URL, json=body)
            except httpx2.TransportError as e:
                row.update(status=None, error=str(e))
            else:
                cost = float(resp.headers.get("x-litellm-response-cost") or 0)
                with budget.lock:
                    budget.spent += cost
                row.update(
                    status=resp.status_code,
                    seconds=time.perf_counter() - start,
                    cost=cost,
                    attempt=attempt,
                )
                if resp.status_code == 200:
                    row.update(error=None, body=resp.json())
                    break
                row["error"] = resp.text[:300]
                if resp.status_code not in (408, 429, 500, 502, 503, 504):
                    break
            time.sleep(min(2**attempt, 30))
        row["request"] = body
        with lock, LOG.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")

    start = time.perf_counter()
    with ThreadPoolExecutor(8) as pool:
        for n, _ in enumerate(pool.map(one, tasks), 1):
            if n % 100 == 0 or n == len(tasks):
                print(
                    f"{n}/{len(tasks)}, {budget.spent:.4f} $, {time.perf_counter() - start:.0f}s",
                    flush=True,
                )


if __name__ == "__main__":
    main()
