"""load_grounded_claims: claims.json (or a bare list of its rows) back as GroundedClaims."""

import json
from pathlib import Path

import pytest

from notinspec.claims import load_grounded_claims
from notinspec.crosscheck.k5a import claim_ref

FIXTURE = Path(__file__).parents[1] / "crosscheck" / "fixtures" / "run009-claims.json"
# run 009's claims.json with its whole header, cut to 3 claims (two kept, one without NLI)
CLI_FILE = Path(__file__).parent / "fixtures" / "run009-claims-cut.json"


def test_load_bare_rows() -> None:
    rows = json.loads(FIXTURE.read_text(encoding="utf-8"))
    claims = load_grounded_claims(FIXTURE)
    assert len(claims) == len(rows)
    first = rows[0]["claim"]
    assert claim_ref(claims[0]) == f"{first['chunk_id']}/{first['extractor']}/{first['local_id']}"
    assert claims[0].status == rows[0]["status"]


def test_load_cli_claims_json() -> None:
    claims = load_grounded_claims(CLI_FILE)
    assert [c.status for c in claims][:2] == ["kept", "kept"]
    assert claims[0].nli is not None
    assert claims[2].nli is None


def write(path: Path, data: object) -> Path:
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_other_schema_version_rejected(tmp_path: Path) -> None:
    data = json.loads(CLI_FILE.read_text(encoding="utf-8")) | {"schema_version": 99}
    with pytest.raises(ValueError, match="schema version 99"):
        load_grounded_claims(write(tmp_path / "claims.json", data))


def test_extracted_claims_rejected(tmp_path: Path) -> None:
    # extracted-claims.json has schema version 1 and `claims` too, but nothing is grounded yet
    data = json.loads(CLI_FILE.read_text(encoding="utf-8"))
    del data["versions"]
    data["claims"] = [row["claim"] for row in data["claims"]]
    with pytest.raises(ValueError, match="not grounded claims"):
        load_grounded_claims(write(tmp_path / "extracted-claims.json", data))


def test_unknown_status_rejected(tmp_path: Path) -> None:
    rows = json.loads(FIXTURE.read_text(encoding="utf-8"))[:1]
    rows[0]["status"] = "bogus"
    with pytest.raises(ValueError, match="bogus"):
        load_grounded_claims(write(tmp_path / "rows.json", rows))
