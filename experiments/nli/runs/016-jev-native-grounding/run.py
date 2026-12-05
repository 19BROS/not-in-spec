# ruff: noqa: E501  (one-off experiment script and data strings)
"""Run 016: grounding asked the way jev is built for, not the way NLI needs (summary.md).

The human gold asks "does the prose of this section state the claim?" (labeling/chatgpt-instructions.md:
the whole section shown, code only for context). The local block premise exists because DeBERTa reads
512 tokens. Here jev gets what the annotator saw, as a JSON state with prose and code apart.

Items: run 012's 290 (223 human pairs split dev/test, 67 E3 pairs), with the extractor's citation.
Forms (one request per item unless said):
  B   local block as `docs_excerpt` (as run 015 J), the annotation guideline as noul criteria
  P   whole section: {project, section_path, prose, code_examples} + claim
  PC  P + the extractor's `citation`
  M   one request per section, every claim as its own noul question (P's wording)
Thresholds fixed before the run: kept = stated >= 0.7; table = stated >= 0.7 and extra_detail <= 0.3.

usage (from experiments/nli, FIIT_API_KEY set): python runs/016-jev-native-grounding/run.py [B P PC M]
Appends every request payload and response to responses-jev-openrouter.jsonl. LIMIT=n: n items only.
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
R012 = HERE.parent / "012-fiit-decision-models"
URL = "https://litellm.blockfinlab.xyz/v1/systemone"
MODEL = "jev-openrouter"
COST_CAP = 0.20
M_MAX = 100  # questions per request in M (the endpoint allows 128)

csv.field_size_limit(10**9)


def stated(doc: str, claim: str) -> dict:
    """The annotation guideline (labeling/chatgpt-instructions.md) as criteria."""
    return {
        "type": "noul",
        "instructions": f"Does {doc} state {claim}?",
        "criteria": {
            "true": f"{doc} states the claim, or the claim follows directly from {doc}. A faithful paraphrase counts.",
            "false": f"{doc} does not state the claim: it may well be true but is not written there, it appears only in a code example, or the claim generalises, strengthens or weakens what {doc} says, or drops a qualifier (can, by default, only, up to), a number or a unit.",
        },
    }


def extra_detail(doc: str, claim: str) -> dict:
    return {
        "type": "noul",
        "instructions": f"Does {claim} contain a detail that {doc} does not give?",
        "criteria": {
            "true": f"The claim has a value, name, condition, reason or consequence that is not in {doc}.",
            "false": f"Every detail of the claim is in {doc}, possibly in other words.",
        },
    }


def section_state(slug: str) -> dict:
    d = json.loads((NLI / "sections" / slug / "section.json").read_text(encoding="utf-8"))
    prose, code = [], []
    for b in d["blocks"]:
        if b["type"] == "code":
            code.append(b["text"])
        else:
            prose.append(("- " if b["type"] == "list_item" else "") + b["text"])
    state = {
        "project": d["source"]["project"],
        "section_path": " > ".join([d["source"]["project"], *d["breadcrumb"]]),
        "prose": "\n\n".join(prose),
    }
    if code:  # left out when empty: an empty list can read as a signal
        state["code_examples"] = code
    return state


def items() -> list[dict]:
    """run 012's split, with section and citation from the run-007 results."""
    f = (
        NLI
        / "runs/007-block-premise-new-models/results/MoritzLaurer__DeBERTa-v3-large-mnli-fever-anli-ling-wanli__ctx-breadcrumb__prem-local-block.csv"
    )
    r7: dict = {}
    for r in csv.DictReader(open(f, encoding="utf-8")):
        r7.setdefault((r["section"], r["extractor"], r["claim_id"]), r)
    human = {}
    for name in ("labels-human.csv", "labels-human-cross.csv"):
        for h in csv.DictReader(open(NLI / name, encoding="utf-8")):
            r = r7[(h["section"], h["extractor"], h["claim_id"])]
            human[(r["premise"], r["hypothesis"])] = {
                "section": h["section"],
                "citation": r["citation"],
            }
    by_hyp = {k[1]: v for k, v in human.items()}
    e3 = {}
    for line in open(R012 / "beyond-jev-openrouter.jsonl", encoding="utf-8"):
        r = json.loads(line)
        if r["exp"] == "E3":
            e3[(r["premise"], r["hypothesis"])] = {
                "section": r["section"],
                "citation": by_hyp[r["original"]]["citation"],
            }
    out = []
    for i, it in enumerate(json.loads((R012 / "prompts-split.json").read_text(encoding="utf-8"))):
        extra = (human if it["part"] != "E3" else e3)[(it["premise"], it["hypothesis"])]
        out.append({"i": i, **it, **extra})
    return out


