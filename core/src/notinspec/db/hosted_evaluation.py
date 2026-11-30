"""Bridge the hosted worker's prepared snapshot to the core evaluation pipeline.

Items are generated between two transactions, never inside one: L2 asks an LLM and runs NLI,
which takes minutes.
"""

import json
from collections.abc import Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from notinspec.chunking import Block, Chunk, SignatureParameter
from notinspec.db import golden, models
from notinspec.db.hosted_l2 import HostedL2, l2_off
from notinspec.db.results import DbResultStore
from notinspec.db.stores import DbCallLog, DbResponseCache
from notinspec.inventory import build_inventory
from notinspec.pipeline import (
    GENERATORS,
    PRESENTERS,
    Generator,
    Plan,
    Presenter,
    Profile,
    evaluate,
    execution_items,
    generation_input,
    plan_items,
)
from notinspec.results import Level, ModelRun, RunResults
from notinspec.runner import GROQ, ModelClient, Provider
from notinspec.tasks import TestItem


class HostedEvaluation:
    """`l2`: None when claims are off; then L2 is `skipped` and says so."""

    def __init__(
        self,
        engine: Engine,
        provider: Provider,
        *,
        per_level: int | None = None,
        l2: HostedL2 | None = None,
    ) -> None:
        if per_level is not None and per_level < 1:
            raise ValueError("evaluation item cap must be positive")
        self.engine = engine
        self.per_level = per_level
        self.l2 = l2
        self.client = ModelClient(provider, limits=GROQ.limiters(), cache=DbResponseCache(engine))

    def __call__(self, run_id: str, folder: Path) -> RunResults | None:
        doc = json.loads((folder / "ingestion.json").read_bytes())
        chunks = tuple(_chunk(value) for value in doc["chunks"])
        model = GROQ.default_model
        assert model is not None
        store = DbResultStore(self.engine, run_id)
        calls = DbCallLog(self.engine)
        plan: Plan | None = None
        model_runs: tuple[ModelRun, ...] = (
            ModelRun(model, GROQ.name, {"max_tokens": 512, "temperature": 0.0}),
        )
        with Session(self.engine) as session, session.begin():
            run = session.scalars(select(models.Run).where(models.Run.public_id == run_id)).one()
            project = session.get_one(models.Project, run.project_id)
            if project.allowed_models and model not in project.allowed_models:
                return None
            slug, created_at, version = project.slug, run.created_at.isoformat(), run.tool_version
            allowed_models = tuple(project.allowed_models)
            frozen = golden.existing_items(session, project)
            if run.modes:
                previous = store.load()
                ids = {item.id for item in previous.items}
                plan = Plan(
                    tuple(item for item in frozen if item.id in ids),
                    previous.levels,
                )
                model_runs = previous.models
        if plan is None:
            generators: dict[Level, Generator] = {**GENERATORS, "L2": l2_off}
            if self.l2 is not None:
                generators["L2"] = self.l2.generator(
                    run_id, folder, calls, allowed_models=allowed_models, cap=self.per_level
                )
            plan = self._generate(chunks, frozen, slug, doc["input_hash"], generators)
            plan = self._store(run_id, plan)
        presenters: dict[Level, Presenter] = dict(PRESENTERS)
        if self.l2 is not None:
            presenters["L2"] = self.l2.presenter()
        elif any(item.level == "L2" for item in plan.items):
            # without this the started run would lose its L2 items and results
            raise RuntimeError(f"run {run_id} has L2 items, but claims and NLI are off")
        items, levels = execution_items(plan, chunks, presenters=presenters)
        return evaluate(
            run_id,
            slug,
            created_at,
            version,
            items,
            model_runs,
            clients={GROQ.name: self.client},
            results=store,
            calls=calls,
            levels=levels,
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

    def _generate(
        self,
        chunks: Sequence[Chunk],
        frozen: Sequence[TestItem],
        project: str,
        snapshot: str,
        generators: Mapping[Level, Generator],
    ) -> Plan:
        built = build_inventory(chunks)
        given = generation_input(
            built.inventory, built.conflicts, chunks, project, snapshot, tuple(frozen)
        )
        return plan_items(given, Profile(per_level=self.per_level), generators=generators)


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
