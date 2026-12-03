# ruff: noqa: E501  (one-off experiment scripts)
"""Run 014: scores B, D and E against the blind labels and applies the rules of PLAN.md. Read-only.

usage: <venv>/python analyze.py [b|d|e ...] [--models deberta,jev,...]
"""

import json
import random
import sys
from collections import Counter

from common import OUT, PROJECTS, mcnemar, read_jsonl
from k2 import slug
from sheets import LABELS_DIR, d_rows, e_rows, rid

MODELS = ["deberta", "jev"]


def labels(task: str) -> dict[str, str]:
    path = LABELS_DIR / f"{task}.json"
    return json.loads(path.read_text(encoding="utf-8"))["labels"] if path.exists() else {}


def b() -> None:
    gold, syn_gold = labels("k2") | labels("k2extra"), labels("k2syn")
    print(
        f"== B K2: labelled pairs {len(gold)} {dict(Counter(gold.values()))}; synthetic {dict(Counter(syn_gold.values()))}"
    )
    res = {}
    for m in MODELS:
        rows = [r for p in PROJECTS for r in read_jsonl(OUT / f"k2-{p}-{slug(m)}.jsonl")]
        syn = [
            r
            for r in read_jsonl(OUT / f"k2-syn-{slug(m)}.jsonl")
            if syn_gold.get(rid(r["claim"], r["fact"], r["fact_sentence"])) == "yes"
        ]
        syn_hit = sum(
            "contradiction" in (r["claim_to_fact"]["label"], r["fact_to_claim"]["label"])
            for r in syn
        )
        for variant, flag in (
            (m, lambda r: r["contradiction"]),
            (f"{m} + code", lambda r: r["contradiction"] or bool(r["narrower"])),
        ):
            flagged = [r for r in rows if flag(r)]
            v = Counter(gold.get(rid(r["claim"], r["fact"]), "unlabelled") for r in flagged)
            res[variant] = (v.get("yes", 0), v.get("no", 0), syn_hit)
            print(
                f"  {variant:16}: {len(rows)} pairs, flagged {len(flagged)} {dict(v)}; synthetic {syn_hit}/{len(syn)}"
            )
    code = [r for p in PROJECTS for r in read_jsonl(OUT / f"k2-{p}-deberta.jsonl") if r["narrower"]]
    print(
        f"  code check alone: {len(code)} pairs {dict(Counter(gold.get(rid(r['claim'], r['fact']), 'unlabelled') for r in code))}"
    )
    jy, jn, js = res["jev + code"]
    dy, dn, ds = res["deberta"]
    ok = jy >= dy and js >= ds - 1 and jn <= dn
    print(
        f"  RULE jev + code vs DeBERTa: true {jy} vs {dy}, synthetic {js} vs {ds}, false {jn} vs {dn} -> {'CONFIRMED' if ok else 'NOT confirmed'}"
    )


def d() -> None:
    gold = labels("d")
    rows = d_rows()
    rows = [r for r in rows if r["id"] in gold]
    print(
        f"== D self-check: {len(rows)} labelled pairs, {dict(Counter(gold[r['id']] for r in rows))}"
    )
    pred = {
        m: {x["id"]: x["label"] for x in read_jsonl(OUT / f"d-{slug(m)}.jsonl")} for m in MODELS
    }
    w = {}
    for m in MODELS:
        fp = sum(pred[m][r["id"]] == "entailment" and gold[r["id"]] == "no" for r in rows)
        fn = sum(pred[m][r["id"]] != "entailment" and gold[r["id"]] == "yes" for r in rows)
        w[m] = 2 * fp + fn
        per = {
            p: sum(
                (pred[m][r["id"]] == "entailment") == (gold[r["id"]] == "yes")
                for r in rows
                if r["project"] == p
            )
            for p in PROJECTS
        }
        print(
            f"  {m:28}: false pass {fp}, false fail {fn}, weighted {2 * fp + fn}; right per project {per}"
        )
    for a in MODELS[1:]:
        ok = {
            m: [(pred[m][r["id"]] == "entailment") == (gold[r["id"]] == "yes") for r in rows]
            for m in ("deberta", a)
        }
        bb = sum(x and not y for x, y in zip(ok[a], ok["deberta"], strict=True))
        cc = sum(y and not x for x, y in zip(ok[a], ok["deberta"], strict=True))
        print(
            f"  {a} vs DeBERTa: right only {a} {bb}, only DeBERTa {cc}, p = {mcnemar(bb, cc):.4f}"
        )
    print(f"  weighted {w}")
    for a in MODELS[1:]:
        for g, what in (("no", "false pass"), ("yes", "false fail")):
            sub = [r for r in rows if gold[r["id"]] == g]
            err = {
                m: [(pred[m][r["id"]] == "entailment") != (g == "yes") for r in sub]
                for m in ("deberta", a)
            }
            bb = sum(x and not y for x, y in zip(err[a], err["deberta"], strict=True))
            cc = sum(y and not x for x, y in zip(err[a], err["deberta"], strict=True))
            print(
                f"  {a} vs DeBERTa, {what} (of {len(sub)}): only {a} {bb}, only DeBERTa {cc}, p = {mcnemar(bb, cc):.4f}"
            )


