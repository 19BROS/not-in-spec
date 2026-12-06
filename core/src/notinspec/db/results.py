"""`results.ResultStore` on Postgres: the results of a run, written as the executor gets them.

- `begin` writes the run's modes (`run.modes`), models (`run_model`), level states (`run_level`)
  and the items it asks (`run_test_item`). The items must already be in `test_item`
  (`notinspec.db.golden.store_items`): their identity key is `Result.item_id`.
- `add` inserts `result` rows, append-only (SPEC §10). A key that is already stored is skipped,
  so a resumed run can send everything again. Each row links its raw response in `llm_call` by
  (model, prompt hash) when that call is stored (the run's own call, else the latest of an
  earlier run whose answer the run reused, `DbResponseCache`), and the golden-set version the
  run asks (`run.golden_set_version_id`, set by `begin` when the store is given one; SPEC
  §10). That is the version the *run* ran against, which a baseline pair needs (SPEC §7): a
  candidate item of the run gets it too, so it does not mean "the item is in that version".
- `update_model` and `update_level` change the mutable state of a model or level.
- `load` reads it all back as `results.RunResults`; the web's summaries are derived there, never
  stored (SPEC §10). Breadcrumb and page of an item come from the run's ingestion.

Every call is its own transaction, like `DbCallLog`: a crash keeps what was written before it.
"""

from collections.abc import Iterable
from datetime import UTC
from decimal import Decimal
from typing import Any, cast

from sqlalchemy import Engine, and_, case, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from notinspec.adapters.canonical import canonical_json
from notinspec.db import models
from notinspec.results import (
    ItemInfo,
    Level,
    LevelState,
    ModelRun,
    Result,
    ResultKey,
    RunResults,
    describe_reference,
)
from notinspec.runner.executor import CALL_ROLE
from notinspec.tasks.models import Option
from notinspec.tasks.serialization import reference_from_json


class RunNotStarted(LookupError):
    """The run exists, but no executor began it: no modes, models or levels yet, no results."""


ITEM_ROLE = "candidate"  # SPEC §7; stable / superseded need a baseline, which comes later


