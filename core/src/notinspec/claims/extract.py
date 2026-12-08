"""Running one extractor over chunks (SPEC §6.4 step 1). Grounding comes after this.

A chunk without prose has nothing to claim and is not sent. The others are sent in **batches**:
consecutive chunks of one page (`Chunk.source`) in one request, while their tokens fit
`BATCH_TOKENS`, at most `MAX_SECTIONS` of them; a chunk of `BATCH_TOKENS` or more goes alone.
A page's chunks are taken in their order in the docs, not in the caller's order, so the same
chunks always make the same requests (and prompt hashes, so the same recordings replay).
Each chunk is still read whole, as its own section (`claims.prompt`), and its claims are stored
on their own (`claims.store`), so a later run asks only for the chunks that changed.

A request that fails as a whole (cut off, malformed, refused) is asked again chunk by chunk, so
one hard chunk does not cost its neighbours their claims; a chunk the answer left out or left
empty is asked again alone too (run 011: models leave some sections of a batch empty, and a
stored answer is reused until the chunk changes, so only an empty answer to the chunk alone is
stored). A failure of one chunk is recorded and the run goes on, except when the model
is gone, the budget is used up, `TIMEOUTS_TO_STOP` requests in a row timed out or
`ERRORS_TO_STOP` requests in a row failed otherwise: then the chunks not asked yet are recorded
as not asked, and a later run continues where this one stopped (the store has the finished
chunks).

`workers` requests may be in flight at once. Results never depend on it: claims come out in
chunk order, whatever order the answers arrive in. An unexpected exception (a bug, Ctrl+C) or a
set `cancel` stops every request not started yet, retries included; the requests already in
flight finish and are logged.
"""

import threading
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime

from notinspec.chunking import DEFAULT_SOFT_LIMIT, Chunk, prose_sentences
from notinspec.claims.model import (
    ExtractedClaim,
    ExtractionCause,
    ExtractionFailure,
    ExtractionProblem,
    ExtractionResult,
    ExtractorSpec,
)
from notinspec.claims.parse import PARSER_VERSION, ParsedClaims, parse_answer
from notinspec.claims.prompt import build_request, section_ids
from notinspec.claims.store import CallLog, ClaimStore, LlmCall, ReuseKey, StoredAnswer
from notinspec.runner import (
    ChatRequest,
    ModelClient,
    ModelUnavailable,
    ProviderError,
    QuotaExhausted,
    RequestTimeout,
)

ROLE = "claim-extractor"
# Requests in a row that timed out (after their one retry) before the extractor stops. Not 1: a
# chunk that always times out would then stop every later run at the same chunk. Not more: a
# stuck shared server costs 2 x timeout per request (FIIT: 30 min) and may keep generating.
TIMEOUTS_TO_STOP = 2
# Requests in a row that failed with any other provider error (after the client's retries)
# before the extractor stops: the provider is down (#164: FIIT answered 503 to every request for
# minutes) or refuses the model (HTTP 400, no credit). Each such request already cost the
# client's 5 attempts (~30 s), so going on through every batch only adds minutes of retries.
ERRORS_TO_STOP = 3
# Chunk tokens per request: the chunker's soft limit, so a batch is as long as the longest
# single chunk, which both FIIT extractors answer whole (run 010: up to 4.7k completion tokens
# for 1.8k chunk tokens; run 011: up to 6.4k for 3 chunks).
BATCH_TOKENS = DEFAULT_SOFT_LIMIT
# Sections per request. Run 011 (hydra-zen, the same 197 chunks asked alone and batched with at
# most 16): in requests of 2-4 chunks qwen gave 98 % and gemma 91 % of the claims it gave alone,
# in requests of 9-16 only 83 % and 72 %. The time hardly depends on it: gemma generates one
# answer at a time and needs about as long for the same claims (14.7 vs 14.4 min), qwen is fast
# either way (requests are what costs it: 9.4 min alone, 3.6 batched).
MAX_SECTIONS = 4
# a failure of the whole answer that a smaller request may avoid
_ASK_ALONE: frozenset[ExtractionCause] = frozenset({"truncated", "malformed-output", "refusal"})

type OnChunk = Callable[[Chunk, tuple[ExtractedClaim, ...]], None]


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def plan_batches(
    chunks: Sequence[Chunk], *, budget: int = BATCH_TOKENS, max_sections: int = MAX_SECTIONS
) -> list[tuple[Chunk, ...]]:
    """Requests for `chunks`: pages in first-seen order, each page's chunks in docs order,
    consecutive chunks while they fit."""
    if budget < 1 or max_sections < 1:
        raise ValueError("budget and max_sections must be positive")
    pages: dict[str, list[Chunk]] = {}
    for chunk in chunks:
        pages.setdefault(chunk.source, []).append(chunk)
    batches: list[tuple[Chunk, ...]] = []
    for page in pages.values():
        current: list[Chunk] = []
        tokens = 0
        for chunk in sorted(page, key=_position):
            alone = chunk.tokens >= budget
            full = tokens + chunk.tokens > budget or len(current) >= max_sections
            if current and (alone or full):
                batches.append(tuple(current))
                current, tokens = [], 0
            current.append(chunk)
            tokens += chunk.tokens
            if alone:
                batches.append(tuple(current))
                current, tokens = [], 0
        if current:
            batches.append(tuple(current))
    return batches


