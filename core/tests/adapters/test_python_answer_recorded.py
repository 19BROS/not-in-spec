"""L3 answers → call records on 32 real answers of `qwen/qwen3.8-27b` (Groq), replayed (SPEC §13).

Recorded on 2026-11-28 with `record_l3_answers.py` from hand-written urllib3 tasks (no L3 items
exist yet, SCRUM-27):

- `groq-l3-answers.json`: 12 tasks of `l3-tasks.json`, each in two wordings, 24 answers. qwen
  fenced every one of them, even when told to send bare code;
- `groq-l3-answers-shapes.json`: 8 tasks of `l3-tasks-shapes.json` asking for the shapes still
  missing (no fence, an untagged fence, aliases, partial code, placeholders, prose only, an
  answer cut off at 40 tokens).

Groq sends LF only and qwen never tagged a fence `py`, so those two cases are real answers with
the line ends or the tag changed.
"""

import importlib.util
import json
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from notinspec.adapters.python import (
    AnswerCalls,
    ApiIndex,
    CallRecord,
    hallucinations,
    read_answer,
)
from notinspec.runner import ChatRequest, FakeProvider
from notinspec.tasks.models import ReferenceCall
from notinspec.verify.l3 import evaluate_calls

HERE = Path(__file__).parent
FIXTURES = HERE / "fixtures"
RECORDINGS = {
    "groq-l3-answers.json": "l3-tasks.json",
    "groq-l3-answers-shapes.json": "l3-tasks-shapes.json",
}

P, REQ = "urllib3.PoolManager", "urllib3.PoolManager.request"
R, T, H = "urllib3.util.Retry", "urllib3.util.Timeout", "urllib3.util.make_headers"
POOL, SPOOL = "urllib3.HTTPConnectionPool", "urllib3.HTTPSConnectionPool"

# (task, style) → the documented calls, in order. `invalid-format` answers have none
CALLS: dict[tuple[str, str], tuple[str, ...]] = {
    ("pool-get", "code"): (P, REQ),
    ("pool-get", "session"): (P, REQ, "urllib3.PoolManager.clear"),
    ("request-retries-timeout", "plain"): (R, P, REQ),
    ("request-retries-timeout", "bare"): (P, REQ),
    ("retry-backoff", "code"): (R,),
    ("retry-backoff", "plain"): (R, P, REQ),
    ("timeout-object", "bare"): (P, T, REQ),
    ("timeout-object", "session"): (T, P, REQ),
    ("headers-basic-auth", "code"): (P, H, REQ),
    ("headers-basic-auth", "plain"): (POOL, SPOOL, POOL),
    ("headers-user-agent", "session"): (H,),
    ("headers-user-agent", "bare"): (P, REQ),
    ("top-level-json", "plain"): (P, REQ),
    ("top-level-json", "code"): (P, REQ),
    ("retry-no-redirect", "bare"): (R,),
    ("retry-no-redirect", "session"): (R,),
    ("pool-defaults", "code"): (T, R, P),
    ("pool-defaults", "plain"): (P, REQ, T, P),
    ("disable-retries", "session"): (P, REQ),
    ("disable-retries", "code"): (P, REQ),
    ("retry-timeout-query", "plain"): (R, T, P, REQ),
    ("retry-timeout-query", "bare"): (R, T, P, REQ),
    ("proxy-auth-header", "code"): (H, H),
    ("proxy-auth-header", "session"): (H,),
    ("alias-module", "file"): (P, REQ),
    ("alias-class", "untagged"): (P, REQ),
    ("partial-line", "code"): (),  # `http` is never bound: its type is unknown
    ("skeleton", "code"): (R, P, REQ),
    ("placeholders", "placeholders"): (),
    ("words-only", "words"): (),
    ("cut-off", "code"): (R,),
    ("top-level-timeout", "file"): (T, "urllib3.request"),
}

INVALID = {
    ("placeholders", "placeholders"): "SyntaxError (line 6) in block 1",  # body = json.dumps(<…>)
    ("words-only", "words"): "no Python code",
}

# (task, style) → import paths the docs name only in cross-reference titles (issue #87):
# `documented-alias`, no hallucination. The code works
RETRY = "urllib3.util.retry.Retry"
DOCUMENTED: dict[tuple[str, str], tuple[str, ...]] = {
    ("retry-backoff", "code"): (RETRY,),
    ("retry-no-redirect", "bare"): (RETRY,),
    ("retry-no-redirect", "session"): (RETRY,),
    ("retry-timeout-query", "plain"): (RETRY, "urllib3.util.timeout.Timeout"),
    ("skeleton", "code"): (RETRY,),
    ("cut-off", "code"): (RETRY,),
}

