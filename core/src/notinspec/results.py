"""Results of a run: every test item × model × mode, and the summaries the web shows.

The contract between the executor (role 7), the evaluators of L0–L3 (roles 7 and 5) and the web
(role 3). Results are stored in Postgres (SPEC §10): the executor writes each result through a
`ResultStore` as soon as it has it, so a crash loses nothing and a resumed run skips what is
stored. The worker passes `notinspec.db.results.DbResultStore`; `MemoryResultStore` is for tests
and CLI runs, which can `save` the results as `run-results.json` (an export, not the store).

- `results`: one `Result` per item × model × mode × paraphrase × repeat, the key of the DB
  `result` row. An answer is either evaluated (score + category), or not evaluated (no evaluator
  for it in this run), or there is no answer (the provider failed; the reason says why). A result
  is append-only like its row: evaluate before `add`. The raw response is in `llm_call`
  (append-only); `call` is its prompt hash.
- `items`: what the web shows about each item: task text, reference in one line, section.
- `levels`: always L0–L4 in order. A level without results says why (`availability`, `reason`),
  so the web shows it as unavailable instead of hiding it.
- `models`: every model under test, also one that disappeared or ran out of quota (SPEC §8: a
  normal state, not an error).
- `cells` (level × model × mode) and `sections` (chunk × level × model × mode) are derived by
  code from the above and checked on load. **Never across levels and never one overall score**
  (SPEC §1.1): every number belongs to one level, one model and one mode.

Categories per level (SPEC §6.10): L3 (and L4) use the table of §6.10. L0–L2 have no such table;
for them an answer is `success`, `wrong-answer` (parsed, not the reference) or `invalid-format`
(cannot be parsed), and an L2 answer to a "not in the documentation" question can be `invented`.
An L2 answer is `unclear` when NLI is `neutral` (the LLM judge will decide these, SPEC §6.10): it
is evaluated with score 0, so L2's success rate is a lower bound, and it is counted on its own.
`passed` is `category == "success"`; `score` is in [0, 1] and may give partial credit (L1:
path + Jaccard of parameters).
"""

import dataclasses
import json
import math
import os
import tempfile
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass, field, fields, is_dataclass
from pathlib import Path
from statistics import fmean
from typing import Any, Literal, Protocol

from notinspec.adapters.canonical import canonical_json
from notinspec.tasks.models import (
    ChoiceReference,
    ClaimReference,
    DefaultReference,
    ExistsReference,
    Option,
    PathReference,
    RequiredParametersReference,
    TestItem,
)

SCHEMA = "notinspec-run-results"
SCHEMA_VERSION = 1
RESULTS_FILE = "run-results.json"

type Level = Literal["L0", "L1", "L2", "L3", "L4"]
type Mode = Literal["none", "retrieved", "gold"]  # SPEC §6.9
type Category = Literal[
    "success",
    "wrong-answer",
    "unclear",
    "invalid-format",
    "invented",
    "wrong-symbol",
    "wrong-arguments",
    "hallucinated-api",
    "deprecated-api",
    "api-bypass",
]
type ResultStatus = Literal["evaluated", "not-evaluated", "no-answer"]
# why a level has no results: `not-implemented` (no generator or evaluator yet), `no-items` (the
# docs give none, e.g. no API reference ⇒ no L1 and L3), `skipped` (left out on purpose, e.g. by
# the demo profile), `failed` (its stage crashed), `out-of-scope` (L4: OpenAPI only, not in the MVP)
type Availability = Literal[
    "available", "not-implemented", "no-items", "skipped", "failed", "out-of-scope"
]
# `stopped`: quota or rate limit, the run can continue later (SPEC §7); `unavailable`: the
# provider does not serve the model (any more)
type ModelState = Literal["done", "stopped", "unavailable"]

LEVELS: tuple[Level, ...] = ("L0", "L1", "L2", "L3", "L4")
MODES: tuple[Mode, ...] = ("none", "retrieved", "gold")
STATUSES: tuple[ResultStatus, ...] = ("evaluated", "not-evaluated", "no-answer")
AVAILABILITIES: tuple[Availability, ...] = (
    "available",
    "not-implemented",
    "no-items",
    "skipped",
    "failed",
    "out-of-scope",
)
MODEL_STATES: tuple[ModelState, ...] = ("done", "stopped", "unavailable")
_L3: tuple[Category, ...] = (
    "success",
    "wrong-symbol",
    "wrong-arguments",
    "hallucinated-api",
    "deprecated-api",
    "api-bypass",
    "invalid-format",
)
CATEGORIES: dict[Level, tuple[Category, ...]] = {
    "L0": ("success", "wrong-answer", "invalid-format"),
    "L1": ("success", "wrong-answer", "invalid-format"),
    "L2": ("success", "wrong-answer", "unclear", "invented", "invalid-format"),
    "L3": _L3,
    "L4": _L3,
}


