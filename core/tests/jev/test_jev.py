"""jev without jev (SPEC §13): the client on a mock transport, JevNli on recorded answers."""

import json
from collections import Counter
from pathlib import Path
from typing import Any

import httpx2
import pytest

from notinspec.claims.store import JsonlCallLog, MemoryCallLog
from notinspec.db import rows
from notinspec.jev import (
    JEV,
    Budget,
    CostCapReached,
    JevAttempt,
    JevClient,
    JevError,
    JevNli,
    JevNliSource,
    LocalNliSource,
    RecordedJev,
    nli_provider,
    nli_source,
)
from notinspec.jev import provider as provider_module
from notinspec.jev.nli import NOT_ANSWERED, QUESTION, V0, scores_of, v0_state
from notinspec.jev.provider import cost_cap
from notinspec.jev.recorded import from_call_log, recording
from notinspec.nli import ARGMAX, STATED, NliScores, NliVersion

FIXTURES = Path(__file__).parent / "fixtures"
JEV_ANSWERED = "typesafe/jev-1.14-20261014"
PAIR = ("The pool keeps idle connections.", "Idle connections are kept by the pool.")


@pytest.fixture(scope="module")
def recorded() -> RecordedJev:
    return RecordedJev.load(FIXTURES / "run015-v0.json")


@pytest.fixture(scope="module")
def run015() -> list[dict[str, str]]:
    pairs: list[dict[str, str]] = json.loads((FIXTURES / "run015-pairs.json").read_bytes())
    return pairs


def _answer(label: str = "entailment", **probabilities: float) -> dict[str, Any]:
    p = {"entailment": 0.0, "neutral": 0.0, "contradiction": 0.0, label: 1.0} | probabilities
    return {"type": "choice", "choice": label, "confidence": 1.0, "probabilities": p}


def _ok(answers: dict[str, Any], cost: str | None = "0.00002") -> httpx2.Response:
    headers = {"x-litellm-response-cost": cost} if cost is not None else {}
    body = {"model": JEV_ANSWERED, "answers": answers, "usage": {"input_tokens": 300}}
    return httpx2.Response(200, json=body, headers=headers)


class Server:
    """Answers with the given responses in turn and keeps every request body."""

    def __init__(self, *responses: httpx2.Response | Exception) -> None:
        self.responses = list(responses)
        self.bodies: list[dict[str, Any]] = []
        self.paths: list[str] = []
        self.auth: list[str | None] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.bodies.append(json.loads(request.content))
        self.paths.append(request.url.path)
        self.auth.append(request.headers.get("authorization"))
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def _client(server: Server, sleeps: list[float] | None = None) -> JevClient:
    return JevClient(
        "sk-test",
        transport=httpx2.MockTransport(server),
        sleep=(sleeps if sleeps is not None else []).append,
    )


def _ask(client: JevClient, budget: Budget | None = None) -> tuple[Any, list[JevAttempt]]:
    attempts: list[JevAttempt] = []
    answer = client.ask(
        v0_state(*PAIR), {QUESTION: V0}, budget=budget or Budget(1.0), on_attempt=attempts.append
    )
    return answer, attempts


# ------------------------------------------------------------------ the client


def test_client_asks_systemone_and_reads_the_cost() -> None:
    server = Server(_ok({QUESTION: _answer()}, cost="0.000025"))
    budget = Budget(1.0)
    answer, attempts = _ask(_client(server), budget)
    assert server.paths == ["/v1/systemone"] and server.auth == ["Bearer sk-test"]
    assert server.bodies == [
        {"model": "jev-openrouter", "state": v0_state(*PAIR), "questions": {"nli": V0}}
    ]
    assert (answer.model, answer.cost_usd) == (JEV_ANSWERED, 0.000025)
    assert answer.answers == {"nli": _answer()}
    assert budget.spent_usd == 0.000025
    (attempt,) = attempts
    assert (attempt.request, attempt.error, attempt.cost_usd) == (server.bodies[0], None, 0.000025)
    assert attempt.response is not None and attempt.response["model"] == JEV_ANSWERED
    assert len(attempt.prompt_hash) == 64


