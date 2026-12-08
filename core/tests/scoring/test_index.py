"""Docs index and CUSUM (docs/SCORING_PLAN.md §7, §8.1)."""

import pytest

from notinspec.scoring import (
    INDEX_START,
    IndexStep,
    ReferenceItem,
    cusum_step,
    docs_index_step,
    index_return,
    mean_value,
    model_index_step,
)

DROP = IndexStep("a", share=0.1, e=-0.2, mean_before=0.5)  # r = −0.04


def test_model_index_step() -> None:
    assert index_return(DROP) == pytest.approx(-0.04)
    assert model_index_step(INDEX_START, DROP) == pytest.approx(96.0)


def test_nothing_to_lose_does_not_move_the_index() -> None:
    assert index_return(IndexStep("a", 0.1, -0.2, 0.0)) == 0.0


def test_index_never_reaches_zero() -> None:
    assert model_index_step(100.0, IndexStep("a", 1.0, -1.0, 0.2)) == pytest.approx(1.0)


def test_combined_index_is_the_geometric_mean() -> None:
    steps = [IndexStep("a", 0.1, 1.05, 0.5), IndexStep("b", 0.1, 0.0, 0.5)]  # 1.21 and 1.0
    assert docs_index_step(100.0, steps, {"a", "b"}) == pytest.approx(110.0)


def test_added_or_removed_model_does_not_move_the_index() -> None:
    both = [DROP, IndexStep("b", 0.1, -0.2, 0.5)]
    reference = docs_index_step(100.0, both, {"a", "b"})
    added = docs_index_step(100.0, [*both, IndexStep("c", 0.5, 0.9, 0.1)], {"a", "b"})
    removed = docs_index_step(100.0, [DROP], {"a", "b"})
    assert reference == pytest.approx(96.0)
    assert added == pytest.approx(reference)
    assert removed == pytest.approx(reference)
    assert docs_index_step(96.0, [IndexStep("c", 0.5, 0.9, 0.1)], {"a"}) == 96.0


def test_mean_value_is_weighted_by_level() -> None:
    items = [ReferenceItem("L0", None, 3, 3, 0.0), ReferenceItem("L3", "copy", 0, 3, 0.0)]
    assert mean_value(items, {"L0": 0.25, "L3": 0.75}) == pytest.approx(0.25)
    assert mean_value(items, {}) == pytest.approx(0.5)
    assert mean_value([], {"L0": 1.0}) == 0.0


def run_cusum(zs: list[float]) -> list[bool]:
    value, alerts = 0.0, []
    for z in zs:
        value, alert = cusum_step(value, z)
        alerts.append(alert)
    return alerts


def test_series_of_small_drops_alerts() -> None:
    # each Z = −1.5 passes the build (score 7); C falls by 1 per PR and alerts at −6
    assert run_cusum([-1.5] * 6) == [False] * 5 + [True]


def test_one_noisy_drop_does_not_alert() -> None:
    assert not any(run_cusum([-4.0, 0.3, -0.2, 0.0, 1.0, -1.0]))


def test_cusum_restarts_after_an_alert() -> None:
    value, alert = cusum_step(-4.9, -1.0)
    assert (value, alert) == (0.0, True)
    assert cusum_step(-1.0, 2.0) == (0.0, False)
