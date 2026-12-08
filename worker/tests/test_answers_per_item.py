import pytest

from notinspec_worker.main import ANSWERS_PER_ITEM, answers_per_item


def test_default_is_three() -> None:
    assert answers_per_item(None) == answers_per_item("") == answers_per_item(" ") == 3


def test_same_default_as_core() -> None:
    from notinspec.pipeline import ANSWERS_PER_ITEM as CORE

    assert ANSWERS_PER_ITEM == CORE


@pytest.mark.parametrize(("value", "k"), [("1", 1), ("3", 3), (" 5 ", 5)])
def test_valid(value: str, k: int) -> None:
    assert answers_per_item(value) == k


@pytest.mark.parametrize("value", ["0", "-1", "two", "1.5"])
def test_invalid_names_the_variable(value: str) -> None:
    with pytest.raises(ValueError, match="NOTINSPEC_ANSWERS_PER_ITEM must be an integer >= 1"):
        answers_per_item(value)


def test_cost_cap_default_and_invalid_values() -> None:
    from notinspec.runner.budget import cost_cap

    assert cost_cap(None) == cost_cap(" ") == 1.0
    assert cost_cap("0.25") == 0.25
    for value in ("0", "-1", "inf", "nan", "one"):
        with pytest.raises(ValueError, match="NOTINSPEC_EVALUATION_COST_CAP_USD"):
            cost_cap(value)
