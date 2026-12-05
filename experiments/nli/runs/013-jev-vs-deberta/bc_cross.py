# ruff: noqa: E501  (one-off experiment scripts)
"""Run 013 B and C: core's K2 and K5a on all of urllib3 run 009, with DeBERTa and with jev.

usage: <venv>/python bc_cross.py real        both models on the real pairs (out/k2-*.jsonl, out/k5a-*.jsonl)
       <venv>/python bc_cross.py synthetic   build the synthetic sets (out/k2-syn.jsonl, out/k5a-syn.jsonl), no NLI
       <venv>/python bc_cross.py score-syn   both models on the synthetic sets
       <venv>/python bc_cross.py repeat      jev again on 100 real pairs per task (repeat = 1)

Nothing here prints a model's decision on a single pair: the label sheets are made blind.
"""

import random
import re
import sys
from collections import Counter

from common import OUT, ROOT, RUN009, GpuNli, JevNli, read_jsonl, write_jsonl

from notinspec.claims import load_grounded_claims
from notinspec.config import load_config
from notinspec.crosscheck import check_claims_against_signatures
from notinspec.crosscheck.k5a import check_claims_within_chunks, claim_ref
from notinspec.ingestion import ingest
from notinspec.inventory import build_inventory
from notinspec.nli import LABELS, NliScores

SEED = 20261203


def inputs():
    config = load_config(ROOT / "core/examples/sphinx/urllib3/notinspec.yaml")
    chunks = list(ingest(config, output=OUT / "ingest").chunks)
    inventory = build_inventory(chunks).inventory
    claims = load_grounded_claims(RUN009 / "claims.json")
    return chunks, inventory, claims


def sc(s: NliScores) -> dict:
    return {k: getattr(s, k) for k in LABELS} | {"label": s.label}


def real() -> None:
    chunks, inventory, claims = inputs()
    text = {claim_ref(c): c.claim.text for c in claims}
    models = {"deberta": GpuNli("float16"), "jev": None}
    for name in models:
        k2_nli = models[name] or JevNli("k2")
        k2 = check_claims_against_signatures(claims, chunks, inventory, k2_nli)
        facts = {f.ref: f for f in k2.facts}
        write_jsonl(OUT / f"k2-{name}.jsonl", [
            {"claim": p.claim, "fact": p.fact, "claim_text": text[p.claim], "fact_sentence": facts[p.fact].sentence,
             "fact_kind": facts[p.fact].kind, "fact_value": facts[p.fact].value,
             "claim_to_fact": sc(p.claim_to_fact), "fact_to_claim": sc(p.fact_to_claim), "contradiction": p.contradiction}
            for p in k2.pairs
        ])  # fmt: skip
        write_jsonl(OUT / f"k2-{name}-findings.jsonl", [
            {"key": f.key, "subject": f.subject, "evidence": [e.ref for e in f.evidence]} for f in k2.findings
        ])  # fmt: skip
        k5_nli = models[name] or JevNli("k5a")
        k5 = check_claims_within_chunks(claims, chunks, k5_nli)
        write_jsonl(OUT / f"k5a-{name}.jsonl", [
            {"a": p.a, "b": p.b, "a_text": text[p.a], "b_text": text[p.b], "a_to_b": sc(p.a_to_b),
             "b_to_a": sc(p.b_to_a), "relation": p.relation}
            for p in k5.pairs
        ])  # fmt: skip
        write_jsonl(OUT / f"k5a-{name}-findings.jsonl", [
            {"key": f.key, "subject": f.subject, "evidence": [e.ref for e in f.evidence]} for f in k5.findings
        ])  # fmt: skip
        print(f"{name}: K2 {len(k2.pairs)} pairs, {len(k2.findings)} findings; K5a {len(k5.pairs)} pairs, "
              f"{len(k5.findings)} findings, statuses {dict(Counter(c.status for c in k5.claims))}")  # fmt: skip


# --- synthetic sets: built by code from the texts only, no model decides what goes in ---

NUM = re.compile(r"(?<![\w.])(\d+(?:\.\d+)?)(?![\w.])")
TYPE_SWAP = {"int": "str", "float": "str", "str": "int", "bool": "int", "bytes": "int", "dict": "list",
             "list": "dict", "tuple": "dict", "None": "int"}  # fmt: skip
NEGATE = [(r"\bis not\b", "is"), (r"\bdoes not\b", "does"), (r"\bcannot\b", "can"), (r"\bis\b", "is not"),
          (r"\bare\b", "are not"), (r"\bcan\b", "cannot"), (r"\bwill\b", "will not"), (r"\bmust\b", "must not")]  # fmt: skip


def change_number(s: str) -> str | None:
    m = NUM.search(s)
    if not m:
        return None
    v = m.group(1)
    new = str(int(v) * 3 + 2) if v.isdigit() else str(round(float(v) * 3 + 0.5, 2))
    return s[: m.start(1)] + new + s[m.end(1) :]


def negate(s: str) -> str | None:
    for pat, rep in NEGATE:
        if re.search(pat, s):
            return re.sub(pat, rep, s, count=1)
    return None


