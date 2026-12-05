# ruff: noqa: E501  (one-off analysis script)
"""Scores run 016 (responses-jev-openrouter.jsonl) against run 012's V0 and run 015's S table. Read-only.

usage (from experiments/nli): python runs/016-jev-native-grounding/analyze.py
Kept = the claim stays grounded. Thresholds as fixed before the run (run.py docstring).
"""

import json
import statistics
from collections import Counter, defaultdict
from collections.abc import Callable
from math import comb
from pathlib import Path

HERE = Path(__file__).parent
R012 = HERE.parent / "012-fiit-decision-models" / "prompts-jev-openrouter.jsonl"
R015 = HERE.parent / "015-decision-questions" / "responses-jev-openrouter.jsonl"


def mcnemar(a: list[bool], b: list[bool]) -> float:
    only_a = sum(x and not y for x, y in zip(a, b, strict=True))
    only_b = sum(y and not x for x, y in zip(a, b, strict=True))
    n = only_a + only_b
    if n == 0:
        return 1.0
    k = min(only_a, only_b)
    return min(1.0, 2 * sum(comb(n, i) for i in range(k + 1)) / 2**n)


def main() -> None:
    rows = [
        json.loads(line) for line in open(HERE / "responses-jev-openrouter.jsonl", encoding="utf-8")
    ]
    meta: dict[int, dict] = {}
    ans: dict[str, dict[int, dict]] = defaultdict(dict)  # form -> item -> answers
    for r in rows:
        for it in r["items"]:
            meta[it["i"]] = it
        if r.get("status") != 200:
            continue
        a = r["body"]["answers"]
        if r["form"] == "M":
            for i in r["ids"]:
                ans["M"][i] = {"stated": a[f"c{i}"]}
        else:
            ans[r["form"]][r["ids"][0]] = a

    print(
        f"{len(rows)} requests, {sum(r.get('cost') or 0 for r in rows):.4f} $, errors {sum(r.get('status') != 200 for r in rows)}"
    )
    for form in ("B", "P", "PC", "M"):
        rs = [r for r in rows if r["form"] == form and r.get("status") == 200]
        if rs:
            n = sum(len(r["ids"]) for r in rs)
            print(f"  {form}: {len(rs)} requests for {n} claims, {sum(r['cost'] for r in rs):.4f} $ "
                  f"({sum(r['cost'] for r in rs) / n * 1000:.3f} $ per 1000 claims), median {statistics.median(r['seconds'] for r in rs):.2f} s per request")  # fmt: skip

    rules: dict[str, tuple[str, Callable[[dict], bool]]] = {}
    v0 = {}
    for line in open(R012, encoding="utf-8"):
        r = json.loads(line)
        if r["variant"] == "V0-baseline" and r.get("status") == 200:
            v0[r["i"]] = {"v0": r["body"]["answers"][0]["choice"]}
    ans["012"] = v0
    s015 = {}
    for line in open(R015, encoding="utf-8"):
        r = json.loads(line)
        if r["form"] == "S" and r.get("status") == 200:
            s015[r["i"]] = r["body"]["answers"]
    ans["015"] = s015

    def t015(a: dict) -> bool:
        return (
            a["supported"]["noul"] >= 0.7
            and a["contradicted"]["noul"] <= 0.3
            and a["same_subject"]["noul"] >= 0.7
        )

    rules["012 V0: local block, 3-way choice"] = ("012", lambda a: a["v0"] == "entailment")
    rules["015 S truth table"] = ("015", t015)
    for form, where in (("B", "local block"), ("P", "whole section"), ("PC", "section + citation")):
        rules[f"{form} stated >= 0.7 ({where})"] = (form, lambda a: a["stated"]["noul"] >= 0.7)
        rules[f"{form} stated >= 0.5"] = (form, lambda a: a["stated"]["noul"] >= 0.5)
        rules[f"{form} table: stated >= 0.7, extra_detail <= 0.3"] = (
            form, lambda a: a["stated"]["noul"] >= 0.7 and a["extra_detail"]["noul"] <= 0.3)  # fmt: skip
    rules["PC stated_citation >= 0.7"] = ("PC", lambda a: a["stated_citation"]["noul"] >= 0.7)
    rules["M stated >= 0.7 (all claims of a section in one request)"] = (
        "M",
        lambda a: a["stated"]["noul"] >= 0.7,
    )
    rules["M stated >= 0.5"] = ("M", lambda a: a["stated"]["noul"] >= 0.5)

    truth = {i: m["gold"] == "entailment" for i, m in meta.items() if m["part"] != "E3"}
    base = {
        i: rules["012 V0: local block, 3-way choice"][1](ans["012"][i])
        for i in truth
        if i in ans["012"]
    }
    print(
        "\ncorrect kept (higher is better) / wrong kept own section / wrong kept other section (cross) | dev and test wrong kept | E3 kept identifier, number, version | McNemar vs 012 V0 (223 pairs)"
    )
    for label, (form, rule) in rules.items():
        got = {i: rule(a) for i, a in ans[form].items()}
        c = Counter()
        for i, k in got.items():
            m = meta[i]
            if m["part"] == "E3":
                c[f"e3 {m['kind']}"] += k
                c[f"e3n {m['kind']}"] += 1
                continue
            key = "good" if m["gold"] == "entailment" else ("cross" if m["cross"] else "own")
            c[key] += k
            c[key + "_n"] += 1
            if m["gold"] != "entailment":
                c[m["part"]] += k
        ids = sorted(i for i in truth if i in got and i in base)
        p = mcnemar([base[i] == truth[i] for i in ids], [got[i] == truth[i] for i in ids])
        print(f"  {c['good']:2}/{c['good_n']} {c['own']:2}/{c['own_n']} {c['cross']:2}/{c['cross_n']} | dev {c['dev']:2} test {c['test']:2} | "
              f"{c['e3 identifier']}/{c['e3n identifier']}, {c['e3 number']}/{c['e3n number']}, {c['e3 version']}/{c['e3n version']} | p={p:.2f}  {label}")  # fmt: skip

    print("\nP vs M: same item, |stated difference|")
    ids = sorted(set(ans["P"]) & set(ans["M"]))
    if ids:
        d = [abs(ans["P"][i]["stated"]["noul"] - ans["M"][i]["stated"]["noul"]) for i in ids]
        flips = sum(
            (ans["P"][i]["stated"]["noul"] >= 0.7) != (ans["M"][i]["stated"]["noul"] >= 0.7)
            for i in ids
        )
        print(
            f"  mean {statistics.mean(d):.3f}, max {max(d):.2f}, decision at 0.7 differs on {flips}/{len(ids)}"
        )

    print("\nWrong claims kept by P table (read one by one)")
    for i, a in sorted(ans["P"].items()):
        m = meta[i]
        if (
            m["part"] != "E3"
            and m["gold"] != "entailment"
            and a["stated"]["noul"] >= 0.7
            and a["extra_detail"]["noul"] <= 0.3
        ):
            print(
                f"  [{m['part']}{' cross' if m['cross'] else ''}] stated {a['stated']['noul']:.2f} extra {a['extra_detail']['noul']:.2f} | {m['section']} | {m['hypothesis'][:150]}"
            )
    print("\nCorrect claims dropped by P table")
    for i, a in sorted(ans["P"].items()):
        m = meta[i]
        if (
            m["part"] != "E3"
            and m["gold"] == "entailment"
            and not (a["stated"]["noul"] >= 0.7 and a["extra_detail"]["noul"] <= 0.3)
        ):
            print(
                f"  [{m['part']}] stated {a['stated']['noul']:.2f} extra {a['extra_detail']['noul']:.2f} | {m['section']} | {m['hypothesis'][:150]}"
            )


if __name__ == "__main__":
    main()
