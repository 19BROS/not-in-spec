"""Base-mode docs score on the worked examples of docs/SCORING_PLAN.md (§4.4, §5.1, §6.2)."""

import pytest

from notinspec.scoring import (
    SCORING_VERSION,
    ItemOutcome,
    Level,
    ModelScore,
    ReferenceItem,
    corrected,
    expectation,
    item_variance,
    level_weights,
    score_model,
    score_run,
)

L3_WEIGHTS = {"L3": 1.0}


def stable(item_id: str, before: float, after: float, k: int = 3) -> ItemOutcome:
    return ItemOutcome(item_id, "L3", "copy", "A", after, k, 0.0, before, k)


def new(item_id: str, correct: float, k: int, operator: str = "adaptation") -> ItemOutcome:
    return ItemOutcome(item_id, "L3", operator, "B", correct, k, 0.0)


def ref(
    level: Level, operator: str | None, correct: float, k: int, chance: float = 0.0
) -> ReferenceItem:
    return ReferenceItem(level, operator, correct, k, chance)


def z_only(model: str, z: float | None) -> ModelScore:
    return ModelScore(model, "base", None, None, z, {}, 0, 0)


# §4.1 item values and noise


def test_guessing_is_corrected() -> None:
    assert corrected(3, 3, 0.5) == 1.0
    assert corrected(2, 4, 0.5) == 0.0
    assert corrected(1, 4, 0.5) == -0.5  # below chance
    assert corrected(1, 4, 0.0) == 0.25
    assert corrected(1.5, 3, 0.0) == 0.5  # L1 partial score


def test_item_noise_from_its_answers() -> None:
    assert item_variance(3, 3, 0.0) == pytest.approx(0.0533, abs=1e-4)
    assert item_variance(0, 3, 0.0) == pytest.approx(0.0533, abs=1e-4)
    assert item_variance(1, 3, 0.0) == pytest.approx(0.080, abs=1e-4)
    assert item_variance(3, 3, 0.5) == pytest.approx(4 * 0.0533, abs=1e-3)


@pytest.mark.parametrize(("correct", "answers", "chance"), [(1, 0, 0.0), (4, 3, 0.0), (1, 3, 1.0)])
def test_bad_item_values_are_refused(correct: float, answers: int, chance: float) -> None:
    with pytest.raises(ValueError):
        corrected(correct, answers, chance)


# §4.2 expectation for new items


def test_expectation_shrinks_the_cell_toward_the_level() -> None:
    reference = [ref("L3", "adaptation", 1, 5)] * 5 + [ref("L3", "copy", 5, 5)] * 15
    expected = expectation("L3", "adaptation", reference)
    assert expected is not None
    # p_level = 0.8; (5 · 0.2 + 20 · 0.8) / 25 = 0.68
    assert expected.mean == pytest.approx(0.68)
    # τ²: cell 0, level 0.12 → (5 · 0 + 20 · 0.12) / 25 = 0.096
    assert expected.spread == pytest.approx(0.096)


def test_expectation_of_an_unseen_cell_is_the_level() -> None:
    reference = [ref("L3", "copy", 3, 5)] * 4
    expected = expectation("L3", "variation", reference)
    assert expected is not None
    assert expected.mean == pytest.approx(0.6)


def test_expectation_without_the_level_uses_the_whole_reference() -> None:
    expected = expectation("L2", None, [ref("L3", "copy", 1, 2), ref("L0", None, 2, 2)])
    assert expected is not None
    assert expected.mean == pytest.approx(0.75)
    assert expectation("L3", "copy", []) is None


# §4.3 level weights


def test_harder_levels_weigh_more() -> None:
    weights = level_weights(
        {
            "a": [ref("L0", None, 3, 3, 0.5), ref("L0", None, 2, 4, 0.5)],  # mean p' 0.5
            "b": [ref("L3", "copy", 1, 4)],  # mean p' 0.25
        }
    )
    assert weights == pytest.approx({"L0": 0.4, "L3": 0.6})


def test_perfect_levels_weigh_the_same() -> None:
    weights = level_weights({"a": [ref("L0", None, 3, 3), ref("L1", None, 3, 3)]})
    assert weights == {"L0": 0.5, "L1": 0.5}
    assert level_weights({}) == {}


def test_a_level_every_model_solves_still_weighs() -> None:
    """L0 solved, L3 at 1/3: without the floor L0 would weigh 0 and an L0 drop would not show."""
    weights = level_weights({"a": [ref("L0", None, 3, 3), ref("L3", "copy", 1, 3)]})
    assert weights == pytest.approx({"L0": 0.05 / (0.05 + 2 / 3), "L3": (2 / 3) / (0.05 + 2 / 3)})
    drop = ItemOutcome("x", "L0", None, "A", 0, 3, 0.0, 3, 3)
    # d = −1, v = 2 · 0.0533 → z = −1 / sqrt(0.1067)
    assert score_model("m", [drop], [], weights).z == pytest.approx(-3.06, abs=0.01)


# §4.4 effect and uncertainty


def test_worked_example_retries_section() -> None:
    """§4.4: 4 stable items 3/4 → 1/4, 2 new adaptation items 0/2 against 0.60: e = −0.53."""
    outcomes = [stable(f"a{i}", 3, 1, k=4) for i in range(4)] + [
        new(f"b{i}", 0, 2) for i in range(2)
    ]
    reference = [ref("L3", "adaptation", 3, 5)] * 5
    score = score_model("m", outcomes, reference, L3_WEIGHTS)
    assert score.e == pytest.approx(-0.5333, abs=1e-4)
    assert round(score.e or 0, 2) == -0.53
    assert (score.count_a, score.count_b) == (4, 2)
    assert score.mode == "base"
    assert score.per_level == pytest.approx({"L3": -0.5333}, abs=1e-4)


