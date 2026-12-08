"""extract_claims on recorded real FIIT answers (conftest.py), and batching, reuse and failures
on scripted answers (built from the request; they only test the mechanics, never a model)."""

import json
import re
import threading
import time
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from notinspec.chunking import Chunk
from notinspec.claims import (
    GEMMA_EXTRACTOR,
    QWEN_EXTRACTOR,
    ExtractorSpec,
    MemoryCallLog,
    MemoryClaimStore,
    extract_claims,
    plan_batches,
)
from notinspec.claims.extract import ERRORS_TO_STOP, reuse_key
from notinspec.claims.prompt import build_request
from notinspec.runner import (
    ChatRequest,
    Completion,
    FakeProvider,
    ModelClient,
    ModelUnavailable,
    ProviderError,
    QuotaExhausted,
    RequestTimeout,
    TransientError,
)

FIXTURES = Path(__file__).parent / "fixtures"
GUIDE_RECORDING = FIXTURES / "fiit-fixturelib-guide.json"  # see conftest.py
URLLIB3_RECORDING = FIXTURES / "fiit-urllib3-demo.json"
# the extractors of the recordings (runs 009-011); gemma is no longer a default
QWEN, GEMMA = QWEN_EXTRACTOR, GEMMA_EXTRACTOR
RECORDED = (QWEN, GEMMA)
SPEC = ExtractorSpec("x", "acme/model")


def _client(provider: object, attempts: int = 1) -> ModelClient:
    return ModelClient(provider, max_attempts=attempts, sleep=lambda _: None)  # type: ignore[arg-type]


def _sections(request: ChatRequest) -> list[tuple[str, str]]:
    """(id, text) of each section of a request."""
    found = re.findall(r'<section id="(s\d+)" location="[^"]*">\n(.*?)\n</section>',
                       request.messages[1].content, re.S)  # fmt: skip
    return [(sid, text) for sid, text in found]


def _claims_of(text: str) -> list[dict[str, str]]:
    """One claim per chunk, citing its last line."""
    line = [ln for ln in text.splitlines() if ln.strip()][-1]
    return [{"claim": f"Says {line}", "citation": line, "type": "fact"}]


class Scripted:
    """Answers from the request: `answer(sections)` → the `sections` list (default: one claim
    each), or `finish` "length" for requests with more sections than `fits`."""

    def __init__(
        self,
        answer: Callable[[list[tuple[str, str]]], list[Any]] | None = None,
        *,
        fits: int | None = None,
        delay: float = 0.0,
    ) -> None:
        self.answer = answer or (lambda ss: [{"id": s, "claims": _claims_of(t)} for s, t in ss])
        self.fits = fits
        self.delay = delay
        self.requests: list[list[str]] = []  # each request's section texts
        self._lock = threading.Lock()

    def complete(self, request: ChatRequest) -> Completion:
        sections = _sections(request)
        with self._lock:
            self.requests.append([t for _, t in sections])
        if self.delay:
            time.sleep(self.delay)
        content = json.dumps({"sections": self.answer(sections)})
        finish = "length" if self.fits is not None and len(sections) > self.fits else "stop"
        return Completion(content, None, finish, request.model, {"model": request.model})


# --- recorded answers ---------------------------------------------------------------------


def test_recorded_guide_is_two_requests_per_extractor(guide_chunks: list[Chunk]) -> None:
    fake = FakeProvider.load(GUIDE_RECORDING)
    log = MemoryCallLog()
    results = [extract_claims(guide_chunks, s, _client(fake), "r", log) for s in (QWEN, GEMMA)]
    for result in results:
        assert (result.asked, result.requests, result.reused) == (8, 2, 0)
        assert not result.failures and not result.problems
    assert [len(r.claims) for r in results] == [15, 15]
    limit = next(c for c in results[0].claims if "100" in c.text)
    assert "At most `100` connections." in limit.citation
    assert limit.extractor == "qwen3.8-flash-next" and limit.local_id == "#1"
    assert {c.chunk_id for r in results for c in r.claims} == {c.id for c in guide_chunks}
    ids = tuple(c.id for c in guide_chunks)
    assert sorted(c.chunk_ids for c in log.calls) == sorted([ids[:4], ids[4:]] * 2)
    assert all(c.chunk_id == c.chunk_ids[0] for c in log.calls)
    assert all(c.response is not None and c.error is None for c in log.calls)


