# ruff: noqa: E501  (one-off experiment scripts)
"""Run 013: scores B-E against the blind labels and applies the rules of PLAN.md. Read-only.

usage: <venv>/python analyze.py [b|c|d|e ...]
"""

import json
import sys
from collections import Counter

from common import OUT, mcnemar, read_jsonl
from sheets import LABELS_DIR, rid

MODELS = ("deberta", "jev")


def labels(task: str) -> dict[str, str]:
    path = LABELS_DIR / f"{task}.json"
    return json.loads(path.read_text(encoding="utf-8"))["labels"] if path.exists() else {}


def d() -> None:
    gold = labels("d")
    rows = read_jsonl(OUT / "d-scores.jsonl")
    print(
        f"== D self-check: {len(rows)} pairs, gold yes {sum(v == 'yes' for v in gold.values())}, no {sum(v == 'no' for v in gold.values())}"
    )
    weighted = {}
    for m in MODELS:
        fp = sum(r[m]["label"] == "entailment" and gold[r["id"]] == "no" for r in rows)
        fn = sum(r[m]["label"] != "entailment" and gold[r["id"]] == "yes" for r in rows)
        weighted[m] = 2 * fp + fn
        print(
            f"  {m:8}: pass {sum(r[m]['label'] == 'entailment' for r in rows)}/{len(rows)}, false pass {fp}, false fail {fn}, weighted {2 * fp + fn}, labels {dict(Counter(r[m]['label'] for r in rows))}"
        )
    ok = {
        m: [(r[m]["label"] == "entailment") == (gold[r["id"]] == "yes") for r in rows]
        for m in MODELS
    }
    b = sum(x and not y for x, y in zip(ok["jev"], ok["deberta"], strict=True))
    c = sum(y and not x for x, y in zip(ok["jev"], ok["deberta"], strict=True))
    print(f"  jev right & DeBERTa wrong {b}, the reverse {c}, McNemar p = {mcnemar(b, c):.4f}")
    # per question: production keeps a question only if main + every paraphrase pass
    by_claim: dict[str, list[dict]] = {}
    for r in rows:
        by_claim.setdefault(r["claim"], []).append(r)
    for m in MODELS:
        kept = sum(all(r[m]["label"] == "entailment" for r in rs) for rs in by_claim.values())
        print(f"  {m:8}: questions kept {kept}/{len(by_claim)} (all wordings pass)")
    print(
        f"  gold   : questions with all wordings 'yes' {sum(all(gold[r['id']] == 'yes' for r in rs) for rs in by_claim.values())}/{len(by_claim)}"
    )
    print(f"  weighted errors {weighted}; D follows E unless E's model has >= 2x the other's")


OUTCOME = {"entailment": "correct", "contradiction": "wrong", "neutral": "unclear"}


def e() -> None:
    gold = labels("e")
    rows = [r for r in read_jsonl(OUT / "e-scores.jsonl") if r["id"] in gold]
    print(
        f"== E L2 evaluation: {len(rows)} labelled answers, gold {dict(Counter(gold[r['id']] for r in rows))}"
    )
    right = {}
    for m in MODELS:
        pred = [OUTCOME[r[m]["label"]] for r in rows]
        right[m] = [p == gold[r["id"]] for p, r in zip(pred, rows, strict=True)]
        false_correct = sum(
            p == "correct" and gold[r["id"]] != "correct" for p, r in zip(pred, rows, strict=True)
        )
        conf = Counter((gold[r["id"]], p) for p, r in zip(pred, rows, strict=True))
        print(
            f"  {m:8}: accuracy {sum(right[m])}/{len(rows)} ({sum(right[m]) / len(rows):.0%}), false correct {false_correct}"
        )
        print(
            "           gold -> predicted: "
            + ", ".join(f"{a}->{b} {n}" for (a, b), n in sorted(conf.items()))
        )
        for sub in ("gemma4-26b-a4b-hpc", "qwen3.8-flash-next", "none", "gold"):
            idx = [i for i, r in enumerate(rows) if sub in (r["model"], r["mode"])]
            print(f"           {sub:20} {sum(right[m][i] for i in idx)}/{len(idx)}")
    b = sum(x and not y for x, y in zip(right["jev"], right["deberta"], strict=True))
    c = sum(y and not x for x, y in zip(right["jev"], right["deberta"], strict=True))
    print(f"  jev right & DeBERTa wrong {b}, the reverse {c}, McNemar p = {mcnemar(b, c):.4f}")


