"""Part B of the calibration (SCORING_PLAN §5.2, §8): the replay job of a new model, sentinel
items on main runs, Slack alerts. The Sphinx fixture through the worker with fake models
(AGENTS.md: never a real LLM); alerts go to a fake sender, never to Slack."""

import re
from dataclasses import replace
from pathlib import Path
from shutil import copytree

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from notinspec.alerts import Alerts
from notinspec.cli import main
from notinspec.db import models
from notinspec.db.calibration import request_replay, update_states
from notinspec.db.calibration_replay import CalibrationReplay
from notinspec.db.hosted import HostedService
from notinspec.db.hosted_evaluation import HostedEvaluation
from notinspec.oidc import WorkflowIdentity
from notinspec.pack import pack_inputs
from notinspec.runner import ModelUnavailable, QuotaExhausted
from notinspec.runner.openai_compat import parse_completion
from notinspec.scoring import SCORING_VERSION

FIXTURE = Path(__file__).parents[1] / "fixtures" / "sphinx" / "xml-plain"
MAIN_SHA = "d" * 40
META = {"schema_version": 0, "head_sha": "b" * 40, "base_sha": MAIN_SHA}
WORKFLOW = "team/repo/.github/workflows/check.yml"
EDIT = "Edited in this PR."
QWEN, LUNA = "qwen3.8-flash-next", "gpt-6-luna-fiit"


def identity(event: str, github_run_id: int) -> WorkflowIdentity:
    pr = event == "pull_request"
    ref = "refs/pull/7/merge" if pr else "refs/heads/main"
    return WorkflowIdentity(
        123, github_run_id, 1, event, ref, "a" * 40 if pr else MAIN_SHA,
        f"{WORKFLOW}@{ref}", 7 if pr else None, {"repository_visibility": "public"},
    )  # fmt: skip


class Sender:
    def __init__(self):
        self.sent = []

    def __call__(self, url, body):
        self.sent.append(body["text"])


@pytest.fixture
def sender():
    return Sender()


@pytest.fixture
def service(engine, tmp_path, sender):
    with Session(engine) as session, session.begin():
        session.add(
            models.Project(
                slug="test",
                name="Test",
                repository="team/repo",
                repository_id=123,
                default_branch="main",
                workflow_path=WORKFLOW,
                calibration="on",
            )  # fmt: skip
        )
    return HostedService(
        engine, tmp_path / "uploads", tmp_path / "runs", "https://example.org",
        alerts=Alerts("https://hooks.slack.example/x", send=sender),
    )  # fmt: skip


def archive(tmp_path: Path, name: str, *, edit: bool = False) -> bytes:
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
        'project: test\ndocs: {sphinx_xml: "xml/"}\n', encoding="utf-8"
    )
    target = tmp_path / f"{name}.tar.gz"
    pack_inputs(root / "notinspec.yaml", target)
    return target.read_bytes()


class Model:
    """Answers `yes`; worse with the PR's edit. `drift`: the model behind the name changed, so
    it answers sentinel items (and everything else) with nonsense."""

    def __init__(self):
        self.requests = []
        self.drift = False

    def complete(self, request):
        self.requests.append(request)
        edited = any(EDIT in str(message) for message in request.messages)
        content = "it depends" if edited or self.drift else "yes"
        raw = {
            "choices": [{"message": {"content": content}, "finish_reason": "stop"}],
            "model": request.model,
            "usage": {"prompt_tokens": 300, "completion_tokens": 1},
        }
        return parse_completion(raw, request.model)


def evaluation(service, model, *names):
    return HostedEvaluation(service.engine, model, per_level=None, models=names or (QWEN,))


def work(service, model, data: bytes, who: WorkflowIdentity, *names: str) -> str:
    accepted, _ = service.accept(who, data, META)
    assert (
        service.work_one(evaluation_runner=evaluation(service, model, *names))
        == (accepted["run_id"])
    )
    return accepted["run_id"]


def run_id(engine, public_id: str) -> int:
    with Session(engine) as session:
        return session.scalars(select(models.Run.id).where(models.Run.public_id == public_id)).one()


