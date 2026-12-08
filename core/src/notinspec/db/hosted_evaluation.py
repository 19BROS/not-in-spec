"""Bridge the hosted worker's prepared snapshot to the core evaluation pipeline.

Items are generated between two transactions, never inside one: L2 asks an LLM and runs NLI,
which takes minutes.
"""

import json
import logging
import math
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import asdict, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session

from notinspec.chunking import Block, Chunk, SignatureParameter
from notinspec.claims.store import LlmCall
from notinspec.crosscheck import K5aResult
from notinspec.db import golden, models, progress, rows, save
from notinspec.db.calibration_replay import model_spent
from notinspec.db.hosted import EvaluationPass
from notinspec.db.hosted_l2 import HostedL2, l2_off
from notinspec.db.results import DbResultStore, _upsert_model
from notinspec.db.stores import DbCallLog, DbResponseCache
from notinspec.inventory import build_inventory
from notinspec.pipeline import (
    ANSWERS_PER_ITEM,
    GENERATORS,
    PRESENTERS,
    CrossChecks,
    GenerationInput,
    Generator,
    Plan,
    Presenter,
    Profile,
    cross_check,
    evaluate,
    execution_items,
    generation_input,
    l2_presenter,
    model_under_test,
    plan_items,
    scored_answers,
)
from notinspec.results import Level, ModelRun, RunResults
from notinspec.runner import (
    ChatRequest,
    Completion,
    ModelClient,
    Provider,
    ProviderError,
    QuotaExhausted,
    RateLimited,
)
from notinspec.runner.budget import EVALUATION_COST_CAP_USD, CappedProvider
from notinspec.runner.executor import (
    CALL_ROLE,
    EvaluatorUnavailable,
    ExecutionItem,
    StopReason,
)
from notinspec.runner.openai_compat import FIIT, FIIT_MODELS_UNDER_TEST
from notinspec.runner.provider import MalformedResponse, PromptRejected
from notinspec.runner.ratelimit import TokenBudgetExceeded
from notinspec.tasks import TestItem

log = logging.getLogger(__name__)

MAX_QUOTA_DELAY = 24 * 60 * 60


