# ruff: noqa: E501  (one-off analysis script)
"""Scores run 015 (responses-<model>.jsonl). Read-only.

usage (from experiments/nli): python runs/015-decision-questions/analyze.py

Kept = the claim stays grounded (SPEC §6.4: entailment keeps, the rest drops). Thresholds and the
truth table were fixed before the run (the skill's 0.7 / 0.3 starting points), not tuned on it:
  keep      supported >= 0.7 and contradicted <= 0.3 and same_subject >= 0.7
  drop      supported <= 0.3 or contradicted >= 0.7 or same_subject <= 0.3
  unsettled anything else (counted apart; "binary" treats it as drop)
McNemar: exact, two-sided, against S.nli (run 012's V0 question through /v1/systemone).
"""

import json
import statistics
from collections import Counter, defaultdict
from collections.abc import Callable
from math import comb
from pathlib import Path

HERE = Path(__file__).parent
R012 = HERE.parent / "012-fiit-decision-models" / "prompts-jev-openrouter.jsonl"
HI, LO = 0.7, 0.3


def table(a: dict) -> str:
    s, c, subj = a["supported"]["noul"], a["contradicted"]["noul"], a["same_subject"]["noul"]
    if s >= HI and c <= LO and subj >= HI:
        return "keep"
    if s <= LO or c >= HI or subj <= LO:
        return "drop"
    return "unsettled"


def table_no_subject(a: dict) -> str:
    s, c = a["supported"]["noul"], a["contradicted"]["noul"]
    if s >= HI and c <= LO:
        return "keep"
    if s <= LO or c >= HI:
        return "drop"
    return "unsettled"


def noul(name: str, t: float) -> Callable[[dict], bool]:
    return lambda a: a[name]["noul"] >= t


def choice(name: str, value: str) -> Callable[[dict], bool]:
    return lambda a: a[name]["choice"] == value


S_RULES: dict[str, Callable[[dict], bool]] = {
    "nli (012 V0)": choice("nli", "entailment"),
    "nli, options reversed": choice("nli_reversed", "entailment"),
    "relation (cookbook)": choice("relation", "supports"),
    "supported >= 0.5": noul("supported", 0.5),
    "supported >= 0.7": noul("supported", 0.7),
    "supported_plain >= 0.5": noul("supported_plain", 0.5),
    "table, unsettled = drop": lambda a: table(a) == "keep",
    "table w/o same_subject": lambda a: table_no_subject(a) == "keep",
}
J_RULES: dict[str, Callable[[dict], bool]] = {
    "relation (cookbook)": choice("relation", "supports"),
    "relation, options reversed": choice("relation_reversed", "supports"),
    "supported >= 0.5": noul("supported", 0.5),
    "supported >= 0.7": noul("supported", 0.7),
    "supported_plain >= 0.5": noul("supported_plain", 0.5),
    "table, unsettled = drop": lambda a: table(a) == "keep",
    "table w/o same_subject": lambda a: table_no_subject(a) == "keep",
}


def mcnemar(a: list[bool], b: list[bool]) -> float:
    only_a = sum(x and not y for x, y in zip(a, b, strict=True))
    only_b = sum(y and not x for x, y in zip(a, b, strict=True))
    n = only_a + only_b
    if n == 0:
        return 1.0
    k = min(only_a, only_b)
    return min(1.0, 2 * sum(comb(n, i) for i in range(k + 1)) / 2**n)


def load(model: str) -> tuple[dict[str, dict[int, dict]], list[dict]]:
    rows = [json.loads(line) for line in open(HERE / f"responses-{model}.jsonl", encoding="utf-8")]
    by: dict[str, dict[int, dict]] = defaultdict(dict)
    for r in rows:
        if r.get("status") == 200:
            by[r["form"]][r["i"]] = r
    return by, rows


def score(label: str, rs: list[dict], rule: Callable[[dict], bool], base: dict[int, bool]) -> None:
    for part in ("dev", "test"):
        p = [r for r in rs if r["part"] == part]
        kept = {r["i"]: rule(r["body"]["answers"]) for r in p}
        good = [kept[r["i"]] for r in p if r["gold"] == "entailment"]
        bad = [kept[r["i"]] for r in p if r["gold"] != "entailment"]
        ids = sorted(i for i in kept if i in base)
        truth = {r["i"]: r["gold"] == "entailment" for r in p}
        pval = mcnemar([base[i] == truth[i] for i in ids], [kept[i] == truth[i] for i in ids])
        print(
            f"    {part}: correct kept {sum(good):2}/{len(good)}, wrong kept {sum(bad):2}/{len(bad)}, p={pval:.2f}",
            end="",
        )
    e3 = Counter()
    n3 = Counter()
    for r in rs:
        if r["part"] == "E3":
            n3[r["kind"]] += 1
            e3[r["kind"]] += rule(r["body"]["answers"])
    print("   E3 kept " + ", ".join(f"{k} {e3[k]}/{n3[k]}" for k in sorted(n3)) + f"   {label}")