def _position(chunk: Chunk) -> tuple[int, int, str]:
    # chunks of one page never overlap, so the start line orders them; the rest only breaks ties
    return chunk.start_line, chunk.end_line, chunk.id


def reuse_key(chunk: Chunk, spec: ExtractorSpec) -> ReuseKey:
    return ReuseKey(
        chunk.content_hash,
        chunk.breadcrumb,
        spec.name,
        spec.model,
        spec.prompt_version,
        spec.reasoning_effort,
        PARSER_VERSION,
        spec.thinking,
    )


@dataclass
class _Outcome:
    answer: StoredAnswer | None = None  # set when the chunk parsed
    cause: ExtractionCause | None = None
    detail: str = ""


@dataclass
class _State:
    lock: threading.Lock = field(default_factory=threading.Lock)
    stopped: ExtractionCause | None = None
    timeouts_in_a_row: int = 0
    errors_in_a_row: int = 0  # provider errors other than timeouts
    requests: int = 0
    asked: set[str] = field(default_factory=set)  # chunk ids


def extract_claims(
    chunks: Sequence[Chunk],
    spec: ExtractorSpec,
    client: ModelClient,
    run_id: str,
    calls: CallLog,
    *,
    store: ClaimStore | None = None,
    reuse: bool = True,
    clock: Callable[[], str] = _now,
    workers: int = 1,
    batch_tokens: int = BATCH_TOKENS,
    max_sections: int = MAX_SECTIONS,
    on_chunk: OnChunk | None = None,
    cancel: threading.Event | None = None,
) -> ExtractionResult:
    """`reuse=False` asks again for every chunk and replaces its stored answer.

    `on_chunk` gets each chunk's claims as soon as they are known (from a worker thread when
    `workers` > 1), stored ones first; the pipeline grounds them while the rest is asked. A set
    `cancel` leaves the batches not started yet unasked (the caller is giving up); so does an
    exception in any batch, which is then raised.
    """
    if workers < 1:
        raise ValueError("workers must be at least 1")
    outcomes: dict[ReuseKey, _Outcome] = {}
    keys: dict[str, ReuseKey] = {}
    twins: dict[ReuseKey, list[Chunk]] = {}  # chunks with the same key are asked once
    to_ask: list[Chunk] = []
    reused = without_prose = 0
    for chunk in chunks:
        if not prose_sentences(chunk):
            without_prose += 1
            continue
        key = keys[chunk.id] = reuse_key(chunk, spec)
        if key in twins:
            twins[key].append(chunk)
            continue
        twins[key] = [chunk]
        if reuse and store is not None and (stored := store.get(key)) is not None:
            outcomes[key] = _Outcome(stored)
            reused += 1
            continue
        to_ask.append(chunk)
    reused += sum(len(v) - 1 for k, v in twins.items() if k in outcomes)
    if on_chunk is not None:
        for key, outcome in outcomes.items():
            for twin in twins[key]:
                on_chunk(twin, _bind(twin, spec, outcome.answer))

    state = _State()
    lock = threading.Lock()
    failed = threading.Event()  # a batch raised: the run raises too, so ask nothing more

    def halted() -> bool:
        return failed.is_set() or (cancel is not None and cancel.is_set())

    def finish(chunk: Chunk, outcome: _Outcome) -> None:
        key = keys[chunk.id]
        with lock:
            outcomes[key] = outcome
        if outcome.answer is None:
            return
        if store is not None:
            store.put(key, outcome.answer)
        if on_chunk is not None:
            for twin in twins[key]:
                on_chunk(twin, _bind(twin, spec, outcome.answer))

    def run(batch: tuple[Chunk, ...]) -> None:
        with state.lock:
            stopped = state.stopped
        if stopped is not None or halted():
            # a cancelled or failed run raises anyway, so its cause is never read
            for chunk in batch:
                finish(chunk, _Outcome(cause=stopped or "provider-error", detail="not asked"))
            return
        results = _ask(batch, spec, client, run_id, calls, clock, state)
        for chunk in batch:
            outcome = results[chunk.id]
            if len(batch) > 1 and (outcome.cause in _ASK_ALONE or _empty(outcome)):
                with state.lock:
                    stopped = state.stopped
                if stopped is None and not halted():
                    outcome = _ask((chunk,), spec, client, run_id, calls, clock, state)[chunk.id]
                elif outcome.answer is not None:
                    # an empty section of a batch is never stored: a later run asks it alone
                    outcome = _Outcome(cause=stopped or "provider-error", detail="not asked alone")
            finish(chunk, outcome)

    def guarded(batch: tuple[Chunk, ...]) -> None:
        try:
            run(batch)
        except BaseException:
            failed.set()
            raise

    batches = plan_batches(to_ask, budget=batch_tokens, max_sections=max_sections)
    if workers == 1:
        for batch in batches:
            run(batch)
    else:
        with ThreadPoolExecutor(workers, thread_name_prefix=f"extract-{spec.name}") as pool:
            futures = [pool.submit(guarded, b) for b in batches]
            try:
                for future in futures:
                    future.result()  # re-raises a worker's exception
            except BaseException:  # also Ctrl+C while waiting here
                failed.set()
                pool.shutdown(wait=False, cancel_futures=True)
                raise

    claims: list[ExtractedClaim] = []
    failures: list[ExtractionFailure] = []
    problems: list[ExtractionProblem] = []
    for chunk in chunks:
        if chunk.id not in keys:
            continue
        outcome = outcomes[keys[chunk.id]]
        if outcome.answer is None:
            assert outcome.cause is not None
            failures.append(ExtractionFailure(chunk.id, spec.name, outcome.cause, outcome.detail))
            continue
        claims.extend(_bind(chunk, spec, outcome.answer))
        problems.extend(ExtractionProblem(chunk.id, spec.name, p) for p in outcome.answer.problems)
    return ExtractionResult(
        extractor=spec,
        claims=tuple(claims),
        failures=tuple(failures),
        problems=tuple(problems),
        asked=len(state.asked),
        reused=reused,
        without_prose=without_prose,
        stopped=state.stopped,
        requests=state.requests,
    )


