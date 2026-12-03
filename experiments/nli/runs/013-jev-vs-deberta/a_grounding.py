# ruff: noqa: E501  (one-off experiment scripts)
"""Run 013 A: grounding with jev, DeBERTa and their combinations, on the 223 human pairs.

No new jev calls: jev's answers are run 012's (part 1 V0 `choice`, part 3 `predicate`); DeBERTa
is fp16 on the GPU (out/deberta-pairs.jsonl from f_parity.py; E3 pairs scored here).
Primary rule (PLAN.md): AND vs jev alone. The rest is exploratory.
"""

import json

from common import OUT, RUN012, GpuNli, mcnemar, read_jsonl

from notinspec.nli import LABELS


def label(p: dict) -> str:
    return max(LABELS, key=lambda k: p[k])


jev_rows = [r for r in read_jsonl(RUN012 / "responses-jev-openrouter.jsonl") if r["set"] == "human"]
deb_rows = [r for r in read_jsonl(OUT / "deberta-pairs.jsonl") if r["set"] == "human"]
assert len(jev_rows) == len(deb_rows) == 223
rows = []
for j, d in zip(jev_rows, deb_rows, strict=True):
    assert (j["premise"], j["hypothesis"]) == (d["premise"], d["hypothesis"])
    a = j["body"]["answers"][0]
    # run 012 asked labels-human.csv (180) first, then labels-human-cross.csv (43): i >= 180
    rows.append({"gold": j["gold"], "cross": j["i"] >= 180, "jev": a["choice"], "deb": label(d["fp16"]),
                 "premise": j["premise"], "hypothesis": j["hypothesis"]})  # fmt: skip

STRATEGIES = {
    "DeBERTa": lambda r: r["deb"] == "entailment",
    "jev": lambda r: r["jev"] == "entailment",
    "jev AND DeBERTa (primary)": lambda r: r["jev"] == "entailment" and r["deb"] == "entailment",
    "jev unless DeBERTa contradiction": lambda r: (
        r["jev"] == "entailment" and r["deb"] != "contradiction"
    ),
    "jev OR DeBERTa": lambda r: r["jev"] == "entailment" or r["deb"] == "entailment",
}


def table(rows: list[dict], keep) -> str:
    good = [r for r in rows if r["gold"] == "entailment"]
    bad = [r for r in rows if r["gold"] != "entailment"]
    own = [r for r in bad if not r["cross"]]
    other = [r for r in bad if r["cross"]]
    return (f"correct kept {sum(map(keep, good))}/{len(good)} | wrong kept {sum(map(keep, bad))}/{len(bad)}"
            f" (own section {sum(map(keep, own))}/{len(own)}, other {sum(map(keep, other))}/{len(other)})")  # fmt: skip


print("== A: 223 human pairs (local-block premise)")
for name, keep in STRATEGIES.items():
    print(f"{name:34} {table(rows, keep)}")

jev_k, and_k = STRATEGIES["jev"], STRATEGIES["jev AND DeBERTa (primary)"]
bad = [r for r in rows if r["gold"] != "entailment"]
good = [r for r in rows if r["gold"] == "entailment"]
b = sum(jev_k(r) and not and_k(r) for r in bad)
lost = sum(jev_k(r) and not and_k(r) for r in good)
p = mcnemar(b, 0)
print(
    f"\nPRIMARY AND vs jev: wrong claims dropped additionally {b}, p = {p:.4f}; correct claims lost {lost} (rule: p < 0.05 and lost <= 2)"
)
print("  -> ADOPT AND" if p < 0.05 and lost <= 2 else "  -> keep jev alone")
print("  wrong claims AND drops (gold | jev | DeBERTa | claim):")
for r in bad:
    if jev_k(r) and not and_k(r):
        print(
            f"    {r['gold'][:4]} {r['jev'][:4]} {r['deb'][:4]} cross={r['cross']!s:5} {r['hypothesis'][:100]}"
        )
print("  correct claims AND loses:")
for r in good:
    if jev_k(r) and not and_k(r):
        print(f"    {r['deb'][:4]} {r['hypothesis'][:110]}")

# exploratory: predicate thresholds, chosen on dev, reported on test (run 012 part 3)
prompts = read_jsonl(RUN012 / "prompts-jev-openrouter.jsonl")
pred = {(r["part"], r["premise"], r["hypothesis"]): r["body"]["answers"][0]["probability"]
        for r in prompts if r["variant"] == "V3-predicate" and r.get("status") == 200}  # fmt: skip
v0 = {(r["part"], r["premise"], r["hypothesis"]): r["body"]["answers"][0]["choice"]
      for r in prompts if r["variant"] == "V0-baseline" and r.get("status") == 200}  # fmt: skip
deb_of = {(r["premise"], r["hypothesis"]): r["deb"] for r in rows}
split = json.loads((RUN012 / "prompts-split.json").read_text(encoding="utf-8"))
e3 = [s for s in split if s["part"] == "E3"]
nli = GpuNli("float16")
for s, sc in zip(e3, nli.score([(s["premise"], s["hypothesis"]) for s in e3]), strict=True):
    deb_of[(s["premise"], s["hypothesis"])] = sc.label


def errs(part: str, keep) -> tuple[int, int, int, int]:
    items = [s for s in split if s["part"] == part]
    g = [s for s in items if s["gold"] == "entailment"]
    w = [s for s in items if s["gold"] != "entailment"]
    return sum(map(keep, g)), len(g), sum(map(keep, w)), len(w)


print("\n== exploratory: predicate thresholds (objective on dev: 2 x wrong kept + correct lost)")
best = None
for t in (0.5, 0.6, 0.7, 0.8, 0.9, 0.95):
    kg, ng, kw, nw = errs("dev", lambda s, t=t: pred[("dev", s["premise"], s["hypothesis"])] >= t)
    cost = 2 * kw + (ng - kg)
    print(f"  dev  >= {t}: correct kept {kg}/{ng}, wrong kept {kw}/{nw}, objective {cost}")
    if best is None or cost < best[0]:
        best = (cost, t)
t = best[1]
for name, keep in {
    f"predicate >= {t} (chosen on dev)": lambda s: (
        pred[(s["part"], s["premise"], s["hypothesis"])] >= t
    ),
    "V0 choice": lambda s: v0[(s["part"], s["premise"], s["hypothesis"])] == "entailment",
    "V0 choice AND DeBERTa": lambda s: (
        v0[(s["part"], s["premise"], s["hypothesis"])] == "entailment"
        and deb_of[(s["premise"], s["hypothesis"])] == "entailment"
    ),
    f"predicate >= {t} AND DeBERTa": lambda s: (
        pred[(s["part"], s["premise"], s["hypothesis"])] >= t
        and deb_of[(s["premise"], s["hypothesis"])] == "entailment"
    ),
    "DeBERTa": lambda s: deb_of[(s["premise"], s["hypothesis"])] == "entailment",
}.items():
    kg, ng, kw, nw = errs("test", keep)
    e3k = sum(map(keep, e3))
    print(
        f"  test {name:34}: correct kept {kg}/{ng}, wrong kept {kw}/{nw} | E3 swaps kept {e3k}/{len(e3)}"
    )