def body(form: str, it: dict) -> dict:
    if form == "B":
        breadcrumb, _, excerpt = it["premise"].partition(":\n\n")
        state = {"project": breadcrumb.split(" > ", 1)[0], "docs_section": breadcrumb,
                 "docs_excerpt": excerpt, "claim": it["hypothesis"]}  # fmt: skip
        qs = {"stated": stated("`docs_excerpt`", "`claim`"),
              "extra_detail": extra_detail("`docs_excerpt`", "`claim`")}  # fmt: skip
        return {"model": MODEL, "state": state, "questions": qs}
    state = {**section_state(it["section"])}
    qs = {
        "stated": stated("`prose`", "`claim`"),
        "extra_detail": extra_detail("`prose`", "`claim`"),
    }
    if form == "PC":
        state["citation"] = it["citation"]
        qs["stated_citation"] = stated("`citation`, read in the context of `prose`,", "`claim`")
    state["claim"] = it["hypothesis"]
    return {"model": MODEL, "state": state, "questions": qs}


def bodies_m(its: list[dict]) -> list[tuple[list[int], dict]]:
    """M: per section, every claim as its own question; at most M_MAX per request."""
    by: dict[str, list[dict]] = {}
    for it in its:
        by.setdefault(it["section"], []).append(it)
    out = []
    for slug, group in sorted(by.items()):
        for k in range(0, len(group), M_MAX):
            part = group[k : k + M_MAX]
            qs = {}
            for it in part:
                q = stated("`prose`", "this claim")
                q["instructions"] = f"Does `prose` state this claim? Claim: {it['hypothesis']}"
                qs[f"c{it['i']}"] = q
            out.append(
                (
                    [it["i"] for it in part],
                    {"model": MODEL, "state": section_state(slug), "questions": qs},
                )
            )
    return out


class Budget:
    def __init__(self, cap: float) -> None:
        self.cap, self.spent, self.lock = cap, 0.0, threading.Lock()

    def add(self, cost: float) -> None:
        with self.lock:
            self.spent += cost


def ask(http: httpx2.Client, payload: dict, budget: Budget) -> dict:
    result: dict = {"status": None, "error": "not sent"}
    for attempt in range(6):
        if budget.spent > budget.cap:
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
    forms = sys.argv[1:] or ["B", "P", "PC", "M"]
    its = items()
    if limit := int(os.environ.get("LIMIT", "0")):
        its = its[:limit]
    tasks: list[tuple[str, list[int], dict]] = []
    for form in forms:
        if form == "M":
            tasks += [("M", ids, b) for ids, b in bodies_m(its)]
        else:
            tasks += [(form, [it["i"]], body(form, it)) for it in its]
    out = HERE / f"responses-{MODEL}.jsonl"
    budget, lock = Budget(COST_CAP), threading.Lock()
    http = httpx2.Client(
        timeout=600, headers={"Authorization": f"Bearer {os.environ['FIIT_API_KEY']}"}
    )
    meta = {it["i"]: it for it in its}

    def one(task: tuple[str, list[int], dict]) -> None:
        form, ids, payload = task
        result = ask(http, payload, budget)
        row = {
            "form": form,
            "ids": ids,
            "items": [meta[i] for i in ids],
            "request": payload,
            **result,
        }
        with lock, out.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")

    start = time.perf_counter()
    with ThreadPoolExecutor(4) as pool:
        for n, _ in enumerate(pool.map(one, tasks), 1):
            if n % 50 == 0 or n == len(tasks):
                print(
                    f"{n}/{len(tasks)}, {budget.spent:.4f} $, {time.perf_counter() - start:.0f}s",
                    flush=True,
                )


if __name__ == "__main__":
    main()
