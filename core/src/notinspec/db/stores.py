"""Database versions of the pipeline's storage protocols (`claims.store.CallLog`, `ClaimStore`,
`nli.cache.NliStore`, `runner.ResponseCache`).

The CLI keeps its JSONL files; the worker and the API pass these instead, and the pipeline does
not know the difference (SPEC §18: pipeline code never imports `notinspec.db`).
"""

from collections.abc import Sequence
from dataclasses import replace

from sqlalchemy import Engine, and_, case, or_, select
from sqlalchemy.orm import Session

from notinspec.claims.model import RawClaim
from notinspec.claims.store import LlmCall, ReuseKey, StoredAnswer
from notinspec.db import models, rows
from notinspec.nli import NliKey, NliScores
from notinspec.runner import CacheKey, Completion
from notinspec.runner.executor import CALL_ROLE
from notinspec.runner.openai_compat import parse_completion


class DbCallLog:
    """`CallLog`: one transaction per call, so a crash keeps every earlier call (SPEC §10).

    `require_run`: the worker always creates the run first, so there a call whose run is not in
    the database is a bug and raises. The CLI's runs are not in the database: off, the call is
    stored with `run_id` NULL and its run ID in `run_ref`.
    """

    def __init__(self, engine: Engine, *, require_run: bool = True) -> None:
        self.engine = engine
        self.require_run = require_run

    def append(self, call: LlmCall) -> None:
        with Session(self.engine) as session, session.begin():
            run_id = session.scalar(
                select(models.Run.id).where(models.Run.public_id == call.run_id)
            )
            if run_id is None and self.require_run:
                raise LookupError(f"run {call.run_id} is not in the database")
            session.add(rows.llm_call(rows.plain(call), run_id))


class DbResponseCache:
    """A model under test's answer to the same request, from this run or an earlier one.

    The key is the requested model and the prompt hash, which covers the whole request: the
    messages (gold context included), temperature, max tokens and the other parameters
    (`ChatRequest.prompt_hash`). This run's own answer wins (a resumed run), then the latest
    answer of any run from the same provider, so a rerun of unchanged docs asks the provider
    nothing (SPEC §7, §10). The provider is part of the key because one model ID can be served by
    several (`qwen/qwen3.8-27b` on Groq and OpenRouter); a call without a provider (logged before
    migration 0007, or a key without one) is never reused by another run. Only answers that came
    back without an error count. Nothing is copied: the new run's result links the original
    `llm_call` (`DbResultStore`), and an answer of another run comes back `reused`, so the
    executor charges this run nothing for it.
    """

    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    def get(self, key: CacheKey) -> Completion | None:
        call = models.LlmCall
        own = call.run_ref == key.run_id
        if key.provider is not None:
            # this run's own answer from the same provider (or logged without one: before 0007),
            # else another run's from the same provider
            own = and_(own, or_(call.provider.is_(None), call.provider == key.provider))
            source = or_(own, call.provider == key.provider)
        else:
            source = own
        with Session(self.engine) as session:
            found = session.execute(
                select(call.response, call.run_ref)
                .where(
                    call.model == key.model,
                    call.prompt_hash == key.prompt_hash,
                    call.role == CALL_ROLE,
                    call.error.is_(None),
                    call.response.is_not(None),
                    source,
                )
                .order_by(case((call.run_ref == key.run_id, 0), else_=1), call.id.desc())
                .limit(1)
            ).first()
        if found is None:
            return None
        raw, run_ref = found
        completion = parse_completion(raw, key.model)
        return replace(completion, reused=True) if run_ref != key.run_id else completion

    def put(self, key: CacheKey, completion: Completion) -> None:
        # The executor's per-attempt observer has already appended this response.
        return None


class DbNliStore:
    """`NliStore` on the append-only `nli_score` table: the latest score for a key wins.

    `require_run` as in `DbCallLog`: off for the CLI, whose runs are not in the database.
    """

    BATCH = 500  # keys per query

    def __init__(self, engine: Engine, *, require_run: bool = True) -> None:
        self.engine = engine
        self.require_run = require_run

    def get_many(self, keys: Sequence[NliKey]) -> dict[str, NliScores]:
        hashes = sorted({k.hash for k in keys})
        s = models.NliScore
        found: dict[str, NliScores] = {}
        with Session(self.engine) as session:
            for start in range(0, len(hashes), self.BATCH):
                rows_ = session.scalars(
                    select(s)
                    .where(s.key_hash.in_(hashes[start : start + self.BATCH]))
                    .order_by(s.id)
                )
                for row in rows_:  # ascending id: the latest wins
                    found[row.key_hash] = NliScores(
                        row.entailment,
                        row.neutral,
                        row.contradiction,
                        row.truncated,
                        answered_model=row.answered_model,
                        prompt_hash=row.prompt_hash,
                    )
        return found

    def put_many(self, entries: Sequence[tuple[NliKey, NliScores]], run_id: str) -> None:
        if not entries:
            return
        with Session(self.engine) as session, session.begin():
            run = session.scalar(select(models.Run.id).where(models.Run.public_id == run_id))
            if run is None and self.require_run:
                raise LookupError(f"run {run_id} is not in the database")
            session.add_all(
                models.NliScore(
                    key_hash=key.hash,
                    model_id=key.model_id,
                    score_version=key.score_version,
                    decision_rule=key.decision_rule,
                    section=key.section,
                    premise=key.premise,
                    hypothesis=key.hypothesis,
                    entailment=scores.entailment,
                    neutral=scores.neutral,
                    contradiction=scores.contradiction,
                    truncated=scores.truncated,
                    answered_model=scores.answered_model,
                    prompt_hash=scores.prompt_hash,
                    run_id=run,
                    run_ref=run_id,
                )
                for key, scores in entries
            )


class DbClaimStore:
    """`ClaimStore` on the append-only `claim_answer` table: the latest answer for a key wins."""

    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    def get(self, key: ReuseKey) -> StoredAnswer | None:
        a = models.ClaimAnswer
        query = (
            select(a)
            .where(
                a.content_hash == key.content_hash,
                a.breadcrumb == key.breadcrumb,
                a.extractor == key.extractor,
                a.model == key.model,
                a.prompt_version == key.prompt_version,
                a.reasoning_effort.is_not_distinct_from(key.reasoning_effort),
                a.parser_version.is_not_distinct_from(key.parser_version),
                a.thinking.is_not_distinct_from(key.thinking),
            )
            .order_by(a.id.desc())
            .limit(1)
        )
        with Session(self.engine) as session:
            row = session.scalar(query)
            if row is None:
                return None
            return StoredAnswer(
                claims=tuple(RawClaim(**c) for c in row.claims),
                problems=tuple(row.problems),
                run_id=row.run_ref,
                prompt_hash=row.prompt_hash,
                model=row.answered_model,
            )

    def put(self, key: ReuseKey, answer: StoredAnswer) -> None:
        with Session(self.engine) as session, session.begin():
            session.add(rows.claim_answer(rows.plain(key), rows.plain(answer)))