# (task, style) → hallucinations as (kind, detail); every other answer has none
HALLUCINATED: dict[tuple[str, str], tuple[tuple[str, str], ...]] = {
    # urllib3 has no HTTPBasicAuth. `pool.request` is real but undocumented on the pools: it may
    # come from their undocumented base RequestMethods (`INHERITED`, issue #88)
    ("headers-basic-auth", "plain"): (
        ("symbol", "HTTPBasicAuth"),
        ("symbol", "HTTPBasicAuth"),
        ("symbol", "HTTPBasicAuth"),
    ),
    ("proxy-auth-header", "code"): (
        ("parameter", "proxy_authorization"),
        ("parameter", "proxy_authorization"),
        ("parameter", "cache_control"),
    ),
    ("proxy-auth-header", "session"): (("parameter", "cache_control"),),
}

# (task, style) → (call, undocumented bases) of members that may be inherited (issue #88): no
# hallucination. PoolManager has clear(), no close(), but `close` is documented on
# HTTPConnectionPool, which shares the undocumented base RequestMethods, so it may come from there
REQUEST_METHODS = ("RequestMethods",)
INHERITED: dict[tuple[str, str], tuple[tuple[str, tuple[str, ...]], ...]] = {
    ("headers-basic-auth", "plain"): (
        ("pool.request", REQUEST_METHODS),
        ("pool.request", REQUEST_METHODS),
        ("pool.request", REQUEST_METHODS),
    ),
    ("pool-defaults", "plain"): (("http.close", REQUEST_METHODS),),
}

# every shape the adapter must read has at least one real answer
SHAPES: dict[str, tuple[tuple[str, str], ...]] = {
    "python fence": (("pool-get", "code"), ("retry-backoff", "code")),
    "untagged fence": (("alias-class", "untagged"),),
    "no fence": (("top-level-timeout", "file"),),
    "prose around the code": (("retry-backoff", "plain"), ("headers-basic-auth", "plain")),
    ">>> session": (("pool-get", "session"), ("retry-no-redirect", "session")),
    "several blocks": (("headers-basic-auth", "plain"), ("pool-defaults", "plain")),
    "import ... as": (("alias-module", "file"),),
    "from ... import ... as": (("alias-class", "untagged"),),
    "partial code": (("partial-line", "code"),),
    "fence cut off": (("cut-off", "code"),),
    "invalid-format": (("placeholders", "placeholders"), ("words-only", "words")),
}


def _script() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "record_l3_answers", HERE / "record_l3_answers.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _answers() -> dict[tuple[str, str], str]:
    """(task, style) → the answer text, replayed through `FakeProvider` from the tasks file."""
    l3_requests = _script().l3_requests
    answers: dict[tuple[str, str], str] = {}
    for recording, tasks_file in RECORDINGS.items():
        tasks: dict[str, Any] = json.loads((FIXTURES / tasks_file).read_text(encoding="utf-8"))
        keys = [(t["id"], w[0]) for t in tasks["tasks"] for w in t["wordings"]]
        requests: list[ChatRequest] = l3_requests(tasks)
        provider = FakeProvider.load(FIXTURES / recording)
        for key, request in zip(keys, requests, strict=True):
            content = provider.complete(request).content
            assert content is not None
            answers[key] = content
    return answers


ANSWERS = _answers()


def test_every_recorded_answer_is_read() -> None:
    assert len(ANSWERS) == 32
    assert set(ANSWERS) == set(CALLS)


@pytest.mark.parametrize("key", sorted(CALLS))
def test_recorded_answer(key: tuple[str, str], urllib3_api: ApiIndex) -> None:
    answer = read_answer(ANSWERS[key], urllib3_api)
    if key in INVALID:
        assert (answer.status, answer.error) == ("invalid-format", INVALID[key])
    else:
        assert (answer.status, answer.error) == ("ok", None)
    assert tuple(c.symbol for c in answer.calls) == CALLS[key]
    found = tuple((h.kind, h.detail) for h in hallucinations(answer, urllib3_api))
    assert found == HALLUCINATED.get(key, ())
    inherited = tuple((u.symbol, u.bases) for u in answer.unresolved if u.bases)
    assert inherited == INHERITED.get(key, ())
    aliases = tuple(
        i.detail for c in answer.calls for i in c.issues if i.kind == "documented-alias"
    )
    assert aliases == DOCUMENTED.get(key, ())
    assert not any(i.kind == "wrong-module" for c in answer.calls for i in c.issues)


@pytest.mark.parametrize("shape", sorted(SHAPES))
def test_shape_has_a_real_answer(shape: str, urllib3_api: ApiIndex) -> None:
    for key in SHAPES[shape]:
        text, answer = ANSWERS[key], read_answer(ANSWERS[key], urllib3_api)
        match shape:
            case "python fence":
                assert text.lstrip().startswith("```python\n")
            case "untagged fence":
                assert text.lstrip().startswith("```\n")
                assert answer.status == "ok"
            case "no fence":
                assert "```" not in text
                assert answer.status == "ok"
            case "prose around the code":
                assert not text.lstrip().startswith("```")
                assert answer.status == "ok"
            case ">>> session":
                assert ">>> " in text
                assert ">>>" not in answer.code
            case "several blocks":
                assert answer.blocks >= 3
            case "import ... as":
                assert "import urllib3 as u" in text
                assert answer.calls[0].symbol == P
            case "from ... import ... as":
                assert "import PoolManager as PM" in text
                assert answer.calls[0].symbol == P
            case "partial code":
                assert [u.reason for u in answer.unresolved] == ["unknown-type"]
            case "fence cut off":
                assert text.count("```") == 1
                assert answer.status == "ok"
            case "invalid-format":
                assert answer.status == "invalid-format"


