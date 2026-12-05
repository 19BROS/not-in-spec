# ruff: noqa: E501  (one-off analysis scripts and data strings)
"""Scores run 012 (responses-*.jsonl) against the human labels and against DeBERTa wanli.

usage (from experiments/nli): python runs/012-fiit-decision-models/analyze.py
Read-only; prints the tables of summary.md.
"""

import json
import statistics
from collections import Counter
from pathlib import Path

HERE = Path(__file__).parent
LABELS = ("entailment", "neutral", "contradiction")
MODELS = ("decision-local", "jev-openrouter")


def load(model: str) -> list[dict]:
    rows = [json.loads(line) for line in open(HERE / f"responses-{model}.jsonl", encoding="utf-8")]
    for r in rows:
        answer = (r.get("body") or {}).get("answers", [{}])[0] if r.get("status") == 200 else {}
        r["label"] = answer.get("choice")
        r["probs"] = {p["value"]: p["probability"] for p in answer.get("probabilities", [])}
    return sorted(rows, key=lambda r: r["i"])


def grounding(rows: list[dict], key: str) -> str:
    """Kept = entailment. Correct claims kept, and wrong claims kept (human gold)."""
    good = [r for r in rows if r["gold"] == "entailment"]
    bad = [r for r in rows if r["gold"] != "entailment"]
    kept_good = sum(r[key] == "entailment" for r in good)
    kept_bad = sum(r[key] == "entailment" for r in bad)
    acc = sum(r[key] == r["gold"] for r in rows)
    gold_c = [r for r in rows if r["gold"] == "contradiction"]
    said_c = [r for r in rows if r[key] == "contradiction"]
    c_hit = sum(r["gold"] == "contradiction" for r in said_c)
    return (
        f"accuracy {acc}/{len(rows)} ({acc / len(rows):.0%}) | correct kept {kept_good}/{len(good)}"
        f" | wrong kept {kept_bad}/{len(bad)} | contradiction recall {c_hit}/{len(gold_c)},"
        f" precision {c_hit}/{len(said_c)}"
    )


def main() -> None:
    for model in MODELS:
        path = HERE / f"responses-{model}.jsonl"
        if not path.exists():
            continue
        rows = load(path.stem.removeprefix("responses-"))
        ok = [r for r in rows if r["label"]]
        errors = Counter((r.get("error") or "")[:80] for r in rows if not r["label"])
        human = [r for r in ok if r["set"] == "human"]
        ref = [r for r in ok if r["set"] == "reference"]
        repeat = [r for r in ok if r["set"] == "repeat"]
        wall = json.loads((HERE / f"wall-{model}.json").read_text())
        secs = sorted(r["seconds"] for r in ok)
        print(f"\n=== {model} ({ok[0]['body'].get('model')})")
        print(f"answers {len(ok)}/{len(rows)}; errors {dict(errors) or 'none'}")
        print(f"human  {model:>15}: {grounding(human, 'label')}")
        print(f"human  {'DeBERTa wanli':>15}: {grounding(human, 'wanli')}")
        agree = sum(r["label"] == r["wanli"] for r in ref)
        print(f"reference: same label as wanli {agree}/{len(ref)} ({agree / len(ref):.0%})")
        confusion = Counter((r["wanli"], r["label"]) for r in ref)
        print(
            "  wanli -> model: "
            + ", ".join(f"{a[:4]}->{b[:4]} {n}" for (a, b), n in sorted(confusion.items()))
        )
        first = {(r["premise"], r["hypothesis"]): r for r in ok if r["set"] == "human"}
        same = [first[(r["premise"], r["hypothesis"])] for r in repeat]
        flips = sum(a["label"] != b["label"] for a, b in zip(same, repeat, strict=True))
        drift = max(
            (
                abs(a["probs"].get(k, 0) - b["probs"].get(k, 0))
                for a, b in zip(same, repeat, strict=True)
                for k in LABELS
            ),
            default=0,
        )
        print(f"repeat: {flips}/{len(repeat)} labels changed, max probability change {drift:.4f}")
        hard = sum(max(r["probs"].values()) >= 0.999 for r in ok)
        print(f"probabilities: top >= 0.999 in {hard}/{len(ok)} answers")
        print(
            f"speed: median {statistics.median(secs):.2f}s, p95 {secs[int(len(secs) * 0.95)]:.2f}s per pair;"
            f" {wall['pairs'] / wall['seconds']:.1f} pairs/s with {wall['threads']} parallel requests"
        )
        print(f"cost: {sum(r.get('cost') or 0 for r in rows):.4f} $ for {len(rows)} requests")


if __name__ == "__main__":
    main()