def points(engine, model: str) -> dict[int, models.ScorePoint]:
    with Session(engine) as session:
        found = session.scalars(
            select(models.ScorePoint).where(
                models.ScorePoint.model == model,
                models.ScorePoint.scoring_version == SCORING_VERSION,
            )
        ).all()
        session.expunge_all()
    return {p.run_id: p for p in found}


def job(engine, model: str) -> models.CalibrationReplay:
    with Session(engine) as session:
        found = session.scalars(
            select(models.CalibrationReplay).where(models.CalibrationReplay.model == model)
        ).one()
        session.expunge(found)
    return found


def job_row(session, model):
    return session.scalars(
        select(models.CalibrationReplay).where(models.CalibrationReplay.model == model)
    ).one()


def test_a_new_model_is_replayed_over_the_main_runs(service, tmp_path):
    model = Model()
    zero = work(service, model, archive(tmp_path, "r0"), identity("push", 900))
    one = work(service, model, archive(tmp_path, "r1", edit=True), identity("push", 901))
    two = work(service, model, archive(tmp_path, "r2"), identity("push", 902))
    ids = {key: run_id(service.engine, key) for key in (zero, one, two)}
    assert set(points(service.engine, QWEN)) == {ids[one], ids[two]}  # the normal steps
    assert points(service.engine, LUNA) == {}

    with Session(service.engine) as session, session.begin():
        request_replay(session, session.scalars(select(models.Project)).one().id, LUNA)
    replayer = evaluation(service, model)
    replay = CalibrationReplay(service.engine, replayer, service.runs_dir, runs_per_pass=1)
    # qwen was new on the project too, so its job was queued with its first run: it has its
    # steps from the normal runs and asks nothing
    before = len(model.requests)
    qwen = replay.run_one()
    assert qwen is not None and (qwen.model, qwen.status, qwen.replayed) == (QWEN, "done", 0)
    assert len(model.requests) == before

    first = replay.run_one()  # run 2 against run 1: run 1 costs only its touched items
    assert first is not None and (first.model, first.status, first.replayed) == (LUNA, "pending", 1)
    asked = [r for r in model.requests[before:] if r.model == LUNA]
    assert asked and all(r.model == LUNA for r in model.requests[before:])
    full = len(asked)
    second = replay.run_one()  # run 1 against run 0: run 0 costs only its touched items
    assert second is not None and (second.status, second.replayed) == ("done", 1)
    assert second.detail == "2 steps from 2 main runs"
    assert replay.run_one() is None  # no job is due
    later = len([r for r in model.requests[before:] if r.model == LUNA]) - full
    assert later == 0  # run 0 has the docs of run 2: every request was answered already

    found = points(service.engine, LUNA)
    assert set(found) == {ids[one], ids[two]}
    assert found[ids[two]].previous_run_id == ids[one]
    assert found[ids[one]].previous_run_id == ids[zero]
    assert found[ids[one]].e is not None and found[ids[one]].e < 0  # the edit, as for qwen
    assert found[ids[two]].e is not None and found[ids[two]].e > 0  # and back
    assert found[ids[one]].e == pytest.approx(points(service.engine, QWEN)[ids[one]].e)
    with Session(service.engine) as session:
        states = session.execute(
            select(models.RunModel.model, models.RunModel.state).where(
                models.RunModel.run_id == ids[zero]
            )
        ).all()
        # the replayed run keeps its modes and gains the model, in gold only
        run = session.get_one(models.Run, ids[zero])
        luna_modes = set(
            session.scalars(
                select(models.Result.mode).where(
                    models.Result.run_id == ids[zero], models.Result.model == LUNA
                )
            )
        )
    assert sorted(tuple(s) for s in states) == [(LUNA, "done"), (QWEN, "done")]
    assert set(run.modes) == {"none", "gold"} and luna_modes == {"gold"}
    with Session(service.engine) as session:
        answers = session.scalar(
            select(func.count())
            .select_from(models.Result)
            .where(models.Result.run_id == ids[two], models.Result.model == LUNA)
        )
    assert answers and answers < full < 2 * answers  # run 1 cost only its touched items
    assert job(service.engine, LUNA).status == "done"