def test_recorded_urllib3_chunks(
    fiit_chunks: list[Chunk], golden: Callable[[str, object], None]
) -> None:
    """Docstrings and a guide section of urllib3; `Retry` answered whole in a batch."""
    fake = FakeProvider.load(URLLIB3_RECORDING)
    results = [
        extract_claims(fiit_chunks, s, _client(fake), "r", MemoryCallLog()) for s in RECORDED
    ]
    assert not any(r.failures or r.problems for r in results)
    assert [r.requests for r in results] == [2, 2]  # one per page
    retry = fiit_chunks[-1]
    assert retry.breadcrumb == "urllib3 > Utilities > Retry"
    per_chunk = [Counter(c.chunk_id for c in r.claims) for r in results]
    assert [c[retry.id] for c in per_chunk] == [79, 57]  # Groq's qwen stopped at 2048 tokens
    assert [sum(c.values()) for c in per_chunk] == [97, 71]
    assert any("retry_after_max" in c.text for c in results[0].claims)
    golden("urllib3-demo-claims", [c for r in results for c in r.claims])


def test_claims_point_at_their_call(guide_chunks: list[Chunk]) -> None:
    log = MemoryCallLog()
    result = extract_claims(
        guide_chunks, QWEN, _client(FakeProvider.load(GUIDE_RECORDING)), "r", log
    )
    calls = {(c.run_id, c.prompt_hash): c for c in log.calls}
    for claim in result.claims:
        call = calls[(claim.run_id, claim.prompt_hash)]
        assert claim.chunk_id in call.chunk_ids
        assert call.response is not None and claim.model == call.response["model"]


# --- batches ------------------------------------------------------------------------------


def _chunk(guide: Chunk, n: int, tokens: int, source: str = "a") -> Chunk:
    # IDs sort the other way than the lines, so a test sees which of them orders the chunks
    return replace(
        guide, id=f"{source}{9 - n}", source=source, tokens=tokens,
        content_hash=f"h{source}{n}", text=f"## Part {n}\n\nLine {source}{n}.",
        start_line=10 * n + 1, end_line=10 * n + 9,
    )  # fmt: skip


def test_batches_pack_consecutive_chunks_of_one_page(guide_chunks: list[Chunk]) -> None:
    g = guide_chunks[0]
    a = [_chunk(g, i, t) for i, t in enumerate((600, 900, 600, 2000, 100, 100))]
    b = [_chunk(g, i, 50, "b") for i in range(3)]
    batches = plan_batches([a[0], b[0], a[1], a[2], b[1], a[3], a[4], b[2], a[5]], budget=2000)
    assert [[c.id for c in batch] for batch in batches] == [
        ["a9", "a8"],  # 600 + 900; the next one would pass 2000
        ["a7"],  # before a chunk that has to go alone
        ["a6"],  # 2000 tokens: alone
        ["a5", "a4"],
        ["b9", "b8", "b7"],  # pages in first-seen order
    ]


def test_batches_follow_the_docs_not_the_input_order(guide_chunks: list[Chunk]) -> None:
    """The same chunks make the same requests (and prompt hashes) in any input order."""
    chunks = [_chunk(guide_chunks[0], i, 100) for i in range(6)]
    in_order = plan_batches(chunks)
    assert [[c.start_line for c in b] for b in in_order] == [[1, 11, 21, 31], [41, 51]]
    for shuffled in (chunks[::-1], [*chunks[3:], *chunks[:3]]):
        assert plan_batches(shuffled) == in_order
    hashes = {build_request(b, SPEC).prompt_hash() for b in plan_batches(chunks[::-1])}
    assert hashes == {build_request(b, SPEC).prompt_hash() for b in in_order}


def test_batches_have_at_most_max_sections(guide_chunks: list[Chunk]) -> None:
    chunks = [_chunk(guide_chunks[0], i, 10) for i in range(7)]
    assert [len(b) for b in plan_batches(chunks, max_sections=3)] == [3, 3, 1]


def test_one_answer_is_split_by_section(guide_chunks: list[Chunk]) -> None:
    provider = Scripted()
    result = extract_claims(guide_chunks, SPEC, _client(provider), "r", MemoryCallLog())
    assert [len(r) for r in provider.requests] == [4, 4] and result.requests == 2  # MAX_SECTIONS
    assert [c.chunk_id for c in result.claims] == [c.id for c in guide_chunks]
    for claim, chunk in zip(result.claims, guide_chunks, strict=True):
        assert claim.citation in chunk.text and claim.local_id == "#1"