def test_cost_falls_back_to_the_usage_of_the_body() -> None:
    response = httpx2.Response(
        200, json={"model": JEV_ANSWERED, "answers": {"nli": _answer()}, "usage": {"cost": 3e-05}}
    )
    answer, _ = _ask(_client(Server(response)))
    assert answer.cost_usd == 3e-05


@pytest.mark.parametrize("usage", [{"input_tokens": 300}, {"cost": "n/a"}, None])
def test_an_answer_without_a_cost_charges_the_estimate(
    usage: dict[str, Any] | None, caplog: pytest.LogCaptureFixture
) -> None:
    """Review of #141, point 2: the cap must still stop a run when the proxy reports no cost."""
    body: dict[str, Any] = {"model": JEV_ANSWERED, "answers": {QUESTION: _answer()}}
    if usage is not None:
        body["usage"] = usage
    budget = Budget(1.0)
    answer, (attempt,) = _ask(_client(Server(httpx2.Response(200, json=body))), budget)
    assert budget.spent_usd == answer.cost_usd == JEV.unknown_cost_usd == 0.0001
    assert attempt.cost_usd is None and attempt.error is None  # the log keeps what jev said
    assert "without a cost" in caplog.text


def test_a_failed_request_without_a_cost_charges_nothing() -> None:
    budget = Budget(1.0)
    with pytest.raises(JevError):
        _ask(_client(Server(httpx2.Response(401, json={"error": "bad key"}))), budget)
    assert budget.spent_usd == 0.0


def test_a_hanging_proxy_fails_a_stage_within_minutes() -> None:
    """Review of #141, point 5: a median request took 0.3-0.8 s."""
    assert JEV.timeout == 30.0
    assert JEV.timeout * JEV.attempts + sum(2.0**i for i in range(JEV.attempts - 1)) < 4 * 60


def test_only_jev_is_allowed_and_nothing_is_sent_for_another_model() -> None:
    server = Server()
    with pytest.raises(JevError, match="not allowed"):
        _client(server).ask(
            "s", {"q": V0}, budget=Budget(1.0), on_attempt=print, model="claude-opus"
        )
    assert server.bodies == []
    # the chat client's allowlist did not grow: jev has its own
    from notinspec.runner import FIIT

    assert FIIT.allowed_models is not None and "jev-openrouter" not in FIIT.allowed_models


@pytest.mark.parametrize(
    "failure",
    [
        httpx2.Response(
            429, json={"error": {"message": "slow down"}}, headers={"retry-after": "3"}
        ),
        httpx2.Response(503, text="upstream down"),
        httpx2.Response(408, json={"error": {"message": "Timeout"}}),
        httpx2.ConnectError("refused"),
        httpx2.ReadTimeout("no answer"),
    ],
)
def test_transient_failures_are_retried_and_logged(failure: httpx2.Response | Exception) -> None:
    sleeps: list[float] = []
    server = Server(failure, _ok({QUESTION: _answer()}))
    answer, attempts = _ask(_client(server, sleeps))
    assert answer.model == JEV_ANSWERED and len(server.bodies) == 2
    assert [a.error is None for a in attempts] == [False, True]  # the failure is in the log too
    told = isinstance(failure, httpx2.Response) and failure.status_code == 429
    assert sleeps == ([3.0] if told else [1.0])  # Retry-After, else the backoff


def test_a_request_that_fails_for_good_is_an_error_never_a_decision() -> None:
    sleeps: list[float] = []
    server = Server(*[httpx2.Response(502, text="bad gateway")] * JEV.attempts)
    with pytest.raises(JevError, match="no answer after 6 attempt"):
        _ask(_client(server, sleeps))
    assert len(server.bodies) == JEV.attempts
    assert sleeps == [1.0, 2.0, 4.0, 8.0, 16.0]  # backoff, none after the last attempt


