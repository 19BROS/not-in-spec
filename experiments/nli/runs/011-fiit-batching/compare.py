"""Claims per chunk of an older run against a batched run, by the size of the batched request.

usage: python compare.py OLD_RUN_DIR NEW_RUN_DIR   (NEW needs its llm-calls.jsonl)

Only chunks that have claims in the old run are counted.
"""

import collections
import json
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
old = json.loads((Path(sys.argv[1]) / "claims.json").read_text(encoding="utf-8"))
new_dir = Path(sys.argv[2])
new = json.loads((new_dir / "claims.json").read_text(encoding="utf-8"))
lines = (new_dir / "llm-calls.jsonl").read_text(encoding="utf-8").splitlines()
old_chunks = {c["claim"]["chunk_id"] for c in old["claims"]}
size: dict[tuple[str, str], int] = {}
for call in map(json.loads, lines):
    ids = call.get("chunk_ids") or [call["chunk_id"]]
    for chunk in ids:
        if chunk in old_chunks:
            size[(call["extractor"], chunk)] = len(ids)


def per_chunk(doc: dict, status: str | None) -> collections.Counter[tuple[str, str]]:
    out: collections.Counter[tuple[str, str]] = collections.Counter()
    for c in doc["claims"]:
        if status is None or c["status"] == status:
            out[(c["claim"]["extractor"], c["claim"]["chunk_id"])] += 1
    return out


def bucket(n: int) -> str:
    return "1" if n == 1 else "2-4" if n <= 4 else "5-8" if n <= 8 else "9-16"


for status in (None, "kept"):
    before, after = per_chunk(old, status), per_chunk(new, status)
    print("==", status or "all claims")
    for extractor in sorted({e for e, _ in size}):
        rows: dict[str, list[int]] = collections.defaultdict(lambda: [0, 0, 0])
        for (e, chunk), n in size.items():
            if e == extractor:
                row = rows[bucket(n)]
                row[0] += 1
                row[1] += before[(e, chunk)]
                row[2] += after[(e, chunk)]
        for b in ("1", "2-4", "5-8", "9-16"):
            if b in rows:
                k, a, z = rows[b]
                print(f"  {extractor[:5]} requests of {b:>4}: {k:>3} chunks, "
                      f"old {a:>5} -> new {z:>5} ({z / max(a, 1):.2f})")  # fmt: skip
