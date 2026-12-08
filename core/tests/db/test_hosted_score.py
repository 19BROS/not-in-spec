"""The `score` step of a hosted PR run (SCRUM-112 part 4): rows, no-baseline, once per run.

A main run, then PR runs of the Sphinx fixture through the worker, with a fake model under test
(AGENTS.md: never a real LLM). The PR edits `connect()`: its text changes and its parameter
`host` becomes `hostname`, so its items are touched (part A), new (part B) or removed.
"""

import math
import re
from dataclasses import replace
from pathlib import Path
from shutil import copytree

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from notinspec.db import models, reads
from notinspec.db.hosted import HostedService
from notinspec.db.hosted_evaluation import HostedEvaluation
from notinspec.oidc import WorkflowIdentity
from notinspec.pack import pack_inputs
from notinspec.runner import ModelUnavailable
from notinspec.runner.openai_compat import parse_completion
from notinspec.scoring import SCORING_VERSION, IndexStep, model_index_step

FIXTURE = Path(__file__).parents[1] / "fixtures" / "sphinx" / "xml-plain"
MAIN_SHA = "d" * 40
META = {"schema_version": 0, "head_sha": "b" * 40, "base_sha": MAIN_SHA}
WORKFLOW = "team/repo/.github/workflows/check.yml"
EDIT = "Edited in this PR."


def identity(event: str, github_run_id: int, attempt: int = 1) -> WorkflowIdentity:
    pr = event == "pull_request"
    ref = "refs/pull/7/merge" if pr else "refs/heads/main"
    return WorkflowIdentity(
        123, github_run_id, attempt, event, ref, "a" * 40 if pr else MAIN_SHA,
        f"{WORKFLOW}@{ref}", 7 if pr else None, {"repository_visibility": "public"},
    )  # fmt: skip


@pytest.fixture
def service(engine, tmp_path):
    with Session(engine) as session, session.begin():
        session.add(
            models.Project(
                slug="test",
                name="Test",
                repository="team/repo",
                repository_id=123,
                default_branch="main",
                workflow_path=WORKFLOW,
            )  # fmt: skip
        )
    return HostedService(engine, tmp_path / "uploads", tmp_path / "runs", "https://example.org")


def archive(tmp_path: Path, name: str, *, edit: bool = False, config: str = "") -> bytes:
    root = tmp_path / name
    copytree(FIXTURE, root / "xml")
    if edit:
        api = root / "xml" / "api.xml"
        text = api.read_text(encoding="utf-8")
        start = text.index("<desc ", text.index("'fixturelib.connect'"))
        end = text.index("</desc>", start)
        block = text[start:end].replace(
            "Open a connection (reST fields).", f"Open a connection (reST fields). {EDIT}"
        )
        block = re.sub(r">host<", ">hostname<", block)
        api.write_text(text[:start] + block + text[end:], encoding="utf-8")
    (root / "notinspec.yaml").write_text(
        f'project: test\ndocs: {{sphinx_xml: "xml/"}}\n{config}', encoding="utf-8"
    )
    target = tmp_path / f"{name}.tar.gz"
    pack_inputs(root / "notinspec.yaml", target)
    return target.read_bytes()


class Model:
    """Answers `yes`, and something unusable to a prompt with the PR's edit: the edited docs
    are worse for it."""

    def __init__(self):
        self.requests = []
        self.down = False  # True: the model is unavailable, as when the proxy refuses it

    def complete(self, request):
        if self.down:
            raise ModelUnavailable("the proxy does not serve this model now")
        self.requests.append(request)
        edited = any(EDIT in str(message) for message in request.messages)
        content = "it depends" if edited else "yes"
        raw = {
            "choices": [{"message": {"content": content}, "finish_reason": "stop"}],
            "model": request.model,
            "usage": {"prompt_tokens": 300, "completion_tokens": 1},
        }
        return parse_completion(raw, request.model)


QWEN = "qwen3.8-flash-next"


def work(service, model, data: bytes, who: WorkflowIdentity, meta=META) -> str:
    accepted, _ = service.accept(who, data, meta)
    # one model under test, so each PR run has one score point (the default asks three)
    runner = HostedEvaluation(service.engine, model, per_level=None, models=(QWEN,))
    assert service.work_one(evaluation_runner=runner) == accepted["run_id"]
    return accepted["run_id"]


