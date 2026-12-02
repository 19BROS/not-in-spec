# ruff: noqa: E501  (one-off analysis scripts and data strings)
"""Scores run 012 part 2 (beyond-*.jsonl, beyond-deberta.jsonl). Read-only.

usage (from experiments/nli): python runs/012-fiit-decision-models/analyze_beyond.py
"""

import csv
import json
import statistics
import sys
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))
from run import human_pairs  # noqa: E402

NLI = HERE.parent.parent
MODELS = ("decision-local", "jev-openrouter")
csv.field_size_limit(10**9)


def rows(name: str) -> list[dict]:
    path = HERE / name
    return [json.loads(line) for line in open(path, encoding="utf-8")] if path.exists() else []


def choice(r: dict) -> str | None:
    answers = (r.get("body") or {}).get("answers") or []
    return answers[0].get("choice") if answers and r.get("status") == 200 else None


def stats(items: list[tuple[str, str | None]]) -> str:
    """items: (gold, label). Kept = entailment."""
    items = [(g, label) for g, label in items if label]
    good = [label for g, label in items if g == "entailment"]
    bad = [label for g, label in items if g != "entailment"]
    acc = sum(g == label for g, label in items)
    return (
        f"acc {acc}/{len(items)} ({acc / len(items):.0%}), correct kept "
        f"{good.count('entailment')}/{len(good)}, wrong kept {bad.count('entailment')}/{len(bad)}"
    )


