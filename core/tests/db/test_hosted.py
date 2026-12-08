"""Upload → PostgreSQL queue → core processing → public status, plus crash/replay cases."""

import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Event

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from notinspec.db import models, save
from notinspec.db.hosted import HostedService, UploadTooLarge, upload_meta
from notinspec.oidc import ForbiddenUpload, WorkflowIdentity
from notinspec.pack import pack_inputs
from notinspec.upload import ClaimsFailed
from notinspec_api import hosted
from notinspec_api.main import app

META = {"schema_version": 0, "head_sha": "b" * 40, "base_sha": None}
# one model under test, so the counts below are per model; the default three have their own test
ONE = ("qwen3.8-flash-next",)


@pytest.fixture
def identity():
    return WorkflowIdentity(
        123,
        456,
        1,
        "pull_request",
        "refs/pull/7/merge",
        "a" * 40,
        "team/repo/.github/workflows/check.yml@refs/pull/7/merge",
        7,
        {"repository_visibility": "public"},
    )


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
                workflow_path="team/repo/.github/workflows/check.yml",
            )
        )
    return HostedService(engine, tmp_path / "uploads", tmp_path / "runs", "https://example.org")


@pytest.fixture
def archive(tmp_path):
    root = tmp_path / "input"
    root.mkdir()
    (root / "notinspec.yaml").write_text('project: test\ndocs: {paths: ["docs.md"]}\n')
    (root / "docs.md").write_text("# API\n\nThe timeout is 30 seconds.\n", encoding="utf-8")
    target = tmp_path / "input.tar.gz"
    pack_inputs(root / "notinspec.yaml", target)
    return target.read_bytes()


@pytest.fixture
def sphinx_archive(tmp_path):
    from shutil import copytree

    root = tmp_path / "sphinx-input"
    copytree(Path(__file__).parents[1] / "fixtures" / "sphinx" / "xml-plain", root / "xml")
    config = root / "notinspec.yaml"
    config.write_text('project: test\ndocs: {sphinx_xml: "xml/"}\n', encoding="utf-8")
    target = tmp_path / "sphinx-input.tar.gz"
    pack_inputs(config, target)
    return target


def count(engine, model):
    with Session(engine) as session:
        return session.scalar(select(func.count()).select_from(model))


def steps(service, run_id):
    """`(status, detail, done, total)` of each pipeline step in the public status."""
    return {
        s["id"]: (s["status"], s["detail"], s["done"], s["total"])
        for s in service.status(run_id)["steps"]
    }


def evaluation_steps(service, public_id):
    """The last three steps of the run.json stored in the database; the folder's must match."""
    with Session(service.engine) as session:
        stored = session.scalar(
            select(models.RunArtifact.content)
            .join(models.Run, models.Run.id == models.RunArtifact.run_id)
            .where(models.Run.public_id == public_id, models.RunArtifact.name == "run.json")
        )
    assert stored == (service.runs_dir / public_id / "run.json").read_bytes()
    return {s["id"]: s["status"] for s in json.loads(stored)["steps"][-3:]}


def run_document_detail(service, public_id, step):
    """The detail of one step of the run.json in the run folder."""
    document = json.loads((service.runs_dir / public_id / "run.json").read_bytes())
    return next(s["detail"] for s in document["steps"] if s["id"] == step)


def test_api_worker_roundtrip(service, identity, archive):
    app.dependency_overrides[hosted.service] = lambda: service
    app.dependency_overrides[hosted.identity] = lambda: identity
    try:
        with TestClient(app) as client:

            def post(data=archive):
                return client.post(
                    "/uploads",
                    files={"archive": ("input.tar.gz", data), "meta": (None, json.dumps(META))},
                )

            accepted = post()
            assert accepted.status_code == 202
            public_id = accepted.json()["run_id"]
            queued = client.get(f"/runs/{public_id}").json()
            assert (queued["status"], queued["steps"], queued["started_at"]) == ("queued", [], None)
            assert post().status_code == 200
            assert post(archive + b"different").status_code == 409
            assert service.work_one() == public_id
            result = client.get(f"/runs/{public_id}").json()
            assert (result["status"], result["verdict"], result["error"]) == ("done", None, None)
            assert [(s["id"], s["status"], s["detail"]) for s in result["steps"]] == [
                ("read", "done", "1 files · 1 chunks · 0 symbols"),
                ("claims", "skipped", "Claims are off on this server"),
                ("tests", "skipped", "Evaluation is off on this server"),
                ("models", "skipped", "Evaluation is off on this server"),
                ("score", "skipped", "Evaluation is off on this server"),
            ]
            read = result["steps"][0]
            assert read["started_at"] <= read["finished_at"] <= result["finished_at"]
            assert result["comment_md"] and client.get("/runs/missing").status_code == 404
            assert set(evaluation_steps(service, public_id).values()) == {"skipped"}
            assert service.work_one() is None
            assert client.post("/pr-closed").status_code == 202
            assert client.post("/pr-closed").status_code == 202
        assert count(service.engine, models.Upload) == count(service.engine, models.Run) == 1
        assert count(service.engine, models.PrClosed) == 1
        assert count(service.engine, models.ReviewDecision) == 0  # the run stored no items
        assert count(service.engine, models.Chunk) > 0
        assert count(service.engine, models.RunArtifact) >= 5
        with Session(service.engine) as session:
            run = session.scalar(select(models.Run))
            assert run.commit_sha == identity.sha != META["head_sha"]
    finally:
        app.dependency_overrides.clear()


def test_a_run_that_fails_on_its_inputs_shows_the_failed_step(service, identity, archive):
    accepted, _ = service.accept(identity, archive, META)
    (stored,) = service.uploads_dir.glob("*.tar.gz")
    stored.write_bytes(b"not an archive any more")
    assert service.work_one() == accepted["run_id"]
    status = service.status(accepted["run_id"])
    assert status["status"] == "error" and status["finished_at"] is not None
    assert steps(service, accepted["run_id"])["read"] == ("failed", status["error"], None, None)


def test_pr_closed_rejects_the_candidates_of_that_pr(service, identity):
    with Session(service.engine) as session, session.begin():
        project = session.scalar(select(models.Project))
        snapshot = models.InputSnapshot(project_id=project.id, input_hash="ih")
        run = models.Run(
            public_id="pr-run", project_id=project.id, trigger="pull_request", status="done",
            pr_number=identity.pr_number, tool_version="0",
        )  # fmt: skip
        session.add_all([snapshot, run])
        session.flush()
        session.add(
            models.TestItem(
                project_id=project.id,
                identity_key="k",
                level="L0",
                operator_version=1,
                format="python",
                difficulty="explicit-single-step",
                chunk_key="c",
                reference={},
                wording={},
                generator_version=1,
                input_snapshot_id=snapshot.id,
                origin_run_id=run.id,
            )  # fmt: skip
        )
    service.close_pr(identity)
    service.close_pr(identity)  # the event again: still one decision
    with Session(service.engine) as session:
        decision = session.scalars(select(models.ReviewDecision)).one()
        assert (decision.decision, decision.reviewer) == ("rejected", "pr-closed")


def test_rejected_upload_never_queues(service, identity, archive):
    with pytest.raises(ForbiddenUpload):
        service.accept(replace(identity, repository_id=999), archive, META)
    with pytest.raises(UploadTooLarge):
        with Session(service.engine) as session, session.begin():
            session.scalar(select(models.Project)).max_upload_bytes = 1
        service.accept(identity, archive, META)
    assert count(service.engine, models.Run) == 0


def test_concurrent_replay_is_one_run(service, identity, archive):
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: service.accept(identity, archive, META), range(2)))
    assert sorted(created for _, created in results) == [False, True]
    assert count(service.engine, models.Run) == 1


