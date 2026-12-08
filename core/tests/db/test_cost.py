"""The cost of a run (SCRUM-117): new calls by role, unpriced calls apart, reused answers."""

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import Engine
from sqlalchemy.orm import Session

from notinspec.db import cost, models, save

NOW = datetime(2026, 12, 8, tzinfo=UTC)


def _call(run: models.Run, role: str, n: int, **fields: Any) -> models.LlmCall:
    return models.LlmCall(
        run_id=run.id, run_ref=run.public_id, role=role, model="m", prompt_hash=f"h{n}",
        request={}, created_at=NOW, **fields,
    )  # fmt: skip


def _answer(cost_usd: float | None = None) -> dict[str, Any]:
    usage: dict[str, Any] = {"prompt_tokens": 10}
    if cost_usd is not None:
        usage["cost"] = cost_usd
    return {"choices": [], "usage": usage}


def test_run_cost_by_role_with_unpriced_and_reused(engine: Engine) -> None:
    with Session(engine) as session, session.begin():
        project = save.project(session, "lib")
        earlier, run, idle = (
            models.Run(public_id=public_id, project_id=project.id, trigger="cli",
                       status="done", tool_version="0")
            for public_id in ("r-earlier", "r-pr", "r-idle")
        )  # fmt: skip
        snapshot = models.InputSnapshot(project_id=project.id, input_hash="ih")
        session.add_all([earlier, run, idle, snapshot])
        session.flush()
        item = models.TestItem(
            project_id=project.id, identity_key="k", level="L3", operator_version=1,
            format="python", difficulty="explicit-single-step", chunk_key="c", reference={},
            wording={}, generator_version=1, input_snapshot_id=snapshot.id,
        )  # fmt: skip
        old_priced = _call(earlier, "model-under-test", 1, response=_answer(0.002))
        old_unpriced = _call(earlier, "model-under-test", 2, response=_answer())
        own = _call(run, "model-under-test", 3, response=_answer(0.001))  # OpenRouter
        session.add_all(
            [
                item,
                old_priced,
                old_unpriced,
                own,
                _call(run, "model-under-test", 4, response=_answer()),  # Groq: no price
                _call(run, "decision", 5, response={"answers": []}, cost_usd=Decimal("0.0001")),
                _call(run, "decision", 6, response={"answers": []}, cost_usd=Decimal("0.0001")),
                _call(run, "claim-extractor", 7, response=_answer()),  # the proxy says nothing
                _call(run, "claim-extractor", 8, response=None, error="timeout"),
                # a retried 429 keeps the provider's error body: still no answer
                _call(run, "claim-extractor", 9, response={"error": {"code": 429}}, error="429"),
            ]
        )
        session.flush()
        for model, call in (("a", old_priced), ("b", old_unpriced), ("c", own)):
            session.add(
                models.Result(
                    run_id=run.id,
                    test_item_id=item.id,
                    model=model,
                    mode="gold",
                    status="evaluated",
                    llm_call_id=call.id,
                )  # fmt: skip
            )
        session.flush()
        ids = (earlier.id, run.id, idle.id)

    with Session(engine) as session:
        costs = cost.run_costs(session, ids)
        found = costs[ids[1]]
        assert found.roles == (
            cost.RoleCost("claim-extractor", 3, Decimal(0), 1),
            cost.RoleCost("decision", 2, Decimal("0.0002"), 0),
            cost.RoleCost("model-under-test", 2, Decimal("0.001"), 1),
        )
        assert (found.calls, found.cost_usd, found.unpriced) == (7, Decimal("0.0012"), 2)
        # its own answer is not reused; the two of the earlier run are
        assert (found.reused, found.saved_usd, found.reused_unpriced) == (2, Decimal("0.002"), 1)
        assert costs[ids[2]] == cost.EMPTY
        assert costs[ids[0]].cost_usd == Decimal("0.002")
        assert cost.run_cost(session, ids[1]) == found
        assert cost.run_costs(session, []) == {}
        assert found.as_json()["roles"][1] == {
            "role": "decision", "calls": 2, "cost_usd": 0.0002, "unpriced": 0,
            "cost_text": "$0.0002",
        }  # fmt: skip