def rows(engine, public_id):
    with Session(engine) as session:
        run = session.scalars(select(models.Run).where(models.Run.public_id == public_id)).one()
        score = session.scalar(select(models.RunScore).where(models.RunScore.run_id == run.id))
        points = session.scalars(
            select(models.ScorePoint).where(models.ScorePoint.run_id == run.id)
        ).all()
        session.expunge_all()
    return run, score, points


def step(service, public_id):
    found = {s["id"]: s for s in service.status(public_id)["steps"]}["score"]
    return found["status"], found["detail"]


def count(engine, table):
    with Session(engine) as session:
        return session.scalar(select(func.count()).select_from(table))


def test_a_pr_run_that_changes_a_section_gets_its_docs_score(service, tmp_path):
    model = Model()
    main = work(service, model, archive(tmp_path, "main"), identity("push", 900))
    assert step(service, main) == (
        "skipped",
        "no calibration step: no earlier main run with answers",
    )
    assert rows(service.engine, main)[1:] == (None, [])
    assert reads.run_score(service.engine, main)["state"] == "not-a-pr"
    assert service.status(main)["score"] is None  # main runs only

    asked = len(model.requests)
    pr = work(service, model, archive(tmp_path, "pr", edit=True), identity("pull_request", 901))
    new_calls = len(model.requests) - asked
    run, score, points = rows(service.engine, pr)
    assert run.status == "done" and run.baseline_run_id is not None

    (point,) = points
    assert point.model == QWEN and point.mode == "base"
    assert point.count_a > 0 and point.count_b > 0 and point.count_removed > 0
    # only the touched items were asked again, k = 3 each in gold (none asks no docs: its
    # requests are the same, except for the new items)
    assert new_calls < asked
    assert point.e is not None and point.e < 0  # the edit made answers unusable
    assert point.se is not None and point.se > 0 and point.z == pytest.approx(point.e / point.se)
    assert set(point.per_level) <= {"L0", "L1"} and point.per_level["L0"] < 0

    assert score is not None
    assert (score.z, score.hard, score.fails) == (point.z, False, False)  # 1 model: warns only
    assert score.score is not None and 0 <= score.score < 5
    assert (score.threshold, score.scoring_version) == (5, SCORING_VERSION)
    assert score.models == [{"model": point.model, "mode": "base", "provider": "fiit"}]
    assert run.verdict == "pass"
    # a clear drop, below the threshold, but with one model the score only warns
    assert step(service, pr) == (
        "done",
        f"score {score.score} / 100 · 1 model · below 5 (warns only)",
    )

    with Session(service.engine) as session:
        states = session.execute(select(models.ModelState.model, models.ModelState.state)).all()
    assert [tuple(s) for s in states] == [(QWEN, "calibrating")]

    view = reads.run_score(service.engine, pr)
    assert view is not None
    assert (view["state"], view["score"], view["threshold"], view["warning"]) == (
        "scored", score.score, 5, False,
    )  # fmt: skip
    assert view["removed"] == point.count_removed
    assert score.baseline_items == view["baseline_items"] and score.baseline_items > 0
    assert view["removed_warning"] == (point.count_removed > 0.2 * score.baseline_items)
    assert [(m["model"], m["count_a"], m["count_b"]) for m in view["models"]] == [
        (point.model, point.count_a, point.count_b)
    ]
    field = service.status(pr)["score"]  # with the comment's sentences for the web
    assert field["headline"].startswith(f"Docs score {score.score} / 100")
    assert field["gate"].startswith("A score below 5 is a warning")

    # a rerun of the same PR commit asks no model and gets a score of its own
    asked = len(model.requests)
    again = work(
        service, model, archive(tmp_path, "pr2", edit=True), identity("pull_request", 901, 2)
    )
    assert len(model.requests) == asked
    _, second, second_points = rows(service.engine, again)
    assert second is not None and second.id != score.id and second.run_id != score.run_id
    assert (second.score, second.z) == (score.score, score.z)
    assert [(p.count_a, p.count_b, p.count_removed) for p in second_points] == [
        (point.count_a, point.count_b, point.count_removed)
    ]
    assert count(service.engine, models.ModelState) == 1  # still calibrating: no new row


