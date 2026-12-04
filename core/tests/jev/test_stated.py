"""`JevStated` without jev (SPEC §13): grounding's `stated` question on a mock transport and on
recorded answers (SCRUM-102)."""

import json
from collections import Counter
from pathlib import Path
from typing import Any

import httpx2
import pytest

from notinspec.claims.store import MemoryCallLog
from notinspec.jev import (
    Budget,
    JevClient,
    JevError,
    JevNli,
    JevNliSource,
    JevStated,
    LocalNliSource,
    RecordedJev,
)
from notinspec.jev.stated import STATED_QUESTION, stated_scores, stated_state
from notinspec.nli import ARGMAX, STATED, NliScores, NliVersion, SectionNli

FIXTURES = Path(__file__).parent / "fixtures"
JEV_ANSWERED = "typesafe/jev-1.14-20261014"
SECTION = "hydra-zen > Configs Are Code: Threat Model"  # a heading with ": "
EXCERPT = "Configs can run arbitrary code."
CLAIM = "A config can run arbitrary code."


class Server:
    def __init__(self, *answers: dict[str, Any]) -> None:
        self.answers = list(answers)
        self.bodies: list[dict[str, Any]] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.bodies.append(json.loads(request.content))
        body = {"model": JEV_ANSWERED, "answers": {"stated": self.answers.pop(0)}}
        return httpx2.Response(200, json=body, headers={"x-litellm-response-cost": "0.00002"})


def _stated(server: Server, calls: MemoryCallLog | None = None) -> JevStated:
    client = JevClient("k", transport=httpx2.MockTransport(server), sleep=lambda _: None)
    return JevStated(client, run_id="r1", calls=calls or MemoryCallLog(), budget=Budget(1.0))


def test_the_request_is_run_016_form_b() -> None:
    calls = MemoryCallLog()
    server = Server({"type": "noul", "noul": 0.82})
    nli = _stated(server, calls)
    assert isinstance(nli, SectionNli)
    assert (nli.model_id, nli.decision_rule) == ("jev-openrouter/stated-v1", STATED)
    (scores,) = nli.score_sections([(SECTION, EXCERPT, CLAIM)])
    assert scores == NliScores(0.82, 1.0 - 0.82, 0.0, answered_model=JEV_ANSWERED)
    assert NliVersion.of(nli) == NliVersion("jev-openrouter/stated-v1", JEV_ANSWERED, "stated>=0.7")
    assert server.bodies == [
        {
            "model": "jev-openrouter",
            "state": {
                "project": "hydra-zen",
                "docs_section": SECTION,
                "docs_excerpt": EXCERPT,
                "claim": CLAIM,
            },
            "questions": {"stated": STATED_QUESTION},
        }
    ]
    (call,) = calls.calls
    assert (call.role, call.extractor, call.model, call.cost_usd) == (
        "decision", "stated", "jev-openrouter", 0.00002,
    )  # fmt: skip


def test_the_question_is_the_annotation_guideline_word_for_word() -> None:
    assert STATED_QUESTION == {
        "type": "noul",
        "instructions": "Does `docs_excerpt` state `claim`?",
        "criteria": {
            "true": "`docs_excerpt` states the claim, or the claim follows directly from "
            "`docs_excerpt`. A faithful paraphrase counts.",
            "false": "`docs_excerpt` does not state the claim: it may well be true but is not "
            "written there, it appears only in a code example, or the claim generalises, "
            "strengthens or weakens what `docs_excerpt` says, or drops a qualifier (can, by "
            "default, only, up to), a number or a unit.",
        },
    }


def test_the_premise_text_splits_at_the_first_colon() -> None:
    """`score` is for callers that only have the premise text; a heading with ": " then puts
    its tail into the excerpt, which `score_sections` avoids."""
    server = Server({"noul": 0.9}, {"noul": 0.1})
    nli = _stated(server)
    nli.score([("urllib3 > Retry > total: Retries in total.", CLAIM)])
    nli.score([(f"{SECTION}: {EXCERPT}", CLAIM)])
    states = [b["state"] for b in server.bodies]
    assert (states[0]["docs_section"], states[0]["docs_excerpt"]) == (
        "urllib3 > Retry > total", "Retries in total.",
    )  # fmt: skip
    assert states[1]["docs_section"] == "hydra-zen > Configs Are Code"


@pytest.mark.parametrize("answer", [{}, {"noul": "high"}, {"noul": True}, {"noul": 1.2}])
def test_an_answer_without_a_probability_is_an_error(answer: dict[str, Any]) -> None:
    with pytest.raises(JevError, match="no probability"):
        stated_scores(answer, JEV_ANSWERED)


def test_an_unreadable_answer_is_logged_with_its_reason() -> None:
    calls = MemoryCallLog()
    with pytest.raises(JevError, match="no probability"):
        _stated(Server({"noul": "high"}), calls).score_sections([(SECTION, EXCERPT, CLAIM)])
    (call,) = calls.calls  # not retried
    assert call.error is not None and "no probability" in call.error


def test_the_rule_keeps_from_0_7() -> None:
    assert STATED.decide(stated_scores({"noul": 0.7}, "m")) == "entailment"
    assert STATED.decide(stated_scores({"noul": 0.69}, "m")) == "neutral"


def test_grounding_and_the_other_stages_share_a_runs_budget() -> None:
    source = JevNliSource(JevClient("k"), cost_cap_usd=0.5)
    stated, v0 = source.stated_for_run("a", MemoryCallLog()), source.for_run("a", MemoryCallLog())
    assert isinstance(stated, JevStated) and isinstance(v0, JevNli)
    assert not isinstance(v0, JevStated) and stated.budget is v0.budget

    class Local:
        model_id, revision, decision_rule = "local", "rev", ARGMAX

    local = LocalNliSource(Local())  # type: ignore[arg-type]
    assert local.stated_for_run("a", MemoryCallLog()) is local.for_run("b", MemoryCallLog())


def test_recorded_jev_replays_run_016_b() -> None:
    """Golden numbers: run 016 form B (`stated ≥ 0.7` on the local block) kept 86 of 94 correct
    claims and 8 of 129 wrong ones (dev 6, test 2), and 2 of 67 E3 claims. The recordings are
    the core's own one-question requests (`make_run016.py`): every decision equals run 016's."""
    items = json.loads((FIXTURES / "run016-items.json").read_text(encoding="utf-8"))
    calls = MemoryCallLog()
    recorded = RecordedJev.load(FIXTURES / "run016-stated.json")
    nli = JevStated(recorded.client(), run_id="r", calls=calls, budget=Budget(1.0))
    scores = nli.score_sections([(i["section"], i["excerpt"], i["hypothesis"]) for i in items])
    kept: Counter[tuple[str, bool]] = Counter()
    for item, s in zip(items, scores, strict=True):
        kept[(item["part"], item["gold"] == "entailment")] += STATED.decide(s) == "entailment"
    assert (kept[("dev", True)], kept[("dev", False)]) == (42, 6)  # of 47 correct, 66 wrong
    assert (kept[("test", True)], kept[("test", False)]) == (44, 2)  # of 47, 63
    assert kept[("E3", False)] == 2  # of 67 claims with one identifier, number, version changed
    assert nli.revision == JEV_ANSWERED and len(calls.calls) == 285  # 5 items are there twice
    assert 0.005 < nli.budget.spent_usd < 0.007
    sent = {json.dumps(r["state"]) for r in recorded.requests}
    asked = (stated_state(i["section"], i["excerpt"], i["hypothesis"]) for i in items)
    assert sent == {json.dumps(s) for s in asked}