def test_a_section_with_no_claims_is_a_result_not_a_failure(guide_chunks: list[Chunk]) -> None:
    provider = Scripted(lambda ss: [{"id": s, "claims": []} for s, _ in ss])
    store = MemoryClaimStore()
    chunk = guide_chunks[0]
    result = extract_claims([chunk], SPEC, _client(provider), "r", MemoryCallLog(), store=store)
    assert result.claims == () and result.failures == () and len(provider.requests) == 1
    stored = store.get(reuse_key(chunk, SPEC))
    assert stored is not None and stored.claims == ()  # asked alone: a real "no claims"


def test_an_empty_section_of_a_batch_is_asked_again_alone(guide_chunks: list[Chunk]) -> None:
    # the model leaves the second section empty in the batch, answers it alone
    second = guide_chunks[1].text.strip()

    def answer(sections: list[tuple[str, str]]) -> list[Any]:
        batch = len(sections) > 1
        return [
            {"id": s, "claims": [] if batch and t == second else _claims_of(t)} for s, t in sections
        ]

    provider = Scripted(answer)
    result = extract_claims(guide_chunks[:4], SPEC, _client(provider), "r", MemoryCallLog())
    assert [len(r) for r in provider.requests] == [4, 1] and provider.requests[1] == [second]
    assert [c.chunk_id for c in result.claims] == [c.id for c in guide_chunks[:4]]
    assert result.requests == 2 and result.failures == ()


def test_an_empty_section_is_not_stored_when_the_run_stops_before_asking_it_alone(
    guide_chunks: list[Chunk],
) -> None:
    # the batch leaves the first two sections empty; asking the first alone hits the quota
    chunks = guide_chunks[:4]
    empty = {c.text.strip() for c in chunks[:2]}

    class Provider(Scripted):
        def complete(self, request: ChatRequest) -> Completion:
            if len(_sections(request)) == 1:
                with self._lock:
                    self.requests.append([t for _, t in _sections(request)])
                raise QuotaExhausted("budget")
            return super().complete(request)

    provider = Provider(
        lambda ss: [{"id": s, "claims": [] if t in empty else _claims_of(t)} for s, t in ss]
    )
    store = MemoryClaimStore()
    result = extract_claims(chunks, SPEC, _client(provider), "r", MemoryCallLog(), store=store)
    assert [len(r) for r in provider.requests] == [4, 1]  # the second is not asked alone
    assert result.stopped == "quota-exhausted"
    assert [(f.chunk_id, f.cause, f.detail) for f in result.failures] == [
        (chunks[0].id, "quota-exhausted", "budget"),
        (chunks[1].id, "quota-exhausted", "not asked alone"),
    ]
    # neither empty answer is stored, so the next run asks both again; the others are kept
    assert [store.get(reuse_key(c, SPEC)) is None for c in chunks] == [True, True, False, False]
    again = extract_claims(chunks, SPEC, _client(Scripted()), "r2", MemoryCallLog(), store=store)
    assert (again.reused, again.asked, len(again.claims)) == (2, 2, 4)


def test_a_section_missing_from_the_answer_is_asked_alone_and_fails_if_still_missing(
    guide_chunks: list[Chunk],
) -> None:
    # the model never answers the third section, alone or not
    third = guide_chunks[2].text.strip()

    def answer(sections: list[tuple[str, str]]) -> list[Any]:
        return [{"id": s, "claims": _claims_of(t)} for s, t in sections if t != third]

    provider = Scripted(answer)
    log = MemoryCallLog()
    store = MemoryClaimStore()
    chunks = guide_chunks[:4]
    result = extract_claims(chunks, SPEC, _client(provider), "r", log, store=store)
    assert [len(r) for r in provider.requests] == [4, 1]
    assert [(f.chunk_id, f.cause, f.detail) for f in result.failures] == [
        (chunks[2].id, "malformed-output", "missing from the answer")
    ]
    assert len(result.claims) == 3 and chunks[2].id not in {c.chunk_id for c in result.claims}
    assert store.get(reuse_key(chunks[2], SPEC)) is None  # asked again next run
    assert result.asked == 4 and result.requests == 2 and len(log.calls) == 2


