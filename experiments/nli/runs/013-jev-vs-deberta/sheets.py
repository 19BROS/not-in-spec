# ruff: noqa: E501  (one-off experiment scripts)
"""Run 013: blind label sheets. A sheet has only texts (never a model's decision), in a seeded
random order, with an id per row. Labels go into labels/<task>.json as {id: label}.

usage: <venv>/python sheets.py d|e|k2|k5a|k2syn|k5asyn
Prints the sheet as plain text for labelling and writes labels/<task>-sheet.jsonl.
"""

import hashlib
import json
import random
import sys

from common import HERE, OUT, read_jsonl, write_jsonl

from notinspec.tasks.l2 import premise
from notinspec.tasks.models import ClaimReference
from notinspec.tasks.serialization import load

SEED = 20261203
LABELS_DIR = HERE / "labels"
LABELS_DIR.mkdir(exist_ok=True)


def rid(*parts: str) -> str:
    return hashlib.sha256("\x1f".join(parts).encode()).hexdigest()[:10]


def items() -> dict:
    gen = load(OUT / "l2-items.json")
    out = {}
    for it in gen.items:
        assert isinstance(it.reference, ClaimReference)
        out[it.id] = {"question": it.wording.text, "claim": it.reference.claim}
    return out


def sheet(task: str) -> list[dict]:
    if task == "d":
        rows = [{"id": rid(r["premise"], r["hypothesis"]), "premise": r["premise"], "claim": r["hypothesis"]}
                for r in read_jsonl(OUT / "l2-selfcheck-pairs.jsonl")]  # fmt: skip
    elif task == "e":
        it = items()
        rows = []
        for r in read_jsonl(OUT / "l2-answers.jsonl"):
            if r["error"] or not (r["content"] or "").strip():
                continue
            q = it[r["item"]]
            rows.append({"id": rid(r["item"], r["model"], r["mode"]), "question": q["question"],
                         "answer": r["content"].strip(), "claim": q["claim"],
                         "premise": premise(q["question"], r["content"].strip())})  # fmt: skip
        rows = list({r["id"]: r for r in rows}.values())  # last answer per key
    elif task == "k2":
        flagged = {}
        for name in ("deberta", "jev"):
            for r in read_jsonl(OUT / f"k2-{name}.jsonl"):
                if (
                    r["claim_to_fact"]["label"] == "contradiction"
                    or r["fact_to_claim"]["label"] == "contradiction"
                ):
                    flagged[(r["claim"], r["fact"])] = r
        rows = [
            {"id": rid(c, f), "claim": r["claim_text"], "fact": r["fact_sentence"]}
            for (c, f), r in flagged.items()
        ]
    elif task == "k5a":
        by = {
            name: {(r["a"], r["b"]): r for r in read_jsonl(OUT / f"k5a-{name}.jsonl")}
            for name in ("deberta", "jev")
        }
        keys = set()
        for k in by["deberta"]:
            d, j = by["deberta"][k], by["jev"][k]
            any_c = any(
                x[s]["label"] == "contradiction" for x in (d, j) for s in ("a_to_b", "b_to_a")
            )
            if any_c or d["relation"] != j["relation"]:
                keys.add(k)
        rows = [
            {"id": rid(*k), "a": by["deberta"][k]["a_text"], "b": by["deberta"][k]["b_text"]}
            for k in keys
        ]
    elif task == "k2syn":
        rows = [{"id": rid(r["claim"], r["fact"], r["fact_sentence"]), "claim": r["claim_text"], "fact": r["fact_sentence"]}
                for r in read_jsonl(OUT / "k2-syn.jsonl")]  # fmt: skip
    elif task == "k5asyn":
        rows = [{"id": rid(r["a"], r["b"], r["b_text"]), "a": r["a_text"], "b": r["b_text"]}
                for r in read_jsonl(OUT / "k5a-syn.jsonl")]  # fmt: skip
    else:
        raise SystemExit(task)
    rows.sort(key=lambda r: r["id"])
    random.Random(f"{SEED}:{task}").shuffle(rows)
    return rows


if __name__ == "__main__":
    task = sys.argv[1]
    rows = sheet(task)
    write_jsonl(LABELS_DIR / f"{task}-sheet.jsonl", rows)
    for r in rows:
        print(
            json.dumps(
                {k: v for k, v in r.items() if k != "premise" or task == "d"}, ensure_ascii=False
            )
        )
    print(f"# {len(rows)} rows")
