# ruff: noqa: E501  (one-off experiment scripts)
"""Run 014: the rows of D and E, and blind label sheets (texts only, never a model's decision,
seeded random order). Labels go into labels/<task>.json as {id: label}.

usage: <venv>/python sheets.py d|e|k2|k2syn [START END]   prints rows START..END of the sheet
Writes labels/<task>-sheet.jsonl on the first call.
"""

import hashlib
import json
import random
import sys

from common import HERE, OUT, PROJECTS, read_jsonl, write_jsonl

from notinspec.tasks.l2 import premise
from notinspec.tasks.models import ClaimReference
from notinspec.tasks.serialization import load

SEED = 20261203
LABELS_DIR = HERE / "labels"
LABELS_DIR.mkdir(exist_ok=True)
K2_MODELS = ("deberta", "jev")  # the union of what they flag, plus the code check, is labelled


def rid(*parts: str) -> str:
    return hashlib.sha256("\x1f".join(parts).encode()).hexdigest()[:10]


def items() -> dict:
    out = {}
    for project in PROJECTS:
        for it in load(OUT / f"l2-items-{project}.json").items:
            assert isinstance(it.reference, ClaimReference)
            out[it.id] = {
                "question": it.wording.text,
                "claim": it.reference.claim,
                "project": project,
            }
    return out


def d_rows() -> list[dict]:
    rows = {}
    for r in read_jsonl(OUT / "l2-selfcheck-pairs.jsonl"):
        i = rid(r["premise"], r["hypothesis"])
        rows[i] = {
            "id": i,
            "project": r["project"],
            "premise": r["premise"],
            "claim": r["hypothesis"],
        }
    return list(rows.values())


def e_rows() -> list[dict]:
    it = items()
    rows = {}
    for r in read_jsonl(OUT / "l2-answers.jsonl"):
        if r["error"] or not (r["content"] or "").strip():
            continue
        q = it[r["item"]]
        i = rid(r["item"], r["model"], r["mode"])
        rows[i] = {"id": i, "project": r["project"], "item": r["item"], "model": r["model"], "mode": r["mode"],
                   "finish_reason": r["finish_reason"], "question": q["question"], "answer": r["content"].strip(),
                   "claim": q["claim"], "premise": premise(q["question"], r["content"].strip())}  # fmt: skip
    return list(rows.values())


def k2_flagged() -> list[dict]:
    flagged = {}
    for project in PROJECTS:
        for name in K2_MODELS:
            for r in read_jsonl(OUT / f"k2-{project}-{name}.jsonl"):
                if r["contradiction"] or r["narrower"]:
                    flagged[(r["claim"], r["fact"])] = r
    return [
        {"id": rid(c, f), "claim": r["claim_text"], "fact": r["fact_sentence"]}
        for (c, f), r in flagged.items()
    ]


def sheet(task: str) -> list[dict]:
    if task == "d":
        rows = [{k: r[k] for k in ("id", "premise", "claim")} for r in d_rows()]
    elif task == "e":
        rows = [{k: r[k] for k in ("id", "question", "answer", "claim")} for r in e_rows()]
    elif task == "k2":
        rows = k2_flagged()
    elif task == "k2syn":
        rows = [{"id": rid(r["claim"], r["fact"], r["fact_sentence"]), "claim": r["claim_text"], "fact": r["fact_sentence"]}
                for r in read_jsonl(OUT / "k2-syn.jsonl")]  # fmt: skip
    else:
        raise SystemExit(task)
    rows.sort(key=lambda r: r["id"])
    random.Random(f"{SEED}:{task}").shuffle(rows)
    return rows


if __name__ == "__main__":
    task = sys.argv[1]
    path = LABELS_DIR / f"{task}-sheet.jsonl"
    if not path.exists():
        write_jsonl(path, sheet(task))
    rows = read_jsonl(path)
    start, end = (int(sys.argv[2]), int(sys.argv[3])) if len(sys.argv) > 3 else (0, len(rows))
    for n, r in enumerate(rows[start:end], start):
        print(n, json.dumps(r, ensure_ascii=False))
    print(f"# {len(rows)} rows")
