# ruff: noqa: E501  (one-off experiment scripts)
"""Run 013 D and E: score the L2 self-check pairs and the L2 answers with DeBERTa and jev.

D: premise "Q: <question or paraphrase> A: <writer's answer>", hypothesis the claim (core's
`tasks.l2.premise`, as `_self_check` builds it). E: premise "Q: <question> A: <model answer>",
hypothesis the claim (core's `evaluate_l2`). Writes out/d-scores.jsonl, out/e-scores.jsonl.

usage: <venv>/python de_l2.py d|e|repeat
"""

import random
import sys

from common import OUT, GpuNli, JevNli, read_jsonl, write_jsonl
from sheets import items, rid

from notinspec.nli import LABELS
from notinspec.tasks.l2 import premise


def sc(s) -> dict:
    return {k: getattr(s, k) for k in LABELS} | {"label": s.label}


def run(task: str, rows: list[dict]) -> None:
    pairs = [(r["premise"], r["claim"]) for r in rows]
    deb = GpuNli("float16").score(pairs)
    jev = JevNli(task).score(pairs)
    write_jsonl(OUT / f"{task}-scores.jsonl", [
        {**r, "deberta": sc(d), "jev": sc(j)} for r, d, j in zip(rows, deb, jev, strict=True)
    ])  # fmt: skip
    print(f"{task}: {len(rows)} scored")


def d() -> None:
    rows = [{"id": rid(r["premise"], r["hypothesis"]), "premise": r["premise"], "claim": r["hypothesis"]}
            for r in read_jsonl(OUT / "l2-selfcheck-pairs.jsonl")]  # fmt: skip
    run("d", rows)


def e() -> None:
    it = items()
    rows = {}
    for r in read_jsonl(OUT / "l2-answers.jsonl"):
        if r["error"] or not (r["content"] or "").strip():
            continue
        q = it[r["item"]]
        rows[rid(r["item"], r["model"], r["mode"])] = {
            "id": rid(r["item"], r["model"], r["mode"]), "item": r["item"], "model": r["model"], "mode": r["mode"],
            "premise": premise(q["question"], r["content"].strip()), "claim": q["claim"],
        }  # fmt: skip
    run("e", list(rows.values()))


def repeat() -> None:
    for task in ("d", "e"):
        rows = read_jsonl(OUT / f"{task}-scores.jsonl")
        sample = random.Random(f"20261203:{task}").sample(rows, min(100, len(rows)))
        again = JevNli(task, repeat=1).score([(r["premise"], r["claim"]) for r in sample])
        flips = sum(r["jev"]["label"] != s.label for r, s in zip(sample, again, strict=True))
        print(f"{task}: jev repeat {flips}/{len(sample)} labels changed")


if __name__ == "__main__":
    {"d": d, "e": e, "repeat": repeat}[sys.argv[1]]()