def test_the_threshold_comes_from_the_config_and_a_failing_score_only_warns(
    service, tmp_path, monkeypatch
):
    from notinspec import scoring

    model = Model()
    work(service, model, archive(tmp_path, "main"), identity("push", 900))
    # a hard fail needs 2 models: pretend this run's one model is two
    real = scoring.score_run
    monkeypatch.setattr(
        "notinspec.scoring_groups.score_run",
        lambda models, threshold, **kw: replace(
            real(models, threshold, **kw), hard=True, fails=True
        ),
    )
    config = "thresholds: {fail_below_score: 60}\n"
    pr = work(
        service, model, archive(tmp_path, "pr", edit=True, config=config),
        identity("pull_request", 901),
    )  # fmt: skip
    run, score, _ = rows(service.engine, pr)
    assert score is not None and score.threshold == 60 and score.fails
    assert run.verdict == "pass"  # WARN_ONLY
    assert step(service, pr)[1].endswith(" · below 60 (warns only)")
    view = reads.run_score(service.engine, pr)
    assert view is not None and view["warning"] and view["fails"]

    # once scores may fail, the same score fails the run
    monkeypatch.setattr("notinspec.scoring_groups.WARN_ONLY", False)
    again = work(
        service, model, archive(tmp_path, "pr2", edit=True, config=config),
        identity("pull_request", 902),
    )  # fmt: skip
    assert rows(service.engine, again)[0].verdict == "fail"
    assert step(service, again)[1].endswith(" · below 60 (fails)")
    view = reads.run_score(service.engine, again)
    assert view is not None and view["fails"] and not view["warning"]
    # the comment is written before the verdict is stored: it must not say "warn only"
    comment = rows(service.engine, again)[0].comment_md
    assert "Docs score" in comment and "warn only" not in comment


def test_a_pr_run_without_a_baseline_has_no_score(service, tmp_path):
    model = Model()
    meta = META | {"base_sha": "e" * 40}  # no main run of that commit
    pr = work(
        service, model, archive(tmp_path, "pr", edit=True), identity("pull_request", 901), meta
    )
    run, score, points = rows(service.engine, pr)
    assert (run.status, run.verdict, score, points) == ("done", None, None, [])
    assert step(service, pr) == ("done", "no score: no baseline")
    view = reads.run_score(service.engine, pr)
    assert view is not None and (view["state"], view["score"], view["models"]) == (
        "no-baseline", None, [],
    )  # fmt: skip
    assert (view["baseline_items"], view["removed_warning"]) == (None, False)
    field = service.status(pr)["score"]  # the API says why there is no score
    assert field is not None and (field["state"], field["score"]) == ("no-baseline", None)
    assert (field["headline"], field["notes"], field["gate"]) == (
        "No docs score: no main run of the base commit", [], None,
    )  # fmt: skip
    assert count(service.engine, models.ModelState) == 0
    assert reads.run_score(service.engine, "unknown") is None


def test_a_repeated_pass_does_not_store_the_score_twice(service, tmp_path):
    from notinspec.db.hosted_score import store_score

    model = Model()
    work(service, model, archive(tmp_path, "main"), identity("push", 900))
    pr = work(service, model, archive(tmp_path, "pr", edit=True), identity("pull_request", 901))
    before = (count(service.engine, models.RunScore), count(service.engine, models.ScorePoint))
    with Session(service.engine) as session, session.begin():
        run = session.scalars(select(models.Run).where(models.Run.public_id == pr)).one()
        stored = store_score(session, run, 5)  # a pass that ran the step again
        assert stored.score is not None and stored.models == 1
        assert stored.detail.startswith(f"score {stored.score.score} / 100")
    after = (count(service.engine, models.RunScore), count(service.engine, models.ScorePoint))
    assert before == after == (1, 1)


def test_a_broken_score_step_does_not_fail_the_run(service, tmp_path, monkeypatch):
    def broken(*args, **kwargs):
        raise RuntimeError("broken")

    model = Model()
    work(service, model, archive(tmp_path, "main"), identity("push", 900))
    monkeypatch.setattr("notinspec.db.hosted.store_score", broken)
    pr = work(service, model, archive(tmp_path, "pr", edit=True), identity("pull_request", 901))
    run, score, _ = rows(service.engine, pr)
    assert (run.status, run.verdict, run.error, score) == ("done", None, None, None)
    status, detail = step(service, pr)
    assert status == "failed" and detail.startswith("The docs score failed")
    assert "| L0 |" in run.comment_md  # the results comment is still there
    view = reads.run_score(service.engine, pr)
    assert view is not None and view["state"] == "failed"


