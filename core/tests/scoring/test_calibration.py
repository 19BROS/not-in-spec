"""Calibrated docs score (docs/SCORING_PLAN.md §4.2, §5.2, §6.1)."""

import math

import pytest

from notinspec.scoring import (
    CALIBRATED_FROM,
    WINDOW,
    CalibrationStep,
    ReferenceItem,
    calibrated_z,
    calibration_stats,
    expectation,
    rho,
    window_reference,
)


def steps(effects: list[float], se: float = 0.05, first_run: int = 1) -> list[CalibrationStep]:
    return [CalibrationStep(first_run + i, e, se) for i, e in enumerate(effects)]


def spread(n: int) -> list[float]:
    """n effects evenly around 0, 0.01 apart."""
    return [(i - (n - 1) / 2) * 0.01 for i in range(n)]


# §5.2 calibration statistics


def test_median_and_mad() -> None:
    calibration = calibration_stats(steps([-0.1, 0.0, 0.1, 0.2, 0.3]))
    assert calibration is not None
    assert calibration.m == pytest.approx(0.1)
    assert calibration.s == pytest.approx(1.4826 * 0.1)
    assert calibration.steps == 5


def test_no_steps_no_calibration() -> None:
    assert calibration_stats([]) is None


def test_only_the_latest_30_steps_count() -> None:
    old = [5.0] * 10
    calibration = calibration_stats(steps(old + spread(WINDOW)))
    assert calibration is not None
    assert calibration.steps == WINDOW
    assert calibration.m == pytest.approx(0.0)


def test_one_odd_step_does_not_move_m_or_s() -> None:
    """SCRUM-120: one PR far off moves the median by one rank at most, the mean by a lot."""
    usual = spread(WINDOW)
    odd = [*usual[:-1], -10.0]
    before, after = calibration_stats(steps(usual)), calibration_stats(steps(odd))
    assert before is not None and after is not None
    assert abs(after.m - before.m) <= 0.01 + 1e-9
    assert abs(after.s - before.s) <= 1.4826 * 0.01 + 1e-9
    mean_shift = abs(sum(odd) - sum(usual)) / WINDOW
    assert mean_shift > 0.3


# §5.2 calibrated z


def test_calibrated_from_20_steps() -> None:
    history = spread(CALIBRATED_FROM)
    assert calibrated_z(-0.3, 0.1, steps(history[:-1])) is None
    assert calibrated_z(-0.3, 0.1, steps(history)) is not None


def test_calibrated_z_formula() -> None:
    history = [-0.1, 0.0, 0.1, 0.2, 0.3] * 4  # m = 0.1, MAD = 0.1
    z = calibrated_z(-0.3, 0.1, steps(history))
    expected = (-0.3 - 0.1) / math.sqrt((1.4826 * 0.1) ** 2 + 0.1**2)
    assert z == pytest.approx(expected)
    assert z == pytest.approx(-2.24, abs=0.01)


def test_a_typical_pr_is_zero() -> None:
    history = [-0.1, 0.0, 0.1, 0.2, 0.3] * 4
    assert calibrated_z(0.1, 0.05, steps(history)) == pytest.approx(0.0)


def test_a_pr_with_few_items_cannot_be_extreme() -> None:
    """The PR's own SE widens the denominator."""
    history = [-0.1, 0.0, 0.1, 0.2, 0.3] * 4
    many = calibrated_z(-0.5, 0.02, steps(history))
    few = calibrated_z(-0.5, 0.40, steps(history))
    assert many is not None and few is not None
    assert many < -2.5 < few


def test_no_spread_at_all_gives_no_z() -> None:
    assert calibrated_z(-0.2, 0.0, steps([0.0] * CALIBRATED_FROM)) is None
    assert calibrated_z(-0.2, 0.1, steps([0.0] * CALIBRATED_FROM)) == pytest.approx(-2.0)