class HostedEvaluation:
    """`models`: the models under test of a new run, all on the FIIT proxy (SPEC §8); a project
    that lists `allowed_models` runs those of them it allows. `l2`: None when claims are off;
    then L2 is `skipped` and says so. `answers_per_item`: k, the answers of each item in `gold`
    (its paraphrases first, docs/SCORING_PLAN.md §4.1); `none` is asked once. `cost_cap_usd`:
    what a run may spend on its models under test (`runner.budget.CappedProvider`)."""

    def __init__(
        self,
        engine: Engine,
        provider: Provider,
        *,
        per_level: int | None = None,
        models: Sequence[str] = FIIT_MODELS_UNDER_TEST,
        l2: HostedL2 | None = None,
        answers_per_item: int = ANSWERS_PER_ITEM,
        cost_cap_usd: float = EVALUATION_COST_CAP_USD,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        if per_level is not None and per_level < 1:
            raise ValueError("evaluation item cap must be positive")
        if answers_per_item < 1:
            raise ValueError("an item needs at least one answer")
        self.answers = scored_answers(answers_per_item)
        self.engine = engine
        self.progress = progress.Progress(engine, clock)
        self.per_level = per_level
        if not models:
            raise ValueError("hosted evaluation needs at least one model under test")
        if FIIT.allowed_models is not None and (
            refused := [m for m in models if m not in FIIT.allowed_models]
        ):
            raise ValueError(f"not allowed on the FIIT proxy (SPEC §8): {', '.join(refused)}")
        self.models = tuple(dict.fromkeys(models))
        self.l2 = l2
        if cost_cap_usd <= 0:
            raise ValueError("the cost cap must be positive")
        self.provider = provider
        self.cost_cap_usd = cost_cap_usd
        self.limits = FIIT.limiters()  # one per worker: the proxy counts across runs

    def _client(self, run_row: int) -> ModelClient:
        """A client for one pass of one run, its cost cap counting what earlier passes spent."""
        call = models.LlmCall
        with Session(self.engine) as session:
            spent = session.execute(
                select(call.model, func.sum(call.cost_usd))
                .where(call.run_id == run_row, call.role == CALL_ROLE, call.cost_usd > 0)
                .group_by(call.model)
            ).all()
        capped = CappedProvider(
            self.provider,
            self.cost_cap_usd,
            spent_usd=float(sum(cost or 0 for _, cost in spent)),
            charged=(model for model, _ in spent),
        )
        return ModelClient(
            capped,
            limits=self.limits,
            cache=DbResponseCache(self.engine),
            max_retry_after=MAX_QUOTA_DELAY,
        )

    def __call__(self, run_id: str, folder: Path) -> EvaluationPass | None:
        doc = json.loads((folder / "ingestion.json").read_bytes())
        chunks = tuple(_chunk(value) for value in doc["chunks"])
        store = DbResultStore(self.engine, run_id)
        calls = DbCallLog(self.engine)
        plan: Plan | None = None
        modes = Profile().modes
        model_runs = tuple(model_under_test(model, FIIT.name) for model in self.models)
        with Session(self.engine) as session, session.begin():
            run = session.scalars(select(models.Run).where(models.Run.public_id == run_id)).one()
            project = session.get_one(models.Project, run.project_id)
            slug, created_at, version = project.slug, run.created_at.isoformat(), run.tool_version
            row_id = run.id
            allowed_models = tuple(project.allowed_models)
            frozen = golden.existing_items(session, project)
            if run.modes:
                previous = store.load()
                ids = {item.id for item in previous.items}
                plan = Plan(
                    tuple(item for item in frozen if item.id in ids),
                    previous.levels,
                )
                model_runs, modes = previous.models, previous.modes
                # a run paused before the move to the FIIT proxy asked Groq, which we no longer
                # ask; and a resumed run keeps all its models or none
                if any(m.provider != FIIT.name for m in model_runs) or (
                    allowed_models and any(m.model not in allowed_models for m in model_runs)
                ):
                    log.warning("run %s: cannot resume its models under test", run_id)
                    return None
            elif allowed_models:
                kept = tuple(m for m in model_runs if m.model in allowed_models)
                if skipped := [m.model for m in model_runs if m not in kept]:
                    log.info("run %s: the project does not allow %s", run_id, ", ".join(skipped))
                if not kept:
                    return None
                model_runs = kept
        if plan is None:
            given = _generation_input(chunks, frozen, slug, doc["input_hash"])
            # before the items: L2 skips the claims K5a did not keep. A resumed run has its
            # items, so it skips this; a pass that ended before them stores no finding twice
            k5a = self._cross_check(run_id, folder, calls, given)
            generators: dict[Level, Generator] = {**GENERATORS, "L2": l2_off}
            if self.l2 is not None:
                generators["L2"] = self.l2.generator(
                    run_id,
                    folder,
                    calls,
                    allowed_models=allowed_models,
                    cap=self.per_level,
                    k5a=k5a,
                )
            plan = plan_items(given, Profile(per_level=self.per_level), generators=generators)
            plan = self._store(run_id, plan)
        # a pass after a pause: tests ended in the first pass, keep that time
        self.progress.finish(row_id, "tests", _tests_detail(plan), unless_done=True)
        # without NLI a started run with L2 items pauses there, it neither fails nor loses them
        nli = self.l2.nli_for(run_id, calls) if self.l2 is not None else None
        presenters: dict[Level, Presenter] = {**PRESENTERS, "L2": l2_presenter(nli)}
        items, levels = execution_items(plan, chunks, presenters=presenters)
        # k answers per item × model in `gold`, one in `none`
        total = len(items) * len(model_runs) * sum(self.answers.get(m, 1) for m in modes)
        self.progress.start(row_id, "models", total=total)
        stops: list[StopReason] = []
        results = evaluate(
            run_id,
            slug,
            created_at,
            version,
            items,
            model_runs,
            clients={FIIT.name: self._client(row_id)},
            results=store,
            calls=calls,
            levels=levels,
            modes=modes,
            answers_per_item=self.answers,
            on_stop=stops.append,
            parallel=True,  # each model has its own limiter on the proxy
            # jev is thread-safe and remote: only the local NLI model grades one at a time
            serial_grading=self.l2 is None or self.l2.nli.provider == "local",
        )
        delays = [
            stop.retry_after for stop in stops if isinstance(stop, (QuotaExhausted, RateLimited))
        ]
        # Only known resets bypass the stall counter. A spent budget with no reset hint
        # can need an operator (e.g. rejected billing credentials).
        quota_delay = (
            min(delay for delay in delays if delay is not None)
            if delays
            and len(delays) == len(stops)
            and all(
                delay is not None and math.isfinite(delay) and 0 <= delay <= MAX_QUOTA_DELAY
                for delay in delays
            )
            else None
        )
        waiting_for_evaluator = bool(stops) and all(
            isinstance(stop, EvaluatorUnavailable) for stop in stops
        )
        with Session(self.engine) as session:
            answers, reused = progress.answer_reuse(session, row_id)
        self.progress.note(row_id, "models", progress.answers_detail(answers, reused))
        return EvaluationPass(
            results,
            quota_delay=quota_delay,
            waiting_for_evaluator=waiting_for_evaluator,
            reused_answers=reused,
        )

    # --- calibration (docs/SCORING_PLAN.md §5.2, §8.2) -----------------------------------------

    def _model_client(
        self, run_row: int, model: str, budget_usd: float | None = None
    ) -> ModelClient:
        """A client for one model's extra answers in a run (a replay, sentinel items): its cost
        cap counts only what that model spent in the run, so the run's own spend never blocks
        it. `budget_usd`: what the caller may still spend (a replay job's cap), when less."""
        spent = model_spent(self.engine, run_row, model)
        cap = self.cost_cap_usd
        if budget_usd is not None and budget_usd > 0:
            cap = min(cap, spent + budget_usd)
        capped = CappedProvider(
            self.provider,
            cap,
            spent_usd=spent,
            charged=(model,) if spent else (),
        )
        return ModelClient(
            capped,
            limits=self.limits,
            cache=DbResponseCache(self.engine),
            max_retry_after=MAX_QUOTA_DELAY,
        )

    def _stored_items(
        self, run_id: str, folder: Path, ids: set[str] | None = None
    ) -> tuple[RunResults, tuple[ExecutionItem, ...], int, str]:
        """A finished run's items as the executor asks them, from its stored inputs (the run
        folder's ingestion.json, no Sphinx build) and its frozen items; only `ids` when given.
        L2 needs NLI: without it, L2 items are left out. Also the run's results, its row ID
        and its project."""
        doc = json.loads((folder / "ingestion.json").read_bytes())
        chunks = tuple(_chunk(value) for value in doc["chunks"])
        previous = DbResultStore(self.engine, run_id).load()
        with Session(self.engine) as session:
            run = session.scalars(select(models.Run).where(models.Run.public_id == run_id)).one()
            project = session.get_one(models.Project, run.project_id)
            row_id, slug = run.id, project.slug
            frozen = golden.existing_items(session, project)
        asked = {item.id for item in previous.items}
        if ids is not None:
            asked &= ids
        nli = None
        if self.l2 is not None:
            nli = self.l2.nli_for(run_id, DbCallLog(self.engine))
        plan = Plan(
            tuple(
                item
                for item in frozen
                if item.id in asked and (item.level != "L2" or nli is not None)
            ),
            previous.levels,
        )
        presenters: dict[Level, Presenter] = {**PRESENTERS}
        if nli is not None:
            presenters["L2"] = l2_presenter(nli)
        items, _ = execution_items(plan, chunks, presenters=presenters)
        return previous, items, row_id, slug

    def replay(
        self, run_id: str, folder: Path, model: str, *, budget_usd: float | None = None
    ) -> bool:
        """Ask `model` the items of an earlier finished run in `gold` (k answers each), and add
        its results to that run (SCORING_PLAN §5.2: the replay of a new model). Answers of the
        same requests are reused, so only the items whose request changed since another
        replayed run cost anything. True only when the model ended `done` in that run; False
        when it stopped (quota, provider down) or is unavailable (a cost cap, the proxy refused
        it). `budget_usd`: what the replay job may still spend (its own cap)."""
        previous, items, row_id, slug = self._stored_items(run_id, folder)
        results = evaluate(
            run_id,
            slug,
            previous.created_at,
            previous.tool_version,
            items,
            (model_under_test(model, FIIT.name),),
            clients={FIIT.name: self._model_client(row_id, model, budget_usd)},
            results=_ReplayResultStore(self.engine, run_id),
            calls=DbCallLog(self.engine),
            modes=("gold",),
            answers_per_item=self.answers,
            serial_grading=self.l2 is None or self.l2.nli.provider == "local",
        )
        return any(m.model == model and m.state == "done" for m in results.models)

    def ask_sentinels(
        self, run_id: str, folder: Path, picks: dict[str, list[str]]
    ) -> dict[str, list[float]]:
        """Ask each model its sentinel items again (SCORING_PLAN §8.2): once each, in `gold`,
        with the run's key in the request (`ChatRequest.sentinel`), so no earlier run's answer
        is reused and the stored requests of the items keep their hash. Returns the scores of
        the counted answers per model; a model that stops (provider error) keeps what it got.
        """
        wanted = {key for keys in picks.values() for key in keys}
        previous, items, row_id, slug = self._stored_items(run_id, folder, wanted)
        by_id = {item.info.id: item for item in items}
        runs = {m.model: m for m in previous.models}
        calls = DbCallLog(self.engine)
        out: dict[str, list[float]] = {}
        for model, keys in sorted(picks.items()):
            run_model = runs.get(model)
            if run_model is None:
                continue
            client = self._model_client(row_id, model)
            scores = out.setdefault(model, [])
            for key in keys:
                item = by_id.get(key)
                if item is None:
                    continue
                try:
                    score = _sentinel_answer(
                        run_id, slug, item, run_model, client, calls, sentinel=run_id
                    )
                except (ProviderError, EvaluatorUnavailable):
                    log.warning("run %s: sentinel items of %s stopped", run_id, model)
                    break
                if score is not None:
                    scores.append(score)
        return out

    def _store(self, run_id: str, plan: Plan) -> Plan:
        """Freeze the items. Another run may have stored the same item since ours read them, with
        another task text (an LLM wrote it): the stored one counts, so that is what we ask."""
        with Session(self.engine) as session, session.begin():
            run = session.scalars(select(models.Run).where(models.Run.public_id == run_id)).one()
            project = session.get_one(models.Project, run.project_id)
            golden.store_items(session, project, plan.items, run=run)
            stored = {item.id: item for item in golden.existing_items(session, project)}
        return replace(plan, items=tuple(stored[item.id] for item in plan.items))

    def _cross_check(
        self, run_id: str, folder: Path, calls: DbCallLog, given: GenerationInput
    ) -> K5aResult | None:
        """Runs the cross-checks and stores their findings; the K5a result for L2.

        Never fails the run (SPEC §1.1: a failing step fails only itself): an error is logged,
        and without a K5a result L2 takes every kept claim, as before K5a ran.
        """
        try:
            checks = (
                self.l2.cross_check(run_id, folder, calls, given)
                if self.l2 is not None
                else cross_check(given, None, None)
            )
        except Exception:
            log.exception("cross-checks failed for run %s", run_id)
            return None
        self._store_findings(run_id, checks)
        return checks.k5a

    def _store_findings(self, run_id: str, checks: CrossChecks) -> None:
        """Append-only and once per key (`save.findings`): a repeated pass adds nothing."""
        try:
            with Session(self.engine) as session, session.begin():
                run = session.scalars(
                    select(models.Run).where(models.Run.public_id == run_id)
                ).one()
                stored = save.findings(session, run, [rows.plain(f) for f in checks.findings])
        except Exception:
            log.exception("could not store the findings of run %s", run_id)
            return
        log.info(
            "run %s: %d findings, %d new%s",
            run_id,
            len(checks.findings),
            stored,
            f"; failed: {'; '.join(checks.failed)}" if checks.failed else "",
        )


class _ReplayResultStore(DbResultStore):
    """Adds one model's results to a finished run: its items, modes and levels stay as they
    are; only the model's row is written."""

    def begin(self, run: RunResults) -> None:
        with Session(self.engine) as session, session.begin():
            row = self._run(session)
            for model in run.models:
                _upsert_model(session, row.id, model)
        self.add(run.results)


def _sentinel_answer(
    run_id: str,
    project: str,
    item: ExecutionItem,
    model: ModelRun,
    client: ModelClient,
    calls: DbCallLog,
    *,
    sentinel: str,
) -> float | None:
    """One sentinel answer: asked, logged like every answer of a model under test, and graded.
    None when it has no counted score (no evaluator, a refused or malformed answer)."""
    order = item.option_order(0)
    request = ChatRequest(
        model.model,
        item.messages("gold", 0, order, project=project),
        **model.params,
        sentinel=sentinel,
    )
    prompt_hash = request.prompt_hash()

    def log_attempt(attempt: Completion | ProviderError) -> None:
        calls.append(
            LlmCall(
                run_id=run_id,
                role=CALL_ROLE,
                extractor=CALL_ROLE,
                chunk_id=item.info.chunk_id,
                model=request.model,
                prompt_hash=prompt_hash,
                request=asdict(request),
                response=attempt.raw,
                error=str(attempt) if isinstance(attempt, ProviderError) else None,
                time=datetime.now(UTC).isoformat(),
                provider=model.provider,
                cost_usd=None if isinstance(attempt, ProviderError) else attempt.cost_usd,
            )
        )

    try:
        completion = client.ask(run_id, request, on_attempt=log_attempt, provider=model.provider)
    except (PromptRejected, MalformedResponse, TokenBudgetExceeded):
        return None
    if item.evaluate is None:
        return None
    try:
        grade = item.evaluate(completion, order, 0)
    except EvaluatorUnavailable:
        raise
    except Exception:
        log.exception("evaluation of sentinel item %s failed", item.info.id)
        return None
    if grade.category == "unclear":
        return None  # not counted, as in the score (scoring_groups.Answer.counted)
    return grade.score


def _generation_input(
    chunks: Sequence[Chunk], frozen: Sequence[TestItem], project: str, snapshot: str
) -> GenerationInput:
    built = build_inventory(chunks)
    return generation_input(
        built.inventory, built.conflicts, chunks, project, snapshot, tuple(frozen)
    )


def _tests_detail(plan: Plan) -> str:
    """Items per level, or why a level has none: `L0 10 · L1 10 · L2 skipped · L3 no-items`."""
    counts: Counter[str] = Counter(item.level for item in plan.items)
    return " · ".join(
        f"{s.level} {counts[s.level] if s.availability == 'available' else s.availability}"
        for s in plan.levels
        if s.level != "L4"
    )


def _chunk(data: dict[str, Any]) -> Chunk:
    # The worker resumes from the existing ingestion artifact, without unpacking a second time.
    blocks = []
    for value in data["blocks"]:
        fields = dict(value)
        fields["directives"] = tuple(tuple(directive) for directive in value["directives"])
        fields["xrefs"] = tuple(tuple(pair) for pair in value.get("xrefs", ()))
        fields["bases"] = tuple(value.get("bases", ()))
        if (params := value["parameters"]) is not None:
            fields["parameters"] = tuple(SignatureParameter(**parameter) for parameter in params)
        blocks.append(Block(**fields))
    return Chunk(**(data | {"blocks": tuple(blocks), "heading_path": tuple(data["heading_path"])}))
