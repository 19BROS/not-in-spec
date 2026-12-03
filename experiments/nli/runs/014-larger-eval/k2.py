# ruff: noqa: E501  (one-off experiment scripts)
"""Run 014 B: core's K2 on urllib3, hydra-zen and trio (run 011 claims), with each NLI model,
plus the code check for a prose class narrower than the signature, plus synthetic contradictions.

usage: <venv>/python k2.py real MODEL...     MODEL: deberta, jev, or a Hugging Face ID (fp16 GPU)
       <venv>/python k2.py synthetic          build out/k2-syn.jsonl from the pairs (text only)
       <venv>/python k2.py score-syn MODEL...
       <venv>/python k2.py repeat             jev again on 200 real pairs (repeat = 1)

Never prints a model's decision on a single pair (the label sheets are blind).
"""

import os
import random
import re
import sys

from common import CANDIDATES, OUT, PROJECTS, GpuNli, JevNli, load_project, read_jsonl, write_jsonl

from notinspec.crosscheck import check_claims_against_signatures
from notinspec.crosscheck.k5a import claim_ref
from notinspec.nli import LABELS, NliScores

SEED = 20261203


def model(name: str, task: str):
    if name == "deberta":
        return GpuNli("float16")
    if name == "jev":
        return JevNli(task)
    revision, tokenizer = CANDIDATES[name]
    batch = int(os.environ.get("NLI_BATCH", "32"))  # the 1.5 B model needs smaller batches in 4 GB
    return GpuNli("float16", batch, model_id=name, revision=revision, tokenizer=tokenizer)


def slug(name: str) -> str:
    return name.replace("/", "__")


def sc(s: NliScores) -> dict:
    return {k: getattr(s, k) for k in LABELS} | {"label": s.label}


# --- the code check, decided by the user 2026-12-03 (run 013 prototype, unchanged logic) ---

_T = r"`?((?:[a-z_]\w*\.)*[A-Z]\w*)`?"
_STATES_CLASS = [
    rf"\b(?:is|are) (?:a|an) {_T} (?:object|instance)",
    rf"\bof (?:class|type) {_T}",
    rf"\baccepts? (?:a|an) {_T}(?:\s+(?:object|instance))?\b",
    rf"\breturns? (?:a|an) {_T} (?:object|instance)",
]


def _names(value: str) -> set[str]:
    return {
        t.strip().strip("`").split(".")[-1].split("[")[0]
        for t in re.split(r"\s*(?:\||,|\bor\b)\s*", value)
        if t.strip()
    }


def narrower_class(claim_text: str, fact_kind: str, fact_value: str) -> list[str] | None:
    """The classes the claim states for the parameter / return value that the signature's type
    does not name, or None when the claim states no class or one the signature names."""
    if fact_kind not in ("type", "returns"):
        return None
    stated = {m.split(".")[-1] for p in _STATES_CLASS for m in re.findall(p, claim_text)}
    if not stated or stated & _names(fact_value):
        return None
    return sorted(stated)


def real(names: list[str]) -> None:
    for project in PROJECTS:
        chunks, inventory, claims = load_project(project)
        text = {claim_ref(c): c.claim.text for c in claims}
        for name in names:
            path = OUT / f"k2-{project}-{slug(name)}.jsonl"
            if path.exists():
                continue
            r = check_claims_against_signatures(claims, chunks, inventory, model(name, "k2"))
            facts = {f.ref: f for f in r.facts}
            write_jsonl(path, [
                {"project": project, "claim": p.claim, "fact": p.fact, "claim_text": text[p.claim],
                 "fact_sentence": facts[p.fact].sentence, "fact_kind": facts[p.fact].kind,
                 "fact_value": facts[p.fact].value, "claim_to_fact": sc(p.claim_to_fact),
                 "fact_to_claim": sc(p.fact_to_claim), "contradiction": p.contradiction,
                 "narrower": narrower_class(text[p.claim], facts[p.fact].kind, facts[p.fact].value)}
                for p in r.pairs
            ])  # fmt: skip
            print(f"{project} {name}: {len(r.pairs)} pairs, {len(r.findings)} findings", flush=True)


# --- synthetic contradictions, as run 013, with the `returns` fix (change the value, not the owner) ---