OUTCOME = {"entailment": "correct", "contradiction": "wrong", "neutral": "unclear"}


def e() -> None:
    gold = labels("e")
    rows = [r for r in e_rows() if r["id"] in gold]
    print(
        f"== E L2 evaluation: {len(rows)} labelled answers, {len({r['item'] for r in rows})} questions, gold {dict(Counter(gold[r['id']] for r in rows))}"
    )
    pred = {
        m: {x["id"]: OUTCOME[x["label"]] for x in read_jsonl(OUT / f"e-{slug(m)}.jsonl")}
        for m in MODELS
    }
    right = {}
    for m in MODELS:
        right[m] = {r["id"]: pred[m][r["id"]] == gold[r["id"]] for r in rows}
        fc = sum(pred[m][r["id"]] == "correct" and gold[r["id"]] != "correct" for r in rows)
        conf = Counter((gold[r["id"]], pred[m][r["id"]]) for r in rows)
        n = sum(right[m].values())
        print(f"  {m:28}: accuracy {n}/{len(rows)} ({n / len(rows):.1%}), false correct {fc}")
        print(
            "      gold -> predicted: "
            + ", ".join(f"{a}->{c} {k}" for (a, c), k in sorted(conf.items()))
        )
        for key in ("project", "model", "mode"):
            groups = sorted({r[key] for r in rows})
            print(
                f"      by {key}: "
                + ", ".join(
                    f"{g} {sum(right[m][r['id']] for r in rows if r[key] == g)}/{sum(r[key] == g for r in rows)}"
                    for g in groups
                )
            )
    for a in MODELS[1:]:
        bb = sum(right[a][i] and not right["deberta"][i] for i in right[a])
        cc = sum(right["deberta"][i] and not right[a][i] for i in right[a])
        # item-level bootstrap of the accuracy difference (answers of one question move together)
        by_item: dict[str, list[str]] = {}
        for r in rows:
            by_item.setdefault(r["item"], []).append(r["id"])
        keys, rnd, diffs = list(by_item), random.Random(20261203), []
        for _ in range(2000):
            ids = [i for k in (rnd.choice(keys) for _ in keys) for i in by_item[k]]
            diffs.append(sum(right[a][i] - right["deberta"][i] for i in ids) / len(ids))
        diffs.sort()
        print(f"  {a} vs DeBERTa: right only {a} {bb}, only DeBERTa {cc}, McNemar p = {mcnemar(bb, cc):.4f}, "
              f"difference {(bb - cc) / len(rows):+.1%} (item bootstrap 95 % {diffs[50]:+.1%} .. {diffs[1949]:+.1%})")  # fmt: skip


if __name__ == "__main__":
    args = sys.argv[1:]
    if "--models" in args:
        i = args.index("--models")
        MODELS[:] = args[i + 1].split(",")
        args = args[:i] + args[i + 2 :]
    for t in args or ["b", "d", "e"]:
        {"b": b, "d": d, "e": e}[t]()