class DbResultStore:
    def __init__(
        self,
        engine: Engine,
        run_id: str,
        *,
        item_role: str = ITEM_ROLE,
        golden_set_version_id: int | None = None,
    ) -> None:
        if item_role not in models.ITEM_ROLES:
            raise ValueError(f"item_role must be one of {', '.join(models.ITEM_ROLES)}")
        self.engine = engine
        self.run_id = run_id  # the run's public ID
        self.item_role = item_role
        # the version the run asks (notinspec.db.golden.golden_set_version); None: candidates only
        self.golden_set_version_id = golden_set_version_id

    def begin(self, run: RunResults) -> None:
        if run.run_id != self.run_id:
            raise ValueError(f"results of run {run.run_id} given to the store of {self.run_id}")
        with Session(self.engine) as session, session.begin():
            row = self._run(session)
            project = session.get_one(models.Project, row.project_id)
            if project.slug != run.project:
                raise ValueError(f"run {self.run_id} belongs to {project.slug}, not {run.project}")
            if self.golden_set_version_id is not None:
                # before modes are written: an empty run.modes means the run has not begun
                _check_version(session, row, self.golden_set_version_id)
                row.golden_set_version_id = self.golden_set_version_id
            row.modes = list(run.modes)
            for model in run.models:
                _upsert_model(session, row.id, model)
            for level in run.levels:
                _upsert_level(session, row.id, level)
            stored = _test_items(session, project.id, [i.id for i in run.items])
            for item in run.items:
                found = stored.get(item.id)
                if found is None:
                    raise ValueError(
                        f"test item {item.id} is not stored; store the items first "
                        "(notinspec.db.golden.store_items)"
                    )
                if found[1] != item.level:
                    raise ValueError(f"test item {item.id} is {found[1]}, not {item.level}")
                session.execute(
                    insert(models.RunTestItem)
                    .values(run_id=row.id, test_item_id=found[0], role=self.item_role)
                    .on_conflict_do_nothing()
                )
        self.add(run.results)

    def add(self, results: Iterable[Result]) -> int:
        results = list(results)
        if not results:
            return 0
        new = 0
        with Session(self.engine) as session, session.begin():
            run = self._run(session)
            items = _run_items(session, run.id)
            run_models = _models(session, run.id)
            params = {m.model: m.params for m in run_models}
            providers = {m.model: m.provider for m in run_models}
            hashes = {r.call for r in results if r.call is not None}
            calls = _calls(session, run.id, hashes, providers)
            for r in results:
                item = items.get(r.item_id)
                if item is None or item[1] != r.level:
                    raise ValueError(f"result for an item not in the run: {r.item_id} ({r.level})")
                if r.model not in params or r.mode not in run.modes:
                    raise ValueError(f"result for a model or mode not in the run: {r.key}")
                inserted = session.scalar(
                    insert(models.Result)
                    .values(
                        run_id=run.id,
                        test_item_id=item[0],
                        golden_set_version_id=run.golden_set_version_id,
                        model=r.model,
                        model_params=params[r.model],
                        mode=r.mode,
                        paraphrase=r.paraphrase,
                        repeat=r.repeat,
                        llm_call_id=calls.get((r.model, r.call)) if r.call else None,
                        prompt_hash=r.call,
                        status=r.status,
                        option_order=list(r.option_order) if r.option_order is not None else None,
                        answer=r.answer,
                        score=r.score,
                        passed=r.passed,
                        error_category=r.category,
                        deprecated_kind=r.deprecated_kind,
                        detail=dict(r.detail),
                        evaluator=r.evaluator,
                        evaluator_version=r.evaluator_version,
                        reason=r.reason,
                        tokens_in=r.tokens_in,
                        tokens_out=r.tokens_out,
                        cost_usd=Decimal(str(r.cost_usd)) if r.cost_usd is not None else None,
                    )
                    .on_conflict_do_nothing(
                        index_elements=[
                            "run_id",
                            "test_item_id",
                            "model",
                            "mode",
                            "paraphrase",
                            "repeat",
                        ]
                    )  # fmt: skip
                    .returning(models.Result.id)
                )
                new += inserted is not None
        return new

    def update_model(self, model: ModelRun) -> None:
        with Session(self.engine) as session, session.begin():
            run = self._run(session)
            if model.model not in {m.model for m in _models(session, run.id)}:
                raise ValueError(f"model {model.model} is not in run {self.run_id}")
            _upsert_model(session, run.id, model)

    def update_level(self, level: LevelState) -> None:
        with Session(self.engine) as session, session.begin():
            _upsert_level(session, self._run(session).id, level)

    def keys(self) -> set[ResultKey]:
        r, t = models.Result, models.TestItem
        with Session(self.engine) as session:
            run = self._run(session)
            found = session.execute(
                select(t.identity_key, r.model, r.mode, r.paraphrase, r.repeat)
                .join(t, t.id == r.test_item_id)
                .where(r.run_id == run.id)
            )
            return {tuple(key) for key in found}  # type: ignore[misc]

    def load(self) -> RunResults:
        """Raises `LookupError` for an unknown run, `RunNotStarted` for one not begun yet."""
        with Session(self.engine) as session:
            run = self._run(session)
            if not run.modes:  # begin() writes the modes first; RunResults refuses none
                raise RunNotStarted(f"run {self.run_id} has no results yet")
            project = session.get_one(models.Project, run.project_id)
            levels = session.scalars(
                select(models.RunLevel).where(models.RunLevel.run_id == run.id)
            )
            items = _load_items(session, run)
            results = session.execute(
                select(models.Result, models.TestItem.identity_key, models.TestItem.level)
                .join(models.TestItem, models.TestItem.id == models.Result.test_item_id)
                .where(models.Result.run_id == run.id)
            )
            return RunResults(
                run_id=run.public_id,
                project=project.slug,
                created_at=run.created_at.astimezone(UTC).isoformat(),  # UTC, as the contract says
                tool_version=run.tool_version,
                modes=tuple(run.modes),  # type: ignore[arg-type]
                models=tuple(
                    ModelRun(m.model, m.provider, m.params, m.state, m.reason)  # type: ignore[arg-type]
                    for m in _models(session, run.id)
                ),
                levels=tuple(
                    LevelState(s.level, s.availability, s.reason)  # type: ignore[arg-type]
                    for s in levels
                ),
                items=items,
                results=tuple(_result(row, key, level) for row, key, level in results),
            )

    def _run(self, session: Session) -> models.Run:
        run = session.scalar(select(models.Run).where(models.Run.public_id == self.run_id))
        if run is None:
            raise LookupError(f"run {self.run_id} is not in the database")
        return run


def _check_version(session: Session, run: models.Run, version_id: int) -> None:
    """The version must be the project's, and a run asks one version only (SPEC §10)."""
    version = session.get(models.GoldenSetVersion, version_id)
    if version is None or version.project_id != run.project_id:
        raise ValueError(f"golden-set version {version_id} is not a version of the run's project")
    if run.golden_set_version_id not in (None, version_id):
        raise ValueError(
            f"run {run.public_id} asks golden-set version {run.golden_set_version_id}, "
            f"not {version_id}"
        )
    if run.golden_set_version_id is None and run.modes:
        # its first results have no version: a version now would mix two in one run
        raise ValueError(f"run {run.public_id} began without a golden-set version")


def _upsert_model(session: Session, run_id: int, model: ModelRun) -> None:
    values = {
        "provider": model.provider,
        "params": dict(model.params),
        "state": model.state,
        "reason": model.reason,
    }
    session.execute(
        insert(models.RunModel)
        .values(run_id=run_id, model=model.model, **values)
        .on_conflict_do_update(index_elements=["run_id", "model"], set_=values)
    )


def _upsert_level(session: Session, run_id: int, level: LevelState) -> None:
    values = {"availability": level.availability, "reason": level.reason}
    session.execute(
        insert(models.RunLevel)
        .values(run_id=run_id, level=level.level, **values)
        .on_conflict_do_update(index_elements=["run_id", "level"], set_=values)
    )


