"""What a run cost (SPEC §7, SCRUM-117): the LLM calls it sent, and what reuse saved.

- **Cost** is the sum over the calls this run logged (`llm_call.run_id` = the run), by role (SPEC
  §8). A call's price is `llm_call.cost_usd` (jev stores what the proxy charged), else the
  `usage.cost` of its response (OpenRouter puts it there; the executor reads the same field).
  A request answered from the cache (the extractors, the L2 writer) is logged at $0, so the
  count is of calls logged, not requests sent; the sum is right either way.
- **Unpriced** calls got an answer but the provider reported no price. A missing price is not
  zero, so they are counted apart and never summed as free. A failed call (an error, even with
  the provider's error body) and no price counts as costing nothing.
- **Reused** answers are results of this run that link an `llm_call` of another run
  (`DbResponseCache`): this run sent nothing for them. Their original price is what reuse
  saved. Claims and NLI scores reused from their stores are not counted here: they link no
  call.
"""

from collections.abc import Iterable
from decimal import Decimal

from sqlalchemy import Numeric, and_, case, cast, func, select
from sqlalchemy.orm import Session

from notinspec.cost import EMPTY, RoleCost, RunCost
from notinspec.db import models

__all__ = ["EMPTY", "RoleCost", "RunCost", "run_cost", "run_costs"]


_call = models.LlmCall
_usage_cost = _call.response["usage"]["cost"]
# the call's price: its own column, else the response's numeric `usage.cost`; NULL: unknown
_price = case(
    (_call.cost_usd.is_not(None), _call.cost_usd),
    (func.jsonb_typeof(_usage_cost) == "number", cast(_usage_cost.astext, Numeric(12, 6))),
    else_=None,
)
# the call got an answer: a failed call's `None` is stored as JSON null, not SQL NULL, and a
# failed call may keep the provider's error body (a retried 429), so its error decides
_answered = and_(func.jsonb_typeof(_call.response) != "null", _call.error.is_(None))


def run_costs(session: Session, run_ids: Iterable[int]) -> dict[int, RunCost]:
    """The cost of each run (database IDs). A run that sent nothing and reused nothing is
    `EMPTY`."""
    ids = sorted(set(run_ids))
    if not ids:
        return {}
    roles: dict[int, list[RoleCost]] = {run: [] for run in ids}
    sent = (
        select(
            _call.run_id,
            _call.role,
            func.count(),
            func.coalesce(func.sum(_price), 0),
            func.count().filter(_price.is_(None), _answered),
        )
        .where(_call.run_id.in_(ids))
        .group_by(_call.run_id, _call.role)
        .order_by(_call.run_id, _call.role)
    )
    for run, role, calls, cost, unpriced in session.execute(sent):
        roles[run].append(RoleCost(role, calls, Decimal(cost), unpriced))

    result = models.Result
    reused = (
        select(
            result.run_id,
            func.count(),
            func.coalesce(func.sum(_price), 0),
            func.count().filter(_price.is_(None)),
        )
        .join(_call, _call.id == result.llm_call_id)
        .where(result.run_id.in_(ids), _call.run_id.is_distinct_from(result.run_id))
        .group_by(result.run_id)
    )
    saved = {
        run: (n, Decimal(cost), unpriced) for run, n, cost, unpriced in session.execute(reused)
    }
    return {run: RunCost(tuple(roles[run]), *saved.get(run, (0, Decimal(0), 0))) for run in ids}


def run_cost(session: Session, run_id: int) -> RunCost:
    """The cost of one run (database ID)."""
    return run_costs(session, [run_id])[run_id]