def main() -> None:
    deberta = rows("beyond-deberta.jsonl")
    cross_pairs = {(p["premise"], p["hypothesis"]) for p in human_pairs() if p["cross"]}
    part1 = {
        m: {
            (r["premise"], r["hypothesis"]): r
            for r in rows(f"responses-{m}.jsonl")
            if r["set"] == "human"
        }
        for m in MODELS
    }
    window = {}
    f = NLI / "runs/006-realistic-negatives/results"
    f = (
        f
        / "MoritzLaurer__DeBERTa-v3-large-mnli-fever-anli-ling-wanli__ctx-breadcrumb__prem-window.csv"
    )
    for r in csv.DictReader(open(f, encoding="utf-8")):
        if r["window_size"] == "400":
            window[(r["section"], r["hypothesis"])] = r["label"]

    print(
        "== E1: whole section as premise (223 human pairs; 'local block' = the core's premise, part 1)"
    )
    d1 = [r for r in deberta if r["exp"] == "E1"]
    print(
        f"  {'DeBERTa section (cut at 512)':32} {stats([(r['gold'], r['label']) for r in d1])}, {sum(r['truncated'] for r in d1)} cut"
    )
    for m in MODELS:
        e1 = [r for r in rows(f"beyond-{m}.jsonl") if r["exp"] == "E1"]
        print(f"  {m + ' section':32} {stats([(r['gold'], choice(r)) for r in e1])}")
        print(
            f"  {m + ' local block':32} {stats([(r['gold'], choice(r) if 'body' in r else None) for r in part1[m].values()])}"
        )
        w = [(r["gold"], window.get((r["section"], r["hypothesis"]))) for r in e1]
    print(f"  {'DeBERTa window-400 (run 006)':32} {stats(w)}")
    print(
        f"  {'DeBERTa local block':32} {stats([(r['gold'], r['wanli']) for r in part1[MODELS[0]].values()])}"
    )
    for m in MODELS:
        e1 = [r for r in rows(f"beyond-{m}.jsonl") if r["exp"] == "E1"]
        cross = [r for r in e1 if r["cross"]]
        print(f"  {m}: other-section claims kept {sum(choice(r) == 'entailment' for r in cross)}/{len(cross)}"
              f" (local block: {sum(choice(r2) == 'entailment' for r2 in part1[m].values() if (r2['premise'], r2['hypothesis']) in cross_pairs)})")  # fmt: skip
    print(
        f"  DeBERTa section: other-section claims kept {sum(r['label'] == 'entailment' for r in d1 if r['cross'])}"
    )

    print("\n== E1b: all six sections as premise (180 own-section pairs) vs E1 on the same pairs")
    for m in MODELS:
        b = rows(f"beyond-{m}.jsonl")
        e1b = [r for r in b if r["exp"] == "E1b"]
        e1 = [r for r in b if r["exp"] == "E1" and not r["cross"]]
        secs = [r["seconds"] for r in e1b if r.get("seconds")]
        print(
            f"  {m:16} all sections {stats([(r['gold'], choice(r)) for r in e1b])}; median {statistics.median(secs):.2f}s"
        )
        print(f"  {m:16} own section  {stats([(r['gold'], choice(r)) for r in e1])}")

    print(
        "\n== E2: all claims of a section in one request (6 requests for 180 claims) vs E1 one by one"
    )
    for m in MODELS:
        b = rows(f"beyond-{m}.jsonl")
        single = {
            (r["section"], r["hypothesis"]): choice(r)
            for r in b
            if r["exp"] == "E1" and not r["cross"]
        }
        items, same, total, secs = [], 0, 0, []
        for r in (r for r in b if r["exp"] == "E2"):
            answers = {
                a.get("name"): a.get("choice") for a in (r.get("body") or {}).get("answers", [])
            }
            secs.append(r.get("seconds") or 0)
            for i, c in enumerate(r["claims"]):
                label = answers.get(f"q{i}")
                items.append((c["gold"], label))
                total += 1
                same += label == single.get((r["section"], c["hypothesis"]))
        print(
            f"  {m:16} {stats(items)}; same label as one by one {same}/{total};"
            f" {sum(secs):.1f}s for 6 requests ({total / sum(secs):.1f} claims/s, one request at a time)"
        )

    print(
        "\n== E3: a correct claim with one number / version / identifier changed (must not be entailment)"
    )
    d3 = [r for r in deberta if r["exp"] == "E3"]
    table: dict[str, dict[str, list[int]]] = defaultdict(lambda: defaultdict(lambda: [0, 0]))
    for r in d3:
        table["DeBERTa"][r["kind"]][0] += r["label"] == "entailment"
        table["DeBERTa"][r["kind"]][1] += 1
    for m in MODELS:
        for r in (r for r in rows(f"beyond-{m}.jsonl") if r["exp"] == "E3"):
            if label := choice(r):
                table[m][r["kind"]][0] += label == "entailment"
                table[m][r["kind"]][1] += 1
    for name, kinds in table.items():
        fooled = sum(v[0] for v in kinds.values())
        n = sum(v[1] for v in kinds.values())
        print(
            f"  {name:16} still entailment: {fooled}/{n} | "
            + ", ".join(f"{k} {v[0]}/{v[1]}" for k, v in sorted(kinds.items()))
        )

    print("\n== E4: the 9 sample pairs in Slovak (3 entailment, 3 neutral, 3 contradiction)")
    d4 = [r for r in deberta if r["exp"] == "E4"]
    print(
        f"  {'DeBERTa':16} {sum(r['label'] == r['gold'] for r in d4)}/9: {[r['label'][:4] for r in d4]}"
    )
    for m in MODELS:
        e4 = [r for r in rows(f"beyond-{m}.jsonl") if r["exp"] == "E4"]
        print(
            f"  {m:16} {sum(choice(r) == r['gold'] for r in e4)}/9: {[(choice(r) or '-')[:4] for r in e4]}"
        )

    for m in MODELS:
        b = rows(f"beyond-{m}.jsonl")
        errors = [r.get("error", "")[:80] for r in b if r.get("status") != 200]
        print(
            f"\n{m}: {len(b)} requests, errors {len(errors)} {errors[:2]}, cost {sum(r.get('cost') or 0 for r in b):.4f} $"
        )


if __name__ == "__main__":
    main()