def main() -> None:
    for model in ("jev-openrouter",):
        path = HERE / f"responses-{model}.jsonl"
        if not path.exists():
            continue
        by, rows = load(model)
        errors = Counter(r.get("error", "")[:60] for r in rows if r.get("status") != 200)
        secs = [r["seconds"] for r in rows if r.get("status") == 200]
        print(f"\n######## {model}: {len(rows)} requests, {sum(r.get('cost') or 0 for r in rows):.4f} $, "
              f"errors {sum(errors.values())} {dict(errors) if errors else ''}, "
              f"median {statistics.median(secs):.2f} s per request (6-7 questions)")  # fmt: skip
        base = {i: S_RULES["nli (012 V0)"](r["body"]["answers"]) for i, r in by["S"].items()}

        if model == "jev-openrouter" and R012.exists():
            v0 = {}
            for line in open(R012, encoding="utf-8"):
                r = json.loads(line)
                if r["variant"] == "V0-baseline" and r.get("status") == 200:
                    v0[r["i"]] = r["body"]["answers"][0]["choice"]
            same = sum(
                v0[i] == by["S"][i]["body"]["answers"]["nli"]["choice"] for i in by["S"] if i in v0
            )
            print(
                f"  012 V0 (/v1/decisions) vs S.nli (/v1/systemone), same 3-way label: {same}/{len(v0)}"
            )

        for form, rules in (("S", S_RULES), ("J", J_RULES), ("J2", J_RULES)):
            if form not in by:
                continue
            rs = list(by[form].values())
            print(f"\n  == {form} ({len(rs)} items)")
            for label, rule in rules.items():
                score(label, rs, rule, base)

        print("\n  == truth table: outcome by gold (dev + test), and E3")
        for form in ("S", "J", "J2"):
            if form not in by:
                continue
            out: dict[str, Counter] = defaultdict(Counter)
            for r in by[form].values():
                gold = r["gold"] if r["part"] != "E3" else "E3"
                out[table(r["body"]["answers"])][gold] += 1
            print(f"    {form}: " + "; ".join(f"{k} {dict(v)}" for k, v in sorted(out.items())))

        print("\n  == option order: items whose answer changed when the options were reversed")
        for form, a, b in (("S", "nli", "nli_reversed"), ("J", "relation", "relation_reversed")):
            if form in by:
                rs = list(by[form].values())
                changed = [
                    r
                    for r in rs
                    if r["body"]["answers"][a]["choice"] != r["body"]["answers"][b]["choice"]
                ]
                first_a = next(iter(rs[0]["body"]["answers"][a]["probabilities"]))
                shift = [
                    r["body"]["answers"][a]["probabilities"][first_a]
                    - r["body"]["answers"][b]["probabilities"][first_a]
                    for r in rs
                ]
                print(
                    f"    {form} {a}: {len(changed)}/{len(rs)} changed; mean P({first_a}) when first minus when last: {statistics.mean(shift):+.3f}"
                )
                for r in changed[:6]:
                    print(
                        f"      [{r['part']}/{r['gold']}] {r['body']['answers'][a]['choice']} -> {r['body']['answers'][b]['choice']}: {r['hypothesis'][:90]}"
                    )

        print("\n  == noul probabilities: share in the unsettled band (0.3, 0.7)")
        for form in ("S", "J"):
            if form in by:
                rs = list(by[form].values())
                for q in ("supported", "supported_plain", "contradicted", "same_subject"):
                    ps = [r["body"]["answers"][q]["noul"] for r in rs]
                    print(
                        f"    {form}.{q:16} {sum(LO < p < HI for p in ps):3}/{len(ps)} in band, {sum(p >= 0.999 or p <= 0.001 for p in ps):3} at 0/1"
                    )

        if "J2" in by:
            print("\n  == repeatability, J vs J2")
            ids = sorted(set(by["J"]) & set(by["J2"]))
            for q in ("relation", "relation_reversed"):
                d = sum(
                    by["J"][i]["body"]["answers"][q]["choice"]
                    != by["J2"][i]["body"]["answers"][q]["choice"]
                    for i in ids
                )
                print(f"    {q:16} choice changed {d}/{len(ids)}")
            for q in ("supported", "supported_plain", "contradicted", "same_subject"):
                diffs = [
                    abs(
                        by["J"][i]["body"]["answers"][q]["noul"]
                        - by["J2"][i]["body"]["answers"][q]["noul"]
                    )
                    for i in ids
                ]
                print(
                    f"    {q:16} |dp| max {max(diffs):.2f}, items with any change {sum(x > 0 for x in diffs)}/{len(ids)}"
                )
            d = sum(
                table(by["J"][i]["body"]["answers"]) != table(by["J2"][i]["body"]["answers"])
                for i in ids
            )
            print(f"    truth table outcome changed {d}/{len(ids)}")


if __name__ == "__main__":
    main()
