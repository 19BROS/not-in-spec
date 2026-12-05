# ruff: noqa: E501  (one-off experiment script)
"""Run 017: score G (two noul questions, table at 0.7) against A2 (run 014 amendment 2) and apply the
rule in run.py's docstring. usage: uv run python experiments/nli/runs/017-jev-grade-noul/analyze.py
"""

import json
import math
from collections import Counter
from pathlib import Path

HERE = Path(__file__).parent
R13 = HERE.parent / "013-jev-vs-deberta"
R14 = HERE.parent / "014-larger-eval"
OUTCOME = {"entailment": "correct", "contradiction": "wrong", "neutral": "unclear"}


def jl(path: Path) -> list[dict]:
    return [json.loads(x) for x in path.open(encoding="utf-8")]


def gold(run: Path) -> dict[str, str]:
    return json.loads((run / "labels/e.json").read_text(encoding="utf-8"))["labels"]


def mcnemar(b: int, c: int) -> float:
    n = b + c
    if n == 0:
        return 1.0
    return min(1.0, 2 * sum(math.comb(n, i) for i in range(min(b, c) + 1)) / 2**n)


def table(fact: float, contra: float, t: float) -> str:
    if fact >= t:
        return "correct"
    if contra >= t:
        return "wrong"
    return "unclear"


answers: dict[tuple[str, int], dict[str, tuple[float, float]]] = {}
cost, seconds, errors = 0.0, [], 0
for r in jl(HERE / "responses-jev-openrouter.jsonl"):
    cost += r.get("cost") or 0
    if r["status"] != 200:
        errors += 1
        continue
    seconds.append(r["seconds"])
    a = r["body"]["answers"]
    answers.setdefault((r["set"], r["repeat"]), {})[r["id"]] = (
        a["gives_fact"]["noul"],
        a["contradicts"]["noul"],
    )
seconds.sort()
print(
    f"requests ok {len(seconds)}, failed attempts {errors}, cost {cost:.4f} $, median {seconds[len(seconds) // 2]:.2f} s, p95 {seconds[int(len(seconds) * 0.95)]:.2f} s"
)
models = {
    r["body"]["model"] for r in jl(HERE / "responses-jev-openrouter.jsonl") if r["status"] == 200
}
print("answered by", models)

# baselines
g14, g13 = gold(R14), gold(R13)
jg14 = {r["id"]: r["grade"] for r in jl(R14 / "out/e-jev-grade.jsonl")}
jn14 = {r["id"]: OUTCOME[r["label"]] for r in jl(R14 / "out/e-jev.jsonl")}
xx14 = {
    r["id"]: OUTCOME[r["label"]] for r in jl(R14 / "out/e-microsoft__deberta-v2-xxlarge-mnli.jsonl")
}
wa14 = {r["id"]: OUTCOME[r["label"]] for r in jl(R14 / "out/e-deberta.jsonl")}
jg13 = {r["id"]: r["grade"] for r in jl(R14 / "out/e013-jev-grade.jsonl")}
s13 = {r["id"]: r for r in jl(R13 / "out/e-scores.jsonl")}
jn13 = {i: OUTCOME[s["jev"]["label"]] for i, s in s13.items()}
wa13 = {i: OUTCOME[s["deberta"]["label"]] for i, s in s13.items()}


def a2(jg: dict[str, str], jn: dict[str, str]) -> dict[str, str]:
    return {i: ("unclear" if g == "correct" and jn[i] != "correct" else g) for i, g in jg.items()}