def test_a_bad_section_id_skips_its_claims_with_a_problem(guide_chunks: list[Chunk]) -> None:
    def answer(sections: list[tuple[str, str]]) -> list[Any]:
        out = [{"id": s, "claims": _claims_of(t)} for s, t in sections]
        return [*out, {"id": "s99", "claims": _claims_of("Not a section.")}]

    chunks = guide_chunks[:4]
    result = extract_claims(chunks, SPEC, _client(Scripted(answer)), "r", MemoryCallLog())
    assert result.failures == () and len(result.claims) == 4
    assert [(p.chunk_id, p.detail) for p in result.problems] == [
        (guide_chunks[0].id, "section 's99' is not in the request: 1 claims skipped")
    ]


def test_a_cut_off_batch_is_asked_again_chunk_by_chunk(guide_chunks: list[Chunk]) -> None:
    provider = Scripted(fits=1)  # cut off whenever a request has more than one section
    result = extract_claims(guide_chunks, SPEC, _client(provider), "r", MemoryCallLog())
    assert [len(r) for r in provider.requests] == ([4] + [1] * 4) * 2
    assert result.failures == () and len(result.claims) == 8
    assert result.requests == 10 and result.asked == 8


def test_a_chunk_that_is_cut_off_alone_fails(guide_chunks: list[Chunk]) -> None:
    provider = Scripted(fits=0)
    result = extract_claims(guide_chunks[:2], SPEC, _client(provider), "r", MemoryCallLog())
    assert [f.cause for f in result.failures] == ["truncated", "truncated"]


def test_workers_change_nothing_but_the_time(guide_chunks: list[Chunk]) -> None:
    chunks = [replace(c, source=f"page{i}") for i, c in enumerate(guide_chunks)]  # 8 requests
    one = extract_claims(chunks, SPEC, _client(Scripted()), "r", MemoryCallLog())
    provider = Scripted(delay=0.05)
    log = MemoryCallLog()
    started = time.perf_counter()
    many = extract_claims(chunks, SPEC, _client(provider), "r", log, workers=4)
    assert time.perf_counter() - started < 8 * 0.05
    assert many.claims == one.claims and many.requests == 8 and len(log.calls) == 8


# --- reuse --------------------------------------------------------------------------------


def test_reuse_asks_nothing(guide_chunks: list[Chunk]) -> None:
    store = MemoryClaimStore()
    fake = FakeProvider.load(GUIDE_RECORDING)
    first = extract_claims(guide_chunks, QWEN, _client(fake), "r1", MemoryCallLog(), store=store)
    log = MemoryCallLog()
    second = extract_claims(
        guide_chunks, QWEN, _client(_Raising(ProviderError("no"))), "r2", log, store=store
    )
    assert (second.asked, second.reused, second.requests) == (0, 8, 0)
    assert second.claims == first.claims
    assert {c.run_id for c in second.claims} == {"r1"}  # the original call, not this run
    assert log.calls == []


def test_a_changed_chunk_is_asked_again_alone(guide_chunks: list[Chunk]) -> None:
    store = MemoryClaimStore()
    extract_claims(guide_chunks, SPEC, _client(Scripted()), "r1", MemoryCallLog(), store=store)
    edited = list(guide_chunks)
    edited[3] = replace(edited[3], content_hash="edited", text=edited[3].text + "\n\nNew line.")
    provider = Scripted()
    again = extract_claims(edited, SPEC, _client(provider), "r2", MemoryCallLog(), store=store)
    assert provider.requests == [[edited[3].text.strip()]]
    assert (again.asked, again.reused) == (1, 7)
    assert [c.chunk_id for c in again.claims] == [c.id for c in guide_chunks]
    assert {c.run_id for c in again.claims if c.chunk_id == edited[3].id} == {"r2"}


def test_problems_are_reused_with_the_claims(guide_chunks: list[Chunk]) -> None:
    store = MemoryClaimStore()
    extract_claims(
        guide_chunks, QWEN, _client(FakeProvider.load(GUIDE_RECORDING)), "r", MemoryCallLog(),
        store=store,
    )  # fmt: skip
    chunk = guide_chunks[0]
    stored = store.get(reuse_key(chunk, QWEN))
    assert stored is not None
    store.put(reuse_key(chunk, QWEN), replace(stored, problems=("claim 3: unknown type 'x'",)))
    result = extract_claims(
        guide_chunks, QWEN, _client(_Raising(ProviderError("x"))), "r2", MemoryCallLog(),
        store=store,
    )  # fmt: skip
    assert result.reused == 8
    assert [(p.chunk_id, p.detail) for p in result.problems] == [
        (chunk.id, "claim 3: unknown type 'x'")
    ]


