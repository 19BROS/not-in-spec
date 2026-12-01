"""Bridge the hosted worker's prepared snapshot to the core evaluation pipeline."""

import json
import math
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from notinspec.chunking import Block, Chunk, SignatureParameter
from notinspec.db import golden, models
from notinspec.db.hosted import EvaluationPass
from notinspec.db.results import DbResultStore
from notinspec.db.stores import DbCallLog, DbResponseCache
from notinspec.inventory import build_inventory
from notinspec.pipeline import (
    Plan,
    Profile,
    evaluate,
    execution_items,
    generation_input,
    plan_items,
)
from notinspec.results import ModelRun
from notinspec.runner import (
    GROQ,
    ModelClient,
    Provider,
    ProviderError,
    QuotaExhausted,
    RateLimited,
)
from notinspec.tasks import TestItem


class HostedEvaluation:
    def __init__(self, engine: Engine, provider: Provider, *, per_level: int | None = None) -> None:
        if per_level is not None and per_level < 1:
            raise ValueError("evaluation item cap must be positive")
        self.engine = engine
        self.per_level = per_level
        self.client = ModelClient(provider, limits=GROQ.limiters(), cache=DbResponseCache(engine))

    def __call__(self, run_id: str, folder: Path) -> EvaluationPass | None:
        doc = json.loads((folder / "ingestion.json").read_bytes())
        chunks = tuple(_chunk(value) for value in doc["chunks"])
        model = GROQ.default_model
        assert model is not None
        store = DbResultStore(self.engine, run_id)
        with Session(self.engine) as session, session.begin():
            run = session.scalars(select(models.Run).where(models.Run.public_id == run_id)).one()
            project = session.get_one(models.Project, run.project_id)
            if project.allowed_models and model not in project.allowed_models:
                return None
            slug, created_at, version = project.slug, run.created_at.isoformat(), run.tool_version
            frozen = golden.existing_items(session, project)
            if run.modes:
                previous = store.load()
                ids = {item.id for item in previous.items}
                plan = Plan(
                    tuple(item for item in frozen if item.id in ids),
                    previous.levels,
                )
                model_runs = previous.models
            else:
                plan = self._generate(chunks, frozen, slug, doc["input_hash"])
                golden.store_items(session, project, plan.items, run=run)
                model_runs = (ModelRun(model, GROQ.name, {"max_tokens": 512, "temperature": 0.0}),)
        items, levels = execution_items(plan, chunks)
        stops: list[ProviderError] = []
        results = evaluate(
            run_id,
            slug,
            created_at,
            version,
            items,
            model_runs,
            clients={GROQ.name: self.client},
            results=store,
            calls=DbCallLog(self.engine),
            levels=levels,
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
                delay is not None and math.isfinite(delay) and 0 <= delay <= 31_536_000
                for delay in delays
            )
            else None
        )
        return EvaluationPass(results, quota_delay)

    def _generate(
        self, chunks: Sequence[Chunk], frozen: Sequence[TestItem], project: str, snapshot: str
    ) -> Plan:
        built = build_inventory(chunks)
        given = generation_input(
            built.inventory, built.conflicts, chunks, project, snapshot, tuple(frozen)
        )
        return plan_items(given, Profile(per_level=self.per_level))


def _chunk(data: dict[str, Any]) -> Chunk:
    # The worker resumes from the existing ingestion artifact, without unpacking a second time.
    blocks = []
    for value in data["blocks"]:
        fields = dict(value)
        fields["directives"] = tuple(tuple(directive) for directive in value["directives"])
        if (params := value["parameters"]) is not None:
            fields["parameters"] = tuple(SignatureParameter(**parameter) for parameter in params)
        blocks.append(Block(**fields))
    return Chunk(**(data | {"blocks": tuple(blocks), "heading_path": tuple(data["heading_path"])}))