def _text(value: object, name: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")


def _optional_text(value: object, name: str) -> None:
    if value is not None:
        _text(value, name)


def _one_of(value: object, allowed: tuple[str, ...], name: str) -> None:
    if value not in allowed:
        raise ValueError(f"{name} must be one of {', '.join(allowed)}; got {value!r}")


def _count(value: object, name: str) -> None:
    if type(value) is not int or value < 0:
        raise ValueError(f"{name} must be a non-negative integer")


@dataclass(frozen=True)
class ItemInfo:
    """What the web shows about one test item; the full item is in the task export."""

    id: str  # TestItem.id
    level: Level
    kind: str  # L0–L2: the question kind ("exists", "default", "claim"); L3: the operator
    symbol: str | None  # the subject's symbol path
    parameter: str | None
    chunk_id: str  # primary chunk: the section a failure points to
    breadcrumb: str
    source: str  # the docs page ("user-guide", "reference/urllib3.util")
    task: str  # the task text as asked
    paraphrases: tuple[str, ...]  # Result.paraphrase n ≥ 1 asked paraphrases[n - 1]
    reference: str  # the reference in one line, for people; evaluation reads the item
    options: tuple[Option, ...] = ()  # L0 choice: internal IDs and texts, see Result.option_order

    def __post_init__(self) -> None:
        for name in ("id", "kind", "chunk_id", "breadcrumb", "source", "task", "reference"):
            _text(getattr(self, name), name)
        _one_of(self.level, LEVELS, "level")
        _optional_text(self.symbol, "symbol")
        _optional_text(self.parameter, "parameter")
        if self.parameter is not None and self.symbol is None:
            raise ValueError("a parameter needs its symbol")
        _tuple_of(self.paraphrases, str, "paraphrases")
        for text in self.paraphrases:
            _text(text, "paraphrase")
        _tuple_of(self.options, Option, "options")
        if len({o.id for o in self.options}) != len(self.options):
            raise ValueError("option IDs repeat")


@dataclass(frozen=True)
class ModelRun:
    """One model under test in this run, with everything that was sent besides the prompt."""

    model: str  # requested model ID
    provider: str  # "groq", "fiit"
    params: Mapping[str, Any]  # temperature, max_tokens, reasoning_effort, … as sent
    state: ModelState = "done"
    reason: str | None = None  # required unless done: "Groq: 1 000 requests/day used up"

    def __post_init__(self) -> None:
        _text(self.model, "model")
        _text(self.provider, "provider")
        _one_of(self.state, MODEL_STATES, "model state")
        if not isinstance(self.params, Mapping):
            raise ValueError("params must be a mapping")
        object.__setattr__(self, "params", dict(sorted(self.params.items())))
        _reason(self.state != "done", self.reason, f"model {self.model}")


@dataclass(frozen=True)
class LevelState:
    level: Level
    availability: Availability
    reason: str | None = None  # required unless available, one line for the web

    def __post_init__(self) -> None:
        _one_of(self.level, LEVELS, "level")
        _one_of(self.availability, AVAILABILITIES, "availability")
        _reason(self.availability != "available", self.reason, f"level {self.level}")


@dataclass(frozen=True)
class Result:
    """One answer: item × model × mode × paraphrase × repeat."""

    item_id: str
    level: Level  # the item's, repeated so a reader can filter without the items
    model: str
    mode: Mode
    status: ResultStatus
    paraphrase: int = 0  # 0: the task text; n: ItemInfo.paraphrases[n - 1]
    repeat: int = 0
    # L0 choice: the internal option IDs in the order shown as A, B, C, D
    option_order: tuple[str, ...] | None = None
    # the model's answer text; "" when it sent none (a refusal: see the raw response); None
    # only when no answer came back
    answer: str | None = None
    call: str | None = None  # prompt hash of its line in llm-calls.jsonl (raw response)
    score: float | None = None  # [0, 1]; set exactly when evaluated
    category: Category | None = None  # set exactly when evaluated
    deprecated_kind: Literal["deprecated", "removed"] | None = None  # deprecated-api only
    # what the evaluator found, for people: L1 path and parameters, L2 NLI scores, L3 the
    # answer's CallRecord and the argument diff. Its shape belongs to the evaluator
    detail: Mapping[str, Any] = field(default_factory=dict)
    evaluator: str | None = None  # "l0-exact"; set exactly when evaluated
    evaluator_version: int | None = None
    reason: str | None = None  # not-evaluated / no-answer: why ("model-unavailable: …")
    tokens_in: int | None = None
    tokens_out: int | None = None
    cost_usd: float | None = None

    def __post_init__(self) -> None:
        _text(self.item_id, "item_id")
        _text(self.model, "model")
        _one_of(self.level, LEVELS, "level")
        _one_of(self.mode, MODES, "mode")
        _one_of(self.status, STATUSES, "status")
        _count(self.paraphrase, "paraphrase")
        _count(self.repeat, "repeat")
        for name in ("tokens_in", "tokens_out"):
            if getattr(self, name) is not None:
                _count(getattr(self, name), name)
        if self.cost_usd is not None:
            if not _number(self.cost_usd, low=0.0):
                raise ValueError("cost_usd must be a non-negative number")
            object.__setattr__(self, "cost_usd", float(self.cost_usd))
        if self.option_order is not None:
            _tuple_of(self.option_order, str, "option_order")
            if len(set(self.option_order)) != len(self.option_order):
                raise ValueError("option_order repeats an option")
        if not isinstance(self.detail, Mapping):
            raise ValueError("detail must be a mapping")
        object.__setattr__(self, "detail", dict(self.detail))
        answered = self.status != "no-answer"
        if (self.answer is not None) != answered:
            raise ValueError("an answer is set exactly when the model answered")
        if answered:
            _text(self.call, "call")
        evaluated = self.status == "evaluated"
        parts = (self.score, self.category, self.evaluator, self.evaluator_version)
        if any((p is not None) != evaluated for p in parts):
            raise ValueError("score, category and evaluator are set exactly when evaluated")
        if evaluated:
            if not _number(self.score, low=0.0, high=1.0):
                raise ValueError("score must be a number in [0, 1]")
            object.__setattr__(self, "score", float(self.score))  # type: ignore[arg-type]
            _one_of(self.category, CATEGORIES[self.level], f"{self.level} category")
            if self.category == "unclear" and self.score != 0:
                raise ValueError("an unclear result has score 0")
            _text(self.evaluator, "evaluator")
            if type(self.evaluator_version) is not int or self.evaluator_version < 1:
                raise ValueError("evaluator_version must be a positive integer")
        if (self.deprecated_kind is not None) != (self.category == "deprecated-api"):
            raise ValueError("deprecated_kind is set exactly for deprecated-api")
        _reason(not evaluated, self.reason, f"{self.status} result")

    @property
    def passed(self) -> bool | None:
        return None if self.category is None else self.category == "success"

    @property
    def key(self) -> "ResultKey":
        return (self.item_id, self.model, self.mode, self.paraphrase, self.repeat)


@dataclass(frozen=True)
class Tally:
    """Counts of one group of results. Rates are None when nothing was evaluated."""

    results: int  # result rows: items × paraphrases × repeats
    items: int  # distinct items
    evaluated: int
    passed: int
    not_evaluated: int
    no_answer: int
    success_rate: float | None  # passed / evaluated
    mean_score: float | None  # mean score of the evaluated results
    categories: Mapping[str, int]  # evaluated results per category; only those that occur

    @classmethod
    def of(cls, results: Iterable[Result]) -> "Tally":
        group = list(results)
        done = [r for r in group if r.status == "evaluated"]
        passed = sum(1 for r in done if r.passed)
        categories: dict[str, int] = {}
        for r in done:
            assert r.category is not None
            categories[r.category] = categories.get(r.category, 0) + 1
        return cls(
            results=len(group),
            items=len({r.item_id for r in group}),
            evaluated=len(done),
            passed=passed,
            not_evaluated=sum(1 for r in group if r.status == "not-evaluated"),
            no_answer=sum(1 for r in group if r.status == "no-answer"),
            success_rate=passed / len(done) if done else None,
            mean_score=fmean(r.score for r in done if r.score is not None) if done else None,
            categories=dict(sorted(categories.items())),
        )


@dataclass(frozen=True)
class Cell:
    """One level × model × mode: the main table of the web. Never merged across levels."""

    level: Level
    model: str
    mode: Mode
    tally: Tally


@dataclass(frozen=True)
class SectionCell:
    """One section (chunk) × level × model × mode: where the failures are (SPEC §2.4)."""

    chunk_id: str
    breadcrumb: str
    source: str
    level: Level
    model: str
    mode: Mode
    tally: Tally


@dataclass(frozen=True)
class RunResults:
    run_id: str  # the run's public ID ("20261202T1000Z-urllib3-ab12")
    project: str
    created_at: str  # UTC, ISO 8601, when the run was created
    tool_version: str
    modes: tuple[Mode, ...]  # modes asked in this run, in SPEC order
    models: tuple[ModelRun, ...]
    levels: tuple[LevelState, ...]  # exactly L0–L4
    items: tuple[ItemInfo, ...]
    results: tuple[Result, ...]
    cells: tuple[Cell, ...] = field(init=False)
    sections: tuple[SectionCell, ...] = field(init=False)

    def __post_init__(self) -> None:
        for name in ("run_id", "project", "created_at", "tool_version"):
            _text(getattr(self, name), name)
        _tuple_of(self.modes, str, "modes")
        _tuple_of(self.models, ModelRun, "models")
        _tuple_of(self.levels, LevelState, "levels")
        _tuple_of(self.items, ItemInfo, "items")
        _tuple_of(self.results, Result, "results")
        for mode in self.modes:
            _one_of(mode, MODES, "mode")
        if not self.modes or len(set(self.modes)) != len(self.modes):
            raise ValueError("modes must be non-empty and unique")
        models = [m.model for m in self.models]
        if not models or len(set(models)) != len(models):
            raise ValueError("models must be non-empty and unique")
        if sorted(s.level for s in self.levels) != list(LEVELS):
            raise ValueError("levels must list L0–L4, each once")
        items = {i.id: i for i in self.items}
        if len(items) != len(self.items):
            raise ValueError("item IDs repeat")
        keys: set[ResultKey] = set()
        for r in self.results:
            item = items.get(r.item_id)
            if item is None:
                raise ValueError(f"result for unknown item {r.item_id}")
            if r.level != item.level:
                raise ValueError(f"result level {r.level} differs from item {r.item_id}")
            if r.model not in models or r.mode not in self.modes:
                raise ValueError(f"result for a model or mode not in the run: {r.key}")
            if r.paraphrase > len(item.paraphrases):
                raise ValueError(f"item {r.item_id} has no paraphrase {r.paraphrase}")
            if (r.option_order is None) != (not item.options) or (
                r.option_order is not None and set(r.option_order) != {o.id for o in item.options}
            ):
                raise ValueError(f"option_order must order the options of item {r.item_id}")
            if r.key in keys:
                raise ValueError(f"result repeats: {r.key}")
            keys.add(r.key)
        with_items = {i.level for i in self.items}
        for state in self.levels:
            if (state.availability == "available") != (state.level in with_items):
                raise ValueError(f"level {state.level} is available exactly when it has items")
        object.__setattr__(self, "modes", tuple(m for m in MODES if m in self.modes))
        object.__setattr__(self, "models", tuple(sorted(self.models, key=lambda m: m.model)))
        object.__setattr__(
            self, "levels", tuple(sorted(self.levels, key=lambda s: LEVELS.index(s.level)))
        )
        object.__setattr__(self, "items", tuple(sorted(self.items, key=_item_order)))
        object.__setattr__(self, "results", tuple(sorted(self.results, key=_result_order)))
        object.__setattr__(self, "cells", self._cells())
        object.__setattr__(self, "sections", self._sections())

    def _cells(self) -> tuple[Cell, ...]:
        """Every available level × model × mode, also with no results (a full grid)."""
        groups: dict[tuple[Level, str, Mode], list[Result]] = {}
        for r in self.results:
            groups.setdefault((r.level, r.model, r.mode), []).append(r)
        return tuple(
            Cell(s.level, m.model, mode, Tally.of(groups.get((s.level, m.model, mode), ())))
            for s in self.levels
            if s.availability == "available"
            for m in self.models
            for mode in self.modes
        )

    def _sections(self) -> tuple[SectionCell, ...]:
        """Only groups with results: sections × models × modes would mostly be empty."""
        items = {i.id: i for i in self.items}
        groups: dict[tuple[str, Level, str, Mode], list[Result]] = {}
        for r in self.results:
            groups.setdefault((items[r.item_id].chunk_id, r.level, r.model, r.mode), []).append(r)
        chunks = {i.chunk_id: i for i in self.items}
        cells = [
            SectionCell(
                chunk,
                chunks[chunk].breadcrumb,
                chunks[chunk].source,
                level,
                model,
                mode,
                Tally.of(results),
            )
            for (chunk, level, model, mode), results in groups.items()
        ]
        return tuple(
            sorted(
                cells,
                key=lambda c: (
                    c.source,
                    c.breadcrumb,
                    c.chunk_id,
                    c.level,
                    c.model,
                    MODES.index(c.mode),
                ),
            )
        )


type ResultKey = tuple[str, str, str, int, int]  # Result.key: item, model, mode, paraphrase, repeat


class ResultStore(Protocol):
    """Where a run's results go, one call at a time, so the executor never holds them all.

    `begin` stores what the run asks (modes, models, levels, items) and any results already in
    `run`; it may be called again by a resumed run. `add` is append-only: a result whose key is
    stored is skipped, and the number of new ones is returned. `keys` lets a resumed run skip
    what it has. `load` gives everything back, validated, with the summaries.
    """

    def begin(self, run: "RunResults") -> None: ...
    def add(self, results: Iterable[Result]) -> int: ...
    def update_model(self, model: ModelRun) -> None: ...
    def update_level(self, level: LevelState) -> None: ...
    def keys(self) -> set[ResultKey]: ...
    def load(self) -> "RunResults": ...


class MemoryResultStore:
    """`ResultStore` in memory: tests and CLI runs (`save(folder, store.load())`)."""

    def __init__(self) -> None:
        self._run: RunResults | None = None
        self._results: dict[ResultKey, Result] = {}

    def begin(self, run: "RunResults") -> None:
        self._run = dataclasses.replace(run, results=())
        self.add(run.results)

    def add(self, results: Iterable[Result]) -> int:
        run = self._started()
        items = {i.id: i.level for i in run.items}
        new = 0
        for r in results:
            if items.get(r.item_id) != r.level:
                raise ValueError(f"result for an item not in the run: {r.item_id} ({r.level})")
            if r.key not in self._results:
                self._results[r.key] = r
                new += 1
        return new

    def update_model(self, model: ModelRun) -> None:
        run = self._started()
        if model.model not in {m.model for m in run.models}:
            raise ValueError(f"model {model.model} is not in the run")
        others = tuple(m for m in run.models if m.model != model.model)
        self._run = dataclasses.replace(run, models=(*others, model))

    def update_level(self, level: LevelState) -> None:
        run = self._started()
        others = tuple(s for s in run.levels if s.level != level.level)
        self._run = dataclasses.replace(run, levels=(*others, level))

    def keys(self) -> set[ResultKey]:
        return set(self._results)

    def load(self) -> "RunResults":
        return dataclasses.replace(self._started(), results=tuple(self._results.values()))

    def _started(self) -> "RunResults":
        if self._run is None:
            raise RuntimeError("call begin() first")
        return self._run


def item_info(item: TestItem, *, breadcrumb: str, source: str) -> ItemInfo:
    """The web's view of a generated item; `breadcrumb` and `source` are its primary chunk's."""
    subject = item.reference.subject
    options = item.reference.options if isinstance(item.reference, ChoiceReference) else ()
    return ItemInfo(
        id=item.id,
        level=item.level,
        kind=item.operator or item.question_kind,
        symbol=subject.symbol,
        parameter=subject.parameter,
        chunk_id=item.chunk_id,
        breadcrumb=breadcrumb,
        source=source,
        task=item.wording.text,
        paraphrases=item.wording.paraphrases,
        reference=describe_reference(item.reference),
        options=options,
    )


def describe_reference(reference: object) -> str:
    """One line for people. A reference type this does not know yet is shown as its JSON."""
    version = getattr(reference, "tested_version", None)
    suffix = f" (in version {version})" if version else ""
    match reference:
        case ExistsReference(exists=exists):
            return ("yes" if exists else "no") + suffix
        case ChoiceReference(options=options, correct_id=correct):
            return next(o.text for o in options if o.id == correct) + suffix
        case RequiredParametersReference(names=names):
            return ", ".join(names) if names else "no required parameters"
        case DefaultReference(value=value):
            return value
        case PathReference(path=path):
            return path
        case ClaimReference(claim=claim):
            return claim
    if is_dataclass(reference) and not isinstance(reference, type):
        return canonical_json(asdict(reference)).decode()
    raise ValueError(f"not a reference: {reference!r}")


# --- serialization -------------------------------------------------------------------------


def dumps(results: RunResults) -> bytes:
    header = {"schema": SCHEMA, "schema_version": SCHEMA_VERSION}
    return canonical_json(header | _plain(results), pretty=True)


def loads(data: bytes | str) -> RunResults:
    """Strict: unknown or missing fields, another schema version, and summaries that do not
    match the results are errors, so a reader never shows numbers the results do not give."""
    value = json.loads(data, object_pairs_hook=_unique_pairs)
    top = _record(value, RunResults, ("schema", "schema_version"))
    if top.pop("schema") != SCHEMA:
        raise ValueError(f"not a {SCHEMA} file")
    version = top.pop("schema_version")
    if type(version) is not int or version != SCHEMA_VERSION:
        raise ValueError(f"unsupported schema_version {version!r}; expected {SCHEMA_VERSION}")
    stored = {name: top.pop(name) for name in ("cells", "sections")}
    loaded = RunResults(
        **top
        | {
            "modes": tuple(_array(top["modes"])),
            "models": tuple(ModelRun(**_record(m, ModelRun)) for m in _array(top["models"])),
            "levels": tuple(LevelState(**_record(s, LevelState)) for s in _array(top["levels"])),
            "items": tuple(_item(i) for i in _array(top["items"])),
            "results": tuple(_result(r) for r in _array(top["results"])),
        }
    )
    plain = _plain(loaded)
    for name, value in stored.items():
        if value != plain[name]:
            raise ValueError(f"{name} do not match the results")
    return loaded


def save(folder: Path, results: RunResults) -> Path:
    """Write `folder/run-results.json` atomically: a reader sees the old file or the new one."""
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / RESULTS_FILE
    fd, partial = tempfile.mkstemp(prefix=f".{RESULTS_FILE}.", dir=folder)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(dumps(results))
        os.replace(partial, target)
    except BaseException:
        Path(partial).unlink(missing_ok=True)
        raise
    return target


def load(folder: Path) -> RunResults:
    return loads((folder / RESULTS_FILE).read_bytes())


def _plain(results: RunResults) -> dict[str, Any]:
    # through JSON, so the stored and the recomputed summaries compare as the same JSON values
    plain: dict[str, Any] = json.loads(canonical_json(asdict(results)))
    return plain


def _item(value: Any) -> ItemInfo:
    data = _record(value, ItemInfo)
    data["paraphrases"] = tuple(_array(data["paraphrases"]))
    data["options"] = tuple(Option(**_record(o, Option)) for o in _array(data["options"]))
    return ItemInfo(**data)


def _result(value: Any) -> Result:
    data = _record(value, Result)
    if data["option_order"] is not None:
        data["option_order"] = tuple(_array(data["option_order"]))
    if not isinstance(data["detail"], dict):
        raise ValueError("detail must be an object")
    return Result(**data)


def _record(value: Any, cls: Any, extra: tuple[str, ...] = ()) -> dict[str, Any]:
    expected = {f.name for f in fields(cls)} | set(extra)
    if not isinstance(value, dict) or set(value) != expected:
        got = sorted(value) if isinstance(value, dict) else type(value).__name__
        raise ValueError(f"invalid {cls.__name__} fields: expected {sorted(expected)}, got {got}")
    return dict(value)


def _array(value: Any) -> list[Any]:
    if not isinstance(value, list):
        raise ValueError("expected a JSON array")
    return value


def _unique_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def _tuple_of(value: object, cls: type, name: str) -> None:
    if not isinstance(value, tuple) or not all(isinstance(v, cls) for v in value):
        raise ValueError(f"{name} must be a tuple of {cls.__name__}")


def _number(value: object, *, low: float, high: float | None = None) -> bool:
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        return False
    return low <= value and (high is None or value <= high)


def _reason(required: bool, reason: str | None, what: str) -> None:
    if required:
        _text(reason, f"reason of {what}")
    elif reason is not None:
        raise ValueError(f"{what} needs no reason")


def _item_order(item: ItemInfo) -> tuple[int, str, str, str]:
    return (LEVELS.index(item.level), item.source, item.chunk_id, item.id)


def _result_order(r: Result) -> tuple[int, str, str, int, int, int]:
    return (LEVELS.index(r.level), r.item_id, r.model, MODES.index(r.mode), r.paraphrase, r.repeat)