def test_worker_lock_prevents_duplicate_execution(service, identity, archive):
    service.accept(identity, archive, META)
    entered, release = Event(), Event()

    def failing_claims(*_):
        entered.set()
        assert release.wait(15)
        raise RuntimeError("injected failure")

    with ThreadPoolExecutor(max_workers=1) as pool:
        running = pool.submit(service.work_one, failing_claims)
        try:
            assert entered.wait(15)
            assert service.work_one() is None
        finally:
            release.set()
        public_id = running.result(timeout=15)
    status = service.status(public_id)
    # a failing claims step no longer fails the run (#164)
    assert (status["status"], status["error_kind"], status["verdict"]) == ("done", None, None)
    assert steps(service, public_id)["claims"][0] == "failed"


def test_recovery_after_artifact_publication(service, identity, archive, monkeypatch):
    accepted, _ = service.accept(identity, archive, META)
    original = save.ingestion

    def crash(*_):
        raise RuntimeError("crashed before final transaction")

    monkeypatch.setattr(save, "ingestion", crash)
    with pytest.raises(RuntimeError, match="crashed"):
        service.work_one()
    assert service.status(accepted["run_id"])["status"] == "running"
    monkeypatch.setattr(save, "ingestion", original)

    def forbidden(*_):
        raise AssertionError("must not run the model again after publication")

    assert service.work_one(forbidden) == accepted["run_id"]
    assert service.status(accepted["run_id"])["status"] == "done"


@pytest.mark.parametrize(
    ("error", "detail"),
    [
        (ClaimsFailed("Claim extraction was incomplete (x)"), "Claim extraction was incomplete"),
        (RuntimeError("jev is down"), "Internal error in the claims step"),
    ],
)
def test_failed_claims_do_not_fail_the_run(service, identity, archive, error, detail):
    """#164: a FIIT or jev outage in the claims step; L0/L1/L3 need no claims."""
    accepted, _ = service.accept(identity, archive, META)

    def claims(ingestion, out, run_id, allowed):
        raise error

    assert service.work_one(claims) == accepted["run_id"]
    status = service.status(accepted["run_id"])
    assert (status["status"], status["error"]) == ("done", None)
    state, text, _, _ = steps(service, accepted["run_id"])["claims"]
    assert state == "failed" and text.startswith(detail)
    assert f"Claims failed: {detail}" in status["comment_md"]
    assert "jev is down" not in status["comment_md"]
    assert count(service.engine, models.Claim) == 0
    assert not (service.runs_dir / accepted["run_id"] / "claims.json").exists()


def test_a_database_error_in_the_claims_step_still_fails_the_run(service, identity, archive):
    from sqlalchemy.exc import OperationalError

    accepted, _ = service.accept(identity, archive, META)

    def claims(ingestion, out, run_id, allowed):
        raise OperationalError("INSERT INTO llm_call", {}, Exception("connection lost"))

    assert service.work_one(claims) == accepted["run_id"]
    status = service.status(accepted["run_id"])
    assert (status["status"], status["error_kind"]) == ("error", "internal")
    assert steps(service, accepted["run_id"])["claims"][0] == "failed"


def test_recorded_fiit_pipeline_persists_claims_and_raw_calls(service, identity, tmp_path):
    """Real FIIT responses and a fake NLI classifier: test storage, not NLI accuracy."""
    from notinspec.claims import GEMMA_EXTRACTOR, QWEN_EXTRACTOR
    from notinspec.db.hosted_claims import HostedClaims
    from notinspec.jev import LocalNliSource
    from notinspec.nli import ARGMAX, NliScores
    from notinspec.runner import FakeProvider, ModelClient

    core = Path(__file__).parents[2]
    fixtures = core / "tests" / "claims" / "fixtures"
    archive = tmp_path / "urllib3.tar.gz"
    pack_inputs(core / "examples" / "sphinx" / "urllib3" / "notinspec.yaml", archive)
    accepted, _ = service.accept(identity, archive.read_bytes(), META)

    class FakeNli:
        model_id = "fake/nli"
        revision = "0" * 40
        decision_rule = ARGMAX

        def score(self, pairs):
            return [NliScores(0.9, 0.05, 0.05) for _ in pairs]

    runner = HostedClaims(
        service.engine,
        ModelClient(FakeProvider.load(fixtures / "fiit-urllib3-demo.json"), max_attempts=1),
        LocalNliSource(FakeNli()),
        service.uploads_dir / "calls",
        extractors=(QWEN_EXTRACTOR, GEMMA_EXTRACTOR),  # the recording's (runs 009-011)
    )
    chunk_ids = {"567cff0c95e2e342", "0f1fe6bd0dcdec3d", "00fb7285ec99b133", "dab80b5788c33002"}

    def recorded_chunks(ingestion, out, run_id, allowed):
        selected = replace(
            ingestion, chunks=tuple(c for c in ingestion.chunks if c.id in chunk_ids)
        )
        assert len(selected.chunks) == 4
        return runner(selected, out, run_id, allowed)

    assert service.work_one(recorded_chunks) == accepted["run_id"]
    status = service.status(accepted["run_id"])
    assert status["status"] == "done", status
    assert count(service.engine, models.Claim) == 168
    claims = steps(service, accepted["run_id"])["claims"]
    assert claims[0] == "done" and claims[1].startswith("168 claims · ")
    assert count(service.engine, models.LlmCall) == 4  # 2 requests (pages) per extractor
    with Session(service.engine) as session:
        batches = session.execute(select(models.LlmCall.chunk_key, models.LlmCall.chunk_keys))
        # every chunk of a batch links to its raw call, in docs order; the first is chunk_key
        assert sorted((key, tuple(keys)) for key, keys in batches) == [
            ("00fb7285ec99b133", ("00fb7285ec99b133",)),
            ("00fb7285ec99b133", ("00fb7285ec99b133",)),
            ("dab80b5788c33002", ("dab80b5788c33002", "567cff0c95e2e342", "0f1fe6bd0dcdec3d")),
            ("dab80b5788c33002", ("dab80b5788c33002", "567cff0c95e2e342", "0f1fe6bd0dcdec3d")),
        ]
    assert count(service.engine, models.ClaimAnswer) == 8
    journal = service.uploads_dir / "calls" / f"{accepted['run_id']}.jsonl"
    assert len(journal.read_text(encoding="utf-8").splitlines()) == 4


def test_raw_journal_survives_database_failure(service, tmp_path, monkeypatch):
    from notinspec.claims.store import LlmCall
    from notinspec.db.hosted_claims import HostedCallLog

    path = tmp_path / "raw.jsonl"
    log = HostedCallLog(service.engine, path)

    def fail(_):
        raise RuntimeError("database unavailable")

    monkeypatch.setattr(log.database, "append", fail)
    call = LlmCall(
        "r",
        "claim-extractor",
        "qwen",
        "chunk",
        "qwen",
        "hash",
        {},
        {"choices": ["raw response"]},
        None,
        "2026-11-23T12:00:00+00:00",
    )
    with pytest.raises(RuntimeError, match="database unavailable"):
        log.append(call)
    assert json.loads(path.read_text())["response"] == call.response


@pytest.mark.parametrize(
    "text",
    [
        "[]",
        "{}",
        '{"schema_version":true,"head_sha":null,"base_sha":null}',
        '{"schema_version":0,"head_sha":"bad","base_sha":null}',
    ],
)
def test_invalid_metadata(text):
    from notinspec.config import ConfigError

    with pytest.raises(ConfigError):
        upload_meta(text)


