"""Hosted uploads and durable worker queue on the existing PostgreSQL schema (SPEC §11.1).

Project row locks serialize replay checks. A worker holds a PostgreSQL session advisory lock
for its run: another worker skips it, and a crashed worker releases it automatically. Completed
artifacts are published before committing the final status, so a retry can finish persistence
without asking the models again. Raw model calls use DbCallLog's independent transactions.
"""

import hashlib
import json
import logging
import os
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from sqlalchemy import Engine, func, or_, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from notinspec import __version__
from notinspec.adapters.canonical import canonical_json
from notinspec.alerts import Alerts
from notinspec.config import FAIL_BELOW_SCORE, ConfigError, load_config
from notinspec.db import golden, models, progress, reads, save
from notinspec.db.baseline import pr_baseline
from notinspec.db.hosted_score import store_score, store_step
from notinspec.db.importer import _artifacts
from notinspec.db.sentinels import SentinelAsker, store_sentinels
from notinspec.demo import reuse_detail, with_evaluation
from notinspec.ingestion import Ingestion, plan_ingestion
from notinspec.oidc import ForbiddenUpload, WorkflowIdentity, authorize
from notinspec.report import NOT_EVALUATED, ScoreTexts, render_results_comment, score_texts
from notinspec.results import RunResults
from notinspec.section_diff import render_changes
from notinspec.upload import CONFIG_NAME, ClaimsFailed, extract_archive, process_upload

log = logging.getLogger(__name__)

MAX_UPLOAD_BYTES = 25 * 1024 * 1024
ClaimsRunner = Callable[[Ingestion, Path, str, tuple[str, ...]], dict[str, Any]]
RESULTS_FALLBACK = "Evaluation completed. The results page shows each level, model and mode."
MAX_STALLED_PASSES = 3
PROVIDER_RETRY_DELAY = timedelta(minutes=1)
EVALUATOR_RETRY_DELAY = timedelta(minutes=1)
MAX_EVALUATION_RETRY_AGE = timedelta(hours=48)


@dataclass(frozen=True)
class EvaluationPass:
    results: RunResults
    quota_delay: float | None = None  # seconds until the provider or local limiter can retry
    waiting_for_evaluator: bool = False
    reused_answers: int | None = None  # answers of earlier runs (SCRUM-105); None: not counted


EvaluationRunner = Callable[[str, Path], EvaluationPass | None]


class ReplayConflict(ValueError):
    """The same GitHub run and attempt sent different inputs; HTTP 409."""


class UploadTooLarge(ValueError):
    """The archive exceeds the service's or project's limit; HTTP 413."""


def upload_meta(value: str) -> dict[str, Any]:
    """Only display/baseline metadata comes from the client, never commit identity."""
    import re

    try:
        doc = json.loads(value)
    except ValueError as error:
        raise ConfigError("meta must be JSON") from error
    if (
        not isinstance(doc, dict)
        or set(doc) != {"schema_version", "head_sha", "base_sha"}
        or type(doc["schema_version"]) is not int
        or doc["schema_version"] != 0
    ):
        raise ConfigError("meta needs schema_version 0, head_sha and base_sha")
    for name in ("head_sha", "base_sha"):
        if doc[name] is not None and (
            not isinstance(doc[name], str) or not re.fullmatch(r"[0-9a-f]{40}", doc[name])
        ):
            raise ConfigError(f"meta {name} must be null or a 40-character lowercase SHA")
    return doc


class ScoreField(reads.RunScoreView, ScoreTexts):
    """The `score` of `GET /api/runs/{run_id}`: `reads.run_score` with the sentences the PR
    comment shows (`report.score_texts`), so the web writes none itself."""


def _score_field(score: reads.RunScoreView | None) -> ScoreField | None:
    """The `score` of `GET /api/runs/{run_id}`: the docs score of a PR run, or its `state` when
    there is none (no baseline, failed, skipped, pending); None for main runs."""
    if score is None or score["state"] == "not-a-pr":
        return None
    return {**score, **score_texts(score)}