@pytest.mark.parametrize(("e", "se"), [(0.0, -0.1), (math.nan, 0.1), (0.0, math.inf)])
def test_bad_effect_is_refused(e: float, se: float) -> None:
    with pytest.raises(ValueError):
        calibrated_z(e, se, steps(spread(CALIBRATED_FROM)))
    with pytest.raises(ValueError):
        CalibrationStep(1, e, se)


# §6.1 ρ̄


def alternating(n: int) -> list[float]:
    return [0.1 if i % 2 == 0 else -0.1 for i in range(n)]


def pairs_of_two(n: int) -> list[float]:
    """Uncorrelated with `alternating`: + + − − + + − − …"""
    return [0.1 if i % 4 < 2 else -0.1 for i in range(n)]


def test_models_that_move_together() -> None:
    a = alternating(CALIBRATED_FROM)
    b = [2 * e + 0.05 for e in a]
    assert rho({"a": steps(a), "b": steps(b)}) == pytest.approx(1.0)


def test_independent_models() -> None:
    n = CALIBRATED_FROM
    assert rho({"a": steps(alternating(n)), "b": steps(pairs_of_two(n))}) == pytest.approx(0.0)


def test_negative_correlation_counts_as_independent() -> None:
    a = alternating(CALIBRATED_FROM)
    assert rho({"a": steps(a), "b": steps([-e for e in a])}) == 0.0


def test_without_shared_history_rho_is_half() -> None:
    n = CALIBRATED_FROM
    assert rho({}) == 0.5
    assert rho({"a": steps(alternating(n))}) == 0.5
    assert rho({"a": steps(alternating(n)), "b": steps(alternating(n), first_run=100)}) == 0.5
    few = alternating(n - 1)
    assert rho({"a": steps(few), "b": steps(few)}) == 0.5  # 19 shared steps are too few


def test_a_new_model_gets_the_mean_of_the_other_pairs() -> None:
    n = CALIBRATED_FROM
    a, c = steps(alternating(n)), steps(pairs_of_two(n))
    b = steps([2 * e for e in alternating(n)])
    new = steps(alternating(5), first_run=500)  # replay not done yet: no shared step
    assert rho({"a": a, "b": b, "c": c, "new": new}) == pytest.approx((1.0 + 0.0 + 0.0) / 3)


def test_rho_uses_the_windows() -> None:
    """Steps before the latest 30 do not count, even when shared."""
    n = CALIBRATED_FROM
    old = alternating(n)
    a = steps(old + pairs_of_two(WINDOW))
    b = steps(old + alternating(WINDOW))
    assert rho({"a": a, "b": b}) == pytest.approx(0.0, abs=0.1)


# §4.2 expectation from the calibration window


def ref(correct: float, operator: str = "copy", answers: int = 3) -> ReferenceItem:
    return ReferenceItem("L3", operator, correct, answers, 0.0)


def test_an_item_of_many_runs_counts_once() -> None:
    runs = [{"x": ref(3), "y": ref(0)}, {"x": ref(0)}, {"x": ref(3), "z": ref(3, "adaptation")}]
    pooled = window_reference(runs)
    assert pooled == [ref(6, answers=9), ref(0), ref(3, "adaptation")]


def test_latest_run_gives_the_item_kind() -> None:
    runs = [{"x": ref(3, "copy")}, {"x": ref(0, "adaptation")}]
    assert window_reference(runs) == [ref(3, "adaptation", answers=6)]


def test_new_items_expect_the_window() -> None:
    """A cell that the window knows at 2 / 3, shrunk toward its level."""
    runs = [{f"i{j}": ref(2) for j in range(20)}] * 5
    expected = expectation("L3", "copy", window_reference(runs))
    assert expected is not None
    assert expected.mean == pytest.approx(2 / 3)
    assert expected.spread == pytest.approx(0.0)


def test_empty_window_has_no_reference() -> None:
    assert window_reference([]) == []