@pytest.mark.parametrize("model", ["qwen3.8-flash-next", "deepseek-v4.1-flash-openrouter"])
def test_hosted_evaluation_resumes_result_write_after_response_commit(
    service, identity, sphinx_archive, monkeypatch, model
):
    from notinspec.db.hosted_evaluation import HostedEvaluation
    from notinspec.db.results import DbResultStore
    from notinspec.runner.openai_compat import parse_completion

    target = sphinx_archive
    accepted, _ = service.accept(identity, target.read_bytes(), META)
    run_id = accepted["run_id"]

    class Replay:
        def __init__(self):
            self.requests = []

        def complete(self, request):
            self.requests.append(request)
            return parse_completion(
                {
                    "choices": [{"message": {"content": "yes"}, "finish_reason": "stop"}],
                    "model": request.model,
                    "usage": {"prompt_tokens": 300, "completion_tokens": 1},
                },
                request.model,
            )

    provider = Replay()
    runner = HostedEvaluation(service.engine, provider, per_level=1, models=(model,))
    original = DbResultStore.add

    def interrupt(self, results):
        rows = tuple(results)
        if rows:
            raise SystemExit("interrupted before saving the result")
        return original(self, rows)

    with monkeypatch.context() as patch:
        patch.setattr(DbResultStore, "add", interrupt)
        with pytest.raises(SystemExit, match="interrupted"):
            service.work_one(evaluation_runner=runner)
    assert service.status(run_id)["status"] == "running"
    assert count(service.engine, models.LlmCall) == 1
    assert count(service.engine, models.Result) == 0
    assert steps(service, run_id) == {
        "read": ("done", "5 files · 24 chunks · 13 symbols", None, None),
        "claims": ("skipped", "Claims are off on this server", None, None),
        "tests": ("done", "L0 1 · L1 1 · L2 skipped · L3 no-items", None, None),
        "models": ("running", None, 0, 8),  # 2 items × 1 model × (1 in none + 3 in gold)
        "score": ("pending", None, None, None),
    }

    # New worker/client: the successful answer must come from PostgreSQL's append-only log.
    different = "gpt-6-luna-fiit"
    runner = HostedEvaluation(service.engine, provider, per_level=1, models=(different,))
    assert service.work_one(evaluation_runner=runner) == run_id
    assert service.status(run_id)["status"] == "done"
    comment = service.status(run_id)["comment_md"]
    assert "| L0 |" in comment and "<!-- notinspec:verdict -->" in comment
    assert f"/api/runs/{run_id}/report.html" in comment
    assert service.status(run_id)["verdict"] is None
    assert steps(service, run_id)["models"] == ("done", "8 answers · 0 reused · 8 new", 8, 8)
    # a PR run without a main run of its base commit: no score, no verdict (only warns)
    assert steps(service, run_id)["score"] == ("done", "no score: no baseline", None, None)
    assert evaluation_steps(service, run_id) == dict.fromkeys(
        ("tests", "models", "evaluate"), "done"
    )
    assert len(provider.requests) == 8
    assert {request.model for request in provider.requests} == {model}
    if model == "deepseek-v4.1-flash-openrouter":
        assert {request.reasoning_enabled for request in provider.requests} == {False}
    else:
        assert {request.thinking for request in provider.requests} == {False}
    assert count(service.engine, models.LlmCall) == 8
    assert count(service.engine, models.Result) == 8
    with Session(service.engine) as session:
        assert all(row.llm_call_id is not None for row in session.scalars(select(models.Result)))
    results = DbResultStore(service.engine, run_id).load()
    assert [(cell.level, cell.mode, cell.tally.evaluated) for cell in results.cells] == [
        ("L0", "none", 1),
        ("L0", "gold", 3),
        ("L1", "none", 1),
        ("L1", "gold", 3),
    ]
    assert service.work_one(evaluation_runner=runner) is None


def test_failed_evaluation_ends_the_run_even_when_run_json_cannot_be_rewritten(
    service, identity, archive, monkeypatch
):
    """Review of #132: a broken run.json rewrite must not keep the run running."""
    accepted, _ = service.accept(identity, archive, META)
    run_id = accepted["run_id"]

    def evaluate(run_id, folder):
        raise RuntimeError("private diagnostic")

    def broken(*args, **kwargs):
        raise OSError("No space left on device")

    monkeypatch.setattr(HostedService, "_run_document", staticmethod(broken))
    assert service.work_one(evaluation_runner=evaluate) == run_id
    failed = service.status(run_id)
    assert (failed["status"], failed["error_kind"]) == ("error", "internal")
    assert service.work_one(evaluation_runner=evaluate) is None  # not picked up again
    assert set(evaluation_steps(service, run_id).values()) == {"not_implemented"}


def test_failed_evaluation_finishes_the_run_and_unblocks_the_queue(service, identity, archive):
    first, _ = service.accept(identity, archive, META)
    second, _ = service.accept(replace(identity, github_run_id=457), archive, META)
    first_id, second_id = first["run_id"], second["run_id"]
    attempted = []

    def evaluate(run_id, folder):
        attempted.append(run_id)
        if run_id == first_id:
            raise RuntimeError("private diagnostic")

    assert service.work_one(evaluation_runner=evaluate) == first_id
    failed = service.status(first_id)
    assert (failed["status"], failed["error_kind"], failed["verdict"]) == (
        "error",
        "internal",
        None,
    )
    assert "Evaluation failed" in failed["comment_md"]
    assert "private diagnostic" not in failed["error"]
    assert steps(service, first_id)["tests"] == ("failed", failed["error"], None, None)
    with Session(service.engine) as session:
        run = session.scalars(select(models.Run).where(models.Run.public_id == first_id)).one()
        assert run.finished_at is not None
    # the dashboard says the evaluation failed, not "not built yet" (review of #122)
    assert set(evaluation_steps(service, first_id).values()) == {"failed"}

    assert service.work_one(evaluation_runner=evaluate) == second_id
    assert service.status(second_id)["status"] == "done"
    assert service.work_one(evaluation_runner=evaluate) is None
    assert attempted == [first_id, second_id]