class HostedService:
    def __init__(
        self,
        engine: Engine,
        uploads_dir: Path,
        runs_dir: Path,
        public_url: str,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        alerts: Alerts | None = None,
    ) -> None:
        self._clock = clock
        # Slack alerts of the docs score (model drift, CUSUM); None: only logged
        self.alerts = alerts
        self.engine = engine
        self.progress = progress.Progress(engine, clock)
        self.uploads_dir = uploads_dir
        self.runs_dir = runs_dir
        self.public_url = public_url.rstrip("/")

    def _project(self, session: Session, identity: WorkflowIdentity) -> models.Project:
        project = session.scalar(
            select(models.Project)
            .where(models.Project.repository_id == identity.repository_id)
            .with_for_update()
        )
        if project is None:
            raise ForbiddenUpload("repository is not registered")
        authorize(
            identity,
            repository_id=project.repository_id,
            default_branch=project.default_branch,
            workflow_path=project.workflow_path,
        )
        return project

    def accept(
        self, identity: WorkflowIdentity, archive: bytes, meta: dict[str, Any]
    ) -> tuple[dict[str, str], bool]:
        if len(archive) > MAX_UPLOAD_BYTES:
            raise UploadTooLarge("archive is larger than 25 MB")
        digest = hashlib.sha256(archive).hexdigest()
        with Session(self.engine) as session, session.begin():
            project = self._project(session, identity)
            if project.max_upload_bytes is not None and len(archive) > project.max_upload_bytes:
                raise UploadTooLarge("archive exceeds the registered project's size limit")
            previous = session.scalar(
                select(models.Upload).where(
                    models.Upload.project_id == project.id,
                    models.Upload.github_run_id == identity.github_run_id,
                    models.Upload.github_run_attempt == identity.github_run_attempt,
                )
            )
            if previous is not None:
                if previous.archive_sha256 != digest:
                    raise ReplayConflict(
                        "this GitHub run attempt already uploaded different inputs"
                    )
                run = session.get(models.Run, previous.run_id)
                assert run is not None
                return self._accepted(run.public_id), False
            self.uploads_dir.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                dir=self.uploads_dir, suffix=".tmp", delete=False
            ) as f:
                temporary = Path(f.name)
                f.write(archive)
            try:
                # Validate selection before accepting a run; never execute uploaded code.
                with tempfile.TemporaryDirectory(prefix="notinspec-check-") as root:
                    folder = Path(root)
                    extract_archive(temporary, folder)
                    config = load_config(folder / "notinspec.yaml")
                    plan_ingestion(config, output=folder / ".notinspec-output")
                os.replace(temporary, self.uploads_dir / f"{digest}.tar.gz")
            finally:
                temporary.unlink(missing_ok=True)
            public_id = (
                f"gh-{identity.repository_id}-{identity.github_run_id}"
                f"-{identity.github_run_attempt}"
            )
            run = models.Run(
                public_id=public_id,
                project_id=project.id,
                trigger=identity.event,
                commit_sha=identity.sha,
                ref=identity.ref,
                pr_number=identity.pr_number,
                status="queued",
                tool_version=__version__,
            )
            session.add(run)
            session.flush()
            session.add(
                models.Upload(
                    run_id=run.id,
                    project_id=project.id,
                    repository_id=identity.repository_id,
                    github_run_id=identity.github_run_id,
                    github_run_attempt=identity.github_run_attempt,
                    event_name=identity.event,
                    ref=identity.ref,
                    sha=identity.sha,
                    workflow_ref=identity.workflow_ref,
                    pr_number=identity.pr_number,
                    head_sha=meta["head_sha"],
                    base_sha=meta["base_sha"],
                    archive_sha256=digest,
                    archive_bytes=len(archive),
                    claims=identity.claims,
                )
            )
            return self._accepted(public_id), True

    def _accepted(self, public_id: str) -> dict[str, str]:
        return {
            "run_id": public_id,
            "status_url": f"{self.public_url}/api/runs/{public_id}",
            "web_url": f"{self.public_url}/#/runs/{public_id}",
        }

    def close_pr(self, identity: WorkflowIdentity) -> None:
        if identity.event != "pull_request" or identity.pr_number is None:
            raise ForbiddenUpload("pr-closed requires a pull_request token")
        with Session(self.engine) as session, session.begin():
            project = self._project(session, identity)
            previous = session.scalar(
                select(models.PrClosed.id).where(
                    models.PrClosed.project_id == project.id,
                    models.PrClosed.github_run_id == identity.github_run_id,
                    models.PrClosed.pr_number == identity.pr_number,
                )
            )
            if previous is None:
                session.add(
                    models.PrClosed(
                        project_id=project.id,
                        pr_number=identity.pr_number,
                        github_run_id=identity.github_run_id,
                        claims=identity.claims,
                    )
                )
            # idempotent, so a repeated event is harmless. Items a PR run still running at
            # this point stores later stay candidates (stale, SPEC §10): a follow-up.
            golden.reject_pr_candidates(session, project, identity.pr_number)

    def status(self, public_id: str) -> dict[str, Any] | None:
        with Session(self.engine) as session:
            run = session.scalar(select(models.Run).where(models.Run.public_id == public_id))
            if run is None:
                return None
            return {
                "schema_version": 0,
                "run_id": public_id,
                "status": run.status,
                "verdict": run.verdict,
                "comment_md": run.comment_md,
                "error": run.error,
                "error_kind": run.error_kind,
                "web_url": f"{self.public_url}/#/runs/{public_id}",
                "started_at": _utc(run.started_at),
                "finished_at": _utc(run.finished_at),
                "steps": progress.steps(session, run.id),
                "score": _score_field(reads.run_score(self.engine, public_id)),
            }

    def _due_runs(self, limit: int) -> list[int]:
        """Uploaded runs waiting for `work_one` (queued, or running and due), oldest first."""
        with Session(self.engine) as session:
            return list(
                session.scalars(
                    select(models.Run.id)
                    .where(
                        models.Run.status.in_(("queued", "running")),
                        models.Run.id.in_(select(models.Upload.run_id)),
                        or_(
                            models.Run.evaluation_retry_at.is_(None),
                            models.Run.evaluation_retry_at <= self._clock(),
                        ),
                    )
                    .order_by(models.Run.id)
                    .limit(limit)
                )
            )

    def has_due_runs(self) -> bool:
        """A run waits for the worker: the calibration replay lets it go first."""
        return bool(self._due_runs(1))

    def work_one(
        self,
        claims_runner: ClaimsRunner | None = None,
        evaluation_runner: EvaluationRunner | None = None,
    ) -> str | None:
        for run_id in self._due_runs(100):
            # A session lock is released on process death, unlike a permanent running flag.
            with self.engine.connect() as connection:
                key = (0x4E49 << 48) + run_id
                locked = connection.scalar(text("SELECT pg_try_advisory_lock(:key)"), {"key": key})
                connection.commit()
                if not locked:
                    continue
                try:
                    result = self._work(run_id, claims_runner, evaluation_runner)
                    if result is not None:
                        return result
                finally:
                    connection.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": key})
                    connection.commit()
        return None

    def _work(
        self,
        run_id: int,
        claims_runner: ClaimsRunner | None,
        evaluation_runner: EvaluationRunner | None,
    ) -> str | None:
        with Session(self.engine) as session, session.begin():
            run = session.get(models.Run, run_id, with_for_update=True)
            assert run is not None
            if run.status not in ("queued", "running") or (
                run.evaluation_retry_at is not None and run.evaluation_retry_at > self._clock()
            ):
                return None
            upload = session.scalar(select(models.Upload).where(models.Upload.run_id == run.id))
            project = session.get(models.Project, run.project_id)
            assert upload is not None and project is not None
            public_id, sha, slug = run.public_id, run.commit_sha, project.slug
            allowed_models = tuple(project.allowed_models)
            archive = self.uploads_dir / f"{upload.archive_sha256}.tar.gz"
            run.status = "running"
            run.evaluation_retry_at = None  # the pause is over; the status stops showing it
            if run.started_at is None:
                run.started_at = self._clock()
        self.progress.plan(run_id, skipped=_skipped(claims_runner, evaluation_runner))
        self.runs_dir.mkdir(parents=True, exist_ok=True)
        folder = self.runs_dir / public_id
        if not (folder / "run.json").is_file():

            def claims(ingestion: Ingestion, out: Path) -> dict[str, Any]:
                assert claims_runner is not None
                self.progress.finish(run_id, "read", _read_detail(ingestion))
                self.progress.start(run_id, "claims")
                try:
                    doc = claims_runner(ingestion, out, public_id, allowed_models)
                except SQLAlchemyError:
                    raise  # a broken database fails the run, as before
                except Exception as error:
                    # #164: the run goes on without claims (L2 skipped), not fail with them
                    log.exception("claims failed for run %s", public_id)
                    message = (
                        str(error)
                        if isinstance(error, ClaimsFailed)
                        else f"Internal error in the claims step (run {public_id}); this run "
                        "has no claims"
                    )
                    self.progress.finish(run_id, "claims", message, status="failed")
                    raise ClaimsFailed(message) from error
                self.progress.finish(run_id, "claims", _claims_detail(doc))
                return doc

            self.progress.start(run_id, "read")
            with tempfile.TemporaryDirectory(prefix=".work-", dir=self.runs_dir) as temporary:
                result = process_upload(
                    archive,
                    Path(temporary),
                    public_id,
                    project=slug,
                    commit=sha,
                    web_url=f"{self.public_url}/#/runs/{public_id}",
                    claims_runner=claims if claims_runner is not None else None,
                )
                if result.status == "error":
                    self._fail_run(run_id, result.error, result.error_kind, result.comment_md)
                    return public_id
                (Path(temporary) / public_id / "comment.md").write_text(
                    result.comment_md, encoding="utf-8"
                )
                os.replace(Path(temporary) / public_id, folder)
            if claims_runner is None:
                ingested = json.loads((folder / "ingestion.json").read_bytes())
                self.progress.finish(run_id, "read", _read_detail_json(ingested))
        # Commit ingestion before the first evaluation call; it and its artifacts already exist
        # when the worker resumes after a quota pause or a process restart.
        with Session(self.engine) as session, session.begin():
            run = session.get_one(models.Run, run_id)
            if run.ingestion_id is None:
                project = session.get_one(models.Project, run.project_id)
                ingestion = json.loads((folder / "ingestion.json").read_bytes())
                stored = save.ingestion(session, project, ingestion)
                run.ingestion_id = stored.id
                snapshot = session.get_one(models.InputSnapshot, stored.snapshot_id)
                upload = session.scalars(
                    select(models.Upload).where(models.Upload.run_id == run.id)
                ).one()
                snapshot.archive_sha256, snapshot.archive_bytes = (
                    upload.archive_sha256,
                    upload.archive_bytes,
                )
                snapshot.archive_path = str(archive)
                if (folder / "claims.json").is_file():
                    save.claims(session, run, json.loads((folder / "claims.json").read_bytes()))
                session.add_all(_artifacts(folder, run.id))
        # a PR run: its baseline and the sections changed since (SCRUM-105); on every pass, so
        # a main run of the base commit that finished in the meantime is found
        with Session(self.engine) as session, session.begin():
            run = session.get_one(models.Run, run_id)
            pr = run.trigger == "pull_request"
            base_sha = session.scalars(
                select(models.Upload.base_sha).where(models.Upload.run_id == run.id)
            ).one()
            baseline = pr_baseline(session, run, base_sha) if pr else None

        def with_baseline(text: str, results: RunResults | None) -> str:
            if not pr:
                return text
            try:
                part = render_changes(
                    baseline,
                    base_sha=base_sha,
                    claims=_claims(folder),
                    results=results,
                    baseline_url=f"{self.public_url}/#/runs/{baseline.run_id}"
                    if baseline
                    else None,
                )
            except Exception:  # the comment's extra part must never stop the run
                log.exception("could not list the changed sections of run %s", public_id)
                return text
            if NOT_EVALUATED not in text:
                return f"{text.rstrip()}\n\n{part}\n"
            return text.replace(NOT_EVALUATED, f"{part}\n\n{NOT_EVALUATED}", 1)

        read = (folder / "comment.md").read_text(encoding="utf-8")
        comment = with_baseline(read, None)
        before = 0
        if evaluation_runner is not None:
            with Session(self.engine) as session:
                before = (
                    session.scalar(
                        select(func.count())
                        .select_from(models.Result)
                        .where(models.Result.run_id == run_id)
                    )
                    or 0
                )
        if evaluation_runner is not None:
            # HostedEvaluation finishes it and starts `models`; a resumed run is past it
            self.progress.start(run_id, "tests", unless_done=True)
        try:
            outcome = (
                evaluation_runner(public_id, folder) if evaluation_runner is not None else None
            )
        except Exception:
            log.exception("evaluation failed for run %s", public_id)
            message = f"Evaluation failed because of an internal error (run {public_id})."
            # best effort: the run must end even when run.json cannot be rewritten (a full
            # disk may be why the evaluation failed); the dashboard then keeps the old steps
            document: bytes | None
            try:
                document = self._run_document(folder, None, enabled=True, failed=message)
            except Exception:
                log.exception("could not mark the evaluation steps failed for run %s", public_id)
                document = None
            self._fail_run(
                run_id,
                message,
                "internal",
                comment.replace(NOT_EVALUATED, message),
                run_document=document,
            )
            return public_id
        enabled = evaluation_runner is not None
        if outcome is None and enabled:
            for step in ("tests", "models", "score"):
                self.progress.finish(run_id, step, "No model under test ran", status="skipped")
        verdict: Literal["pass", "fail"] | None = None
        if outcome is not None:
            comment = with_baseline(read, outcome.results)
            if any(model.state == "stopped" for model in outcome.results.models):
                finished = self._pause_evaluation(run_id, public_id, comment, before, outcome)
                self._paused_step(run_id)
                return finished
            verdict = self._score(run_id, public_id, folder, pr=pr, runner=evaluation_runner)
            comment = comment.replace(
                NOT_EVALUATED, self._results_comment(public_id, outcome.results)
            )
        results = outcome.results if outcome is not None else None
        reused = outcome.reused_answers if outcome is not None else None
        document = self._run_document(folder, results, enabled=enabled, reused=reused)
        with Session(self.engine) as session, session.begin():
            run = session.get_one(models.Run, run_id)
            run.comment_md = comment
            _replace_artifact(session, run_id, "run.json", document)
            run.evaluation_retry_at = None
            run.evaluation_stalled_passes = 0
            run.status, run.finished_at = "done", self._clock()
            # the gate: the docs score of a PR run (only warns for now), None without one
            run.verdict = verdict
        self.progress.close(run_id)
        return public_id

    def _score(
        self,
        run_id: int,
        public_id: str,
        folder: Path,
        *,
        pr: bool,
        runner: EvaluationRunner | None = None,
    ) -> Literal["pass", "fail"] | None:
        """The `score` step: the docs score of a PR run, stored once (`hosted_score`); the run's
        verdict. On a main run, its calibration step instead (no score, no verdict). A failure
        fails only the step, never the run (like the results comment)."""
        self.progress.start(run_id, "score")
        if not pr:
            self._step(run_id, public_id, folder, runner)
            return None
        try:
            threshold = _fail_below_score(folder)
            with Session(self.engine) as session, session.begin():
                run = session.get_one(models.Run, run_id, with_for_update=True)
                stored = store_score(session, run, threshold)
                detail, verdict = stored.detail, stored.verdict
        except Exception:
            log.exception("the docs score of run %s failed", public_id)
            message = f"The docs score failed because of an internal error (run {public_id})"
            self.progress.finish(run_id, "score", message, status="failed")
            return None
        self.progress.finish(run_id, "score", detail)
        self._cusum_alert(public_id)
        return verdict

    def _cusum_alert(self, public_id: str) -> None:
        """A Slack alert when this PR run's Z made the CUSUM over merged PRs alert
        (SCORING_PLAN §8.1). Only a warning: an error is logged."""
        if self.alerts is None or not self.alerts.enabled:
            return
        try:
            with Session(self.engine) as session:
                slug = session.scalar(
                    select(models.Project.slug)
                    .join(models.Run, models.Run.project_id == models.Project.id)
                    .where(models.Run.public_id == public_id)
                )
            history = reads.score_history(self.engine, slug) if slug else None
            point = next(
                (p for p in (history or {"points": []})["points"] if p["run_id"] == public_id),
                None,
            )
            if point is not None and point["cusum_alert"]:
                self.alerts.send(
                    f"Slow docs drift on {slug}: the CUSUM over merged PRs fell below "
                    f"−5 at run {public_id} (Z = {point['z']:.2f}). No single PR failed, "
                    "but many small drops added up."
                )
        except Exception:
            log.exception("the CUSUM alert of run %s failed", public_id)

    def _step(
        self, run_id: int, public_id: str, folder: Path, runner: EvaluationRunner | None
    ) -> None:
        """The `score` step of a main run: its calibration step (SCORING_PLAN §5.2), then, with
        `calibration: on`, its sentinel items (§8.2)."""
        try:
            with Session(self.engine) as session, session.begin():
                run = session.get_one(models.Run, run_id, with_for_update=True)
                stored = store_step(session, run)
                detail = stored.detail
                previous_id = stored.previous.id if stored.previous is not None else None
                calibration = session.get_one(models.Project, run.project_id).calibration
        except Exception:
            log.exception("the calibration step of run %s failed", public_id)
            message = f"The calibration step failed because of an internal error (run {public_id})"
            self.progress.finish(run_id, "score", message, status="failed")
            return
        if calibration == "on" and isinstance(runner, SentinelAsker):
            try:
                with Session(self.engine) as session:
                    previous = session.get_one(models.Run, previous_id) if previous_id else None
                    if previous is not None:
                        session.expunge(previous)
                detail += " · " + store_sentinels(
                    self.engine, run_id, folder, runner, previous, self.alerts
                )
            except Exception:
                log.exception("the sentinel items of run %s failed", public_id)
                detail += " · sentinel items failed"
        status: Literal["done", "skipped"] = "done" if previous_id is not None else "skipped"
        self.progress.finish(run_id, "score", detail, status=status)

    def _results_comment(self, public_id: str, results: RunResults) -> str:
        """The comment's results block; a plain line when it cannot be made, so the run still
        ends."""
        try:
            return render_results_comment(
                results,
                f"{self.public_url}/#/runs/{public_id}",
                reads.findings(self.engine, public_id) or (),
                reads.run_score(self.engine, public_id),
            )
        except Exception:
            log.exception("could not write the results comment of run %s", public_id)
            return RESULTS_FALLBACK

    def _pause_evaluation(
        self, run_id: int, public_id: str, comment: str, before: int, outcome: EvaluationPass
    ) -> str | None:
        now = self._clock()
        with Session(self.engine) as session, session.begin():
            run = session.get_one(models.Run, run_id)
            assert run.started_at is not None
            deadline = run.started_at + MAX_EVALUATION_RETRY_AGE
            made_progress = len(outcome.results.results) > before
            retry_at = None
            error_kind = "provider"

            if now >= deadline:
                if outcome.waiting_for_evaluator:
                    error_kind = "internal"
                    waiting_for = "the NLI evaluator"
                else:
                    waiting_for = "the model provider"
                message = (
                    f"Evaluation reached its retry deadline while waiting for {waiting_for} "
                    f"(run {public_id})."
                )
            elif outcome.waiting_for_evaluator:
                if made_progress:
                    run.evaluation_stalled_passes = 0
                retry_at = min(now + EVALUATOR_RETRY_DELAY, deadline)
                message = "Evaluation paused while waiting for the NLI evaluator."
            elif outcome.quota_delay is not None:
                run.evaluation_stalled_passes = 0
                retry_at = min(now + timedelta(seconds=max(30, outcome.quota_delay)), deadline)
                message = f"Evaluation paused for quota. Next retry at {retry_at.isoformat()}."
            else:
                run.evaluation_stalled_passes = (
                    0 if made_progress else run.evaluation_stalled_passes + 1
                )
                if run.evaluation_stalled_passes >= MAX_STALLED_PASSES:
                    message = (
                        f"Evaluation failed after {MAX_STALLED_PASSES} passes without new "
                        f"results from the model provider (run {public_id})."
                    )
                else:
                    retry_at = min(now + PROVIDER_RETRY_DELAY, deadline)
                    message = "Evaluation paused after a provider error. The worker will retry."

            run.evaluation_retry_at = retry_at
            failed = retry_at is None
            if failed:
                run.status, run.error_kind, run.error = "error", error_kind, message
                run.finished_at = now
            else:
                message += " Completed results are stored."
            run.comment_md = comment.replace(NOT_EVALUATED, message)
            try:
                document = self._run_document(
                    self.runs_dir / public_id,
                    outcome.results,
                    enabled=True,
                    paused_until=retry_at,
                    failed=message if failed else None,
                    reused=outcome.reused_answers,
                )
            except (OSError, ValueError):
                # Reporting must not undo the retry schedule or leave a failed run waiting.
                log.exception("could not update the evaluation steps for run %s", public_id)
            else:
                _replace_artifact(session, run_id, "run.json", document)
        return public_id if failed else None

    def _paused_step(self, run_id: int) -> None:
        """After `_pause_evaluation`: the `models` step says until when, or failed with the run."""
        with Session(self.engine) as session:
            run = session.get_one(models.Run, run_id)
            status, error, retry_at = run.status, run.error, run.evaluation_retry_at
        if status == "error":
            self.progress.fail_running(run_id, error)
        elif retry_at is not None:
            self.progress.note(run_id, "models", progress.paused_detail(retry_at))

    @staticmethod
    def _run_document(
        folder: Path,
        results: RunResults | None,
        *,
        enabled: bool,
        paused_until: datetime | None = None,
        failed: str | None = None,
        reused: int | None = None,
    ) -> bytes:
        """Rewrites the folder's run.json with its evaluation steps set (#116); its new bytes."""
        path = folder / "run.json"
        document = with_evaluation(
            json.loads(path.read_bytes()),
            results,
            enabled=enabled,
            paused_until=paused_until,
            failed=failed,
            reused=reused,
        )
        data = canonical_json(document, pretty=True)
        partial = folder / "run.json.tmp"
        partial.write_bytes(data)
        os.replace(partial, path)  # atomic: the demo API reads run.json from the folder
        return data

    def _fail_run(
        self,
        run_id: int,
        error: str | None,
        kind: str | None,
        comment: str,
        *,
        run_document: bytes | None = None,  # a failed evaluation: run.json with failed steps
    ) -> None:
        with Session(self.engine) as session, session.begin():
            run = session.get_one(models.Run, run_id)
            run.status, run.error, run.error_kind = "error", error, kind
            run.comment_md, run.finished_at = comment, self._clock()
            run.evaluation_retry_at = None
            if run_document is not None:
                _replace_artifact(session, run_id, "run.json", run_document)
        self.progress.fail_running(run_id, error)


