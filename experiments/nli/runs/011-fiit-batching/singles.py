"""Control for run 011: the chunks that were batched with others, asked one per request (v2).

usage: python singles.py CONFIG BATCHED_RUN_DIR OUT_DIR [min_batch]
"""

import json
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from pathlib import Path

from notinspec.adapters.canonical import canonical_json
from notinspec.claims import DEFAULT_EXTRACTORS, FIIT_WORKERS, JsonlCallLog, extract_claims
from notinspec.config import load_config
from notinspec.ingestion import ingest
from notinspec.runner import ModelClient, OpenAICompatProvider
from notinspec.runner.openai_compat import FIIT

config, batched, out = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
min_batch = int(sys.argv[4]) if len(sys.argv) > 4 else 2
out.mkdir(parents=True, exist_ok=True)
calls = [json.loads(line) for line in (batched / "llm-calls.jsonl").open(encoding="utf-8")]
wanted = {i for c in calls if len(c.get("chunk_ids") or []) >= min_batch for i in c["chunk_ids"]}
ing = ingest(load_config(config), output=Path(tempfile.mkdtemp()))
chunks = [c for c in ing.chunks if c.id in wanted]
client = ModelClient(OpenAICompatProvider.from_env(FIIT), limits=FIIT.limiters())
log = JsonlCallLog(out / "llm-calls.jsonl")
start = time.time()
with ThreadPoolExecutor(2) as pool:
    futures = [
        pool.submit(
            extract_claims, chunks, s, client, "singles", log, workers=FIIT_WORKERS, batch_tokens=1
        )  # fmt: skip
        for s in DEFAULT_EXTRACTORS
    ]
    results = [f.result() for f in futures]
for r in results:
    print(r.extractor.name, len(r.claims), "claims,", r.requests, "requests,", len(r.failures),
          "failed")  # fmt: skip
print(f"{len(chunks)} chunks, {time.time() - start:.0f} s")
doc = {"claims": [asdict(c) for r in results for c in r.claims]}
(out / "extracted-claims.json").write_bytes(canonical_json(doc, pretty=True))
