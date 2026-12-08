"""How a run's cost reads in the PR comment and the report (SCRUM-117), on fixed numbers."""

from decimal import Decimal

from notinspec.cost import EMPTY, RoleCost, RunCost, format_usd, headline, priced, role_rows

COST = RunCost(
    roles=(
        RoleCost("claim-extractor", 40, Decimal("0.025"), 0),
        RoleCost("decision", 60, Decimal("0.006"), 0),
        RoleCost("model-under-test", 300, Decimal(0), 300),
    ),
    reused=120,
    saved_usd=Decimal("0.012"),
    reused_unpriced=100,
)


def test_format_usd() -> None:
    assert format_usd(Decimal("0.031")) == "$0.031"
    assert format_usd(0) == "$0"
    assert format_usd(0.0002) == "$0.0002"
    assert format_usd(1.5) == "$1.500"


def test_headline_names_unpriced_calls_and_reuse() -> None:
    assert headline(COST) == "$0.031 + 300 calls without a price (120 answers reused)"
    one = RunCost((RoleCost("decision", 1, Decimal("0.031"), 1),), 1, Decimal(0), 0)
    assert headline(one) == "$0.031 + 1 call without a price (1 answer reused)"
    assert headline(EMPTY) == "$0"
    groq = RunCost((RoleCost("model-under-test", 40, Decimal(0), 40),), 0, Decimal(0), 0)
    assert headline(groq) == "unknown (40 calls without a price)"  # $0 would read as free


def test_priced() -> None:
    assert priced(Decimal("0.031"), 0) == "$0.031"
    assert priced(Decimal(0), 0) == "$0"
    assert priced(Decimal("0.031"), 4) == "$0.031 + 4 without a price"
    assert priced(Decimal(0), 4) == "unknown (4 without a price)"


def test_role_rows() -> None:
    assert role_rows(COST) == [
        ("claim-extractor", "40", "$0.025"),
        ("decision", "60", "$0.006"),
        ("model-under-test", "300", "unknown (300 without a price)"),
        ("reused answers (saved)", "120", "$0.012 + 100 without a price"),
    ]
    assert (COST.calls, COST.cost_usd, COST.unpriced) == (400, Decimal("0.031"), 300)
    assert role_rows(EMPTY) == []


def test_as_json_carries_the_texts() -> None:
    found = COST.as_json()
    assert found["headline"] == headline(COST)
    assert found["saved_text"] == "$0.012 + 100 without a price"
    assert [r["cost_text"] for r in found["roles"]] == [
        "$0.025", "$0.006", "unknown (300 without a price)",
    ]  # fmt: skip