@pytest.mark.parametrize(
    ("retry_after", "wait_for_quota"),
    [(900, True), (86_400, True), (86_401, False), (None, False)],
    ids=["quota-reset", "one-day-reset", "invalid-reset", "provider-outage"],
)
def test_worker_persists_retry_schedule_and_limits_stalled_passes(
    service, identity, sphinx_archive, retry_after, wait_for_quota, monkeypatch
):
    from notinspec.db.hosted import MAX_STALLED_PASSES, PROVIDER_RETRY_DELAY
    from notinspec.db.hosted_evaluation import HostedEvaluation
    from notinspec.runner import Completion, ProviderConfig, ProviderError, RateLimited

    now = datetime(2026, 12, 1, 23, 45, tzinfo=UTC)
    make_limiters = ProviderConfig.limiters

    def unexpected_sleep(seconds):
        pytest.fail(f"the scheduled retry unexpectedly waited {seconds}s inside the limiter")

    monkeypatch.setattr(
        ProviderConfig,
        "limiters",
        lambda config: make_limiters(config, clock=lambda: now.timestamp(), sleep=unexpected_sleep),
    )
    service = HostedService(
        service.engine,
        service.uploads_dir,
        service.runs_dir,
        service.public_url,
        clock=lambda: now,
    )
    accepted, _ = service.accept(identity, sphinx_archive.read_bytes(), META)
    run_id = accepted["run_id"]

    class Provider:
        called = 0
        recovered = False

        def complete(self, request):
            self.called += 1
            if self.recovered:
                return Completion(
                    "yes",
                    None,
                    "stop",
                    request.model,
                    {
                        "choices": [{"message": {"content": "yes"}, "finish_reason": "stop"}],
                        "usage": {"prompt_tokens": 300, "completion_tokens": 1},
                    },
                )
            if retry_after is not None:
                raise RateLimited("HTTP 429: daily limit", retry_after=retry_after)
            raise ProviderError("HTTP 401: rejected")

    provider = Provider()
    runner = HostedEvaluation(service.engine, provider, models=ONE, per_level=1, clock=lambda: now)
    assert service.work_one(evaluation_runner=runner) is None
    assert provider.called == 1
    assert service.status(run_id)["status"] == "running"
    paused = steps(service, run_id)["models"]
    retry_at = (
        now + timedelta(seconds=retry_after) if wait_for_quota else now + PROVIDER_RETRY_DELAY
    )
    detail = f"Paused, the worker retries at {retry_at:%Y-%m-%d %H:%M} UTC"
    assert paused == ("running", detail, 0, 8)
    by_id = {s["id"]: s for s in service.status(run_id)["steps"]}
    tests_finished = by_id["tests"]["finished_at"]
    assert by_id["models"]["retry_at"] == retry_at.isoformat()
    assert by_id["models"]["started_at"] == now.isoformat()  # the service's clock
    assert by_id["tests"]["retry_at"] is None
    assert evaluation_steps(service, run_id) == dict.fromkeys(
        ("tests", "models", "evaluate"), "running"
    ) | {"tests": "done"}
    assert f"paused until {retry_at:%Y-%m-%d %H:%M} UTC" in run_document_detail(
        service, run_id, "models"
    )
    now += timedelta(seconds=10)
    assert service.work_one(evaluation_runner=runner) is None
    assert provider.called == 1

    # Restart the service/client to verify that the delay lives in PostgreSQL.
    service = HostedService(
        service.engine,
        service.uploads_dir,
        service.runs_dir,
        service.public_url,
        clock=lambda: now,
    )
    runner = HostedEvaluation(service.engine, provider, models=ONE, per_level=1, clock=lambda: now)
    if wait_for_quota:
        assert "paused for quota" in service.status(run_id)["comment_md"]
        now += timedelta(seconds=retry_after - 10)
        provider.recovered = True
        assert service.work_one(evaluation_runner=runner) == run_id
        assert service.status(run_id)["status"] == "done"
        assert steps(service, run_id)["models"] == ("done", "8 answers · 0 reused · 8 new", 8, 8)
        models_step = service.status(run_id)["steps"][-2]
        # the resumed pass leaves the time tests ended in the first pass
        assert service.status(run_id)["steps"][-3]["finished_at"] == tests_finished
        assert (models_step["retry_at"], models_step["finished_at"]) == (None, now.isoformat())
        assert set(evaluation_steps(service, run_id).values()) == {"done"}
        assert provider.called == 9
    else:
        for attempt in range(2, MAX_STALLED_PASSES + 1):
            now += PROVIDER_RETRY_DELAY
            stopped = service.work_one(evaluation_runner=runner)
            assert stopped == (run_id if attempt == MAX_STALLED_PASSES else None)
        status = service.status(run_id)
        assert (status["status"], status["error_kind"], status["verdict"]) == (
            "error",
            "provider",
            None,
        )
        assert "without new results from the model provider" in status["comment_md"]
        assert steps(service, run_id)["models"] == ("failed", status["error"], 0, 8)
        assert evaluation_steps(service, run_id) == dict.fromkeys(
            ("tests", "models", "evaluate"), "failed"
        )
        assert run_document_detail(service, run_id, "models") == status["error"]
        assert provider.called == MAX_STALLED_PASSES
        assert service.work_one(evaluation_runner=runner) is None
    with Session(service.engine) as session:
        run = session.scalars(select(models.Run).where(models.Run.public_id == run_id)).one()
        assert run.started_at == datetime(2026, 12, 1, 23, 45, tzinfo=UTC)
        assert run.finished_at == now
        assert run.evaluation_retry_at is None


@pytest.mark.parametrize(
    ("waiting_for_nli", "error_kind", "waiting_for"),
    [(False, "provider", "the model provider"), (True, "internal", "the NLI evaluator")],
    ids=["repeated-quota", "nli-off"],
)
def test_evaluation_retry_deadline(
    service, identity, archive, monkeypatch, waiting_for_nli, error_kind, waiting_for
):
    from notinspec.db.hosted import MAX_EVALUATION_RETRY_AGE, EvaluationPass
    from notinspec.results import LEVELS, LevelState, ModelRun, RunResults

    start = datetime(2026, 12, 1, 12, tzinfo=UTC)
    now = start
    monkeypatch.setattr(service, "_clock", lambda: now)
    accepted, _ = service.accept(identity, archive, META)
    run_id = accepted["run_id"]
    passes = 0

    def stopped(public_id, folder):
        nonlocal now, passes
        with Session(service.engine) as session:
            row_id = session.scalar(select(models.Run.id).where(models.Run.public_id == public_id))
        service.progress.finish(row_id, "tests", None)
        service.progress.start(row_id, "models")
        passes += 1
        if passes == 1:
            # Exercise a run that has already spent nearly its entire retry window.
            now = start + MAX_EVALUATION_RETRY_AGE - timedelta(seconds=30)
        results = RunResults(
            run_id=public_id,
            project="test",
            created_at=start.isoformat(),
            tool_version="test",
            modes=("none",),
            models=(ModelRun("test-model", "groq", {}, "stopped", waiting_for),),
            levels=tuple(LevelState(level, "no-items", "test") for level in LEVELS),
            items=(),
            results=(),
        )
        return EvaluationPass(
            results,
            quota_delay=None if waiting_for_nli else 900,
            waiting_for_evaluator=waiting_for_nli,
        )

    deadline = start + MAX_EVALUATION_RETRY_AGE
    assert service.work_one(evaluation_runner=stopped) is None
    status = service.status(run_id)
    assert status["status"] == "running"
    with Session(service.engine) as session:
        run = session.scalars(select(models.Run).where(models.Run.public_id == run_id)).one()
        assert run.evaluation_retry_at == deadline

    now = deadline - timedelta(seconds=1)
    assert service.work_one(evaluation_runner=stopped) is None
    assert passes == 1
    now = deadline
    assert service.work_one(evaluation_runner=stopped) == run_id

    status = service.status(run_id)
    assert (status["status"], status["error_kind"], status["verdict"]) == (
        "error",
        error_kind,
        None,
    )
    assert "retry deadline" in status["error"]
    assert waiting_for in status["comment_md"]
    assert status["finished_at"] == deadline.isoformat()
    models_step = next(step for step in status["steps"] if step["id"] == "models")
    assert models_step["status"] == "failed"
    with Session(service.engine) as session:
        run = session.scalars(select(models.Run).where(models.Run.public_id == run_id)).one()
        assert run.evaluation_retry_at is None
    assert service.work_one(evaluation_runner=stopped) is None
    assert passes == 2