# --- calibration (SCORING_PLAN §5.2, §6.1, §7, §8.1, §9; SCRUM-120 part A) ------------------


def step_points(engine, public_id):
    with Session(engine) as session:
        run = session.scalars(select(models.Run).where(models.Run.public_id == public_id)).one()
        found = session.scalars(
            select(models.ScorePoint).where(models.ScorePoint.run_id == run.id)
        ).all()
        session.expunge_all()
    return run, found


def states(engine):
    with Session(engine) as session:
        found = session.execute(
            select(models.ModelState.model, models.ModelState.state).order_by(models.ModelState.id)
        )
        return [tuple(row) for row in found]


def test_a_main_run_that_touched_items_is_a_calibration_step(service, tmp_path):
    model = Model()
    first = work(service, model, archive(tmp_path, "main"), identity("push", 900))
    assert step(service, first) == (
        "skipped",
        "no calibration step: no earlier main run with answers",
    )
    assert step_points(service.engine, first)[1] == []
    assert states(service.engine) == [(QWEN, "calibrating")]

    second = work(service, model, archive(tmp_path, "main2", edit=True), identity("push", 901))
    run, (point,) = step_points(service.engine, second)
    previous, _ = step_points(service.engine, first)
    assert (run.verdict, rows(service.engine, second)[1]) == (None, None)  # no run_score
    assert (point.model, point.mode, point.previous_run_id) == (QWEN, "base", previous.id)
    assert point.e is not None and point.e < 0 and point.z == pytest.approx(point.e / point.se)
    assert point.count_a > 0 and point.count_b > 0
    assert point.items is not None and point.items >= point.count_a + point.count_b
    assert point.mean_before is not None  # the first main run had the model
    assert (point.m, point.s, point.steps) == (None, None, None)
    touched = point.count_a + point.count_b
    assert step(service, second) == (
        "done",
        f"calibration step · 1 model · {touched} touched items since {first}",
    )
    assert reads.run_score(service.engine, second)["state"] == "not-a-pr"

    # the same docs again: nothing touched, no step
    third = work(service, model, archive(tmp_path, "main3", edit=True), identity("push", 902))
    assert step_points(service.engine, third)[1] == []
    assert step(service, third) == ("done", f"no calibration step: no item touched since {second}")
    assert states(service.engine) == [(QWEN, "calibrating")]  # calibration is off

    history = reads.score_history(service.engine, "test")
    assert history is not None
    assert (history["project"], history["calibration"]) == ("test", "off")
    assert history["models"] == [
        {"model": QWEN, "state": "calibrating", "steps": 1, "m": None, "s": None}
    ]
    (only,) = history["points"]
    assert (only["run_id"], only["kind"], only["trigger"]) == (second, "main-step", "push")
    assert (only["commit_sha"], only["z"], only["score"]) == (MAIN_SHA, None, None)
    expected = model_index_step(
        100.0, IndexStep(QWEN, touched / point.items, point.e, point.mean_before)
    )
    assert only["index"] == {QWEN: pytest.approx(expected)}
    assert only["index_combined"] == pytest.approx(expected)  # one model: its own index
    assert (only["cusum"], only["cusum_alert"]) == (None, False)
    assert reads.score_history(service.engine, "unknown") is None


def test_a_broken_calibration_step_fails_only_the_step(service, tmp_path, monkeypatch):
    def broken(*args, **kwargs):
        raise RuntimeError("broken")

    monkeypatch.setattr("notinspec.db.hosted.store_step", broken)
    main = work(service, Model(), archive(tmp_path, "main"), identity("push", 900))
    status, detail = step(service, main)
    assert status == "failed" and detail.startswith("The calibration step failed")
    assert rows(service.engine, main)[0].status == "done"