def test_a_rejected_request_is_not_retried() -> None:
    server = Server(httpx2.Response(400, json={"error": {"message": "budget_exceeded"}}))
    with pytest.raises(JevError, match="HTTP 400: budget_exceeded"):
        _ask(_client(server))
    assert len(server.bodies) == 1


def test_an_answer_missing_a_question_is_an_error_and_logged_as_one() -> None:
    server = Server(_ok({"other": _answer()}), _ok({QUESTION: _answer()}))
    attempts: list[JevAttempt] = []
    with pytest.raises(JevError, match="did not answer nli"):
        _client(server).ask(
            v0_state(*PAIR), {QUESTION: V0}, budget=Budget(1.0), on_attempt=attempts.append
        )
    (attempt,) = attempts  # not retried
    assert attempt.error == "unusable answer: jev did not answer nli"
    assert attempt.response is not None and len(server.bodies) == 1


def test_the_cost_cap_stops_before_sending() -> None:
    budget = Budget(0.00003)
    server = Server(_ok({QUESTION: _answer()}, cost="0.00002"), _ok({QUESTION: _answer()}))
    _ask(_client(server), budget)
    _ask(_client(server), budget)  # 0.00002 spent: still under the cap
    with pytest.raises(CostCapReached, match="NOTINSPEC_JEV_COST_CAP_USD"):
        _ask(_client(server), budget)
    assert len(server.bodies) == 2


def test_from_env_needs_the_key() -> None:
    with pytest.raises(JevError, match="FIIT_API_KEY"):
        JevClient.from_env(environ={})
    assert JevClient.from_env(environ={"FIIT_API_KEY": " k "}).config == JEV


# ------------------------------------------------------------------ JevNli


def _jev_nli(client: JevClient, calls: MemoryCallLog | None = None) -> JevNli:
    return JevNli(client, run_id="r1", calls=calls or MemoryCallLog(), budget=Budget(1.0))


def test_jev_nli_logs_every_decision_as_an_append_only_call() -> None:
    calls = MemoryCallLog()
    server = Server(httpx2.Response(503), _ok({QUESTION: _answer("neutral")}, cost="0.00001"))
    nli = _jev_nli(_client(server), calls)
    assert (nli.model_id, nli.revision, nli.decision_rule) == (
        "jev-openrouter/nli-v0",  # the question's version is part of the model
        NOT_ANSWERED,
        ARGMAX,
    )
    (scores,) = nli.score([PAIR])
    assert scores == NliScores(0.0, 1.0, 0.0, answered_model=JEV_ANSWERED)
    assert nli.revision == JEV_ANSWERED  # not pinned: the model that answered
    assert NliVersion.of(nli) == NliVersion("jev-openrouter/nli-v0", JEV_ANSWERED, "argmax")
    failed, answered = calls.calls
    assert (failed.role, failed.extractor, failed.chunk_id, failed.run_id) == (
        "decision", "nli", None, "r1",
    )  # fmt: skip
    assert failed.error is not None and failed.response is None
    assert answered.error is None and answered.cost_usd == 0.00001
    assert answered.request == server.bodies[1] and answered.prompt_hash == failed.prompt_hash
    # the row it becomes in llm_call
    row = rows.llm_call(rows.plain(answered), run_id=None)
    assert (row.role, row.actor, row.chunk_key, row.chunk_keys) == ("decision", "nli", None, [])
    assert (row.model, row.answered_model, row.tokens_in) == ("jev-openrouter", JEV_ANSWERED, 300)
    assert str(row.cost_usd) == "0.00001"


