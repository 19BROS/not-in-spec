# ruff: noqa: E501  (one-off experiment scripts)
"""Run 014 D and E: score the L2 self-check pairs and the L2 answers with each NLI model.

D: premise "Q: <wording> A: <writer's answer>", hypothesis the claim (as core's `_self_check`).
E: premise "Q: <question> A: <model answer>", hypothesis the claim (as core's `evaluate_l2`).

usage: <venv>/python de.py d|e MODEL...      MODEL: deberta, jev, or a Hugging Face ID
       <venv>/python de.py repeat             jev again on 200 answers of E (repeat = 1)
Writes out/<d|e>-<model>.jsonl: id + scores.
"""

import random
import sys

from common import OUT, read_jsonl, write_jsonl
from k2 import model, sc, slug
from sheets import d_rows, e_rows


def run(task: str, names: list[str]) -> None:
    rows = d_rows() if task == "d" else e_rows()
    pairs = [(r["premise"], r["claim"]) for r in rows]
    for name in names:
        path = OUT / f"{task}-{slug(name)}.jsonl"
        if path.exists():
            continue
        if name == "jev-grade":  # amendment 1: E's own question, not NLI (label kept in NLI terms)
            from common import JevGrade

            assert task == "e"
            grades = JevGrade("e-grade").grade(
                [(r["question"], r["answer"], r["claim"]) for r in rows]
            )
            as_nli = {"correct": "entailment", "wrong": "contradiction", "unclear": "neutral"}
            write_jsonl(
                path,
                [
                    {"id": r["id"], "grade": g, "label": as_nli[g]}
                    for r, g in zip(rows, grades, strict=True)
                ],
            )
            print(f"{task} {name}: {len(rows)} graded", flush=True)
            continue
        s = model(name, task).score(pairs)
        write_jsonl(path, [{"id": r["id"], **sc(x)} for r, x in zip(rows, s, strict=True)])
        print(f"{task} {name}: {len(rows)} scored", flush=True)


def repeat() -> None:
    rows = e_rows()
    first = {r["id"]: r["label"] for r in read_jsonl(OUT / "e-jev.jsonl")}
    sample = random.Random("20261203:e").sample(rows, min(200, len(rows)))
    from common import JevGrade, JevNli

    again = JevNli("e", repeat=1).score([(r["premise"], r["claim"]) for r in sample])
    flips = sum(first[r["id"]] != s.label for r, s in zip(sample, again, strict=True))
    print(f"E: jev repeat {flips}/{len(sample)} labels changed")
    first = {r["id"]: r["grade"] for r in read_jsonl(OUT / "e-jev-grade.jsonl")}
    again_g = JevGrade("e-grade", repeat=1).grade(
        [(r["question"], r["answer"], r["claim"]) for r in sample]
    )
    flips = sum(first[r["id"]] != g for r, g in zip(sample, again_g, strict=True))
    print(f"E: jev-grade repeat {flips}/{len(sample)} grades changed")


if __name__ == "__main__":
    stage, *args = sys.argv[1:]
    if stage == "repeat":
        repeat()
    else:
        run(stage, args)