@pytest.mark.parametrize("key", sorted(CALLS))
def test_recorded_block_lines(key: tuple[str, str], urllib3_api: ApiIndex) -> None:
    """The blocks cover `code` in order, and every record lies in exactly one block."""
    answer = read_answer(ANSWERS[key], urllib3_api)
    lines = answer.code.count("\n")
    edges = [line for block in answer.block_lines for line in block]
    assert edges == sorted(edges)
    assert all(1 <= first <= last <= lines for first, last in answer.block_lines)
    for record in (*answer.calls, *answer.unresolved):
        end = record.end_line if isinstance(record, CallRecord) else record.line
        assert sum(first <= record.line and end <= last for first, last in answer.block_lines) == 1


def test_alternatives_are_separate_blocks(urllib3_api: ApiIndex) -> None:
    """`headers-basic-auth/plain` gives three alternatives, each with its own pool: the L3
    evaluator credits the required calls only within one block (review of #90)."""
    answer = read_answer(ANSWERS[("headers-basic-auth", "plain")], urllib3_api)
    assert answer.block_lines == ((1, 14), (15, 23), (24, 32))
    assert [(c.symbol, c.line) for c in answer.calls] == [(POOL, 4), (SPOOL, 17), (POOL, 26)]


def _same_records(a: AnswerCalls, b: AnswerCalls) -> bool:
    return (a.status, a.code, a.calls, a.unresolved) == (b.status, b.code, b.calls, b.unresolved)


def test_crlf_and_py_tag_read_the_same(urllib3_api: ApiIndex) -> None:
    for key in (("pool-defaults", "plain"), ("retry-no-redirect", "session")):
        lf = read_answer(ANSWERS[key], urllib3_api)
        crlf = read_answer(ANSWERS[key].replace("\n", "\r\n"), urllib3_api)
        py = read_answer(ANSWERS[key].replace("```python", "```py"), urllib3_api)
        assert _same_records(lf, crlf)
        assert _same_records(lf, py)


def test_inherited_urllib3_members_are_found(urllib3_api: ApiIndex) -> None:
    """Issue #88: the docs say "Bases: HTTPConnectionPool" for HTTPSConnectionPool and
    "Bases: PoolManager" for ProxyManager, and document `urlopen` and `request` only there."""
    code = (
        "import urllib3\n"
        "pool = urllib3.HTTPSConnectionPool('example.com')\n"
        "pool.urlopen('GET', '/')\n"
        "urllib3.ProxyManager('http://proxy:3128').request('GET', 'http://example.com')\n"
    )
    answer = read_answer(code, urllib3_api)
    assert [c.symbol for c in answer.calls] == [
        SPOOL,
        "urllib3.HTTPConnectionPool.urlopen",
        "urllib3.ProxyManager",
        REQ,
    ]
    assert all(c.issues == () for c in answer.calls)
    assert urllib3_api.mro(SPOOL) == (
        SPOOL,
        POOL,
        "urllib3.connectionpool.ConnectionPool",
        "RequestMethods",
        "object",
    )


@pytest.mark.parametrize(
    ("key", "reference", "category"),
    [
        (
            ("retry-backoff", "code"),
            ReferenceCall(
                R,
                (
                    ("total", (3,)),
                    ("backoff_factor", (0.5,)),
                    ("status_forcelist", ((502, 503, 504),)),
                ),
            ),
            "success",
        ),
        (
            ("disable-retries", "session"),
            ReferenceCall(
                REQ,
                (("method", ("GET",)), ("url", ("https://example.com",)), ("retries", (False,))),
            ),
            "wrong-arguments",
        ),
        (("top-level-json", "plain"), ReferenceCall("urllib3.request", ()), "wrong-symbol"),
        (("headers-basic-auth", "plain"), ReferenceCall(H, ()), "hallucinated-api"),
        (("partial-line", "code"), ReferenceCall(REQ, ()), "api-bypass"),
        (("words-only", "words"), ReferenceCall(REQ, ()), "invalid-format"),
    ],
)
def test_recorded_answer_evaluation(key, reference, category, urllib3_api):
    answer = read_answer(ANSWERS[key], urllib3_api)
    grade = evaluate_calls(answer, reference, urllib3_api)
    assert grade.category == category
    assert grade.score == float(category == "success")
