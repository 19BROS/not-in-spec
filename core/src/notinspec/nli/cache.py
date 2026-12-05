"""NLI scores reused across runs (SPEC §6.4, SCRUM-105).

Grounding, the L2 self-check, L2 evaluation and K2 all score (premise, hypothesis) pairs, and a
rerun of the same docs asks for nearly the same pairs again: ~12 min of NLI on the VM's CPU, or
jev requests that cost money. `CachedNli` wraps any `NliModel` and asks it only for the pairs no
earlier run scored with the same model.

The key is everything a score depends on: the premise, the hypothesis (and the section, for a
model that reads it apart), `model_id`, the model's `score_version` (the local model: its pinned
revision and token limit; jev: its question's wording), and the decision rule. A model without a
`score_version` is not cached: its scores could change under the same name. Only scores the model
returned are stored, a slice of `SLICE` pairs at a time: a failure stores nothing of its slice,
so the next run asks for that slice and the ones after it again, and keeps the slices before it.
A stored score keeps the model that answered (jev) and the hash of jev's request, so a run that
reused it still records that model and links the raw response.

The deterministic checks around NLI (citation, identifiers, premise choice) are not cached: they
are cheap and read the whole section and the inventory.
"""

import hashlib
import json
import threading
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from notinspec.nli.scores import DecisionRule, NliModel, NliScores

if TYPE_CHECKING:
    from notinspec.claims.store import CallLog
    from notinspec.jev.provider import NliSource, Provider

# bumped when the key's shape changes, so old entries are never read with a new meaning
KEY_VERSION = 1
# pairs asked and stored at a time (as `claims.pipeline.NLI_STEP`): one failing pair loses at
# most its slice; the scores of the slices before it are stored
SLICE = 64


@dataclass(frozen=True)
class NliKey:
    model_id: str
    score_version: str  # what the scores depend on besides `model_id`
    decision_rule: str
    premise: str
    hypothesis: str
    section: str | None = None  # `score_sections` (jev's `stated`): the section, apart

    @property
    def hash(self) -> str:
        data = {"key_version": KEY_VERSION, **asdict(self)}
        canonical = json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        return hashlib.sha256(canonical.encode()).hexdigest()


class NliStore(Protocol):
    def get_many(self, keys: Sequence[NliKey]) -> dict[str, NliScores]:
        """Stored scores by `NliKey.hash`; keys not stored are left out."""
        ...

    def put_many(self, entries: Sequence[tuple[NliKey, NliScores]], run_id: str) -> None:
        """Stores scores the model returned in run `run_id`."""
        ...


class MemoryNliStore:
    def __init__(self) -> None:
        self.items: dict[str, NliScores] = {}

    def get_many(self, keys: Sequence[NliKey]) -> dict[str, NliScores]:
        return {k.hash: self.items[k.hash] for k in keys if k.hash in self.items}

    def put_many(self, entries: Sequence[tuple[NliKey, NliScores]], run_id: str) -> None:
        for key, scores in entries:
            self.items[key.hash] = scores


class JsonlNliStore:
    """The CLI's store: a JSONL file next to `claims-store.jsonl`, read once and appended to. A
    line that does not parse (a crash cut it off) is skipped: its pair is scored again."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()
        self.items: dict[str, NliScores] = {}
        if not path.exists():
            return
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                entry = json.loads(line)
                self.items[entry["hash"]] = NliScores(**entry["scores"])
            except (ValueError, TypeError, KeyError):
                continue

    def get_many(self, keys: Sequence[NliKey]) -> dict[str, NliScores]:
        return {k.hash: self.items[k.hash] for k in keys if k.hash in self.items}

    def put_many(self, entries: Sequence[tuple[NliKey, NliScores]], run_id: str) -> None:
        lines = [
            json.dumps(
                {"hash": key.hash, "key": asdict(key), "scores": asdict(s), "run_id": run_id},
                ensure_ascii=False,
                sort_keys=True,
            )
            for key, s in entries
        ]
        with self._lock, self.path.open("a", encoding="utf-8", newline="\n") as f:
            for (key, s), line in zip(entries, lines, strict=True):
                self.items[key.hash] = s
                f.write(line + "\n")


def score_version(model: NliModel) -> str | None:
    """The model's `score_version`, or None: then its scores are not cached."""
    value = getattr(model, "score_version", None)
    return value if isinstance(value, str) and value else None