def test_no_reuse_asks_again_and_replaces(guide_chunks: list[Chunk]) -> None:
    store = MemoryClaimStore()
    fake = FakeProvider.load(GUIDE_RECORDING)
    extract_claims(guide_chunks, QWEN, _client(fake), "r1", MemoryCallLog(), store=store)
    again = extract_claims(
        guide_chunks, QWEN, _client(fake), "r2", MemoryCallLog(), store=store, reuse=False
    )
    assert (again.asked, again.reused) == (8, 0)
    later = extract_claims(
        guide_chunks, QWEN, _client(_Raising(ProviderError("x"))), "r3", MemoryCallLog(),
        store=store,
    )  # fmt: skip
    assert later.reused == 8 and {c.run_id for c in later.claims} == {"r2"}


def test_reuse_needs_the_same_breadcrumb(guide_chunks: list[Chunk]) -> None:
    store = MemoryClaimStore()
    extract_claims(
        guide_chunks, QWEN, _client(FakeProvider.load(GUIDE_RECORDING)), "r", MemoryCallLog(),
        store=store,
    )  # fmt: skip
    moved = [
        replace(c, breadcrumb=c.breadcrumb.replace("User Guide", "Guide")) for c in guide_chunks
    ]
    result = extract_claims(
        moved, QWEN, _client(_Raising(ProviderError("x"))), "r", MemoryCallLog(), store=store
    )
    assert result.reused == 0 and len(result.failures) == 8


def test_same_chunk_twice_is_asked_once(guide_chunks: list[Chunk]) -> None:
    chunk = next(c for c in guide_chunks if "100" in c.text)
    twin = replace(chunk, id="0123456789abcdef")
    provider = Scripted()
    result = extract_claims([chunk, twin], SPEC, _client(provider), "r", MemoryCallLog())
    assert provider.requests == [[chunk.text.strip()]] and result.asked == 1
    assert [c.chunk_id for c in result.claims] == [chunk.id, twin.id]


def test_chunks_without_prose_are_not_sent(guide_chunks: list[Chunk]) -> None:
    code_only = replace(
        guide_chunks[0], blocks=tuple(b for b in guide_chunks[0].blocks if b.kind == "heading")
    )
    provider = _Raising(ProviderError("must not be called"))
    result = extract_claims([code_only], QWEN, _client(provider), "r", MemoryCallLog())
    assert (result.without_prose, provider.calls) == (1, 0)


def test_on_chunk_gets_stored_and_new_claims(guide_chunks: list[Chunk]) -> None:
    store = MemoryClaimStore()
    extract_claims(guide_chunks[:3], SPEC, _client(Scripted()), "r1", MemoryCallLog(), store=store)
    seen: list[str] = []
    result = extract_claims(
        guide_chunks, SPEC, _client(Scripted()), "r2", MemoryCallLog(), store=store,
        on_chunk=lambda chunk, claims: seen.extend(c.chunk_id for c in claims),
    )  # fmt: skip
    assert seen == [c.chunk_id for c in result.claims]  # stored first, then in answer order


# --- provider failures --------------------------------------------------------------------


class _Raising:
    def __init__(self, error: Exception) -> None:
        self.error = error
        self.calls = 0

    def complete(self, request: ChatRequest) -> Completion:
        self.calls += 1
        raise self.error


def _alone(chunks: Sequence[Chunk], spec: ExtractorSpec = SPEC, **kw: Any) -> Any:
    """extract_claims with one chunk per request."""
    return extract_claims(chunks, spec, batch_tokens=1, **kw)


@pytest.mark.parametrize(
    ("error", "cause"),
    [
        (QuotaExhausted("budget"), "quota-exhausted"),
        (ModelUnavailable("gone"), "model-unavailable"),
    ],
)
def test_stop_leaves_the_rest_unasked(
    guide_chunks: list[Chunk], error: Exception, cause: str
) -> None:
    provider = _Raising(error)
    log = MemoryCallLog()
    result = _alone(guide_chunks, client=_client(provider), run_id="r", calls=log)
    assert result.stopped == cause
    assert provider.calls == 1 and result.asked == 1
    assert [f.cause for f in result.failures] == [cause] * 8
    assert [f.detail for f in result.failures[1:]] == ["not asked"] * 7
    assert len(log.calls) == 1 and log.calls[0].response is None
    assert log.calls[0].error is not None and type(error).__name__ in log.calls[0].error