def test_hosted_l2_generates_outside_a_transaction_and_resumes(
    service, identity, tmp_path, monkeypatch
):
    """Claims of the run → L2 items (fake FIIT and NLI) → none and gold, across a restart."""
    from shutil import copytree

    from sqlalchemy import event

    from notinspec.adapters.canonical import canonical_json
    from notinspec.claims import ExtractedClaim, GroundedClaim
    from notinspec.db.hosted import EVALUATOR_RETRY_DELAY, MAX_STALLED_PASSES
    from notinspec.db.hosted_evaluation import HostedEvaluation
    from notinspec.db.hosted_l2 import HostedL2
    from notinspec.db.results import DbResultStore
    from notinspec.jev import LocalNliSource
    from notinspec.nli import ARGMAX, NliScores
    from notinspec.runner import Completion, ModelClient

    root = tmp_path / "l2-input"
    copytree(Path(__file__).parents[1] / "fixtures" / "sphinx" / "xml-plain", root / "xml")
    config = root / "notinspec.yaml"
    config.write_text('project: test\ndocs: {sphinx_xml: "xml/"}\n', encoding="utf-8")
    target = tmp_path / "l2-input.tar.gz"
    pack_inputs(config, target)
    now = datetime(2026, 12, 1, 12, tzinfo=UTC)
    service = HostedService(
        service.engine,
        service.uploads_dir,
        service.runs_dir,
        service.public_url,
        clock=lambda: now,
    )
    accepted, _ = service.accept(identity, target.read_bytes(), META)
    run_id = accepted["run_id"]
    text = "fixturelib.Connection.close() closes the connection."

    def claims(ingestion, out, run_id, allowed):
        symbol = next(
            s for s in ingestion.inventory.symbols if s.path == "fixturelib.Connection.close"
        )
        chunk = next(c for c in ingestion.chunks if c.section_id == symbol.sources[0].section_id)
        extracted = ExtractedClaim(
            chunk.id, "qwen", "c1", text, text, "fact", run_id, "hash", "qwen"
        )
        grounded = GroundedClaim(extracted, 1, "kept", (0, 5), 1, 1, text, (0, 5), None, ())
        doc = {"schema_version": 1, "versions": {}, "claims": [grounded]}
        (out / "claims.json").write_bytes(canonical_json(doc))
        return None

    transactions = 0  # open in this process

    def begin(connection):
        nonlocal transactions
        transactions += 1

    def end(connection):
        nonlocal transactions
        transactions -= 1

    event.listen(service.engine, "begin", begin)
    event.listen(service.engine, "commit", end)
    event.listen(service.engine, "rollback", end)
    # saving the claims is tested with HostedClaims; here they are only the input of L2
    monkeypatch.setattr(save, "claims", lambda *args: None)

    class Fiit:
        calls = 0

        def complete(self, request):
            self.calls += 1
            assert transactions == 0, "the writer was called inside a transaction"
            content = json.dumps(
                {
                    "question": "What happens?",
                    "answer": text,
                    "paraphrases": ["What does it do?", "Which effect does it have?"],
                    "other_answers": [],
                }
            )
            raw = {"choices": [{"message": {"content": content}, "finish_reason": "stop"}]}
            return Completion(content, None, "stop", request.model, raw)

    class Nli:
        model_id = "fake/nli"
        revision = "0" * 40
        decision_rule = ARGMAX

        def score(self, pairs):
            assert transactions == 0, "NLI ran inside a transaction"
            return [
                NliScores(0.1, 0.8, 0.1) if p.endswith("A: yes") else NliScores(0.9, 0.05, 0.05)
                for p, _ in pairs
            ]

    class Groq:
        def complete(self, request):
            gold = "Reference documentation:" in request.messages[1].content
            content = "it closes the connection" if gold else "yes"
            raw = {
                "choices": [{"message": {"content": content}, "finish_reason": "stop"}],
                # without it Groq's limiter keeps all of max_tokens and waits a minute per answer
                "usage": {"prompt_tokens": 300, "completion_tokens": 5},
            }
            return Completion(content, None, "stop", request.model, raw)

    fiit = Fiit()

    def worker(with_l2=True):
        l2 = HostedL2(ModelClient(fiit), LocalNliSource(Nli())) if with_l2 else None
        return HostedEvaluation(service.engine, Groq(), models=ONE, per_level=1, l2=l2)

    original = DbResultStore.add

    def interrupt(self, results):
        rows = tuple(results)
        if any(r.level == "L2" for r in rows):
            raise SystemExit("interrupted before saving the L2 result")
        return original(self, rows)

    with monkeypatch.context() as patch:
        patch.setattr(DbResultStore, "add", interrupt)
        with pytest.raises(SystemExit, match="interrupted"):
            service.work_one(claims, worker())
    assert fiit.calls == 1

    # Claims/NLI are off across several retry deadlines. The run stays resumable.
    paused_worker = worker(with_l2=False)
    for _ in range(MAX_STALLED_PASSES + 1):
        assert service.work_one(claims, paused_worker) is None
        status = service.status(run_id)
        assert status["status"] == "running"
        assert status["error_kind"] is None
        assert "waiting for the NLI evaluator" in status["comment_md"]
        with Session(service.engine) as session:
            run = session.scalars(select(models.Run).where(models.Run.public_id == run_id)).one()
            assert run.evaluation_stalled_passes == 0
            assert run.evaluation_retry_at == now + EVALUATOR_RETRY_DELAY
        now += EVALUATOR_RETRY_DELAY
    paused = DbResultStore(service.engine, run_id).load()
    assert (paused.models[0].state, paused.models[0].reason) == (
        "stopped",
        "L2 needs the NLI model, and it is off on this server",
    )
    assert "L2" in {i.level for i in paused.items}
    assert "L2" not in {r.level for r in paused.results}

    # The item is frozen, so a new worker resumes without asking the writer again.
    assert service.work_one(claims, worker()) == run_id
    assert service.status(run_id)["status"] == "done"
    assert fiit.calls == 1
    results = DbResultStore(service.engine, run_id).load()
    l2 = {r.mode: r for r in results.results if r.level == "L2"}
    assert {mode: r.category for mode, r in l2.items()} == {"none": "unclear", "gold": "success"}
    assert l2["gold"].detail["nli"]["model_id"] == "fake/nli"
    with Session(service.engine) as session:
        roles = session.scalars(select(models.LlmCall.role)).all()
    assert roles.count("task-writer") == 1


def test_hosted_l2_is_skipped_with_a_reason_when_claims_are_off(service, identity, archive):
    from notinspec.db.hosted_evaluation import HostedEvaluation
    from notinspec.db.results import DbResultStore

    class Unused:
        def complete(self, request):
            raise AssertionError("these docs have no items")

    accepted, _ = service.accept(identity, archive, META)
    run_id = accepted["run_id"]
    runner = HostedEvaluation(service.engine, Unused(), models=ONE)
    assert service.work_one(evaluation_runner=runner) == run_id
    states = {s.level: s for s in DbResultStore(service.engine, run_id).load().levels}
    assert (states["L2"].availability, states["L2"].reason) == (
        "skipped",
        "Claims are off on this server",
    )


# --- reuse across runs, baseline and changed sections (SCRUM-105) ------------------------------

MAIN_SHA = "d" * 40


def main_identity(github_run_id: int = 900) -> WorkflowIdentity:
    return WorkflowIdentity(
        123,
        github_run_id,
        1,
        "push",
        "refs/heads/main",
        MAIN_SHA,
        "team/repo/.github/workflows/check.yml@refs/heads/main",
        None,
        {"repository_visibility": "public"},
    )


def pr_identity(identity, github_run_id: int) -> WorkflowIdentity:
    return replace(identity, github_run_id=github_run_id)


def markdown_archive(tmp_path, name: str, timeout: str) -> bytes:
    root = tmp_path / name
    root.mkdir()
    (root / "notinspec.yaml").write_text('project: test\ndocs: {paths: ["docs.md"]}\n')
    (root / "docs.md").write_text(
        f"# API\n\nThe timeout is {timeout} seconds.\n\n## Retries\n\nThree retries.\n",
        encoding="utf-8",
    )
    target = tmp_path / f"{name}.tar.gz"
    pack_inputs(root / "notinspec.yaml", target)
    return target.read_bytes()


def run_row(engine, public_id):
    with Session(engine) as session:
        return session.scalars(select(models.Run).where(models.Run.public_id == public_id)).one()