@pytest.mark.parametrize(
    ("answers", "reason"),
    [
        ({"other": _answer()}, "did not answer nli"),
        ({QUESTION: _answer() | {"probabilities": {"entailment": "high"}}}, "not numbers"),
        ({QUESTION: {"type": "choice", "choice": "maybe", "probabilities": {}}}, "no label"),
        ({QUESTION: {"type": "choice", "choice": "neutral"}}, "no probabilities"),
    ],
)
def test_an_unreadable_answer_is_logged_with_its_reason(
    answers: dict[str, Any], reason: str, tmp_path: Path
) -> None:
    """Review of #141, point 3: the call is checked before it is logged, so its `llm-calls.jsonl`
    line and `llm_call` row say why the stage stopped. Not retried."""
    server = Server(_ok(answers), _ok({QUESTION: _answer()}))
    log = JsonlCallLog(tmp_path / "llm-calls.jsonl")
    nli = JevNli(_client(server), run_id="r", calls=log, budget=Budget(1.0))
    with pytest.raises(JevError, match=reason):
        nli.score([PAIR])
    (line,) = (json.loads(text) for text in log.path.read_text("utf-8").splitlines())
    assert line["error"].startswith("unusable answer: ") and reason in line["error"]
    assert line["response"]["answers"] == answers  # the raw answer is kept
    assert rows.llm_call(line, run_id=None).error == line["error"]
    assert len(server.bodies) == 1 and nli.revision == NOT_ANSWERED


def test_jev_nli_asks_each_pair_once() -> None:
    other = ("The pool is closed.", "The pool is open.")
    server = Server(*[_ok({QUESTION: _answer()}) for _ in range(2)])
    nli = _jev_nli(_client(server))
    scores = nli.score([PAIR, other, PAIR])
    assert len(scores) == 3 and scores[0] == scores[2]
    assert nli.score([other]) == [scores[1]]  # already answered in this run
    assert sorted(b["state"] for b in server.bodies) == sorted(v0_state(*p) for p in (PAIR, other))


def test_jev_nli_fails_the_stage_when_jev_fails() -> None:
    server = Server(httpx2.Response(401, json={"error": {"message": "bad key"}}))
    with pytest.raises(JevError, match="HTTP 401"):
        _jev_nli(_client(server)).score([PAIR])


def test_a_tie_goes_to_jevs_choice() -> None:
    tie = _answer("neutral", entailment=0.5, neutral=0.5)
    assert scores_of(tie, "m") == NliScores(0.0, 1.0, 0.0, answered_model="m")
    assert scores_of(_answer("entailment", neutral=0.1, entailment=0.9), "m").entailment == 0.9
    with pytest.raises(JevError, match="no label choice"):
        scores_of({"type": "choice", "choice": "maybe", "probabilities": {}}, "m")


def test_recorded_jev_replays_run_015(recorded: RecordedJev, run015: list[dict[str, str]]) -> None:
    """Golden numbers: JevNli on the recorded answers gives run 015's V0 row (its summary.md,
    and run 012's V0): kept = entailment, correct = the human label is entailment."""
    calls = MemoryCallLog()
    nli = JevNli(recorded.client(), run_id="r", calls=calls, budget=Budget(1.0))
    scores = nli.score([(p["premise"], p["hypothesis"]) for p in run015])
    kept: Counter[tuple[str, bool]] = Counter()
    for p, s in zip(run015, scores, strict=True):
        kept[(p["part"], p["gold"] == "entailment")] += nli.decision_rule.decide(s) == "entailment"
    assert (kept[("dev", True)], kept[("dev", False)]) == (42, 8)  # of 47 correct, 66 wrong
    assert (kept[("test", True)], kept[("test", False)]) == (44, 6)  # of 47, 63
    assert kept[("E3", False)] == 1  # of 67 claims with one identifier, number, version changed
    assert nli.revision == JEV_ANSWERED and len(calls.calls) == 285  # 5 pairs are there twice
    assert 0.001 < nli.budget.spent_usd < 0.002


def test_an_unrecorded_question_is_an_error_not_a_guess(recorded: RecordedJev) -> None:
    nli = JevNli(recorded.client(), run_id="r", calls=MemoryCallLog(), budget=Budget(1.0))
    with pytest.raises(LookupError, match="no recorded jev answer"):
        nli.score([("never", "recorded")])