def _models(session: Session, run_id: int) -> list[models.RunModel]:
    return list(
        session.scalars(
            select(models.RunModel)
            .where(models.RunModel.run_id == run_id)
            .order_by(models.RunModel.model)
        )
    )


def _test_items(session: Session, project_id: int, keys: list[str]) -> dict[str, tuple[int, str]]:
    """Identity key → (row ID, level) of the project's stored items among `keys`."""
    t = models.TestItem
    found = session.execute(
        select(t.identity_key, t.id, t.level).where(
            t.project_id == project_id, t.identity_key.in_(keys)
        )
    )
    return {key: (row_id, level) for key, row_id, level in found}


def _run_items(session: Session, run_id: int) -> dict[str, tuple[int, str]]:
    """Identity key → (row ID, level) of the items this run asks."""
    t = models.TestItem
    found = session.execute(
        select(t.identity_key, t.id, t.level)
        .join(models.RunTestItem, models.RunTestItem.test_item_id == t.id)
        .where(models.RunTestItem.run_id == run_id)
    )
    return {key: (row_id, level) for key, row_id, level in found}


def _calls(
    session: Session, run_id: int, hashes: set[str], providers: dict[str, str]
) -> dict[tuple[str, str], int]:
    """(model, prompt hash) → the call with the answer: the run's own latest (a retry appends
    rows), else the latest of any run from the model's provider in this run (`providers`), which
    `DbResponseCache` reused. Never copied."""
    if not hashes:
        return {}
    c = models.LlmCall
    found = session.execute(
        select(c.model, c.prompt_hash, c.id, c.run_id, c.provider)
        .where(
            c.prompt_hash.in_(hashes),
            c.role == CALL_ROLE,
            c.response.is_not(None),
            c.error.is_(None),
        )
        # ascending, the run's own calls last: the last one per key wins
        .order_by(case((c.run_id == run_id, 1), else_=0), c.id)
    )
    out: dict[tuple[str, str], int] = {}
    for model, prompt_hash, call_id, call_run, provider in found:
        wanted = providers.get(model)
        if call_run == run_id:
            if provider is None or provider == wanted:
                out[model, prompt_hash] = call_id
        elif provider is not None and provider == wanted:
            out[model, prompt_hash] = call_id
    return out


def _load_items(session: Session, run: models.Run) -> tuple[ItemInfo, ...]:
    t, ch = models.TestItem, models.Chunk
    found = session.execute(
        select(t, ch.breadcrumb, ch.source)
        .join(models.RunTestItem, models.RunTestItem.test_item_id == t.id)
        .outerjoin(ch, and_(ch.ingestion_id == run.ingestion_id, ch.chunk_key == t.chunk_key))
        .where(models.RunTestItem.run_id == run.id)
    )
    return tuple(_item(row, breadcrumb, source) for row, breadcrumb, source in found)


def _item(row: models.TestItem, breadcrumb: str | None, source: str | None) -> ItemInfo:
    """`test_item` (+ its chunk, when the run's ingestion has it) as the web shows it."""
    reference: dict[str, Any] = row.reference
    subject = reference.get("subject")
    wording: dict[str, Any] = row.wording
    try:
        shown = describe_reference(reference_from_json(canonical_json(reference)))
    except ValueError:  # a reference type the task loader does not know (yet): its JSON
        shown = canonical_json(reference).decode()
    options = reference.get("options", []) if row.question_kind == "choice" else []
    return ItemInfo(
        id=row.identity_key,
        level=cast(Level, row.level),
        kind=row.question_kind or row.operator or row.level,
        symbol=subject.get("symbol") if isinstance(subject, dict) else row.symbol_path,
        parameter=subject.get("parameter") if isinstance(subject, dict) else None,
        chunk_id=row.chunk_key,
        breadcrumb=breadcrumb or row.chunk_key,  # chunk not in this run's ingestion
        source=source or "unknown",
        task=wording["text"],
        paraphrases=tuple(wording.get("paraphrases", ())),
        reference=shown,
        options=tuple(Option(o["id"], o["text"]) for o in options),
    )


def _result(row: models.Result, item_id: str, level: str) -> Result:
    return Result(
        item_id=item_id,
        level=cast(Level, level),
        model=row.model,
        mode=row.mode,  # type: ignore[arg-type]
        status=row.status,  # type: ignore[arg-type]
        paraphrase=row.paraphrase,
        repeat=row.repeat,
        option_order=tuple(row.option_order) if row.option_order is not None else None,
        answer=row.answer,
        call=row.prompt_hash,
        score=row.score,
        category=row.error_category,  # type: ignore[arg-type]
        deprecated_kind=row.deprecated_kind,  # type: ignore[arg-type]
        detail=row.detail,
        evaluator=row.evaluator,
        evaluator_version=row.evaluator_version,
        reason=row.reason,
        tokens_in=row.tokens_in,
        tokens_out=row.tokens_out,
        cost_usd=float(row.cost_usd) if row.cost_usd is not None else None,
    )