def test_a_stop_fails_the_whole_batch(guide_chunks: list[Chunk]) -> None:
    result = extract_claims(
        guide_chunks, SPEC, _client(_Raising(QuotaExhausted("budget"))), "r", MemoryCallLog()
    )
    assert result.requests == 1 and result.asked == 4
    assert [f.detail for f in result.failures] == ["budget"] * 4 + ["not asked"] * 4


class _TimesOut:
    """Scripted answers, except for requests with the chunks given: those time out every time
    (or raise `error`)."""

    def __init__(self, chunks: Sequence[Chunk], error: ProviderError | None = None) -> None:
        self.scripted = Scripted()
        self.hanging = {c.text.strip() for c in chunks}
        self.error = error or RequestTimeout("no answer within 900s")
        self.calls = 0

    def complete(self, request: ChatRequest) -> Completion:
        self.calls += 1
        if any(t in self.hanging for _, t in _sections(request)):
            raise self.error
        return self.scripted.complete(request)


def test_one_request_that_times_out_does_not_stop_the_extractor(
    guide_chunks: list[Chunk],
) -> None:
    # chunks 2 and 5 time out, but never two in a row: each fails, the run goes on
    provider = _TimesOut([guide_chunks[1], guide_chunks[4]])
    result = _alone(guide_chunks, client=_client(provider, 5), run_id="r", calls=MemoryCallLog())
    assert result.stopped is None and result.asked == 8
    assert provider.calls == 10  # each hanging chunk: one retry
    assert [(f.chunk_id, f.cause) for f in result.failures] == [
        (guide_chunks[1].id, "timed-out"),
        (guide_chunks[4].id, "timed-out"),
    ]


def test_two_requests_in_a_row_timing_out_stop_and_a_later_run_continues(
    guide_chunks: list[Chunk],
) -> None:
    store = MemoryClaimStore()
    provider = _TimesOut(guide_chunks[3:])  # a stuck server after 3 answers
    first = _alone(
        guide_chunks, client=_client(provider, 5), run_id="r1", calls=MemoryCallLog(), store=store
    )
    # chunks 4 and 5 timed out twice each, the other 3 were not asked
    assert first.stopped == "timed-out" and provider.calls == 7 and first.asked == 5
    assert [f.cause for f in first.failures] == ["timed-out"] * 5
    assert [f.detail for f in first.failures[2:]] == ["not asked"] * 3

    again = extract_claims(
        guide_chunks, SPEC, _client(Scripted()), "r2", MemoryCallLog(), store=store
    )
    assert again.stopped is None and again.reused == 3 and again.asked == 5
    assert again.failures == () and again.requests == 2  # the 5 left: 4 + 1


def test_provider_error_fails_its_batch_and_goes_on(guide_chunks: list[Chunk]) -> None:
    # two in a row, then an answer: not enough to stop
    bad = [guide_chunks[1], guide_chunks[2], guide_chunks[4], guide_chunks[5]]
    provider = _TimesOut(bad, ProviderError("HTTP 400: bad"))
    result = _alone(guide_chunks, client=_client(provider), run_id="r", calls=MemoryCallLog())
    assert result.stopped is None and result.asked == 8
    assert provider.calls == 8  # a provider error is not asked again chunk by chunk
    assert [(f.chunk_id, f.cause) for f in result.failures] == [
        (c.id, "provider-error") for c in bad
    ]


def test_provider_errors_in_a_row_stop_and_a_later_run_continues(
    guide_chunks: list[Chunk],
) -> None:
    """#164: the FIIT proxy answered 503 to every request; each costs the client's retries."""
    assert ERRORS_TO_STOP == 3
    store = MemoryClaimStore()
    provider = _TimesOut(guide_chunks[2:], TransientError("HTTP 503: no_db_connection"))
    first = _alone(
        guide_chunks, client=_client(provider, 2), run_id="r1", calls=MemoryCallLog(), store=store
    )
    # chunks 3-5 failed after 2 attempts each, the other 3 were not asked
    assert first.stopped == "provider-error" and first.asked == 5 and provider.calls == 2 + 3 * 2
    assert [f.cause for f in first.failures] == ["provider-error"] * 6
    assert [f.detail for f in first.failures[3:]] == ["not asked"] * 3

    again = extract_claims(
        guide_chunks, SPEC, _client(Scripted()), "r2", MemoryCallLog(), store=store
    )
    assert again.stopped is None and again.reused == 2 and again.failures == ()