class CachedNli:
    """`NliModel` that asks `inner` only for pairs `store` does not have. `reused` and `scored`
    count distinct keys over the instance's life (a run's step reports them)."""

    def __init__(self, inner: NliModel, store: NliStore, run_id: str, version: str) -> None:
        self.inner, self.store, self.run_id, self.version = inner, store, run_id, version
        self.model_id = inner.model_id
        self.reused = 0
        self.scored = 0
        self._lock = threading.Lock()
        self._answered: dict[str, None] = {}  # models that answered the scores returned, in order

    @property
    def decision_rule(self) -> DecisionRule:
        return self.inner.decision_rule

    @property
    def revision(self) -> str:
        """The inner model's revision; for a model that names who answered (jev), the models of
        every score returned, the reused ones too."""
        with self._lock:
            answered = ",".join(self._answered)
        return answered or self.inner.revision

    def score(self, pairs: Sequence[tuple[str, str]]) -> list[NliScores]:
        keys = [self._key(premise, hypothesis) for premise, hypothesis in pairs]
        return self._scores(keys, self.inner.score, list(pairs))

    def _key(self, premise: str, hypothesis: str, section: str | None = None) -> NliKey:
        rule = self.inner.decision_rule.name
        return NliKey(self.model_id, self.version, rule, premise, hypothesis, section)

    def _scores(
        self, keys: list[NliKey], ask: Callable[[list[Any]], list[NliScores]], inputs: list[Any]
    ) -> list[NliScores]:
        found = self.store.get_many(list({k.hash: k for k in keys}.values()))
        todo: dict[str, tuple[NliKey, Any]] = {}
        for key, value in zip(keys, inputs, strict=True):
            if key.hash not in found and key.hash not in todo:
                todo[key.hash] = (key, value)
        scored: dict[str, NliScores] = {}
        pending = list(todo.values())
        try:
            # in slices, each stored as it returns: a failure (jev's proxy down, the run's
            # budget spent) loses only its slice, not the scores already paid for
            for start in range(0, len(pending), SLICE):
                part = pending[start : start + SLICE]
                new = ask([value for _, value in part])  # raises: this slice is not stored
                entries = [(key, s) for (key, _), s in zip(part, new, strict=True)]
                self.store.put_many(entries, self.run_id)
                scored.update((key.hash, s) for key, s in entries)
        finally:
            with self._lock:
                self.scored += len(scored)
        out = [found[k.hash] if k.hash in found else scored[k.hash] for k in keys]
        with self._lock:
            self.reused += len({k.hash for k in keys if k.hash in found})
            for s in out:
                if s.answered_model:
                    self._answered.setdefault(s.answered_model, None)
        return out


class CachedSectionNli(CachedNli):
    """`CachedNli` for a model that reads the section apart (`score_sections`, jev's `stated`)."""

    def score_sections(self, items: Sequence[tuple[str, str, str]]) -> list[NliScores]:
        keys = [self._key(excerpt, claim, section) for section, excerpt, claim in items]
        ask = self.inner.score_sections  # type: ignore[attr-defined]
        return self._scores(keys, ask, list(items))


def cached_nli(inner: NliModel, store: NliStore, run_id: str) -> NliModel:
    """`inner` with its scores reused from `store`; `inner` itself when it has no
    `score_version`."""
    version = score_version(inner)
    if version is None:
        return inner
    if callable(getattr(inner, "score_sections", None)):
        return CachedSectionNli(inner, store, run_id, version)
    return CachedNli(inner, store, run_id, version)


def nli_reuse(model: NliModel) -> tuple[int, int] | None:
    """(scored, reused) distinct pairs of a `CachedNli`; None for a model that is not one."""
    if isinstance(model, CachedNli):
        with model._lock:
            return model.scored, model.reused
    return None


class CachedNliSource:
    """An `NliSource` whose models reuse stored scores: the worker wraps its source with the
    database store, so claims, L2 generation and L2 evaluation of every run go through it."""

    def __init__(self, source: "NliSource", store: NliStore) -> None:
        self.source, self.store = source, store
        self.provider: Provider = source.provider

    def for_run(self, run_id: str, calls: "CallLog") -> NliModel:
        return cached_nli(self.source.for_run(run_id, calls), self.store, run_id)

    def stated_for_run(self, run_id: str, calls: "CallLog") -> NliModel:
        """Grounding's model, when the source has one apart (jev's `stated`, SCRUM-102)."""
        build = getattr(self.source, "stated_for_run", self.source.for_run)
        model: NliModel = build(run_id, calls)
        return cached_nli(model, self.store, run_id)