def test_a_rerun_reuses_the_answers_and_links_the_original_calls(service, identity, sphinx_archive):
    from notinspec.db.hosted_evaluation import HostedEvaluation
    from notinspec.db.results import DbResultStore
    from notinspec.runner.openai_compat import parse_completion

    class Replay:
        def __init__(self):
            self.requests = []

        def complete(self, request):
            self.requests.append(request)
            raw = {
                "choices": [{"message": {"content": "yes"}, "finish_reason": "stop"}],
                "model": request.model,
                "usage": {"prompt_tokens": 300, "completion_tokens": 1, "cost": 0.001},
            }
            return parse_completion(raw, request.model)

    provider = Replay()
    runner = HostedEvaluation(service.engine, provider, models=ONE, per_level=1)
    data = sphinx_archive.read_bytes()
    main, _ = service.accept(main_identity(), data, META)
    assert service.work_one(evaluation_runner=runner) == main["run_id"]
    assert steps(service, main["run_id"])["models"][1] == "8 answers · 0 reused · 8 new"
    assert len(provider.requests) == 8
    # k = 3 answers per item in gold, one in none, each its own request (SCRUM-112)
    first_results = DbResultStore(service.engine, main["run_id"]).load()
    for info in first_results.items:
        rows = [r for r in first_results.results if r.item_id == info.id]
        assert sorted((r.mode, r.paraphrase, r.repeat) for r in rows) == [
            ("gold", 0, 0), ("gold", 1, 0), ("gold", 2, 0), ("none", 0, 0),
        ]  # fmt: skip
        assert len({r.call for r in rows}) == 4

    meta = META | {"base_sha": MAIN_SHA}
    pr, _ = service.accept(pr_identity(identity, 901), data, meta)
    runner = HostedEvaluation(
        service.engine, provider, models=ONE, per_level=1
    )  # a restarted worker
    assert service.work_one(evaluation_runner=runner) == pr["run_id"]
    assert len(provider.requests) == 8  # nothing asked again, no answer merged into another
    assert count(service.engine, models.LlmCall) == 8  # nothing logged or copied
    assert steps(service, pr["run_id"])["models"] == ("done", "8 answers · 8 reused · 0 new", 8, 8)
    assert "8 reused · 0 new" in run_document_detail(service, pr["run_id"], "models")
    again = DbResultStore(service.engine, pr["run_id"]).load()
    assert {(r.key, r.call, r.option_order) for r in again.results} == {
        (r.key, r.call, r.option_order) for r in first_results.results
    }
    first, second = run_row(service.engine, main["run_id"]), run_row(service.engine, pr["run_id"])
    with Session(service.engine) as session:
        calls = set(
            session.scalars(select(models.LlmCall.id).where(models.LlmCall.run_id == first.id))
        )
        results = session.scalars(
            select(models.Result).where(models.Result.run_id == second.id)
        ).all()
    assert len(results) == 8 and {r.llm_call_id for r in results} == calls
    assert all(r.cost_usd == 0 and r.status == "evaluated" for r in results)
    # the baseline: the main run of the base commit, where nothing changed
    assert second.baseline_run_id == first.id
    # nothing changed: no touched item, no score, and the verdict passes (SCRUM-112)
    assert second.verdict == "pass"
    assert steps(service, pr["run_id"])["score"][:2] == ("done", "no score: no touched item")
    assert (
        f"No section changed since the [main run](https://example.org/#/runs/{main['run_id']}) "
        "of the base commit `ddddddd`" in second.comment_md
    )
    # then the results: the changed sections come first
    comment = second.comment_md
    assert comment.index("No section changed") < comment.index("Evaluation completed.")
    assert comment.index("Evaluation completed.") < comment.index("| L0 |")


@pytest.mark.parametrize("broken", ["reads.findings", "render_results_comment"])
def test_a_results_comment_that_fails_does_not_stop_the_run(
    service, identity, sphinx_archive, monkeypatch, broken
):
    from notinspec.db.hosted_evaluation import HostedEvaluation
    from notinspec.runner import Completion

    class Groq:
        def complete(self, request):
            raw = {"choices": [{"message": {"content": "yes"}, "finish_reason": "stop"}]}
            return Completion("yes", None, "stop", request.model, raw)

    def fail(*args, **kwargs):
        raise RuntimeError("broken")

    monkeypatch.setattr(f"notinspec.db.hosted.{broken}", fail)
    meta = META | {"base_sha": "e" * 40}
    run, _ = service.accept(pr_identity(identity, 901), sphinx_archive.read_bytes(), meta)
    runner = HostedEvaluation(service.engine, Groq(), models=ONE, per_level=1)
    assert service.work_one(evaluation_runner=runner) == run["run_id"]
    status = service.status(run["run_id"])
    assert status["status"] == "done"
    assert "Evaluation completed. The results page shows" in status["comment_md"]
    assert "No main run of the base commit `eeeeeee` yet" in status["comment_md"]  # kept
    assert "broken" not in status["comment_md"]


def test_a_pr_run_lists_the_sections_changed_since_its_baseline(service, identity, tmp_path):
    main, _ = service.accept(main_identity(), markdown_archive(tmp_path, "main", "30"), META)
    assert service.work_one() == main["run_id"]
    changed = markdown_archive(tmp_path, "pr", "60")
    pr, _ = service.accept(pr_identity(identity, 901), changed, META | {"base_sha": MAIN_SHA})
    assert service.work_one() == pr["run_id"]
    run = run_row(service.engine, pr["run_id"])
    assert run.baseline_run_id == run_row(service.engine, main["run_id"]).id
    assert "**1 of 2 sections changed** since the [main run]" in run.comment_md
    assert "- `test > API` (changed)" in run.comment_md
    assert "Retries" not in run.comment_md

    # no main run of the base commit: one line, and no baseline
    other, _ = service.accept(pr_identity(identity, 902), changed, META | {"base_sha": "e" * 40})
    assert service.work_one() == other["run_id"]
    run = run_row(service.engine, other["run_id"])
    assert run.baseline_run_id is None
    assert (
        "No main run of the base commit `eeeeeee` yet: the whole documentation was checked."
        in run.comment_md
    )


def test_a_main_run_has_no_baseline_part(service, tmp_path):
    main, _ = service.accept(main_identity(), markdown_archive(tmp_path, "main", "30"), META)
    assert service.work_one() == main["run_id"]
    run = run_row(service.engine, main["run_id"])
    assert run.baseline_run_id is None and "whole documentation" not in run.comment_md


def test_a_pr_run_finds_its_baseline_chunks_before_its_claims(service, identity, tmp_path):
    from notinspec.db.baseline import baseline_chunks

    main, _ = service.accept(main_identity(), markdown_archive(tmp_path, "main", "30"), META)
    assert service.work_one() == main["run_id"]
    changed = markdown_archive(tmp_path, "pr", "60")
    pr, _ = service.accept(pr_identity(identity, 901), changed, META | {"base_sha": MAIN_SHA})
    other, _ = service.accept(pr_identity(identity, 902), changed, META | {"base_sha": "e" * 40})
    with Session(service.engine) as session:
        before = baseline_chunks(session, pr["run_id"])  # the PR run is not worked on yet
        assert before is not None
        assert len(before) == 2 and before[0].breadcrumb == "test > API"  # the main run's
        assert baseline_chunks(session, other["run_id"]) is None  # no main run of its base
        assert baseline_chunks(session, main["run_id"]) is None  # not a PR run