def test_a_timeout_does_not_reset_the_provider_errors_in_a_row(guide_chunks: list[Chunk]) -> None:
    class Flaky:
        calls = 0

        def complete(self, request: ChatRequest) -> Completion:
            self.calls += 1
            if self.calls in (1, 3):
                raise RequestTimeout("slow")
            raise ProviderError("HTTP 400: bad")

    result = _alone(guide_chunks, client=_client(Flaky()), run_id="r", calls=MemoryCallLog())
    # timeout, error, timeout, error, error: the third error (timeouts aside) stops it
    assert result.stopped == "provider-error" and result.asked == 5


def test_cancel_leaves_the_batches_not_started_unasked(guide_chunks: list[Chunk]) -> None:
    cancel = threading.Event()
    cancel.set()
    provider = Scripted()
    result = _alone(
        guide_chunks, client=_client(provider), run_id="r", calls=MemoryCallLog(), cancel=cancel
    )
    assert provider.requests == [] and {f.detail for f in result.failures} == {"not asked"}


class _FirstFails:
    """Scripted answers; the first request raises a bug (not a ProviderError) once `in_flight`
    requests have started, so the others are in flight when it fails."""

    def __init__(self, in_flight: int) -> None:
        self.scripted = Scripted()
        self.started = threading.Barrier(in_flight, timeout=5)
        self.in_flight = in_flight
        self.calls = 0
        self._lock = threading.Lock()

    def complete(self, request: ChatRequest) -> Completion:
        with self._lock:
            self.calls += 1
            n = self.calls
        if n <= self.in_flight:
            self.started.wait()
        if n == 1:
            raise RuntimeError("bug in a provider")
        time.sleep(0.05)  # the failure is seen before these finish
        return self.scripted.complete(request)


def _pages(guide: Chunk, n: int) -> list[Chunk]:
    """`n` chunks on `n` pages: one request each."""
    return [
        replace(guide, id=f"c{i}", source=f"p{i}", breadcrumb=f"Page {i}", content_hash=f"h{i}")
        for i in range(n)
    ]


@pytest.mark.parametrize("workers", [1, 4])
def test_an_exception_stops_the_batches_not_started(
    guide_chunks: list[Chunk], workers: int
) -> None:
    provider = _FirstFails(in_flight=workers)
    log = MemoryCallLog()
    with pytest.raises(RuntimeError, match="bug in a provider"):
        extract_claims(
            _pages(guide_chunks[0], 16), SPEC, _client(provider), "r", log, workers=workers
        )
    # only the requests already in flight were sent, not 16
    assert provider.calls == workers
    assert len(log.calls) == workers - 1  # the bug raised before its call was logged


def test_cancel_skips_asking_a_cut_off_batch_again(guide_chunks: list[Chunk]) -> None:
    cancel = threading.Event()

    class CutOffThenCancel(Scripted):
        def complete(self, request: ChatRequest) -> Completion:
            cancel.set()  # the caller gives up while this request is in flight
            return super().complete(request)

    provider = CutOffThenCancel(fits=1)
    result = extract_claims(
        guide_chunks[:4], SPEC, _client(provider), "r", MemoryCallLog(), cancel=cancel
    )
    assert len(provider.requests) == 1  # not again chunk by chunk
    assert [f.cause for f in result.failures] == ["truncated"] * 4


def test_calls_carry_what_the_provider_charged(guide_chunks: list[Chunk]) -> None:
    """The FIIT proxy's price reaches `llm_call.cost_usd`, so the run's cost includes Luna."""

    class Priced(Scripted):
        def complete(self, request: ChatRequest) -> Completion:
            return replace(super().complete(request), cost_usd=0.0004)

    log, client = MemoryCallLog(), _client(Priced())
    extract_claims(guide_chunks[:2], SPEC, client, "r", log)
    assert log.calls and all(c.cost_usd == 0.0004 for c in log.calls)
    asked = len(log.calls)
    # the same requests again in this run: answered from the cache, charged once
    extract_claims(guide_chunks[:2], SPEC, client, "r", log)
    assert [c.cost_usd for c in log.calls[asked:]] == [0.0] * asked