def test_a_stopped_replay_waits_and_an_error_backs_off(service, tmp_path, monkeypatch):
    model = Model()
    work(service, model, archive(tmp_path, "r0"), identity("push", 900))
    work(service, model, archive(tmp_path, "r1", edit=True), identity("push", 901))
    with Session(service.engine) as session, session.begin():
        request_replay(session, session.scalars(select(models.Project)).one().id, LUNA)
        session.execute(
            update(models.CalibrationReplay)
            .where(models.CalibrationReplay.model == QWEN)
            .values(status="done")
        )

    class Stopped:
        def replay(self, run_id, folder, model, *, budget_usd=None):
            return False

    class Broken:
        def replay(self, run_id, folder, model, *, budget_usd=None):
            raise RuntimeError("bad")

    stopped = CalibrationReplay(service.engine, Stopped(), service.runs_dir).run_one()
    assert stopped is not None and stopped.status == "pending" and "stopped" in stopped.detail
    found = job(service.engine, LUNA)
    assert found.next_at is not None and found.attempts == 0
    assert CalibrationReplay(service.engine, Stopped(), service.runs_dir).run_one() is None

    with Session(service.engine) as session, session.begin():
        job_row(session, LUNA).next_at = None
    for attempt in range(1, 6):
        broken = CalibrationReplay(service.engine, Broken(), service.runs_dir).run_one()
        assert broken is not None and job(service.engine, LUNA).attempts == attempt
        with Session(service.engine) as session, session.begin():
            job_row(session, LUNA).next_at = None
    assert job(service.engine, LUNA).status == "failed"
    assert points(service.engine, LUNA) == {}


def test_a_replay_with_calibration_off_ends(service, tmp_path):
    with Session(service.engine) as session, session.begin():
        project = session.scalars(select(models.Project)).one()
        project.calibration = "off"
        request_replay(session, project.id, LUNA)
    done = CalibrationReplay(
        service.engine, evaluation(service, Model()), service.runs_dir
    ).run_one()
    assert done is not None and (done.status, done.detail) == ("done", "calibration is off")


def test_a_new_model_with_calibration_on_asks_for_its_replay(engine):
    with Session(engine) as session, session.begin():
        on = models.Project(slug="on", name="On", calibration="on")
        off = models.Project(slug="off", name="Off")
        session.add_all([on, off])
        session.flush()
        update_states(session, on, [QWEN])
        update_states(session, off, [QWEN])
        update_states(session, on, [QWEN])  # no change: no new request
        jobs = session.execute(
            select(models.CalibrationReplay.project_id, models.CalibrationReplay.model)
        ).all()
        assert [tuple(j) for j in jobs] == [(on.id, QWEN)]


def test_switching_calibration_on_queues_a_replay_per_model(
    engine, db_url, schema, monkeypatch, capsys
):
    with Session(engine) as session, session.begin():
        project = models.Project(slug="p", name="P")
        session.add(project)
        session.flush()
        update_states(session, project, [QWEN, LUNA])
        update_states(session, project, [QWEN], retire_others=True)  # Luna is retired
    sep = "&" if "?" in db_url else "?"
    monkeypatch.setenv("DATABASE_URL", f"{db_url}{sep}options=-csearch_path%3D{schema}")
    args = ["db", "add-project", "p", "--repository", "o/p", "--repository-id", "5",
            "--workflow", "notinspec.yml"]  # fmt: skip
    assert main([*args, "--calibration", "on"]) == 0
    assert "calibration replay queued for 1 models" in capsys.readouterr().out
    assert main([*args, "--calibration", "on"]) == 0  # already on: nothing new
    assert "replay queued" not in capsys.readouterr().out
    with Session(engine) as session:
        jobs = session.scalars(select(models.CalibrationReplay.model)).all()
    assert jobs == [QWEN]


