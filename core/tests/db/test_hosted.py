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
from notinspec_api import hosted
from notinspec_api.main import app

META = {"schema_version": 0, "head_sha": "b" * 40, "base_sha": None}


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
            assert client.get(f"/runs/{public_id}").json()["status"] == "queued"
            assert post().status_code == 200
            assert post(archive + b"different").status_code == 409
            assert service.work_one() == public_id
            result = client.get(f"/runs/{public_id}").json()
            assert (result["status"], result["verdict"], result["error"]) == ("done", None, None)
            assert result["comment_md"] and client.get("/runs/missing").status_code == 404
            assert service.work_one() is None
            assert client.post("/pr-closed").status_code == 202
            assert client.post("/pr-closed").status_code == 202
        assert count(service.engine, models.Upload) == count(service.engine, models.Run) == 1
        assert count(service.engine, models.PrClosed) == 1
        assert count(service.engine, models.Chunk) > 0
        assert count(service.engine, models.RunArtifact) >= 5
        with Session(service.engine) as session:
            run = session.scalar(select(models.Run))
            assert run.commit_sha == identity.sha != META["head_sha"]
    finally:
        app.dependency_overrides.clear()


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
    assert (status["status"], status["error_kind"], status["verdict"]) == (
        "error",
        "internal",
        None,
    )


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


def test_recorded_fiit_pipeline_persists_claims_and_raw_calls(service, identity, tmp_path):
    """Real FIIT responses and a fake NLI classifier: test storage, not NLI accuracy."""
    from notinspec.db.hosted_claims import HostedClaims
    from notinspec.nli import NliScores
    from notinspec.runner import FakeProvider, ModelClient

    core = Path(__file__).parents[2]
    fixtures = core / "tests" / "claims" / "fixtures"
    archive = tmp_path / "urllib3.tar.gz"
    pack_inputs(core / "examples" / "sphinx" / "urllib3" / "notinspec.yaml", archive)
    accepted, _ = service.accept(identity, archive.read_bytes(), META)

    class FakeNli:
        model_id = "fake/nli"
        revision = "0" * 40

        def score(self, pairs):
            return [NliScores(0.9, 0.05, 0.05) for _ in pairs]

    runner = HostedClaims(
        service.engine,
        ModelClient(FakeProvider.load(fixtures / "fiit-urllib3-demo.json"), max_attempts=1),
        FakeNli(),
        service.uploads_dir / "calls",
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
    assert count(service.engine, models.Claim) == 153
    assert count(service.engine, models.LlmCall) == 8
    assert count(service.engine, models.ClaimAnswer) == 8
    journal = service.uploads_dir / "calls" / f"{accepted['run_id']}.jsonl"
    assert len(journal.read_text(encoding="utf-8").splitlines()) == 8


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


def test_hosted_evaluation_resumes_result_write_after_response_commit(
    service, identity, sphinx_archive, monkeypatch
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
    runner = HostedEvaluation(service.engine, provider, per_level=1)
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

    # New worker/client: the successful answer must come from PostgreSQL's append-only log.
    runner = HostedEvaluation(service.engine, provider, per_level=1)
    assert service.work_one(evaluation_runner=runner) == run_id
    assert service.status(run_id)["status"] == "done"
    assert service.status(run_id)["verdict"] is None
    assert len(provider.requests) == 4
    assert count(service.engine, models.LlmCall) == 4
    assert count(service.engine, models.Result) == 4
    with Session(service.engine) as session:
        assert all(row.llm_call_id is not None for row in session.scalars(select(models.Result)))
    results = DbResultStore(service.engine, run_id).load()
    assert [(cell.level, cell.mode, cell.tally.evaluated) for cell in results.cells] == [
        ("L0", "none", 1),
        ("L0", "gold", 1),
        ("L1", "none", 1),
        ("L1", "gold", 1),
    ]
    assert service.work_one(evaluation_runner=runner) is None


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
    with Session(service.engine) as session:
        run = session.scalars(select(models.Run).where(models.Run.public_id == first_id)).one()
        assert run.finished_at is not None

    assert service.work_one(evaluation_runner=evaluate) == second_id
    assert service.status(second_id)["status"] == "done"
    assert service.work_one(evaluation_runner=evaluate) is None
    assert attempted == [first_id, second_id]


@pytest.mark.parametrize("quota", [True, False], ids=["quota-reset", "provider-outage"])
def test_worker_persists_retry_schedule_and_limits_stalled_passes(
    service, identity, sphinx_archive, quota, monkeypatch
):
    from notinspec.db.hosted import MAX_STALLED_PASSES, PROVIDER_RETRY_DELAY
    from notinspec.db.hosted_evaluation import HostedEvaluation
    from notinspec.runner import Completion, ProviderConfig, ProviderError, QuotaExhausted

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
            if quota:
                raise QuotaExhausted("daily limit", retry_after=900)
            raise ProviderError("HTTP 401: rejected")

    provider = Provider()
    runner = HostedEvaluation(service.engine, provider, per_level=1)
    assert service.work_one(evaluation_runner=runner) is None
    assert provider.called == 1
    assert service.status(run_id)["status"] == "running"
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
    runner = HostedEvaluation(service.engine, provider, per_level=1)
    if quota:
        assert "paused for quota" in service.status(run_id)["comment_md"]
        now += timedelta(seconds=890)
        provider.recovered = True
        assert service.work_one(evaluation_runner=runner) == run_id
        assert service.status(run_id)["status"] == "done"
        assert provider.called == 5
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
        assert provider.called == MAX_STALLED_PASSES
        assert service.work_one(evaluation_runner=runner) is None