SWAP_ORDER = ("int", "str", "bytes", "float", "dict", "list", "bool")


def type_names(value: str) -> list[str]:
    return [t for t in re.split(r"\s*(?:\||,|\bor\b)\s*", value.strip()) if t]


def k2_changed(f: dict) -> str | None:
    """The fact sentence with its value changed so that a claim stating the old value contradicts it."""
    s, v, kind = f["fact_sentence"], f["fact_value"], f["fact_kind"]
    if kind == "default":
        if v in ("True", "False"):
            return s.replace(v, "False" if v == "True" else "True")
        return change_number(s) if NUM.fullmatch(v.strip()) else None
    if kind in ("type", "returns"):
        names = type_names(v)
        target = next(
            (t for t in names if t != "None" and re.search(rf"\b{re.escape(t)}\b", s)), None
        )
        new = next((t for t in SWAP_ORDER if t not in names), None)
        if target is None or new is None or kind == "returns" and target == "Self":
            return None
        return re.sub(rf"\b{re.escape(target)}\b", new, s, count=1)
    if kind == "unit":
        return s.replace("seconds", "milliseconds") if "seconds" in s else None
    return None


def states_value(f: dict) -> bool:
    """The claim states the fact's value, by text only (no model chooses the pairs)."""
    claim, v, kind = norm(f["claim_text"]), f["fact_value"].strip().strip("'\""), f["fact_kind"]
    if kind in ("type", "returns"):
        names = [norm(t) for t in type_names(v) if t != "None"]
        return bool(names) and all(
            re.search(rf"(?<![\w.]){re.escape(t)}(?![\w])", claim) for t in names
        )
    if kind == "unit":
        return "second" in claim
    return bool(v) and re.search(rf"(?<![\w.]){re.escape(norm(v))}(?![\w.])", claim) is not None


def norm(s: str) -> str:
    return re.sub(r"[`'\"]", "", s).casefold()


def synthetic() -> None:
    rnd = random.Random(SEED)
    k2 = read_jsonl(OUT / "k2-deberta.jsonl")  # pairs are the same for both models
    out2 = []
    for p in k2:
        if not states_value(p):
            continue
        changed = k2_changed(p)
        if changed and changed != p["fact_sentence"]:
            out2.append({"claim": p["claim"], "fact": p["fact"], "claim_text": p["claim_text"],
                         "fact_sentence": changed, "original_fact": p["fact_sentence"]})  # fmt: skip
    write_jsonl(OUT / "k2-syn.jsonl", out2)

    k5 = read_jsonl(OUT / "k5a-deberta.jsonl")
    out5 = []
    for p in k5:
        a, b = p["a_text"], p["b_text"]
        ta, tb = set(re.findall(r"\w+", a.casefold())), set(re.findall(r"\w+", b.casefold()))
        if len(ta & tb) / max(1, len(ta | tb)) < 0.5:  # near-duplicates by words only
            continue
        how = rnd.choice(("number", "negation"))
        changed = (
            (change_number(b) if how == "number" else negate(b)) or negate(b) or change_number(b)
        )
        if changed and changed != b:
            out5.append({"a": p["a"], "b": p["b"], "a_text": a, "b_text": changed, "original_b": b})
    rnd.shuffle(out5)
    write_jsonl(OUT / "k5a-syn.jsonl", out5)
    print(f"synthetic: K2 {len(out2)} pairs, K5a {len(out5)} pairs")


def score_syn() -> None:
    deb = GpuNli("float16")
    for task, a_key, b_key in (
        ("k2-syn", "claim_text", "fact_sentence"),
        ("k5a-syn", "a_text", "b_text"),
    ):
        rows = read_jsonl(OUT / f"{task}.jsonl")
        pairs = [(r[a_key], r[b_key]) for r in rows] + [(r[b_key], r[a_key]) for r in rows]
        for name, nli in (("deberta", deb), ("jev", JevNli(task))):
            s = nli.score(pairs)
            n = len(rows)
            write_jsonl(OUT / f"{task}-{name}.jsonl", [
                {**r, "a_to_b": sc(s[i]), "b_to_a": sc(s[n + i])} for i, r in enumerate(rows)
            ])  # fmt: skip
    print("scored")


def repeat() -> None:
    rnd = random.Random(SEED + 1)
    for task, a_key, b_key, first in (
        ("k2", "claim_text", "fact_sentence", "claim_to_fact"),
        ("k5a", "a_text", "b_text", "a_to_b"),
    ):
        rows = read_jsonl(OUT / f"{task}-jev.jsonl")
        sample = rnd.sample(rows, min(100, len(rows)))
        again = JevNli(task, repeat=1).score([(r[a_key], r[b_key]) for r in sample])
        flips = sum(r[first]["label"] != s.label for r, s in zip(sample, again, strict=True))
        print(f"{task}: jev repeat {flips}/{len(sample)} labels changed")


if __name__ == "__main__":
    {"real": real, "synthetic": synthetic, "score-syn": score_syn, "repeat": repeat}[sys.argv[1]]()
