"""The worker's L2 inputs, without a database: claims of the run folder, allowed models, calls."""

import json
from pathlib import Path
from typing import Any

import pytest

from notinspec.claims import MemoryCallLog
from notinspec.config import load_config
from notinspec.db.hosted_l2 import HostedL2, l2_off
from notinspec.ingestion import Ingestion, ingest
from notinspec.jev import LocalNliSource
from notinspec.nli import ARGMAX, NliScores
from notinspec.pipeline import Plan, Profile, generation_input, plan_items
from notinspec.runner import ChatRequest, Completion, ModelClient
from notinspec.tasks.l2_writer import L2_WRITER_MODEL

CORE = Path(__file__).parents[2]
HEADER = CORE / "tests" / "claims" / "fixtures" / "run009-claims-cut.json"
ROWS = CORE / "tests" / "crosscheck" / "fixtures" / "run009-k2-claims.json"


def write_claims(folder: Path) -> None:
    """A real claims.json of run 009 (its header and rows), as the worker writes it."""
    doc = json.loads(HEADER.read_text(encoding="utf-8"))
    doc["claims"] = json.loads(ROWS.read_text(encoding="utf-8"))
    (folder / "claims.json").write_text(json.dumps(doc), encoding="utf-8")


@pytest.fixture(scope="module")
def urllib3(tmp_path_factory: pytest.TempPathFactory) -> Ingestion:
    config = load_config(CORE / "examples" / "sphinx" / "urllib3" / "notinspec.yaml")
    return ingest(config, output=tmp_path_factory.mktemp("ingest"))


class Fiit:
    def __init__(self) -> None:
        self.requests: list[ChatRequest] = []

    def complete(self, request: ChatRequest) -> Completion:
        self.requests.append(request)
        claim = request.messages[1].content.split("Claim: ")[1]
        content = json.dumps(
            {
                "question": "Which fact is it?",
                "answer": claim,
                "paraphrases": ["Name the fact.", "What is it?"],
                "other_answers": [],
            }
        )
        return Completion(content, None, "stop", request.model, {"content": content})


class Nli:
    model_id = "stub"
    revision = "0"
    decision_rule = ARGMAX

    def score(self, pairs: Any) -> list[NliScores]:
        return [NliScores(0.9, 0.05, 0.05) for _ in pairs]


def generate(
    ingestion: Ingestion, folder: Path, fiit: Fiit, calls: MemoryCallLog, allowed: tuple[str, ...]
) -> Plan:
    l2 = HostedL2(ModelClient(fiit), LocalNliSource(Nli()))
    given = generation_input(
        ingestion.inventory,
        ingestion.conflicts,
        ingestion.chunks,
        ingestion.project,
        ingestion.input_hash,
    )
    generator = l2.generator("run-1", folder, calls, allowed_models=allowed, cap=1)
    return plan_items(given, Profile(levels=("L2",)), generators={"L2": generator})


def l2_state(plan: Plan) -> tuple[str, str | None]:
    state = next(s for s in plan.levels if s.level == "L2")
    return state.availability, state.reason


def test_items_from_the_claims_of_the_run_folder(urllib3: Ingestion, tmp_path: Path) -> None:
    write_claims(tmp_path)
    fiit, calls = Fiit(), MemoryCallLog()
    plan = generate(urllib3, tmp_path, fiit, calls, ())
    assert l2_state(plan) == ("available", None)
    assert [i.level for i in plan.items] == ["L2"]
    # every raw answer of the writer is logged, under this run
    assert [(c.run_id, c.role, c.model) for c in calls.calls] == [
        ("run-1", "task-writer", L2_WRITER_MODEL)
    ] * len(fiit.requests)
    assert all(c.response is not None for c in calls.calls)


def test_run_without_claims(urllib3: Ingestion, tmp_path: Path) -> None:
    fiit = Fiit()
    plan = generate(urllib3, tmp_path, fiit, MemoryCallLog(), ())
    assert l2_state(plan) == ("skipped", "This run has no grounded claims")
    assert fiit.requests == []


def test_project_must_allow_the_writer_model(urllib3: Ingestion, tmp_path: Path) -> None:
    write_claims(tmp_path)
    fiit = Fiit()
    plan = generate(urllib3, tmp_path, fiit, MemoryCallLog(), ("qwen/qwen3.8-27b",))
    assert l2_state(plan) == ("skipped", f"The project does not allow {L2_WRITER_MODEL}")
    assert fiit.requests == []
    allowed = generate(urllib3, tmp_path, fiit, MemoryCallLog(), (L2_WRITER_MODEL,))
    assert l2_state(allowed) == ("available", None)


def test_claims_that_cannot_be_read_fail_only_l2(urllib3: Ingestion, tmp_path: Path) -> None:
    (tmp_path / "claims.json").write_text('{"schema_version": 99, "claims": []}')
    availability, reason = l2_state(generate(urllib3, tmp_path, Fiit(), MemoryCallLog(), ()))
    assert availability == "failed"
    assert reason is not None and "schema version 99" in reason
    assert str(tmp_path) not in reason  # shown on the web: no server paths


def test_worker_with_claims_off(urllib3: Ingestion) -> None:
    given = generation_input(
        urllib3.inventory, urllib3.conflicts, urllib3.chunks, "urllib3", urllib3.input_hash
    )
    plan = plan_items(given, Profile(levels=("L2",)), generators={"L2": l2_off})
    assert l2_state(plan) == ("skipped", "Claims are off on this server")
