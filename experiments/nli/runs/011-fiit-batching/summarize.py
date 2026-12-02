"""The numbers of run 011's summary: extraction, grounding, page types, tokens and time.

usage: python summarize.py OUT_DIR START_EPOCH [END_EPOCH [CONFIG]]

OUT_DIR is a `notinspec claims run` output folder with its llm-calls.jsonl. CONFIG (the
project's notinspec.yaml) adds the table by page type.
"""

import collections
import json
import sys
import tempfile
from datetime import datetime
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
out = Path(sys.argv[1])
start = float(sys.argv[2])
end = float(sys.argv[3]) if len(sys.argv) > 3 else None
data = json.loads((out / "claims.json").read_text(encoding="utf-8"))
calls = [json.loads(x) for x in (out / "llm-calls.jsonl").read_text("utf-8").splitlines()]
names = [e["name"] for e in data["extractors"]]
STATUSES = ("kept", "citation_not_found", "not_checkable", "nli_neutral", "nli_contradiction",
            "id_missing")  # fmt: skip


def of(name: str) -> list[dict]:
    return [c for c in data["claims"] if c["claim"]["extractor"] == name]


print("## Extraction")
print("| extractor | claims | requests | chunks failed | claims skipped |")
for n in names:
    requests = sum(1 for c in calls if c["extractor"] == n)
    failed = sum(1 for f in data["failures"] if f["extractor"] == n)
    skipped = sum(1 for p in data["problems"] if p["extractor"] == n)
    print(f"| {n} | {len(of(n))} | {requests} | {failed} | {skipped} |")

print("\n## Grounding")
print("| extractor | " + " | ".join(STATUSES) + " |")
for n in names:
    c = data["counts"][n]
    kept = f"{c['kept']} ({100 * c['kept'] / sum(c.values()):.0f} %)"
    print(f"| {n} | " + " | ".join([kept] + [str(c[s]) for s in STATUSES[1:]]) + " |")


def page_type(source: str) -> str:
    if source.startswith(("generated/", "reference")) or source == "api_reference":
        return "API reference"
    if "change" in source or "history" in source:
        return "changelog"
    for prefix, name in (("tutorial", "tutorials"), ("explanation", "explanation"),
                         ("how_to", "how-to")):  # fmt: skip
        if source.startswith(prefix):
            return name
    return "other"


if len(sys.argv) > 4:
    from notinspec.config import load_config
    from notinspec.ingestion import ingest

    ingestion = ingest(load_config(Path(sys.argv[4])), output=Path(tempfile.mkdtemp()))
    source = {c.id: c.source for c in ingestion.chunks}
    print("\n## By page type (kept / claims)")
    for t in sorted({page_type(s) for s in source.values()}):
        cells = []
        for n in names:
            mine = [c for c in of(n) if page_type(source[c["claim"]["chunk_id"]]) == t]
            kept = sum(c["status"] == "kept" for c in mine)
            cells.append(f"{100 * kept / max(1, len(mine)):.0f} % of {len(mine)}")
        print(f"| {t} | " + " | ".join(cells) + " |")

print("\n## Tokens and time")
for n in names:
    mine = [c for c in calls if c["extractor"] == n and c["response"]]
    usage = [c["response"].get("usage", {}) for c in mine]
    prompt = sum(u.get("prompt_tokens", 0) for u in usage)
    completion = sum(u.get("completion_tokens", 0) for u in usage)
    cached = sum((u.get("prompt_tokens_details") or {}).get("cached_tokens") or 0 for u in usage)
    longest = max((u.get("completion_tokens", 0) for u in usage), default=0)
    finish = collections.Counter(c["response"]["choices"][0].get("finish_reason") for c in mine)
    times = [datetime.fromisoformat(c["time"]).timestamp() for c in calls if c["extractor"] == n]
    last = (max(times) - start) / 60 if times else 0.0
    asked = sum(len(c.get("chunk_ids") or [c["chunk_id"]]) for c in calls if c["extractor"] == n)
    print(f"{n}: {len(mine)} answers, prompt {prompt} (cached {cached}), completion "
          f"{completion}, longest {longest}, finish {dict(finish)}, last answer {last:.1f} min "
          f"after start, {asked} chunks asked")  # fmt: skip
    if last:
        print(f"  {asked / last:.1f} chunks/min, {len(of(n)) / last:.1f} claims/min")
candidates = sum(c["premise_candidates"] for c in data["claims"])
print(f"claims {len(data['claims'])}, premise candidates {candidates}")
if end:
    print(f"wall {(end - start) / 60:.1f} min")
print("models called:", sorted({c["model"] for c in calls}))