def worked_example_base_mode() -> ModelScore:
    """§5.1: 12 stable L3 items all 3/3; after the PR 2 of them are 1/3."""
    outcomes = [stable(f"a{i}", 3, 1 if i < 2 else 3) for i in range(12)]
    return score_model("m", outcomes, [], L3_WEIGHTS)


def test_worked_example_base_mode_z() -> None:
    score = worked_example_base_mode()
    assert score.e == pytest.approx(-0.111, abs=1e-3)
    assert score.se == pytest.approx(0.096, abs=1e-3)
    assert score.z == pytest.approx(-1.15, abs=0.01)


def test_one_model_scores_but_only_warns() -> None:
    run = score_run([worked_example_base_mode()])
    assert run.score == 12
    assert run.z == pytest.approx(-1.15, abs=0.01)
    assert (run.hard, run.fails, run.capped_by) == (False, False, None)


def test_levels_are_weighted() -> None:
    outcomes = [
        ItemOutcome("l0", "L0", None, "A", 0, 3, 0.0, 3, 3),  # d = −1
        stable("l3", 3, 3),  # d = 0
    ]
    score = score_model("m", outcomes, [], {"L0": 0.25, "L3": 0.75})
    assert score.e == pytest.approx(-0.25)
    assert score.per_level == {"L0": -1.0, "L3": 0.0}


def test_a_level_without_weight_weighs_like_the_mean_level() -> None:
    outcomes = [ItemOutcome("l1", "L1", None, "A", 0, 3, 0.0, 3, 3), stable("l3", 3, 3)]
    score = score_model("m", outcomes, [], {"L0": 0.2, "L3": 0.2})
    assert score.e == pytest.approx(-0.5)
    assert score_model("m", outcomes, [], {}).e == pytest.approx(-0.5)


def test_model_without_touched_items_has_no_z() -> None:
    score = score_model("m", [], [], L3_WEIGHTS)
    assert (score.e, score.se, score.z, score.count_a, score.count_b) == (None, None, None, 0, 0)


def test_new_items_without_reference_are_left_out() -> None:
    score = score_model("m", [new("b", 0, 3)], [], L3_WEIGHTS)
    assert (score.z, score.count_b) == (None, 0)


def test_items_without_a_counted_answer_are_left_out() -> None:
    unanswered = ItemOutcome("a", "L3", "copy", "B", 0, 0, 0.0)
    no_baseline_answer = ItemOutcome("b", "L3", "copy", "A", 1, 3, 0.0, 0, 0)
    score = score_model("m", [unanswered, no_baseline_answer, stable("c", 3, 0)], [], L3_WEIGHTS)
    assert (score.count_a, score.count_b, score.e) == (1, 0, -1.0)


def test_stable_item_needs_its_baseline() -> None:
    with pytest.raises(ValueError, match="no baseline"):
        score_model("m", [ItemOutcome("a", "L3", "copy", "A", 1, 3, 0.0)], [], L3_WEIGHTS)


# §6 one docs score per PR


def test_worked_example_combined_score_fails() -> None:
    """§6.2: z = −0.4, −2.8, −1.9 with ρ̄ = 0.5 → Z = −2.08 → score 2 → fail."""
    run = score_run([z_only("a", -0.4), z_only("b", -2.8), z_only("c", -1.9)])
    assert run.z == pytest.approx(-2.08, abs=0.01)
    assert run.score == 2
    assert (run.capped_by, run.hard, run.fails) == (None, True, True)


@pytest.mark.parametrize(("rho", "z"), [(0.0, -2.94), (0.5, -2.08), (1.0, -1.70)])
def test_correlation_of_the_models(rho: float, z: float) -> None:
    """§6.1: ρ̄ = 0 is Stouffer, ρ̄ = 1 the plain mean of the z."""
    run = score_run([z_only("a", -0.4), z_only("b", -2.8), z_only("c", -1.9)], rho=rho)
    assert run.z == pytest.approx(z, abs=0.01)


@pytest.mark.parametrize("rho", [-0.1, 1.1])
def test_correlation_outside_0_1_is_refused(rho: float) -> None:
    with pytest.raises(ValueError):
        score_run([z_only("a", -1.0)], rho=rho)


def test_single_model_guard_caps_the_score() -> None:
    """§6.2: z = −5.0, +1.0, +1.0 → Z = −1.22 would score 11; the guard caps it at 4."""
    run = score_run([z_only("a", -5.0), z_only("b", 1.0), z_only("c", 1.0)])
    assert run.z == pytest.approx(-1.22, abs=0.01)
    assert run.score == 4
    assert run.capped_by == "a"
    assert run.fails


def test_guard_follows_the_threshold() -> None:
    models = [z_only("a", -5.0), z_only("b", 3.0), z_only("c", 3.0)]
    run = score_run(models, threshold=3)
    assert (run.score, run.capped_by) == (2, "a")  # a threshold below 5 lowers the cap
    run = score_run(models, threshold=20)
    assert (run.score, run.capped_by, run.fails) == (4, "a", True)  # a higher one does not raise it


def test_scoring_version_is_an_integer() -> None:
    assert SCORING_VERSION == 1  # `run_score.scoring_version` is an integer column


def test_models_without_z_are_not_counted() -> None:
    run = score_run([z_only("a", 0.0), z_only("b", None)])
    assert run.score == 50
    assert (run.hard, run.fails) == (False, False)
    assert len(run.models) == 2


def test_no_model_with_z_gives_no_score() -> None:
    run = score_run([z_only("a", None)])
    assert (run.z, run.score, run.capped_by, run.hard, run.fails) == (
        None,
        None,
        None,
        False,
        False,
    )