def test_a_call_log_becomes_recordings(tmp_path: Path) -> None:
    """A run on the real jev writes llm-calls.jsonl; its decisions replay as recordings."""
    log = JsonlCallLog(tmp_path / "llm-calls.jsonl")
    live = Server(_ok({QUESTION: _answer("contradiction")}, cost="0.00004"))
    first = JevNli(_client(live), run_id="r", calls=log, budget=Budget(1.0)).score([PAIR])
    entries = from_call_log(log.path, "test run")
    answer = _answer("contradiction")
    assert entries == [recording(v0_state(*PAIR), V0, answer, JEV_ANSWERED, 4e-05, "test run")]
    replayed = JevNli(RecordedJev(entries).client(), run_id="r2", calls=log, budget=Budget(1.0))
    assert replayed.score([PAIR]) == first


# ------------------------------------------------------------------ choosing the NLI


def test_nli_provider_is_jev_unless_set() -> None:
    assert nli_provider({}) == "jev"
    assert nli_provider({"NLI_PROVIDER": " Local "}) == "local"
    with pytest.raises(ValueError, match="jev, local"):
        nli_provider({"NLI_PROVIDER": "deberta"})


def test_cost_cap_from_env() -> None:
    assert cost_cap({}) == 1.0
    assert cost_cap({"NOTINSPEC_JEV_COST_CAP_USD": "0.25"}) == 0.25
    for bad in ("free", "0", "-1"):
        with pytest.raises(ValueError, match="NOTINSPEC_JEV_COST_CAP_USD"):
            cost_cap({"NOTINSPEC_JEV_COST_CAP_USD": bad})


def test_jev_source_has_one_budget_per_run() -> None:
    source = nli_source({"FIIT_API_KEY": "k", "NOTINSPEC_JEV_COST_CAP_USD": "0.5"})
    assert isinstance(source, JevNliSource) and source.provider == "jev"
    a, again, b = (source.for_run(run, MemoryCallLog()) for run in ("a", "a", "b"))
    assert isinstance(a, JevNli) and isinstance(again, JevNli) and isinstance(b, JevNli)
    assert a.budget is again.budget and a.budget is not b.budget and a.budget.cap_usd == 0.5


def test_jev_without_a_key_stops_before_any_run() -> None:
    with pytest.raises(JevError, match="FIIT_API_KEY"):
        nli_source({"NLI_PROVIDER": "jev"})


def test_local_source_loads_the_model_once(monkeypatch: pytest.MonkeyPatch) -> None:
    loaded: list[str] = []

    class Model:
        model_id, revision, decision_rule = "local", "rev", ARGMAX

        def load(self) -> None:
            loaded.append("load")

    monkeypatch.setattr(provider_module, "TransformersNli", Model)
    source = nli_source({"NLI_PROVIDER": "local"})
    assert isinstance(source, LocalNliSource) and source.provider == "local"
    assert source.for_run("a", MemoryCallLog()) is source.for_run("b", MemoryCallLog())
    assert loaded == ["load"]


# ------------------------------------------------------------------ decision rules


@pytest.mark.parametrize(
    ("scores", "argmax", "stated"),
    [
        (NliScores(0.7, 0.3, 0.0), "entailment", "entailment"),
        (NliScores(0.69, 0.31, 0.0), "entailment", "neutral"),
        (NliScores(0.4, 0.4, 0.2), "entailment", "neutral"),  # argmax: a tie, earlier label
        (NliScores(0.1, 0.2, 0.7), "contradiction", "neutral"),
    ],
)
def test_decision_rules(scores: NliScores, argmax: str, stated: str) -> None:
    assert (ARGMAX.decide(scores), STATED.decide(scores)) == (argmax, stated)
    assert scores.label == argmax
    assert (ARGMAX.name, STATED.name) == ("argmax", "stated>=0.7")
