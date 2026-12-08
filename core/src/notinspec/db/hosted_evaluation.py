"""Bridge the hosted worker's prepared snapshot to the core evaluation pipeline.

Items are generated between two transactions, never inside one: L2 asks an LLM and runs NLI,
which takes minutes.
"""

import json
import logging
import math
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from notinspec.chunking import Block, Chunk, SignatureParameter
from notinspec.crosscheck import K5aResult
from notinspec.db import golden, models, progress, rows, save
from notinspec.db.hosted import EvaluationPass
from notinspec.db.hosted_l2 import HostedL2, l2_off
from notinspec.db.results import DbResultStore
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
from notinspec.results import Level, ModelRun
from notinspec.runner import (
    ModelClient,
    Provider,
    QuotaExhausted,
    RateLimited,
)
from notinspec.runner.executor import EvaluatorUnavailable, StopReason
from notinspec.runner.openai_compat import GROQ_EVALUATION
from notinspec.tasks import TestItem

log = logging.getLogger(__name__)

MAX_QUOTA_DELAY = 24 * 60 * 60


class HostedEvaluation:
    """`l2`: None when claims are off; then L2 is `skipped` and says so. `answers_per_item`: k,
    the answers of each item in `gold` (its paraphrases first, docs/SCORING_PLAN.md §4.1);
    `none` is asked once."""

    def __init__(
        self,
        engine: Engine,
        provider: Provider,
        *,
        per_level: int | None = None,
        model: str | None = None,
        l2: HostedL2 | None = None,
        answers_per_item: int = ANSWERS_PER_ITEM,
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
        selected_model = model or GROQ_EVALUATION.default_model
        assert selected_model is not None
        self.model = selected_model
        self.l2 = l2
        self.client = ModelClient(
            provider,
            limits=GROQ_EVALUATION.limiters(),
            cache=DbResponseCache(engine),
            max_retry_after=MAX_QUOTA_DELAY,
        )

    def __call__(self, run_id: str, folder: Path) -> EvaluationPass | None:
        doc = json.loads((folder / "ingestion.json").read_bytes())
        chunks = tuple(_chunk(value) for value in doc["chunks"])
        store = DbResultStore(self.engine, run_id)
        calls = DbCallLog(self.engine)
        plan: Plan | None = None
        modes = Profile().modes
        model_runs: tuple[ModelRun, ...] = (model_under_test(self.model, GROQ_EVALUATION.name),)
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
            if allowed_models and any(m.model not in allowed_models for m in model_runs):
                return None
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
            clients={GROQ_EVALUATION.name: self.client},
            results=store,
            calls=calls,
            levels=levels,
            modes=modes,
            answers_per_item=self.answers,
            on_stop=stops.append,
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
