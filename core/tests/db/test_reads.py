"""What the web reads about runs (notinspec.db.reads), against a real Postgres."""

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from notinspec.cli import main
from notinspec.db import models, reads, rows, save
from notinspec.db.importer import import_runs
from notinspec.findings import Evidence, Finding

TRIO = Path(__file__).parents[2] / "examples" / "sphinx" / "trio" / "notinspec.yaml"


@pytest.fixture(scope="module")
def demo_run(tmp_path_factory: pytest.TempPathFactory) -> Path:
    runs = tmp_path_factory.mktemp("runs")
    assert main(["demo", "--config", str(TRIO), "--runs-dir", str(runs), "--no-claims"]) == 0
    (folder,) = runs.iterdir()
    return folder


def test_imported_run_is_listed_with_its_counts_and_document(
    engine: Engine, demo_run: Path
) -> None:
    import_runs(engine, demo_run.parent)
    run_json = json.loads((demo_run / "run.json").read_bytes())

    (listed,) = reads.runs(engine)
    assert (listed["id"], listed["project"], listed["status"]) == (
        run_json["id"],
        run_json["project"],
        "done",
    )
    assert listed["counts"] == run_json["counts"]
    assert listed["created_at"].endswith("+00:00")  # UTC whatever the session's time zone
    assert (listed["document"], listed["results"]) == (True, False)
    assert reads.run_document(engine, run_json["id"]) == (demo_run / "run.json").read_bytes()
    assert reads.run_document(engine, "no-such-run") is None


def test_queued_run_without_document_and_results_flag(engine: Engine) -> None:
    with Session(engine) as session, session.begin():
        project = save.project(session, "lib")
        queued = models.Run(
            public_id="r-queued", project_id=project.id, trigger="push", status="queued",
            commit_sha="a" * 40, tool_version="0",
        )  # fmt: skip
        answered = models.Run(
            public_id="r-answered", project_id=project.id, trigger="cli", status="done",
            tool_version="0",
        )  # fmt: skip
        snapshot = models.InputSnapshot(project_id=project.id, input_hash="ih")
        session.add_all([queued, answered, snapshot])
        session.flush()
        item = models.TestItem(
            project_id=project.id, identity_key="k", level="L0", operator_version=1,
            format="python", difficulty="explicit-single-step", chunk_key="c", reference={},
            wording={}, generator_version=1, input_snapshot_id=snapshot.id,
        )  # fmt: skip
        session.add(item)
        session.flush()
        session.add(
            models.Result(
                run_id=answered.id,
                test_item_id=item.id,
                model="m",
                mode="gold",
                status="evaluated",
                score=1.0,
                passed=True,
                error_category="success",
            )  # fmt: skip
        )

    by_id = {r["id"]: r for r in reads.runs(engine)}
    assert by_id["r-queued"]["counts"] is None  # no run.json until the worker is done
    assert by_id["r-queued"]["document"] is False  # so the list does not link the dashboard
    assert (by_id["r-queued"]["commit"], by_id["r-queued"]["trigger"]) == ("a" * 40, "push")
    assert by_id["r-queued"]["results"] is False
    assert by_id["r-answered"]["results"] is True
    assert reads.run_document(engine, "r-queued") is None
    with Session(engine) as session:
        newest = session.scalars(select(models.Run.public_id).order_by(models.Run.id.desc()))
        assert [r["id"] for r in reads.runs(engine, limit=1)] == [newest.first()]


def test_newest_first_by_creation_time_not_by_id(engine: Engine) -> None:
    """An old run imported after a new upload has a higher ID but is listed after it."""
    with Session(engine) as session, session.begin():
        project = save.project(session, "lib")
        session.add(
            models.Run(
                public_id="r-upload", project_id=project.id, trigger="push", status="done",
                tool_version="0", created_at=datetime(2026, 12, 1, tzinfo=UTC),
            )
        )  # fmt: skip
        session.flush()
        session.add(
            models.Run(
                public_id="r-imported", project_id=project.id, trigger="cli", status="done",
                tool_version="0", created_at=datetime(2026, 11, 20, tzinfo=UTC),
            )
        )  # fmt: skip
    assert [r["id"] for r in reads.runs(engine)] == ["r-upload", "r-imported"]


