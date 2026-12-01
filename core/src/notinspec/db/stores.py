"""Database versions of the pipeline's storage protocols (`claims.store.CallLog`, `ClaimStore`).

The CLI keeps its JSONL files; the worker and the API pass these instead, and the pipeline does
not know the difference (SPEC §18: pipeline code never imports `notinspec.db`).
"""

from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from notinspec.claims.model import RawClaim
from notinspec.claims.store import LlmCall, ReuseKey, StoredAnswer
from notinspec.db import models, rows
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
    """Replay the raw answer if the process stopped after logging it but before scoring it."""

    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    def get(self, key: CacheKey) -> Completion | None:
        call = models.LlmCall
        with Session(self.engine) as session:
            raw = session.scalar(
                select(call.response)
                .where(
                    call.run_ref == key.run_id,
                    call.model == key.model,
                    call.prompt_hash == key.prompt_hash,
                    call.role == CALL_ROLE,
                    call.error.is_(None),
                    call.response.is_not(None),
                )
                .order_by(call.id.desc())
                .limit(1)
            )
        return parse_completion(raw, key.model) if raw is not None else None

    def put(self, key: CacheKey, completion: Completion) -> None:
        # The executor's per-attempt observer has already appended this response.
        return None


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