def _history(engine, first_main: str, values: list[float]) -> None:
    """Steps for QWEN: the real first main run, then fake main runs (no inputs read, so never a
    previous main run or a baseline), one `score_point` each."""
    with Session(engine) as session, session.begin():
        project = session.scalars(select(models.Project)).one()
        real = session.scalars(select(models.Run).where(models.Run.public_id == first_main)).one()
        run_ids = [real.id]
        for i in range(len(values) - 1):
            fake = models.Run(
                public_id=f"fake-{i}", project_id=project.id, trigger="push", status="done",
                tool_version="0", commit_sha=f"{i:040x}", ref="refs/heads/main",
            )  # fmt: skip
            session.add(fake)
            session.flush()
            run_ids.append(fake.id)
        session.add_all(
            models.ScorePoint(
                run_id=run_id,
                model=QWEN,
                mode="base",
                e=e,
                se=0.1,
                z=e / 0.1,
                per_level={},
                count_a=1,
                count_b=0,
                count_removed=0,
                scoring_version=SCORING_VERSION,
            )  # fmt: skip
            for run_id, e in zip(run_ids, values, strict=True)
        )


def _set_calibration(engine, value: str) -> None:
    with Session(engine) as session, session.begin():
        session.scalars(select(models.Project)).one().calibration = value


def test_with_calibration_on_and_20_steps_a_pr_is_calibrated(service, tmp_path):
    from notinspec.scoring import CalibrationStep, calibrated_z, calibration_stats

    model = Model()
    main = work(service, model, archive(tmp_path, "main"), identity("push", 900))
    values = [0.0] * 10 + [-0.1] * 10
    _history(service.engine, main, values)
    with Session(service.engine) as session:
        ids = session.scalars(
            select(models.ScorePoint.run_id)
            .where(models.ScorePoint.e.is_not(None))
            .order_by(models.ScorePoint.run_id)
        ).all()[:20]
    found = [CalibrationStep(run_id, e, 0.1) for run_id, e in zip(ids, values, strict=True)]

    # off: base mode, as without any history
    off = work(service, model, archive(tmp_path, "pr", edit=True), identity("pull_request", 901))
    _, off_score, (off_point,) = rows(service.engine, off)
    assert off_point.mode == "base" and off_point.z == pytest.approx(off_point.e / off_point.se)
    assert (off_point.m, off_point.s, off_point.steps) == (None, None, None)
    assert off_score.models[0]["mode"] == "base"
    assert states(service.engine) == [(QWEN, "calibrating")]

    _set_calibration(service.engine, "on")
    on = work(service, model, archive(tmp_path, "pr2", edit=True), identity("pull_request", 902))
    _, on_score, (on_point,) = rows(service.engine, on)
    stats = calibration_stats(found)
    assert stats is not None
    m, s = stats.m, stats.s
    assert on_point.mode == "calibrated" and on_score.models[0]["mode"] == "calibrated"
    assert (on_point.m, on_point.s, on_point.steps) == (pytest.approx(m), pytest.approx(s), 20)
    assert on_point.se == pytest.approx(off_point.se)  # SE is the same in both modes
    assert on_point.z == pytest.approx(calibrated_z(on_point.e, on_point.se, found))
    assert on_point.count_b > 0  # its new items were expected from the window
    assert states(service.engine) == [(QWEN, "calibrating"), (QWEN, "active")]
    view = reads.run_score(service.engine, on)
    assert view is not None and view["models"][0]["mode"] == "calibrated"

    history = reads.score_history(service.engine, "test")
    assert history is not None and history["calibration"] == "on"
    (qwen,) = history["models"]
    assert (qwen["state"], qwen["steps"]) == ("active", 20)
    assert (qwen["m"], qwen["s"]) == (pytest.approx(m), pytest.approx(s))
    prs = [p for p in history["points"] if p["kind"] == "pr"]
    assert [p["run_id"] for p in prs] == [off, on]
    # the same PR twice: only its latest run counts in the CUSUM
    assert prs[0]["cusum"] is None and prs[1]["cusum"] == min(0.0, on_score.z + 0.5)
    assert len([p for p in history["points"] if p["kind"] == "main-step"]) == 20
    assert len(reads.score_history(service.engine, "test", limit=3)["points"]) == 3


def test_19_steps_keep_a_pr_in_base_mode(service, tmp_path):
    model = Model()
    main = work(service, model, archive(tmp_path, "main"), identity("push", 900))
    _history(service.engine, main, [0.0] * 10 + [-0.1] * 9)
    _set_calibration(service.engine, "on")
    pr = work(service, model, archive(tmp_path, "pr", edit=True), identity("pull_request", 901))
    _, _, (point,) = rows(service.engine, pr)
    assert point.mode == "base" and point.z == pytest.approx(point.e / point.se)
    assert states(service.engine) == [(QWEN, "calibrating")]