def report(
    name: str, g: dict[str, str], preds: dict[str, dict[str, str]]
) -> dict[str, tuple[int, int]]:
    ids = sorted(g)
    print(f"\n== {name}: {len(ids)} answers, gold {dict(Counter(g.values()))}")
    out = {}
    for m, p in preds.items():
        acc = sum(p[i] == g[i] for i in ids)
        fc = sum(p[i] == "correct" and g[i] != "correct" for i in ids)
        ww = sum(p[i] == "wrong" and g[i] == "wrong" for i in ids)
        wu = sum(p[i] == "unclear" and g[i] == "wrong" for i in ids)
        cu = sum(p[i] != "correct" and g[i] == "correct" for i in ids)
        out[m] = (acc, fc)
        print(
            f"  {m:24} accuracy {acc}/{len(ids)} ({acc / len(ids):.1%}), false correct {fc}, correct lost {cu}, wrong->wrong {ww}, wrong->unclear {wu}"
        )
    b = sum(preds["G 0.7"][i] == g[i] and preds["A2"][i] != g[i] for i in ids)
    c = sum(preds["A2"][i] == g[i] and preds["G 0.7"][i] != g[i] for i in ids)
    print(f"  G 0.7 vs A2: right only G {b}, only A2 {c}, McNemar p = {mcnemar(b, c):.4f}")
    return out


res = {}
for name, g, jg, jn, wa, extra in (
    ("run 014's 1 000 answers", g14, jg14, jn14, wa14, {"xxlarge (NLI)": xx14}),
    ("run 013's 192 answers (held out in 014)", g13, jg13, jn13, wa13, {}),
):
    key = "e014" if g is g14 else "e013"
    noul = answers[(key, 0)]
    missing = set(g) - set(noul)
    assert not missing, f"{key}: {len(missing)} answers not asked"
    preds = {
        "DeBERTa wanli (NLI)": wa,
        **extra,
        "jev NLI": jn,
        "jev-grade": jg,
        "A2": a2(jg, jn),
        **{f"G {t}": {i: table(*noul[i], t) for i in g} for t in (0.5, 0.7, 0.9)},
    }
    res[key] = report(name, g, preds)

rep = answers.get(("e014", 1), {})
first = answers[("e014", 0)]
flips = sum(table(*rep[i], 0.7) != table(*first[i], 0.7) for i in rep)
moved = [max(abs(rep[i][k] - first[i][k]) for k in (0, 1)) for i in rep]
print(
    f"\nrepeat: {flips}/{len(rep)} G grades changed; noul moved on {sum(m > 0 for m in moved)}, max {max(moved):.2f}"
)

(a14, f14), (g14acc, gf14) = res["e014"]["A2"], res["e014"]["G 0.7"]
f13, gf13 = res["e013"]["A2"][1], res["e013"]["G 0.7"][1]
ok = [
    ("accuracy >= A2 - 1 point (1 000)", g14acc >= a14 - 10),
    ("false correct <= A2 + 2 (1 000)", gf14 <= f14 + 2),
    ("false correct <= A2 + 1 (192)", gf13 <= f13 + 1),
    ("repeat <= 1 %", flips <= 0.01 * len(rep)),
]
print("\nrule:", "; ".join(f"{n}: {'yes' if v else 'NO'}" for n, v in ok))
print("=> G replaces A2" if all(v for _, v in ok) else "=> A2 stays")

# exploratory, designed after seeing the results above (not ruled): jev-grade whose `correct` is
# confirmed by G's gives_fact instead of jev NLI (A3); still two questions per answer
print(
    "\n== exploratory (not ruled): A3 = jev-grade, `correct` kept only if gives_fact >= t, else unclear"
)
for key, g, jg in (("e014", g14, jg14), ("e013", g13, jg13)):
    n = answers[(key, 0)]
    for t in (0.5, 0.7):
        p = {i: ("unclear" if jg[i] == "correct" and n[i][0] < t else jg[i]) for i in g}
        acc = sum(p[i] == g[i] for i in g)
        fc = sum(p[i] == "correct" and g[i] != "correct" for i in g)
        cl = sum(p[i] != "correct" and g[i] == "correct" for i in g)
        print(
            f"  {key} t={t}: accuracy {acc}/{len(g)} ({acc / len(g):.1%}), false correct {fc}, correct lost {cl}"
        )