def test_a_rerun_reuses_claims_and_nli_scores(service, identity, tmp_path):
    """Real FIIT responses and a fake NLI classifier, as above: the second run asks nothing."""
    from notinspec.claims import GEMMA_EXTRACTOR, QWEN_EXTRACTOR
    from notinspec.db.hosted_claims import HostedClaims
    from notinspec.db.stores import DbNliStore
    from notinspec.jev import LocalNliSource
    from notinspec.nli import ARGMAX, CachedNliSource, NliScores
    from notinspec.runner import FakeProvider, ModelClient

    core = Path(__file__).parents[2]
    fixtures = core / "tests" / "claims" / "fixtures"
    archive = tmp_path / "urllib3.tar.gz"
    pack_inputs(core / "examples" / "sphinx" / "urllib3" / "notinspec.yaml", archive)

    class FakeNli:
        model_id = "fake/nli"
        revision = "0" * 40
        score_version = "fake-1"
        decision_rule = ARGMAX

        def __init__(self):
            self.asked = 0

        def score(self, pairs):
            self.asked += len(pairs)
            return [NliScores(0.9, 0.05, 0.05) for _ in pairs]

    nli = FakeNli()
    provider = FakeProvider.load(fixtures / "fiit-urllib3-demo.json")
    runner = HostedClaims(
        service.engine,
        ModelClient(provider, max_attempts=1),
        CachedNliSource(LocalNliSource(nli), DbNliStore(service.engine)),
        service.uploads_dir / "calls",
        extractors=(QWEN_EXTRACTOR, GEMMA_EXTRACTOR),  # the recording's (runs 009-011)
    )
    chunk_ids = {"567cff0c95e2e342", "0f1fe6bd0dcdec3d", "00fb7285ec99b133", "dab80b5788c33002"}

    def recorded_chunks(ingestion, out, run_id, allowed):
        selected = replace(
            ingestion, chunks=tuple(c for c in ingestion.chunks if c.id in chunk_ids)
        )
        return runner(selected, out, run_id, allowed)

    details = []
    for github_run_id in (901, 902):
        accepted, _ = service.accept(
            pr_identity(identity, github_run_id), archive.read_bytes(), META
        )
        assert service.work_one(recorded_chunks) == accepted["run_id"]
        details.append(steps(service, accepted["run_id"])["claims"][1])
    pairs = nli.asked
    assert pairs > 0
    assert details[0].endswith(f" · 4 new chunks, 0 reused · NLI {pairs} new, 0 reused")
    assert details[1].endswith(f" · 0 new chunks, 4 reused · NLI 0 new, {pairs} reused")
    assert details[0].split(" · ")[:2] == details[1].split(" · ")[:2]  # the same claims
    assert nli.asked == pairs and count(service.engine, models.NliScore) == pairs
    assert count(service.engine, models.LlmCall) == 4  # the first run's requests only


# --- cross-checks of a hosted run (#160) -------------------------------------------------------

QWEN_SAYS = "fixturelib.Connection.close() closes the connection."
HAIKU_SAYS = "fixturelib.Connection.close() keeps the connection open."