def test_model_states_follow_the_switch_and_the_models(engine):
    from notinspec.db.calibration import latest_states, update_states

    with Session(engine) as session, session.begin():
        project = models.Project(slug="p", name="P", calibration="on")
        session.add(project)
        session.flush()
        runs = []
        for i in range(20):
            run = models.Run(
                public_id=f"r{i}", project_id=project.id, trigger="push", status="done",
                tool_version="0",
            )  # fmt: skip
            session.add(run)
            session.flush()
            runs.append(run.id)
        session.add_all(
            models.ScorePoint(
                run_id=run_id,
                model="a",
                mode="base",
                e=0.0,
                se=0.1,
                z=0.0,
                per_level={},
                count_a=1,
                count_b=0,
                count_removed=0,
                scoring_version=SCORING_VERSION,
            )  # fmt: skip
            for run_id in runs
        )
        update_states(session, project, ["a", "b"])
        assert latest_states(session, project.id) == {"a": "active", "b": "calibrating"}
        update_states(session, project, ["a", "b"])  # nothing changed: no new row
        project.calibration = "off"
        update_states(session, project, ["a", "b"])
        assert latest_states(session, project.id) == {"a": "calibrating", "b": "calibrating"}
        # a main run without `b`: it is retired; a PR run never retires anything
        update_states(session, project, ["a"])
        assert latest_states(session, project.id)["b"] == "calibrating"
        update_states(session, project, ["a"], retire_others=True)
        assert latest_states(session, project.id) == {"a": "calibrating", "b": "retired"}
        update_states(session, project, ["a", "b"])  # back in the models: calibrating again
        assert latest_states(session, project.id)["b"] == "calibrating"
        found = session.scalars(
            select(models.ModelState.state)
            .where(models.ModelState.model == "b")
            .order_by(models.ModelState.id)
        ).all()
    assert found == ["calibrating", "retired", "calibrating"]


def test_the_history_chains_the_index_and_runs_the_cusum(engine):
    with Session(engine) as session, session.begin():
        project = models.Project(slug="p", name="P")
        session.add(project)
        session.flush()

        def run(public_id, trigger="push", pr=None):
            row = models.Run(
                public_id=public_id, project_id=project.id, trigger=trigger, status="done",
                tool_version="0", pr_number=pr,
            )  # fmt: skip
            session.add(row)
            session.flush()
            return row.id

        def point(run_id, model, e, items=10, mean_before=0.5):
            session.add(
                models.ScorePoint(
                    run_id=run_id,
                    model=model,
                    mode="base",
                    e=e,
                    se=0.1,
                    z=None if e is None else e / 0.1,
                    per_level={},
                    count_a=2,
                    count_b=0,
                    count_removed=0,
                    scoring_version=SCORING_VERSION,
                    items=items,
                    mean_before=mean_before,
                )  # fmt: skip
            )

        def scored(run_id, z):
            session.add(
                models.RunScore(
                    run_id=run_id,
                    z=z,
                    score=50,
                    hard=True,
                    fails=False,
                    threshold=5,
                    models=[],
                    scoring_version=SCORING_VERSION,
                )  # fmt: skip
            )

        first = run("m1")
        point(first, "a", -0.25)  # r = 0.2 · −0.25 / 0.5 = −0.1
        point(first, "b", 0.25, mean_before=None)  # b was not in the run before
        run("m-no-step")  # no point: not on the timeline
        second = run("m2")
        point(second, "a", 0.5)  # r = +0.2
        point(second, "b", -0.5)  # r = −0.2
        scored(run("pr1", "pull_request", 1), -3.0)
        scored(run("pr2a", "pull_request", 2), -1.0)
        scored(run("pr2b", "pull_request", 2), -4.0)  # PR 2's latest run
        scored(run("pr3", "pull_request", 3), -9.0)  # closed without merging
        session.add(models.PrClosed(project_id=project.id, pr_number=3, github_run_id=1, claims={}))
    history = reads.score_history(engine, "p")
    assert history is not None
    points = {p["run_id"]: p for p in history["points"]}
    assert list(points) == ["m1", "m2", "pr1", "pr2a", "pr2b", "pr3"]
    assert points["m1"]["index"] == {"a": pytest.approx(90.0), "b": 100.0}  # b starts here
    assert points["m1"]["index_combined"] == pytest.approx(90.0)  # only a was there before
    assert points["m2"]["index"] == {"a": pytest.approx(108.0), "b": pytest.approx(80.0)}
    combined = 90.0 * math.sqrt(1.2 * 0.8)
    assert points["m2"]["index_combined"] == pytest.approx(combined)
    # CUSUM: −3 + 0.5 = −2.5; −2.5 − 4 + 0.5 = −6 < −5 → alert, back to 0
    assert (points["pr1"]["cusum"], points["pr1"]["cusum_alert"]) == (-2.5, False)
    assert points["pr2a"]["cusum"] is None
    assert (points["pr2b"]["cusum"], points["pr2b"]["cusum_alert"]) == (0.0, True)
    assert (points["pr3"]["cusum"], points["pr3"]["z"]) == (None, -9.0)
    assert all(p["kind"] == "pr" for k, p in points.items() if k.startswith("pr"))
    assert history["models"] == [
        {"model": "a", "state": "calibrating", "steps": 2, "m": None, "s": None},
        {"model": "b", "state": "calibrating", "steps": 2, "m": None, "s": None},
    ]


