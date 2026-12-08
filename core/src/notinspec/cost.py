"""What a run cost, in shapes the pipeline, report and PR comment can use without the database
(SCRUM-117). `notinspec.db.cost` computes it from the stored calls.

A missing price is not zero (Groq's free tier, the FIIT proxy's extractors), so unpriced calls
are always named next to the sum, never added to it as free.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any


@dataclass(frozen=True)
class RoleCost:
    """The calls of one role (SPEC §8) that a run sent."""

    role: str
    calls: int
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
        """For the API and run.json: money as numbers in USD."""
        return {
            "cost_usd": float(self.cost_usd),
            "calls": self.calls,
            "unpriced": self.unpriced,
            "reused": self.reused,
            "saved_usd": float(self.saved_usd),
            "reused_unpriced": self.reused_unpriced,
            "roles": [
                {
                    "role": r.role,
                    "calls": r.calls,
                    "cost_usd": float(r.cost_usd),
                    "unpriced": r.unpriced,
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


def headline(cost: RunCost) -> str:
    """The PR comment's short form: `$0.031 (120 answers reused)`, with unpriced calls named,
    since a missing price is not zero: `$0.031 + 40 calls without a price`."""
    parts = [format_usd(cost.cost_usd)]
    if cost.unpriced:
        parts.append(f"+ {cost.unpriced} call{'s' if cost.unpriced != 1 else ''} without a price")
    text = " ".join(parts)
    if cost.reused:
        text += f" ({cost.reused} answer{'s' if cost.reused != 1 else ''} reused)"
    return text


def role_rows(cost: RunCost) -> Sequence[tuple[str, str, str]]:
    """Rows of the breakdown by role, for the report: role, calls, cost."""
    rows = [
        (
            r.role,
            str(r.calls),
            format_usd(r.cost_usd) + (f" + {r.unpriced} without a price" if r.unpriced else ""),
        )
        for r in cost.roles
    ]
    if cost.reused:
        saved = format_usd(cost.saved_usd)
        if cost.reused_unpriced:
            saved += f" + {cost.reused_unpriced} without a price"
        rows.append(("reused answers (saved)", str(cost.reused), saved))
    return rows