def _ask(
    batch: tuple[Chunk, ...],
    spec: ExtractorSpec,
    client: ModelClient,
    run_id: str,
    calls: CallLog,
    clock: Callable[[], str],
    state: _State,
) -> dict[str, _Outcome]:
    """One request for `batch`; the outcome of each of its chunks."""
    request = build_request(batch, spec)
    with state.lock:
        state.requests += 1
        state.asked.update(c.id for c in batch)
    try:
        completion = client.ask(run_id, request)
    except ProviderError as e:
        timed_out = isinstance(e, RequestTimeout)
        cause: ExtractionCause = "timed-out" if timed_out else "provider-error"
        with state.lock:
            state.timeouts_in_a_row = state.timeouts_in_a_row + 1 if timed_out else 0
            if not timed_out:
                state.errors_in_a_row += 1
            if isinstance(e, QuotaExhausted):
                cause = state.stopped = "quota-exhausted"
            elif isinstance(e, ModelUnavailable):
                cause = state.stopped = "model-unavailable"
            elif state.timeouts_in_a_row >= TIMEOUTS_TO_STOP:
                state.stopped = state.stopped or "timed-out"
            elif state.errors_in_a_row >= ERRORS_TO_STOP:
                state.stopped = state.stopped or "provider-error"
        calls.append(_call(run_id, spec, batch, request, None, f"{type(e).__name__}: {e}", clock))
        return {c.id: _Outcome(cause=cause, detail=str(e)[:300]) for c in batch}
    with state.lock:
        state.timeouts_in_a_row = state.errors_in_a_row = 0
    # an earlier run's answer costs this run nothing; its own call keeps the price
    cost = None if completion.reused else completion.cost_usd
    calls.append(_call(run_id, spec, batch, request, completion.raw, None, clock, cost))
    ids = section_ids(len(batch))
    parsed = parse_answer(
        completion.content, ids, refusal=completion.refusal, finish_reason=completion.finish_reason
    )
    return {
        c.id: _outcome(parsed[sid], run_id, request, completion.model)
        for sid, c in zip(ids, batch, strict=True)
    }


def _empty(outcome: _Outcome) -> bool:
    """An answer without claims and without skipped ones: the section was left empty."""
    answer = outcome.answer
    return answer is not None and not answer.claims and not answer.problems


def _outcome(parsed: ParsedClaims, run_id: str, request: ChatRequest, model: str) -> _Outcome:
    if parsed.cause is not None:
        return _Outcome(cause=parsed.cause, detail=parsed.detail)
    return _Outcome(
        StoredAnswer(parsed.claims, parsed.problems, run_id, request.prompt_hash(), model)
    )


def _bind(
    chunk: Chunk, spec: ExtractorSpec, answer: StoredAnswer | None
) -> tuple[ExtractedClaim, ...]:
    if answer is None:
        return ()
    return tuple(
        ExtractedClaim(
            chunk.id,
            spec.name,
            c.local_id,
            c.text,
            c.citation,
            c.type,
            run_id=answer.run_id,
            prompt_hash=answer.prompt_hash,
            model=answer.model,
        )
        for c in answer.claims
    )


def _call(
    run_id: str,
    spec: ExtractorSpec,
    batch: tuple[Chunk, ...],
    request: ChatRequest,
    response: dict[str, object] | None,
    error: str | None,
    clock: Callable[[], str],
    cost_usd: float | None = None,
) -> LlmCall:
    return LlmCall(
        run_id=run_id,
        role=ROLE,
        extractor=spec.name,
        chunk_id=batch[0].id,
        model=request.model,
        prompt_hash=request.prompt_hash(),
        request=asdict(request),
        response=response,
        error=error,
        time=clock(),
        chunk_ids=tuple(c.id for c in batch),
        cost_usd=cost_usd,
    )