class FindingsRun:
    """A Sphinx run whose two claims (two extractors, one chunk, same premise) contradict each
    other for the fake NLI: K5a finds it and keeps neither, so L2 has no claim to ask about."""

    def __init__(self, service, identity, tmp_path, monkeypatch):
        from shutil import copytree

        root = tmp_path / "findings-input"
        copytree(Path(__file__).parents[1] / "fixtures" / "sphinx" / "xml-plain", root / "xml")
        config = root / "notinspec.yaml"
        config.write_text('project: test\ndocs: {sphinx_xml: "xml/"}\n', encoding="utf-8")
        target = tmp_path / "findings-input.tar.gz"
        pack_inputs(config, target)
        self.service = service
        self.run_id = service.accept(identity, target.read_bytes(), META)[0]["run_id"]
        self.writer_calls = 0
        # saving the claims is tested with HostedClaims; here they are only the checks' input
        monkeypatch.setattr(save, "claims", lambda *args: None)

    def claims(self, ingestion, out, run_id, allowed):
        from notinspec.adapters.canonical import canonical_json
        from notinspec.claims import ExtractedClaim, GroundedClaim

        symbol = next(
            s for s in ingestion.inventory.symbols if s.path == "fixturelib.Connection.close"
        )
        chunk = next(c for c in ingestion.chunks if c.section_id == symbol.sources[0].section_id)
        grounded = [
            GroundedClaim(
                ExtractedClaim(chunk.id, name, "c1", text, text, "fact", run_id, "hash", name),
                1,
                "kept",
                (0, 5),
                1,
                1,
                text,
                (0, 5),
                None,
                (),
            )
            for name, text in (("qwen", QWEN_SAYS), ("haiku", HAIKU_SAYS))
        ]
        doc = {"schema_version": 1, "versions": {}, "claims": grounded}
        (out / "claims.json").write_bytes(canonical_json(doc))
        return None

    def worker(self):
        from notinspec.db.hosted_evaluation import HostedEvaluation
        from notinspec.db.hosted_l2 import HostedL2
        from notinspec.jev import LocalNliSource
        from notinspec.nli import ARGMAX, NliScores
        from notinspec.runner import Completion, ModelClient

        run = self

        class Fiit:
            def complete(self, request):
                run.writer_calls += 1
                content = json.dumps(
                    {
                        "question": "What happens?",
                        "answer": QWEN_SAYS,
                        "paraphrases": ["What does it do?", "Which effect does it have?"],
                        "other_answers": [],
                    }
                )
                raw = {"choices": [{"message": {"content": content}, "finish_reason": "stop"}]}
                return Completion(content, None, "stop", request.model, raw)

        class Nli:
            model_id = "fake/nli"
            revision = "0" * 40
            decision_rule = ARGMAX

            def score(self, pairs):
                claims = {QWEN_SAYS, HAIKU_SAYS}
                return [
                    NliScores(0.02, 0.08, 0.9)  # the two claims contradict each other
                    if {p, h} == claims
                    else NliScores(0.1, 0.8, 0.1)
                    if p.endswith("A: yes")
                    else NliScores(0.9, 0.05, 0.05)
                    for p, h in pairs
                ]

        class Groq:
            def complete(self, request):
                gold = "Reference documentation:" in request.messages[1].content
                content = "it closes the connection" if gold else "yes"
                raw = {
                    "choices": [{"message": {"content": content}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 300, "completion_tokens": 5},
                }
                return Completion(content, None, "stop", request.model, raw)

        l2 = HostedL2(ModelClient(Fiit()), LocalNliSource(Nli()))
        return HostedEvaluation(self.service.engine, Groq(), models=ONE, per_level=1, l2=l2)

    def work(self):
        return self.service.work_one(self.claims, self.worker())

    def findings(self):
        with Session(self.service.engine) as session:
            return session.execute(
                select(models.Finding.check_code, models.Finding.kind, models.Finding.key)
                .join(models.Run, models.Run.id == models.Finding.run_id)
                .where(models.Run.public_id == self.run_id)
                .order_by(models.Finding.key)
            ).all()

    def l2_state(self):
        from notinspec.db.results import DbResultStore

        levels = DbResultStore(self.service.engine, self.run_id).load().levels
        return next((s.availability, s.reason) for s in levels if s.level == "L2")


def test_a_hosted_run_stores_its_findings_and_l2_skips_what_k5a_did_not_keep(
    service, identity, tmp_path, monkeypatch
):
    run = FindingsRun(service, identity, tmp_path, monkeypatch)
    assert run.work() == run.run_id
    assert service.status(run.run_id)["status"] == "done"
    found = run.findings()
    assert [(check, kind) for check, kind, _ in found] == [("K5a", "contradiction")]
    from notinspec.db import reads

    assert reads.findings(service.engine, run.run_id) == []  # low waits for our review
    (shown,) = reads.findings(service.engine, run.run_id, include_low=True)
    assert shown["confidence"] == "low" and shown["key"] == found[0].key
    # both claims are `contradicted`, so L2 asks no question about them
    assert run.writer_calls == 0
    assert run.l2_state() == ("no-items", "No claim of this documentation gives a question")


def test_a_resumed_run_does_not_store_its_findings_twice(service, identity, tmp_path, monkeypatch):
    from notinspec.db.hosted_evaluation import HostedEvaluation

    run = FindingsRun(service, identity, tmp_path, monkeypatch)
    original = HostedEvaluation._store

    def crash(self, run_id, plan):
        raise SystemExit("the worker died after the checks, before the items were stored")

    with monkeypatch.context() as patch:
        patch.setattr(HostedEvaluation, "_store", crash)
        with pytest.raises(SystemExit):
            run.work()
    first = run.findings()
    assert len(first) == 1
    monkeypatch.setattr(HostedEvaluation, "_store", original)
    assert run.work() == run.run_id  # the checks run again, their findings are stored already
    assert service.status(run.run_id)["status"] == "done"
    assert run.findings() == first


@pytest.mark.parametrize("broken", ["check", "store"])
def test_a_failing_cross_check_does_not_fail_the_run(
    service, identity, tmp_path, monkeypatch, caplog, broken
):
    from notinspec import pipeline

    def boom(*args, **kwargs):
        raise ValueError("boom")

    if broken == "check":
        monkeypatch.setattr(pipeline, "check_claims_within_chunks", boom)
    else:
        monkeypatch.setattr(save, "findings", boom)
    run = FindingsRun(service, identity, tmp_path, monkeypatch)
    assert run.work() == run.run_id
    status = service.status(run.run_id)
    assert (status["status"], status["error"]) == ("done", None)
    assert run.findings() == []
    if broken == "check":
        assert "cross-check K5a failed" in caplog.text
        # without K5a's result L2 takes every kept claim, as before K5a ran
        assert run.writer_calls == 1
        assert run.l2_state() == ("available", None)
    else:
        assert "could not store the findings" in caplog.text
        assert run.writer_calls == 0  # K5a's result still reaches L2


class _Answers:
    """Answers `yes` to every request, as any model would."""

    def __init__(self, fail: bool = False):
        self.requests = []
        self.fail = fail

    def complete(self, request):
        from notinspec.runner import ProviderError
        from notinspec.runner.openai_compat import parse_completion

        self.requests.append(request)
        if self.fail:
            raise ProviderError("HTTP 503: the proxy is down")
        raw = {
            "choices": [{"message": {"content": "yes"}, "finish_reason": "stop"}],
            "model": request.model,
            "usage": {"prompt_tokens": 300, "completion_tokens": 1},
        }
        return parse_completion(raw, request.model)


def _allow(service, *names):
    with Session(service.engine) as session, session.begin():
        session.scalars(select(models.Project)).one().allowed_models = list(names)


def test_a_hosted_run_asks_the_three_models_on_the_fiit_proxy(service, identity, sphinx_archive):
    """SPEC §8 (decision 2026-12-08): qwen and DeepSeek with thinking off, Luna at its default."""
    from notinspec.db.hosted_evaluation import HostedEvaluation
    from notinspec.db.results import DbResultStore
    from notinspec.runner.openai_compat import FIIT_MODELS_UNDER_TEST

    accepted, _ = service.accept(identity, sphinx_archive.read_bytes(), META)
    run_id = accepted["run_id"]
    provider = _Answers()
    assert (
        service.work_one(evaluation_runner=HostedEvaluation(service.engine, provider, per_level=1))
        == run_id
    )
    # 2 items × 3 models × (1 in none + 3 in gold)
    assert steps(service, run_id)["models"] == ("done", "24 answers · 0 reused · 24 new", 24, 24)
    sent = {(r.model, r.thinking, r.reasoning_enabled, r.max_tokens) for r in provider.requests}
    assert sent == {
        ("qwen3.8-flash-next", False, None, 512),
        ("gpt-6-luna-fiit", None, None, 2048),
        ("deepseek-v4.1-flash-openrouter", None, False, 512),
    }
    ran = DbResultStore(service.engine, run_id).load().models
    assert {(m.model, m.provider, m.state) for m in ran} == {
        (model, "fiit", "done") for model in FIIT_MODELS_UNDER_TEST
    }


def test_a_project_runs_only_the_models_under_test_it_allows(service, identity, sphinx_archive):
    from notinspec.db.hosted_evaluation import HostedEvaluation

    _allow(service, "gpt-6-luna-fiit", "qwen/qwen3.8-27b")
    accepted, _ = service.accept(identity, sphinx_archive.read_bytes(), META)
    provider = _Answers()
    runner = HostedEvaluation(service.engine, provider, per_level=1)
    assert service.work_one(evaluation_runner=runner) == accepted["run_id"]
    assert {r.model for r in provider.requests} == {"gpt-6-luna-fiit"}
    assert steps(service, accepted["run_id"])["models"][:2] == (
        "done",
        "8 answers · 0 reused · 8 new",
    )

    _allow(service, "qwen/qwen3.8-27b")  # none of the three
    second, _ = service.accept(main_identity(), sphinx_archive.read_bytes(), META)
    provider = _Answers()
    runner = HostedEvaluation(service.engine, provider, per_level=1)
    assert service.work_one(evaluation_runner=runner) == second["run_id"]
    assert provider.requests == []
    assert steps(service, second["run_id"])["models"][:2] == ("skipped", "No model under test ran")


def test_a_run_paused_on_groq_is_not_resumed_on_the_proxy(service, identity, sphinx_archive):
    from notinspec.db.hosted_evaluation import HostedEvaluation

    accepted, _ = service.accept(identity, sphinx_archive.read_bytes(), META)
    run_id = accepted["run_id"]
    down = _Answers(fail=True)
    assert (
        service.work_one(
            evaluation_runner=HostedEvaluation(service.engine, down, models=ONE, per_level=1)
        )
        is None
    )
    assert service.status(run_id)["status"] == "running"  # paused
    # as a run paused before the move to the FIIT proxy left it
    with Session(service.engine) as session, session.begin():
        run = session.scalars(select(models.Run).where(models.Run.public_id == run_id)).one()
        (model,) = session.scalars(select(models.RunModel).where(models.RunModel.run_id == run.id))
        model.model, model.provider = "qwen/qwen3.8-27b", "groq"
        run.evaluation_retry_at = None
    provider = _Answers()
    assert (
        service.work_one(evaluation_runner=HostedEvaluation(service.engine, provider, per_level=1))
        == run_id
    )
    assert provider.requests == []
    assert service.status(run_id)["status"] == "done"
    assert steps(service, run_id)["models"][:2] == ("skipped", "No model under test ran")


def test_hosted_evaluation_refuses_a_model_the_proxy_does_not_allow(engine):
    from notinspec.db.hosted_evaluation import HostedEvaluation

    with pytest.raises(ValueError, match="not allowed on the FIIT proxy"):
        HostedEvaluation(engine, _Answers(), models=("qwen/qwen3.8-27b",))
    with pytest.raises(ValueError, match="at least one model"):
        HostedEvaluation(engine, _Answers(), models=())


def test_the_paid_models_stop_at_the_runs_cost_cap(service, identity, sphinx_archive):
    """Luna and DeepSeek draw from the team's key (SPEC §8): past the cap they are `unavailable`,
    qwen (free) answers everything, and the run ends done."""
    from notinspec.db.hosted_evaluation import HostedEvaluation
    from notinspec.db.results import DbResultStore
    from notinspec.runner import Completion

    class Priced:
        def complete(self, request):
            raw = {
                "choices": [{"message": {"content": "yes"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 300, "completion_tokens": 1},
            }
            cost = None if request.model == "qwen3.8-flash-next" else 0.01
            return Completion("yes", None, "stop", request.model, raw, cost_usd=cost)

    accepted, _ = service.accept(identity, sphinx_archive.read_bytes(), META)
    run_id = accepted["run_id"]
    runner = HostedEvaluation(service.engine, Priced(), per_level=1, cost_cap_usd=0.015)
    assert service.work_one(evaluation_runner=runner) == run_id
    assert service.status(run_id)["status"] == "done"
    results = DbResultStore(service.engine, run_id).load()
    states = {m.model: (m.state, m.reason) for m in results.models}
    assert states["qwen3.8-flash-next"] == ("done", None)
    for paid in ("gpt-6-luna-fiit", "deepseek-v4.1-flash-openrouter"):
        state, reason = states[paid]
        assert state == "unavailable" and "cost cap of 0.015 $" in reason
    answered = {r.model for r in results.results if r.status == "evaluated"}
    assert sum(r.model == "qwen3.8-flash-next" for r in results.results) == 8
    assert sum(r.model != "qwen3.8-flash-next" for r in results.results) <= 3
    assert "qwen3.8-flash-next" in answered
