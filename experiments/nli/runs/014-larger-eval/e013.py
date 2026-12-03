# ruff: noqa: E501  (one-off experiment scripts)
"""Run 014, amendment 1: jev-grade on run 013's 192 labelled L2 answers (second set for E; its
labels were committed in run 013 before any model was scored on them).

usage: <venv>/python e013.py     writes out/e013-jev-grade.jsonl, prints the comparison
"""

import json
from collections import Counter

from common import OUT, RUN013, JevGrade, mcnemar, read_jsonl, write_jsonl

OUTCOME = {"entailment": "correct", "contradiction": "wrong", "neutral": "unclear"}

sheet = read_jsonl(RUN013 / "labels/e-sheet.jsonl")
gold = json.loads((RUN013 / "labels/e.json").read_text(encoding="utf-8"))["labels"]
scores = {r["id"]: r for r in read_jsonl(RUN013 / "out/e-scores.jsonl")}
path = OUT / "e013-jev-grade.jsonl"
if not path.exists():
    grades = JevGrade("e013-grade").grade([(r["question"], r["answer"], r["claim"]) for r in sheet])
    write_jsonl(path, [{"id": r["id"], "grade": g} for r, g in zip(sheet, grades, strict=True)])
grade = {r["id"]: r["grade"] for r in read_jsonl(path)}
pred = {
    "deberta": {i: OUTCOME[s["deberta"]["label"]] for i, s in scores.items()},
    "jev": {i: OUTCOME[s["jev"]["label"]] for i, s in scores.items()},
    "jev-grade": grade,
}
ids = [r["id"] for r in sheet]
print(f"== E on run 013's set: {len(ids)} answers, gold {dict(Counter(gold[i] for i in ids))}")
right = {}
for m, p in pred.items():
    right[m] = {i: p[i] == gold[i] for i in ids}
    fc = sum(p[i] == "correct" and gold[i] != "correct" for i in ids)
    conf = Counter((gold[i], p[i]) for i in ids)
    print(f"  {m:10} accuracy {sum(right[m].values())}/{len(ids)}, false correct {fc}; "
          + ", ".join(f"{a}->{c} {k}" for (a, c), k in sorted(conf.items())))  # fmt: skip
for base in ("deberta", "jev"):
    b = sum(right["jev-grade"][i] and not right[base][i] for i in ids)
    c = sum(right[base][i] and not right["jev-grade"][i] for i in ids)
    print(
        f"  jev-grade vs {base}: right only jev-grade {b}, only {base} {c}, p = {mcnemar(b, c):.4f}"
    )
