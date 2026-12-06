"""The web's sample findings (web/src/fixtures): real K2 findings of the committed urllib3 docs,
in the shape of `GET /runs/{id}/findings`, so the sample stays in step with the checks."""

import json
import os
from pathlib import Path

from notinspec.config import load_config
from notinspec.crosscheck import check_documented_types
from notinspec.db import rows
from notinspec.ingestion import ingest

ROOT = Path(__file__).parents[3]
SAMPLE = ROOT / "web" / "src" / "fixtures" / "findings.sample.json"
RESULTS = ROOT / "web" / "src" / "fixtures" / "run-results.sample.json"


def test_web_findings_sample_is_current(tmp_path: Path) -> None:
    config = load_config(ROOT / "core" / "examples" / "sphinx" / "urllib3" / "notinspec.yaml")
    chunks = ingest(config, output=tmp_path).chunks
    by_id = {c.id: c for c in chunks}
    findings = []
    for found in check_documented_types(chunks):
        doc = rows.plain(found)
        doc["versions"] = dict(doc["versions"])  # an object, as the finding row stores it
        for e in doc["evidence"]:  # what reads.findings adds
            chunk = by_id[e["chunk_id"]]
            e.update(breadcrumb=chunk.breadcrumb, source=chunk.source)
        findings.append(doc)
    assert findings and all(f["confidence"] != "low" for f in findings)
    run_id = json.loads(RESULTS.read_bytes())["run_id"]  # the sample run of the results screen
    sample = {"run_id": run_id, "findings": findings}
    expected = (json.dumps(sample, indent=2, ensure_ascii=False) + "\n").encode()
    if os.environ.get("UPDATE_GOLDEN") == "1":
        SAMPLE.write_bytes(expected)
    assert SAMPLE.read_bytes() == expected, "rerun with UPDATE_GOLDEN=1"