def test_a_run_json_postgres_jsonb_refuses_does_not_break_the_list(engine: Engine) -> None:
    """#136: JSON allows the escape of NUL, Postgres jsonb does not; that run gets counts None."""
    with Session(engine) as session, session.begin():
        project = save.project(session, "lib")
        for public_id, citation in (("r-nul", "we\x00"), ("r-ok", "we")):
            run = models.Run(
                public_id=public_id, project_id=project.id, trigger="cli", status="done",
                tool_version="0",
            )  # fmt: skip
            session.add(run)
            session.flush()
            content = json.dumps({"counts": {"files": 1}, "citation": citation}).encode()
            session.add(
                models.RunArtifact(
                    run_id=run.id, name="run.json", media_type="application/json",
                    content=content, sha256="0" * 64,
                )
            )  # fmt: skip
    assert r"\u0000" in json.dumps("we\x00")  # the escape Postgres refuses
    by_id = {r["id"]: r for r in reads.runs(engine)}
    assert (by_id["r-nul"]["counts"], by_id["r-nul"]["document"]) == (None, True)
    assert by_id["r-ok"]["counts"] == {"files": 1}
    assert reads.run_document(engine, "r-nul") is not None  # the dashboard still opens it


def _finding(check: str, confidence: str, quote: str) -> dict[str, object]:
    evidence = (
        Evidence("claim", f"c/{quote}", quote, "s1", chunk_id="c", quote=quote),
        Evidence("signature", "lib.f", "f(x: int)", "s1", chunk_id="c"),
    )
    found = Finding(check, "type-mismatch", "lib.f", "m", confidence, evidence,  # type: ignore[arg-type]
                    versions=(("k2", "1"),))  # fmt: skip
    return rows.plain(found)  # type: ignore[no-any-return]


def test_findings_are_stored_once_per_key_and_read_most_trusted_first(engine: Engine) -> None:
    low = _finding("K5a", "low", "x is a str")
    medium = _finding("K2", "medium", "x is an int")
    with Session(engine) as session, session.begin():
        project = save.project(session, "lib")
        run = models.Run(public_id="r-f", project_id=project.id, trigger="cli", status="done",
                         tool_version="0")  # fmt: skip
        empty = models.Run(public_id="r-none", project_id=project.id, trigger="cli",
                           status="done", tool_version="0")  # fmt: skip
        session.add_all([run, empty])
        session.flush()
        assert save.findings(session, run, [low, medium, low]) == 2
        assert save.findings(session, run, [medium]) == 0  # already stored for this run

    public = reads.findings(engine, "r-f")
    assert public is not None
    assert [f["check"] for f in public] == ["K2"]  # SPEC §6.5: low waits for our review
    found = reads.findings(engine, "r-f", include_low=True)
    assert found is not None
    assert [(f["check"], f["confidence"]) for f in found] == [("K2", "medium"), ("K5a", "low")]
    assert found[0]["key"] == medium["key"]
    assert found[0]["versions"] == {"k2": "1"}
    assert [e["ref"] for e in found[0]["evidence"]] == ["c/x is an int", "lib.f"]
    assert reads.findings(engine, "r-none") == []
    assert reads.findings(engine, "no-such-run") is None


def test_one_key_with_different_content_in_one_call_is_an_error(engine: Engine) -> None:
    first = _finding("K2", "medium", "x is an int")
    with Session(engine) as session, session.begin():
        project = save.project(session, "lib")
        run = models.Run(public_id="r-dup", project_id=project.id, trigger="cli", status="done",
                         tool_version="0")  # fmt: skip
        session.add(run)
        session.flush()
        with pytest.raises(ValueError, match="two different K2 findings"):
            save.findings(session, run, [first, {**first, "message": "other"}])
    assert reads.findings(engine, "r-dup") == []


def test_finding_evidence_names_its_section_and_page(engine: Engine, demo_run: Path) -> None:
    """`section_id` is a hash, so the reader gets the breadcrumb, also without a chunk (K4)."""
    import_runs(engine, demo_run.parent)
    with Session(engine) as session, session.begin():
        run = session.scalars(select(models.Run)).one()
        chunk = session.scalars(select(models.Chunk).order_by(models.Chunk.id)).first()
        assert chunk is not None
        evidence = (
            Evidence("call_record", "call", "f(1)", chunk.section_id, chunk_id=chunk.chunk_key),
            Evidence("change", "change", "f removed in 2", chunk.section_id),
            Evidence("signature", "gone", "f()", "no-such-section"),
        )
        found = Finding("K4", "type-mismatch", "lib.f", "m", "high", evidence)
        save.findings(session, run, [rows.plain(found)])
        public_id, expected = run.public_id, (chunk.breadcrumb, chunk.source)

    views = reads.findings(engine, public_id)
    assert views is not None
    places = {e["ref"]: (e["breadcrumb"], e["source"]) for e in views[0]["evidence"]}
    assert places == {"call": expected, "change": expected, "gone": (None, None)}
