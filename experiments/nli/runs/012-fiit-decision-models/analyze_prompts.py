# ruff: noqa: E501  (one-off analysis scripts and data strings)
"""Scores run 012 part 3 (prompts-jev-openrouter.jsonl). Read-only.

usage (from experiments/nli): python runs/012-fiit-decision-models/analyze_prompts.py
Kept = entailment (choice) or probability >= 0.5 (predicate). McNemar: exact, two-sided, against V0.
"""

import json
import statistics
from collections import defaultdict
from math import comb
from pathlib import Path

HERE = Path(__file__).parent


def answer(r: dict) -> tuple[bool | None, str | None]:
    """(kept, 3-way label or None)."""
    if r.get("status") != 200:
        return None, None
    a = r["body"]["answers"][0]
    if a["type"] == "predicate":
        return a["probability"] >= 0.5, None
    return a["choice"] == "entailment", a["choice"]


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
        json.loads(line) for line in open(HERE / "prompts-jev-openrouter.jsonl", encoding="utf-8")
    ]
    by: dict[str, dict[int, dict]] = defaultdict(dict)
    for r in rows:
        by[r["variant"]][r["i"]] = r
    variants = list(by)
    print(f"{len(rows)} requests, cost {sum(r.get('cost') or 0 for r in rows):.4f} $, "
          f"errors {sum(r.get('status') != 200 for r in rows)}")  # fmt: skip

    for part in ("dev", "test"):
        print(
            f"\n== {part}: correct kept (higher is better), wrong kept (lower), binary accuracy, 3-way accuracy"
        )
        base = None
        for v in variants:
            rs = [r for r in by[v].values() if r["part"] == part]
            good = [answer(r)[0] for r in rs if r["gold"] == "entailment"]
            bad = [answer(r)[0] for r in rs if r["gold"] != "entailment"]
            correct = [
                answer(r)[0] == (r["gold"] == "entailment")
                for r in sorted(rs, key=lambda r: r["i"])
            ]
            three = [answer(r)[1] == r["gold"] for r in rs if answer(r)[1]]
            if base is None:
                base = correct
            p = mcnemar(base, correct) if v != variants[0] else float("nan")
            print(
                f"  {v:24} correct kept {sum(g is True for g in good):3}/{len(good)}  wrong kept "
                f"{sum(b is True for b in bad):3}/{len(bad)}  binary {sum(correct)}/{len(correct)} "
                f"({sum(correct) / len(correct):.0%}), McNemar vs V0 p={p:.2f}"
                + (f"  3-way {sum(three)}/{len(three)}" if three else "")
            )

    print("\n== E3: changed number / version / identifier, still kept (lower is better)")
    for v in variants:
        kinds: dict[str, list[int]] = defaultdict(lambda: [0, 0])
        for r in by[v].values():
            if r["part"] == "E3" and (kept := answer(r)[0]) is not None:
                kinds[r["kind"]][0] += kept
                kinds[r["kind"]][1] += 1
        print(f"  {v:24} " + ", ".join(f"{k} {a}/{n}" for k, (a, n) in sorted(kinds.items())))

    print("\n== noise: V0 against V0 again (same request twice)")
    a, b = by["V0-baseline"], by["V0-baseline-again"]
    flips = [i for i in a if answer(a[i])[0] != answer(b[i])[0]]
    print(f"  kept/dropped changed in {len(flips)}/{len(a)} pairs")

    print("\n== hard probabilities (top >= 0.999), median latency, cost")
    for v in variants:
        rs = [r for r in by[v].values() if r.get("status") == 200]
        top = []
        for r in rs:
            x = r["body"]["answers"][0]
            top.append(
                x["probability"]
                if x["type"] == "predicate"
                else max(p["probability"] for p in x["probabilities"])
            )
        hard = sum(t >= 0.999 or t <= 0.001 for t in top)
        print(f"  {v:24} {hard}/{len(rs)} hard, median {statistics.median(r['seconds'] for r in rs):.2f}s, "
              f"{sum(r.get('cost') or 0 for r in by[v].values()):.4f} $")  # fmt: skip


if __name__ == "__main__":
    main()