def test_sentinel_items_catch_a_model_that_changed(service, tmp_path, sender):
    model = Model()
    runs = [
        work(service, model, archive(tmp_path, f"r{n}"), identity("push", 900 + n))
        for n in range(6)
    ]
    sentinels = [r for r in model.requests if r.sentinel is not None]
    assert {r.sentinel for r in sentinels} == set(runs)  # every main run asks them again
    per_run = [r for r in sentinels if r.sentinel == runs[0]]
    assert 0 < len(per_run) <= 20
    # the same items each run, but never the same request: no answer is reused
    assert {r.messages for r in sentinels if r.sentinel == runs[1]} == {r.messages for r in per_run}
    assert not {r.prompt_hash() for r in per_run} & {
        r.prompt_hash() for r in model.requests if r.sentinel is None
    }
    with Session(service.engine) as session:
        found = session.scalars(
            select(models.SentinelPoint).order_by(models.SentinelPoint.id)
        ).all()
        session.expunge_all()
    assert [p.model for p in found] == [QWEN] * 6
    assert [p.z for p in found[:5]] == [None] * 5 and found[5].z == pytest.approx(0.0)
    assert not any(p.alert for p in found) and sender.sent == []

    model.drift = True
    drifted = work(service, model, archive(tmp_path, "r6"), identity("push", 906))
    with Session(service.engine) as session:
        last = session.scalars(
            select(models.SentinelPoint).order_by(models.SentinelPoint.id.desc()).limit(1)
        ).one()
    assert last.alert and last.z is not None and last.z < -3
    (text,) = sender.sent
    assert f"Model drift on test: {QWEN}" in text and drifted in text
    status = {s["id"]: s for s in service.status(drifted)["steps"]}["score"]
    assert f"drift: {QWEN}" in status["detail"]


def test_no_sentinel_items_with_calibration_off(service, tmp_path):
    with Session(service.engine) as session, session.begin():
        session.scalars(select(models.Project)).one().calibration = "off"
    model = Model()
    work(service, model, archive(tmp_path, "r0"), identity("push", 900))
    assert not [r for r in model.requests if r.sentinel is not None]
    with Session(service.engine) as session:
        assert session.scalars(select(models.SentinelPoint)).all() == []


def test_the_cusum_alert_goes_to_slack(service, sender):
    with Session(service.engine) as session, session.begin():
        project = session.scalars(select(models.Project)).one()
        for n, z in enumerate((-3.0, -4.0)):
            run = models.Run(
                public_id=f"pr{n}", project_id=project.id, trigger="pull_request",
                status="done", tool_version="0", pr_number=n + 1,
            )  # fmt: skip
            session.add(run)
            session.flush()
            session.add(
                models.RunScore(
                    run_id=run.id,
                    z=z,
                    score=1,
                    hard=True,
                    fails=True,
                    threshold=5,
                    models=[],
                    scoring_version=SCORING_VERSION,
                )  # fmt: skip
            )
    service._cusum_alert("pr0")
    assert sender.sent == []  # C = −2.5
    service._cusum_alert("pr1")
    (text,) = sender.sent
    assert "Slow docs drift on test" in text and "pr1" in text


class Failing(Model):
    """`Model`, but Luna fails with `error` after `answers` answers while `failing` is set."""

    def __init__(self, error, answers=0):
        super().__init__()
        self.error, self.answers, self.failing, self.luna = error, answers, True, 0

    def complete(self, request):
        if request.model == LUNA and self.failing:
            if self.luna >= self.answers:
                raise self.error
            self.luna += 1
        return super().complete(request)


def two_main_runs(service, tmp_path, model):
    zero = work(service, model, archive(tmp_path, "r0"), identity("push", 900))
    one = work(service, model, archive(tmp_path, "r1", edit=True), identity("push", 901))
    with Session(service.engine) as session, session.begin():
        request_replay(session, session.scalars(select(models.Project)).one().id, LUNA)
        session.execute(
            update(models.CalibrationReplay)
            .where(models.CalibrationReplay.model == QWEN)
            .values(status="done")
        )
    return run_id(service.engine, zero), run_id(service.engine, one)


def luna_state(engine, run_row):
    with Session(engine) as session:
        return session.scalar(
            select(models.RunModel.state).where(
                models.RunModel.run_id == run_row, models.RunModel.model == LUNA
            )
        )