def b() -> None:
    gold = labels("k2")
    print(f"== B K2: labelled flagged pairs {len(gold)}: {dict(Counter(gold.values()))}")
    for m in MODELS:
        rows = read_jsonl(OUT / f"k2-{m}.jsonl")
        flagged = [r for r in rows if r["contradiction"]]
        verdict = Counter(gold.get(rid(r["claim"], r["fact"]), "?") for r in flagged)
        findings = read_jsonl(OUT / f"k2-{m}-findings.jsonl")
        subjects = sorted(f["subject"] for f in findings)
        print(
            f"  {m:8}: {len(rows)} pairs, {len(flagged)} flagged {dict(verdict)}; {len(findings)} findings"
        )
        print(
            f"           true findings found: is_connection_dropped {any(s.endswith('is_connection_dropped') for s in subjects)}, connect_timeout {any(s.endswith('connect_timeout') for s in subjects)}"
        )
        print(f"           findings: {subjects}")
    syn_gold = labels("k2syn")
    for m in MODELS:
        p = OUT / f"k2-syn-{m}.jsonl"
        if not p.exists():
            continue
        rows = [
            r
            for r in read_jsonl(p)
            if syn_gold.get(rid(r["claim"], r["fact"], r["fact_sentence"])) == "yes"
        ]
        hit = sum(
            r["a_to_b"]["label"] == "contradiction" or r["b_to_a"]["label"] == "contradiction"
            for r in rows
        )
        print(f"  synthetic {m:8}: contradiction found {hit}/{len(rows)}")


def c() -> None:
    gold = labels("k5a")
    print(f"== C K5a: labelled pairs {len(gold)}: {dict(Counter(gold.values()))}")
    for m in MODELS:
        rows = read_jsonl(OUT / f"k5a-{m}.jsonl")
        both = [r for r in rows if r["relation"] == "contradiction"]
        one = [r for r in rows if "contradiction" in (r["a_to_b"]["label"], r["b_to_a"]["label"])]
        lab = [r for r in rows if rid(r["a"], r["b"]) in gold]
        # textual relation: an extraction-made contradiction is a contradiction between the texts
        rel = {
            k: ("contradiction" if v.startswith("contradiction") else v) for k, v in gold.items()
        }
        rel_ok = sum(r["relation"] == rel[rid(r["a"], r["b"])] for r in lab)
        dup_gold = [r for r in lab if rel[rid(r["a"], r["b"])] == "duplicate"]
        dup_said = [r for r in lab if r["relation"] == "duplicate"]
        print(
            f"           duplicates: found {sum(r['relation'] == 'duplicate' for r in dup_gold)}/{len(dup_gold)} gold, "
            f"said duplicate {len(dup_said)} of which gold duplicate {sum(rel[rid(r['a'], r['b'])] == 'duplicate' for r in dup_said)}"
        )
        print(f"  {m:8}: {len(rows)} pairs, relations {dict(Counter(r['relation'] for r in rows))}")
        print(
            f"           both-way contradictions {len(both)} (gold: {dict(Counter(gold.get(rid(r['a'], r['b']), '?') for r in both))}), one-way or more {len(one)}"
        )
        print(f"           relation right on the labelled pairs {rel_ok}/{len(lab)}")
    syn_gold = labels("k5asyn")
    res = {}
    for m in MODELS:
        p = OUT / f"k5a-syn-{m}.jsonl"
        if not p.exists():
            continue
        rows = [r for r in read_jsonl(p) if syn_gold.get(rid(r["a"], r["b"], r["b_text"])) == "yes"]
        res[m] = {rid(r["a"], r["b"], r["b_text"]): r for r in rows}
        both = sum(r["a_to_b"]["label"] == r["b_to_a"]["label"] == "contradiction" for r in rows)
        one = sum("contradiction" in (r["a_to_b"]["label"], r["b_to_a"]["label"]) for r in rows)
        print(f"  synthetic {m:8}: both-way {both}/{len(rows)}, at least one way {one}/{len(rows)}")
    if len(res) == 2:
        caught = [
            k
            for k, r in res["jev"].items()
            if r["a_to_b"]["label"] == r["b_to_a"]["label"] == "contradiction"
        ]
        covered = sum(
            "contradiction"
            in (res["deberta"][k]["a_to_b"]["label"], res["deberta"][k]["b_to_a"]["label"])
            for k in caught
        )
        print(
            f"  cascade: DeBERTa one-way flag covers {covered}/{len(caught)} of jev's both-way synthetic contradictions"
        )


if __name__ == "__main__":
    for t in sys.argv[1:] or ["b", "c", "d", "e"]:
        {"b": b, "c": c, "d": d, "e": e}[t]()