def test_a_main_run_without_evaluation_is_never_the_previous_main_run(service, tmp_path):
    model = Model()
    first = work(service, model, archive(tmp_path, "main"), identity("push", 900))
    accepted, _ = service.accept(identity("push", 901), archive(tmp_path, "bare"), META)
    assert service.work_one() == accepted["run_id"]  # evaluation off: no results
    assert rows(service.engine, accepted["run_id"])[0].status == "done"

    third = work(service, model, archive(tmp_path, "main3", edit=True), identity("push", 902))
    previous, _ = step_points(service.engine, first)
    _, (point,) = step_points(service.engine, third)
    assert point.previous_run_id == previous.id and point.e is not None
    assert step(service, third)[1].endswith(f"since {first}")


def test_a_run_where_the_model_has_no_answers_is_never_its_step_base(service, tmp_path):
    """Case 1 of the review of #226: the model was unavailable in run B, so B has no step for
    it, and C is compared with A: B's docs change is in C's step, not lost."""
    model = Model()
    first = work(service, model, archive(tmp_path, "a"), identity("push", 900))
    model.down = True
    b = work(service, model, archive(tmp_path, "b", edit=True), identity("push", 901))
    assert step_points(service.engine, b)[1] == []
    model.down = False
    c = work(service, model, archive(tmp_path, "c", edit=True), identity("push", 902))
    a_row, _ = step_points(service.engine, first)
    _, (point,) = step_points(service.engine, c)
    assert point.previous_run_id == a_row.id
    assert point.e is not None and point.e < 0 and point.count_a > 0  # B's edit counts here
    assert step(service, c)[1].endswith(f"since {first}")


def test_a_paused_main_run_never_counts_a_change_twice(service, tmp_path, monkeypatch):
    """Case 2 of the review of #226: run 1 waits for a retry while run 2 finishes and is
    compared with run 0. When run 1 finishes, a later main run has the model's step, so run 1
    stores none."""
    from notinspec.db.hosted_score import store_step

    def later(*args, **kwargs):
        raise RuntimeError("the step runs below, in another order")

    model = Model()
    monkeypatch.setattr("notinspec.db.hosted.store_step", later)
    zero = work(service, model, archive(tmp_path, "r0"), identity("push", 900))
    one = work(service, model, archive(tmp_path, "r1", edit=True), identity("push", 901))
    two = work(service, model, archive(tmp_path, "r2", edit=True), identity("push", 902))
    ids = {key: step_points(service.engine, key)[0].id for key in (zero, one, two)}
    with Session(service.engine) as session, session.begin():
        session.get_one(models.Run, ids[one]).status = "running"  # paused for a retry
        stored = store_step(session, session.get_one(models.Run, ids[two]))
        (point,) = stored.points
        assert point.previous_run_id == ids[zero] and point.e is not None and point.e < 0
    with Session(service.engine) as session, session.begin():
        run = session.get_one(models.Run, ids[one])
        run.status = "done"
        stored = store_step(session, run)
        assert stored.points == () and stored.later == (QWEN,)
        assert stored.detail.endswith(f"{QWEN}: a later main run has the step")
    assert step_points(service.engine, one)[1] == []