def test_a_stopped_replay_is_asked_again_not_scored_from_part_of_it(service, tmp_path):
    """Jana's review, point 1: a stop after a few answers must not leave a step of those few."""
    model = Failing(QuotaExhausted("quota"), answers=3)
    zero, one = two_main_runs(service, tmp_path, model)
    replay = CalibrationReplay(service.engine, evaluation(service, model), service.runs_dir)
    stopped = replay.run_one()
    assert stopped is not None and stopped.status == "pending" and "stopped" in stopped.detail
    assert luna_state(service.engine, one) == "stopped"
    assert points(service.engine, LUNA) == {}

    model.failing = False
    with Session(service.engine) as session, session.begin():
        job_row(session, LUNA).next_at = None
    done = replay.run_one()
    assert done is not None and done.status == "done"
    assert luna_state(service.engine, one) == "done" == luna_state(service.engine, zero)
    luna, qwen = points(service.engine, LUNA)[one], points(service.engine, QWEN)[one]
    assert luna.items == qwen.items and luna.e == pytest.approx(qwen.e)  # every answer


def test_an_unavailable_model_is_an_attempt_and_stores_no_point(service, tmp_path):
    """Jana's review, point 2: a cost cap or a refusal is not `done`; it fails after 5."""
    model = Failing(ModelUnavailable("HTTP 403: model not allowed"))
    _, one = two_main_runs(service, tmp_path, model)
    replay = CalibrationReplay(service.engine, evaluation(service, model), service.runs_dir)
    for attempt in range(1, 6):
        found = replay.run_one()
        assert found is not None and "unavailable" in found.detail
        assert job(service.engine, LUNA).attempts == attempt
        with Session(service.engine) as session, session.begin():
            job_row(session, LUNA).next_at = None
    assert luna_state(service.engine, one) == "unavailable"
    assert job(service.engine, LUNA).status == "failed"
    assert points(service.engine, LUNA) == {}  # no point with e NULL marks a run done


class Priced(Model):
    """`Model`, but every answer of Luna costs a cent."""

    def complete(self, request):
        completion = super().complete(request)
        return replace(completion, cost_usd=0.01) if request.model == LUNA else completion


def test_a_replay_job_stops_at_its_cost_cap(service, tmp_path):
    """Damián's review, point 3: the job has its own cap over all its main runs."""
    model = Priced()
    two_main_runs(service, tmp_path, model)
    replay = CalibrationReplay(
        service.engine, evaluation(service, model), service.runs_dir, cost_cap_usd=0.05
    )
    for _ in range(3):
        found = replay.run_one()
        if found is None or found.status != "pending":
            break
        with Session(service.engine) as session, session.begin():
            job_row(session, LUNA).next_at = None
    ended = job(service.engine, LUNA)
    assert ended.status == "done" and ended.detail is not None
    assert ended.detail.startswith("stopped at the job's cost cap of 0.05 $")
    assert 0.05 <= ended.spent_usd < 0.1  # the answers in flight at most
    asked = len([r for r in model.requests if r.model == LUNA])
    assert ended.spent_usd == pytest.approx(0.01 * asked)

    with Session(service.engine) as session, session.begin():  # asked again: a new budget
        request_replay(session, session.scalars(select(models.Project)).one().id, LUNA)
    assert job(service.engine, LUNA).spent_usd == 0


def test_a_replay_lets_a_waiting_run_go_first(service, tmp_path):
    """Damián's review, point 4: the pass ends before its next main run while a run waits."""
    model = Model()
    two_main_runs(service, tmp_path, model)
    before = len(model.requests)
    found = CalibrationReplay(
        service.engine, evaluation(service, model), service.runs_dir, busy=lambda: True
    ).run_one()
    assert found is not None and (found.status, found.replayed) == ("pending", 0)
    assert len(model.requests) == before
    assert not service.has_due_runs()
    service.accept(identity("push", 950), archive(tmp_path, "r9"), META)
    assert service.has_due_runs()


def test_an_old_scoring_version_point_does_not_count(service, tmp_path):
    """Jana's review, minor: `_has_point` counts only points of this scoring version."""
    model = Model()
    _, one = two_main_runs(service, tmp_path, model)
    replay = CalibrationReplay(service.engine, evaluation(service, model), service.runs_dir)
    with Session(service.engine) as session, session.begin():
        session.add(
            models.ScorePoint(
                run_id=one,
                model=LUNA,
                mode="base",
                e=None,
                se=None,
                z=None,
                per_level={},
                count_a=0,
                count_b=0,
                count_removed=0,
                scoring_version=SCORING_VERSION - 1,
                items=0,
            )  # fmt: skip
        )
    assert not replay._has_point(one, LUNA)
    assert replay._has_point(one, QWEN)
