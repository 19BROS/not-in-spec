"""K1 and K4 on the whole urllib3 and hydra-zen docs (`core/examples/sphinx/`).

`fixtures/run011-urllib3-changes.json`: the `Change` candidates of `claims.changes_from_claims`
on the kept claims of all of urllib3 in run 011 (`experiments/nli/runs/011-fiit-batching`, FIIT
extractors), 35 changes, 17 of them removals (`Retry(method_whitelist)`, `HTTPResponse(strict)`,
`urllib3.contrib.appengine.AppEngineManager`, …). Written with `dataclasses.asdict`.
"""

import json
from collections import Counter
from pathlib import Path

import pytest

from notinspec.chunking import Chunk
from notinspec.config import load_config
from notinspec.crosscheck import check_calls_against_changes, check_calls_against_signatures
from notinspec.examples import ExampleCallRecords, example_call_records
from notinspec.examples.extract import Example
from notinspec.ingestion import ingest
from notinspec.inventory import Change, Inventory, Source

CORE = Path(__file__).parents[2]
RUN011_CHANGES = Path(__file__).parent / "fixtures" / "run011-urllib3-changes.json"

type Examples = tuple[tuple[Example, ExampleCallRecords], ...]


def _change(row: dict[str, object]) -> Change:
    sources = tuple(Source(**s) for s in row.pop("sources"))  # type: ignore[attr-defined]
    return Change(sources=sources, **row)  # type: ignore[arg-type]


@pytest.fixture(scope="module")
def urllib3_examples(urllib3_chunks: list[Chunk], urllib3_inventory: Inventory) -> Examples:
    return example_call_records(urllib3_chunks, urllib3_inventory)


def test_urllib3_examples_fit_their_signatures(
    urllib3_chunks: list[Chunk], urllib3_inventory: Inventory, urllib3_examples: Examples
) -> None:
    """urllib3's 116 example calls have no issue K1 reports. 11 calls of its own packages are
    not in the inventory: 10 inherited members (`ProxyManager.request`, #88) and
    `urllib3.HTTPHeaderDict`, which the API reference does not document. K1 reports neither."""
    calls = [c for _, r in urllib3_examples for c in r.calls]
    assert len(calls) == 116
    assert [i for c in calls for i in c.issues] == []
    own = [
        u.path
        for _, r in urllib3_examples
        for u in r.unresolved
        if u.reason == "not-in-inventory" and (u.path or "").startswith("urllib3")
    ]
    assert len(own) == 11 and "urllib3.HTTPHeaderDict" in own
    findings = check_calls_against_signatures(urllib3_examples, urllib3_chunks, urllib3_inventory)
    assert findings == ()


def test_urllib3_examples_use_no_removed_name(
    urllib3_chunks: list[Chunk], urllib3_inventory: Inventory, urllib3_examples: Examples
) -> None:
    """Neither the 3 version directives (all `deprecated`) nor the 17 removals in the changelog
    give a finding: no example of the docs uses a removed name, and the migration guide shows
    only new code."""
    changes = [_change(r) for r in json.loads(RUN011_CHANGES.read_text(encoding="utf-8"))]
    assert Counter(c.kind for c in changes) == {"deprecated": 18, "removed": 17}
    assert Counter(c.kind for c in urllib3_inventory.changes) == {"deprecated": 3}
    for given in (None, (*urllib3_inventory.changes, *changes)):
        assert (
            check_calls_against_changes(
                urllib3_examples, urllib3_chunks, urllib3_inventory, changes=given
            )
            == ()
        )


@pytest.fixture(scope="module")
def hydra_zen(tmp_path_factory: pytest.TempPathFactory) -> tuple[list[Chunk], Inventory]:
    config = load_config(CORE / "examples" / "sphinx" / "hydra-zen" / "notinspec.yaml")
    ingestion = ingest(config, output=tmp_path_factory.mktemp("hydra-zen"))
    return list(ingestion.chunks), ingestion.inventory


def test_hydra_zen_incomplete_signature_line(hydra_zen: tuple[list[Chunk], Inventory]) -> None:
    """hydra-zen documents `zen(func, /, pre_call, ZenWrapper)`, without defaults, and its
    `Parameters` entries name `unpack_kwargs`, `exclude`, … and call `pre_call` and
    `ZenWrapper` optional. Of the 74 issues of its examples, all on `zen()`, K1 keeps the one
    the entries do not explain: `zen(pre_call=…)(f1)` leaves out `func`, which both the line
    and its entry require (the decorator form is not in the docs' signature)."""
    chunks, inventory = hydra_zen
    examples = example_call_records(chunks, inventory)
    issues = Counter((c.symbol, i.kind) for _, r in examples for c in r.calls for i in c.issues)
    assert issues == {
        ("hydra_zen.zen", "missing-required"): 67,
        ("hydra_zen.zen", "unknown-parameter"): 7,
    }
    (finding,) = check_calls_against_signatures(examples, chunks, inventory)
    assert (finding.kind, finding.subject, finding.confidence) == (
        "missing-required",
        "hydra_zen.zen",
        "high",
    )
    assert "leaves out `func`" in finding.message
    call = next(e for e in finding.evidence if e.kind == "call_record")
    assert call.quote == ">>> zf1 = zen(pre_call=lambda cfg: random.seed(cfg.seed))(f1)"
    assert check_calls_against_changes(examples, chunks, inventory) == ()
