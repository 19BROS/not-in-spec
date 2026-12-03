# ruff: noqa: E501  (one-off experiment script and data strings)
"""Run 015: the TypeSafe skill's advice for decision models, tried on our NLI (summary.md).

Same 290 items as run 012 part 3 (prompts-split.json: 223 human pairs split dev/test, 67 E3 pairs).
LiteLLM's native System One endpoint (/v1/systemone), which takes a JSON state, named questions,
`noul` questions with true/false criteria and `choice` options with descriptions (run 012 used
/v1/decisions, which takes only a string and no noul criteria).

Per item and model, every question of a request is answered on its own (no question sees another):
  S  string state as in run 012 ("Premise: ... Hypothesis: ..."), questions about "the premise"
  J  JSON state {project, docs_section, docs_excerpt, claim}, questions refer to the fields by name
  J2 J once more (repeatability of noul probabilities); jev only

usage (from experiments/nli, FIIT_API_KEY set):
    python runs/015-decision-questions/run.py jev-openrouter [S J J2]
decision-local is no longer a candidate (2026-12-03), so it was not run.
Appends every request payload and response to responses-<model>.jsonl. LIMIT=n sends only n items.
"""

import json
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx2

HERE = Path(__file__).parent
SPLIT = HERE.parent / "012-fiit-decision-models" / "prompts-split.json"
URL = "https://litellm.blockfinlab.xyz/v1/systemone"
COST_CAP = 0.15  # USD per model and call of this script; jev expected ~0.05
THREADS = {"jev-openrouter": 4, "decision-local": 2}  # decision-local: HTTP 429 at 4 in run 012

# run 012's V0 question, word for word
NLI = (
    "Natural language inference. Does the premise entail the hypothesis (the hypothesis "
    "follows from the premise alone), contradict it (they cannot both be true), or neither "
    "(neutral)?"
)


def questions(doc: str, claim: str) -> dict:
    """The questions, with the excerpt and the claim named as `doc` and `claim` say."""
    return {
        # citation_check cookbook (docs.typesafe.ai), its criteria word for word
        "relation": {
            "type": "choice",
            "instructions": f"How does {doc} relate to {claim}?",
            "criteria": {
                "supports": f"{doc} states the claim or directly implies that it is true",
                "contradicts": f"{doc} states the opposite of the claim or implies it is false",
                "says_nothing": f"{doc} does not address what the claim asserts, either way",
            },
        },
        "supported": {
            "type": "noul",
            "instructions": f"Does {doc} support {claim}?",
            "criteria": {
                "true": f"{doc} states what the claim says, or it follows directly from {doc}.",
                "false": f"{doc} does not mention what the claim says, gives only part of it, or says something different, even if the claim is probably true of the software.",
            },
        },
        "supported_plain": {"type": "noul", "instructions": f"Does {doc} support {claim}?"},
        "contradicted": {
            "type": "noul",
            "instructions": f"Does {doc} say something that cannot be true together with {claim}?",
            "criteria": {
                "true": f"{doc} gives another value, name, version or behaviour for what the claim describes.",
                "false": f"{doc} agrees with the claim, or does not mention what the claim describes.",
            },
        },
        "same_subject": {
            "type": "noul",
            "instructions": f"Is {claim} about the same function, option or feature that {doc} describes?",
            "criteria": {
                "true": "The claim names the function, class, parameter or feature that the excerpt describes, with the same name.",
                "false": "The claim gives the described behaviour to a different function, class or parameter than the excerpt does, even one the excerpt mentions elsewhere.",
            },
        },
    }


def reversed_choice(q: dict) -> dict:
    return {**q, "criteria": dict(reversed(list(q["criteria"].items())))}


def body(model: str, form: str, item: dict) -> dict:
    # 4 human pairs have an empty premise (as in runs 007 and 012); they stay empty here too
    breadcrumb, _, excerpt = item["premise"].partition(":\n\n")
    if form == "S":
        qs = questions("the premise", "the hypothesis")
        nli = {"type": "choice", "instructions": NLI,
               "criteria": {"entailment": None, "neutral": None, "contradiction": None}}  # fmt: skip
        return {
            "model": model,
            "state": f"Premise:\n{item['premise']}\n\nHypothesis:\n{item['hypothesis']}",
            "questions": {"nli": nli, "nli_reversed": reversed_choice(nli), **qs},
        }
    qs = questions("`docs_excerpt`", "`claim`")
    return {
        "model": model,
        "state": {
            # urllib3 or httpx; "" when the premise is empty
            "project": breadcrumb.split(" > ", 1)[0],
            "docs_section": breadcrumb,
            "docs_excerpt": excerpt,
            "claim": item["hypothesis"],
        },
        "questions": {**qs, "relation_reversed": reversed_choice(qs["relation"])},
    }


class Budget:
    def __init__(self, cap: float) -> None:
        self.cap, self.spent, self.lock = cap, 0.0, threading.Lock()

    def add(self, cost: float) -> None:
        with self.lock:
            self.spent += cost

    @property
    def exceeded(self) -> bool:
        return self.spent > self.cap


def ask(http: httpx2.Client, payload: dict, budget: Budget) -> dict:
    result: dict = {"status": None, "error": "not sent"}
    for attempt in range(6):
        if budget.exceeded:  # checked before every request: nothing is sent past the cap
            return {"status": None, "error": f"cost cap {budget.cap} $ reached"}
        start = time.perf_counter()
        try:
            r = http.post(URL, json=payload)
        except httpx2.TransportError as e:
            result = {"status": None, "error": str(e)}
        else:
            cost = float(r.headers.get("x-litellm-response-cost") or 0)
            budget.add(cost)
            result = {"status": r.status_code, "seconds": time.perf_counter() - start, "cost": cost}
            if r.status_code == 200:
                result["body"] = r.json()
                return result
            result["error"] = r.text[:300]
            if r.status_code not in (408, 429, 500, 502, 503, 504):
                return result
        time.sleep(2**attempt)
    return result


def main() -> None:
    model, forms = sys.argv[1], sys.argv[2:] or ["S", "J", "J2"]
    items = json.loads(SPLIT.read_text(encoding="utf-8"))
    if limit := int(os.environ.get("LIMIT", "0")):
        items = items[:limit]
    tasks = [(form, i) for form in forms for i in range(len(items))]
    out = HERE / f"responses-{model}.jsonl"
    budget, lock = Budget(COST_CAP), threading.Lock()
    http = httpx2.Client(
        timeout=600, headers={"Authorization": f"Bearer {os.environ['FIIT_API_KEY']}"}
    )

    def one(task: tuple[str, int]) -> None:
        form, i = task
        payload = body(model, "J" if form == "J2" else form, items[i])
        result = ask(http, payload, budget)
        row = {"form": form, "i": i, "model": model, **items[i], "request": payload, **result}
        with lock, out.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")

    start = time.perf_counter()
    with ThreadPoolExecutor(THREADS.get(model, 2)) as pool:
        for n, _ in enumerate(pool.map(one, tasks), 1):
            if n % 50 == 0 or n == len(tasks):
                print(f"{model}: {n}/{len(tasks)}, {budget.spent:.4f} $, "
                      f"{time.perf_counter() - start:.0f}s", flush=True)  # fmt: skip


if __name__ == "__main__":
    main()