def _skipped(
    claims: ClaimsRunner | None, evaluation: EvaluationRunner | None
) -> dict[progress.StepId, str]:
    skipped: dict[progress.StepId, str] = {}
    if claims is None:
        skipped["claims"] = "Claims are off on this server"
    if evaluation is None:
        for step in ("tests", "models", "score"):
            skipped[step] = "Evaluation is off on this server"
    return skipped


def _fail_below_score(folder: Path) -> int:
    """`thresholds.fail_below_score` of the config the run read; the default for a run folder
    written before the config was kept there."""
    path = folder / CONFIG_NAME
    return load_config(path).fail_below_score if path.is_file() else FAIL_BELOW_SCORE


def _read_detail(ingestion: Ingestion) -> str:
    files, chunks = len(ingestion.files), len(ingestion.chunks)
    return f"{files} files · {chunks} chunks · {len(ingestion.inventory.symbols)} symbols"


def _read_detail_json(doc: dict[str, Any]) -> str:
    symbols = len(doc["inventory"]["symbols"])
    return f"{len(doc['files'])} files · {len(doc['chunks'])} chunks · {symbols} symbols"


def _claims_detail(doc: dict[str, Any] | None) -> str | None:
    """From claims.json's `counts`: claims per extractor and grounding status."""
    counts = (doc or {}).get("counts")
    if not isinstance(counts, dict):
        return None
    total = sum(n for row in counts.values() for n in row.values())
    kept = sum(row.get("kept", 0) for row in counts.values())
    detail = f"{total} claims · {kept} kept"
    if failed := len((doc or {}).get("failures") or ()):
        detail += f" · {failed} chunks failed"  # cut off or malformed alone, not an outage
    return detail + reuse_detail((doc or {}).get("reuse"))


def _claims(folder: Path) -> list[dict[str, Any]] | None:
    """The grounded claims of the run's claims.json; None when claims did not run."""
    path = folder / "claims.json"
    if not path.is_file():
        return None
    claims: list[dict[str, Any]] = json.loads(path.read_bytes())["claims"]
    return claims


def _utc(value: datetime | None) -> str | None:
    return None if value is None else value.astimezone(UTC).isoformat()


def _replace_artifact(session: Session, run_id: int, name: str, data: bytes) -> None:
    """New content for a stored artifact (`run_artifact` is not append-only)."""
    artifact = session.scalars(
        select(models.RunArtifact).where(
            models.RunArtifact.run_id == run_id, models.RunArtifact.name == name
        )
    ).one_or_none()
    if artifact is not None:
        artifact.content, artifact.sha256 = data, hashlib.sha256(data).hexdigest()
