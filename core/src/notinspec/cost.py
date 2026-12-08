"""What a run cost, in shapes the pipeline, report and PR comment can use without the database
(SCRUM-117). `notinspec.db.cost` computes it from the stored calls.

A missing price is not zero (the provider did not report one), so unpriced calls are always
named next to the sum, never added to it as free; with nothing priced the cost is "unknown".
"""

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any


@dataclass(frozen=True)
class RoleCost:
    """The calls of one role (SPEC §8) that a run logged. A request answered from the cache
    (the extractors, the L2 writer) is logged at $0, so `calls` can exceed the requests sent."""

    role: str
    calls: int  # calls logged
    cost_usd: Decimal  # sum over the priced calls
    unpriced: int  # answered calls without a price


@dataclass(frozen=True)
class RunCost:
    """What a run cost, by role, and what reuse saved it."""

    roles: tuple[RoleCost, ...]  # by role name
    reused: int  # answers of models under test taken from earlier runs
    saved_usd: Decimal  # the original price of the reused answers that had one
    reused_unpriced: int  # reused answers whose original call has no price

    @property
    def calls(self) -> int:
        return sum(r.calls for r in self.roles)

    @property
    def cost_usd(self) -> Decimal:
        return sum((r.cost_usd for r in self.roles), Decimal(0))

    @property
    def unpriced(self) -> int:
        return sum(r.unpriced for r in self.roles)

    def as_json(self) -> dict[str, Any]:
        """For the API and run.json: money as numbers in USD, and the texts the PR comment and
        the report show (`headline`, each role's `cost_text`, `saved_text`), so a client does
        not format money itself."""
        return {
            "headline": headline(self),
            "cost_usd": float(self.cost_usd),
            "calls": self.calls,
            "unpriced": self.unpriced,
            "reused": self.reused,
            "saved_usd": float(self.saved_usd),
            "reused_unpriced": self.reused_unpriced,
            "saved_text": priced(self.saved_usd, self.reused_unpriced),
            "roles": [
                {
                    "role": r.role,
                    "calls": r.calls,
                    "cost_usd": float(r.cost_usd),
                    "unpriced": r.unpriced,
                    "cost_text": priced(r.cost_usd, r.unpriced),
                }
                for r in self.roles
            ],
        }


EMPTY = RunCost((), 0, Decimal(0), 0)


def format_usd(amount: Decimal | float) -> str:
    """`$0.031`: three decimals, more for amounts below a tenth of a cent, `$0` for none."""
    value = float(amount)
    if value == 0:
        return "$0"
    if abs(value) < 0.001:
        return f"${value:.6f}".rstrip("0")
    return f"${value:.3f}"


def _calls(n: int) -> str:
    return f"{n} call{'s' if n != 1 else ''}"


def priced(amount: Decimal, unpriced: int) -> str:
    """A sum with its unpriced calls: `$0.031`, `$0.031 + 40 without a price`, or `unknown (40
    without a price)` when nothing in it has a price: $0 would read as free."""
    if not unpriced:
        return format_usd(amount)
    if amount == 0:
        return f"unknown ({unpriced} without a price)"
    return f"{format_usd(amount)} + {unpriced} without a price"


def headline(cost: RunCost) -> str:
    """The PR comment's short form: `$0.031 (120 answers reused)`, with unpriced calls named,
    since a missing price is not zero: `$0.031 + 40 calls without a price`, or `unknown (40 calls
    without a price)` when no call has one."""
    if not cost.unpriced:
        text = format_usd(cost.cost_usd)
    elif cost.cost_usd == 0:
        text = f"unknown ({_calls(cost.unpriced)} without a price)"
    else:
        text = f"{format_usd(cost.cost_usd)} + {_calls(cost.unpriced)} without a price"
    if cost.reused:
        text += f" ({cost.reused} answer{'s' if cost.reused != 1 else ''} reused)"
    return text


def role_rows(cost: RunCost) -> Sequence[tuple[str, str, str]]:
    """Rows of the breakdown by role, for the report: role, calls logged, cost."""
    rows = [(r.role, str(r.calls), priced(r.cost_usd, r.unpriced)) for r in cost.roles]
    if cost.reused:
        saved = priced(cost.saved_usd, cost.reused_unpriced)
        rows.append(("reused answers (saved)", str(cost.reused), saved))
    return rows