NUM = re.compile(r"(?<![\w.])(\d+(?:\.\d+)?)(?![\w.])")
SWAP_ORDER = ("int", "str", "bytes", "float", "dict", "list", "bool")


def norm(s: str) -> str:
    return re.sub(r"[`'\"]", "", s).casefold()


def type_names(value: str) -> list[str]:
    return [t for t in re.split(r"\s*(?:\||,|\bor\b)\s*", value.strip()) if t]


def change_number(s: str) -> str | None:
    m = NUM.search(s)
    if not m:
        return None
    v = m.group(1)
    new = str(int(v) * 3 + 2) if v.isdigit() else str(round(float(v) * 3 + 0.5, 2))
    return s[: m.start(1)] + new + s[m.end(1) :]


def k2_changed(f: dict) -> str | None:
    s, v, kind = f["fact_sentence"], f["fact_value"], f["fact_kind"]
    if kind == "default":
        if v in ("True", "False"):
            return s.replace(v, "False" if v == "True" else "True")
        return change_number(s) if NUM.fullmatch(v.strip()) else None
    if kind in ("type", "returns"):
        head, sep, tail = s.partition(" returns " if kind == "returns" else " has type ")
        if not sep:
            return None
        names = type_names(v)
        target = next(
            (
                t
                for t in names
                if t not in ("None", "Self") and re.search(rf"\b{re.escape(t)}\b", tail)
            ),
            None,
        )
        new = next((t for t in SWAP_ORDER if t not in names), None)
        if target is None or new is None:
            return None
        return head + sep + re.sub(rf"\b{re.escape(target)}\b", new, tail, count=1)
    if kind == "unit":
        return s.replace("seconds", "milliseconds") if "seconds" in s else None
    return None


def states_value(f: dict) -> bool:
    claim, v, kind = norm(f["claim_text"]), f["fact_value"].strip().strip("'\""), f["fact_kind"]
    if kind in ("type", "returns"):
        names = [norm(t) for t in type_names(v) if t not in ("None", "Self")]
        return bool(names) and all(
            re.search(rf"(?<![\w.]){re.escape(t)}(?![\w])", claim) for t in names
        )
    if kind == "unit":
        return "second" in claim
    return bool(v) and re.search(rf"(?<![\w.]){re.escape(norm(v))}(?![\w.])", claim) is not None


def synthetic() -> None:
    out = []
    for project in PROJECTS:
        for p in read_jsonl(
            OUT / f"k2-{project}-deberta.jsonl"
        ):  # the pairs are the same for every model
            if not states_value(p):
                continue
            changed = k2_changed(p)
            if changed and changed != p["fact_sentence"]:
                out.append({"project": project, "claim": p["claim"], "fact": p["fact"], "claim_text": p["claim_text"],
                            "fact_sentence": changed, "original_fact": p["fact_sentence"]})  # fmt: skip
    write_jsonl(OUT / "k2-syn.jsonl", out)
    print(f"synthetic K2: {len(out)} pairs")


def score_syn(names: list[str]) -> None:
    rows = read_jsonl(OUT / "k2-syn.jsonl")
    pairs = [(r["claim_text"], r["fact_sentence"]) for r in rows] + [
        (r["fact_sentence"], r["claim_text"]) for r in rows
    ]
    n = len(rows)
    for name in names:
        s = model(name, "k2-syn").score(pairs)
        write_jsonl(OUT / f"k2-syn-{slug(name)}.jsonl", [
            {**r, "claim_to_fact": sc(s[i]), "fact_to_claim": sc(s[n + i])} for i, r in enumerate(rows)
        ])  # fmt: skip
        print(f"synthetic scored with {name}")


def repeat() -> None:
    rows = [r for p in PROJECTS for r in read_jsonl(OUT / f"k2-{p}-jev.jsonl")]
    sample = random.Random(SEED).sample(rows, min(200, len(rows)))
    again = JevNli("k2", repeat=1).score([(r["claim_text"], r["fact_sentence"]) for r in sample])
    flips = sum(r["claim_to_fact"]["label"] != s.label for r, s in zip(sample, again, strict=True))
    print(f"K2: jev repeat {flips}/{len(sample)} labels changed")


if __name__ == "__main__":
    stage, *args = sys.argv[1:]
    {
        "real": lambda: real(args),
        "synthetic": synthetic,
        "score-syn": lambda: score_syn(args),
        "repeat": repeat,
    }[stage]()
