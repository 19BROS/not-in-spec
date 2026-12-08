"""Item groups of a PR run against its baseline (SCORING_PLAN §3.2), over hand-built rows."""

import pytest

from notinspec.scoring import ItemOutcome, Level, ReferenceItem
from notinspec.scoring_groups import (
    Answer,
    GroupItem,
    RunAnswers,
    chance,
    score_groups,
)

M, N = "test/model-a", "test/model-b"


def item(key: str, level: Level = "L3", operator: str = "copy", *sections: str) -> GroupItem:
    return GroupItem(key, level, operator, 0.0, frozenset(sections or (f"s-{key}",)))


def rows(
    key: str,
    scores: list[float],
    *,
    model: str = M,
    hash_: str = "h",
    mode: str = "gold",
    status: str = "evaluated",
) -> list[Answer]:
    """k rows of one item × model: paraphrases first, as the executor asks them."""
    if status == "no-answer":
        return [Answer(key, model, mode, slot, 0, None, status) for slot in range(len(scores))]
    return [
        Answer(
            key,
            model,
            mode,
            slot,
            0,
            f"{hash_}-{key}-{slot}",
            status,
            score,
            "success" if score == 1 else "wrong-answer",
        )  # fmt: skip
        for slot, score in enumerate(scores)
    ]


def test_chance_of_guessing() -> None:
    assert chance("exists") == 0.5
    assert chance("choice") == 0.25
    assert chance("path") == chance("calls") == chance(None) == 0.0


def test_every_group_with_three_answers_per_item() -> None:
    same, edited, renamed_old, renamed_new, added, deleted = (
        item("same"),
        item("edited", "L3", "adaptation"),
        item("old"),
        item("new"),
        item("added", "L1", "default"),
        item("deleted"),
    )
    before = RunAnswers(
        [same, edited, renamed_old, deleted],
        [
            *rows("same", [1, 1, 0]),
            *rows("edited", [1, 1, 1]),
            *rows("old", [0, 1, 1]),
            *rows("deleted", [1, 0, 0]),
        ],
    )
    after = RunAnswers(
        [same, edited, renamed_new, added],
        [
            *rows("same", [1, 1, 0]),  # the same requests: reused answers
            *rows("edited", [1, 0, 0], hash_="h2"),  # its section changed
            *rows("new", [1, 1, 1], hash_="h2"),
            *rows("added", [0.5, 1, 0], hash_="h2"),  # L1 partial score
        ],
    )
    groups = score_groups(before, after, changed_sections=None)
    (model,) = groups.models
    assert model.model == M
    assert (model.untouched, model.unpaired, model.unanswered) == (1, 0, 0)
    assert model.outcomes == (
        ItemOutcome("added", "L1", "default", "B", 1.5, 3, 0.0),
        ItemOutcome("edited", "L3", "adaptation", "A", 1.0, 3, 0.0, 3.0, 3),
        ItemOutcome("new", "L3", "copy", "B", 3.0, 3, 0.0),
    )
    assert (model.part_a, model.part_b) == (1, 2)
    # the renamed item's old version and the deleted one: listed, never scored
    assert (groups.baseline_items, groups.removed, groups.dropped) == (4, 2, 0)
    assert groups.removed_warning  # 2 of 4 > 20 %
    # every counted gold item of the base run, for the expectation of new items
    assert model.references == (
        ReferenceItem("L3", "copy", 1.0, 3, 0.0),  # deleted
        ReferenceItem("L3", "adaptation", 3.0, 3, 0.0),  # edited
        ReferenceItem("L3", "copy", 2.0, 3, 0.0),  # old
        ReferenceItem("L3", "copy", 2.0, 3, 0.0),  # same
    )


def test_today_one_row_per_item_works_the_same() -> None:
    a, b = item("a"), item("b")
    before = RunAnswers([a, b], [*rows("a", [1]), *rows("b", [1])])
    after = RunAnswers([a, b], [*rows("a", [1]), *rows("b", [0], hash_="h2")])
    (model,) = score_groups(before, after).models
    assert model.untouched == 1
    assert model.outcomes == (ItemOutcome("b", "L3", "copy", "A", 0.0, 1, 0.0, 1.0, 1),)


def test_l0_items_carry_their_chance_and_question_kind() -> None:
    yes_no = GroupItem("yn", "L0", "exists", chance("exists"), frozenset({"s"}))
    four = GroupItem("mc", "L0", "choice", chance("choice"), frozenset({"s"}))
    after = RunAnswers([yes_no, four], [*rows("yn", [1, 0, 1]), *rows("mc", [0, 0, 1])])
    (model,) = score_groups(RunAnswers([], []), after).models
    assert [(o.item_id, o.part, o.correct, o.chance) for o in model.outcomes] == [
        ("mc", "B", 1.0, 0.25),
        ("yn", "B", 2.0, 0.5),
    ]


def test_only_evaluated_and_decided_answers_count() -> None:
    a = item("a", "L2", "claim")
    after_rows = [
        *rows("a", [1.0], hash_="h2"),
        Answer("a", M, "gold", 1, 0, None, "no-answer"),  # the provider failed
        Answer("a", M, "gold", 2, 0, "h2-a-2", "not-evaluated"),  # no evaluator
        Answer("a", M, "gold", 3, 0, "h2-a-3", "evaluated", 0.0, "unclear"),  # NLI undecided
        Answer("a", M, "gold", 4, 0, "h2-a-4", "evaluated", 0.0, "invalid-format"),  # counts
    ]
    before = RunAnswers([a], rows("a", [1.0, 1.0]))
    (model,) = score_groups(before, RunAnswers([a], after_rows)).models
    assert model.outcomes == (ItemOutcome("a", "L2", "claim", "A", 1.0, 2, 0.0, 2.0, 2),)


def test_other_modes_are_left_out() -> None:
    a = item("a")
    before = RunAnswers([a], rows("a", [1]))
    after = RunAnswers([a], [*rows("a", [1]), *rows("a", [0], mode="none", hash_="x")])
    (model,) = score_groups(before, after).models
    assert (model.untouched, model.outcomes) == (1, ())
    only_none = score_groups(before, RunAnswers([a], rows("a", [0], mode="none")))
    assert only_none.models == ()


def test_an_unchanged_item_stays_untouched_while_k_grows() -> None:
    """The base run asked once, the PR run three times: the shared slot decides."""
    a, b = item("a"), item("b")
    before = RunAnswers([a, b], [*rows("a", [1]), *rows("b", [1])])
    grown = [*rows("a", [1, 0, 1]), *rows("b", [1]), *rows("b", [1, 1], hash_="h2")[1:]]
    (model,) = score_groups(before, RunAnswers([a, b], grown)).models
    assert model.untouched == 2


def test_a_changed_slot_makes_the_item_touched() -> None:
    a = item("a")
    before = RunAnswers([a], rows("a", [1, 1, 1]))
    changed = rows("a", [1, 1]) + rows("a", [0, 0, 0], hash_="h2")[2:]
    (model,) = score_groups(before, RunAnswers([a], changed)).models
    assert model.outcomes == (ItemOutcome("a", "L3", "copy", "A", 2.0, 3, 0.0, 3.0, 3),)


def test_groups_are_per_model() -> None:
    a = item("a")
    before = RunAnswers([a], [*rows("a", [1]), *rows("a", [1], model=N)])
    # model N got another request (e.g. other parameters): touched for N only
    after = RunAnswers([a], [*rows("a", [1]), *rows("a", [0], model=N, hash_="h2")])
    first, second = score_groups(before, after).models
    assert (first.model, first.untouched, first.outcomes) == (M, 1, ())
    assert (second.model, second.untouched, second.part_a) == (N, 0, 1)


def test_without_counted_answers_nothing_is_compared() -> None:
    a, b = item("a"), item("b")
    before = RunAnswers([a, b], [*rows("a", [1]), *rows("b", [0], status="no-answer")])
    after = RunAnswers([a, b], [*rows("a", [0], status="no-answer"), *rows("b", [1], hash_="h2")])
    (model,) = score_groups(before, after).models
    # a: no answer now; b: no answer before, so it is compared with the expectation (B)
    assert model.unanswered == 1
    assert model.outcomes == (ItemOutcome("b", "L3", "copy", "B", 1.0, 1, 0.0),)
    assert model.references == (ReferenceItem("L3", "copy", 1.0, 1, 0.0),)


def test_the_cap_does_not_make_unchanged_items_removed_or_new() -> None:
    """Sections that did not change: a baseline item not asked now is dropped, an item the
    baseline did not answer is unpaired; neither is scored nor warned about."""
    kept, shifted_out, shifted_in, edited_in = (
        item("kept", "L0", "exists", "s1"),
        item("out", "L0", "exists", "s1"),
        item("in", "L0", "exists", "s2"),
        item("edited", "L0", "exists", "s3"),
    )
    before = RunAnswers([kept, shifted_out], [*rows("kept", [1]), *rows("out", [1])])
    after = RunAnswers(
        [kept, shifted_in, edited_in],
        [*rows("kept", [1]), *rows("in", [1]), *rows("edited", [0], hash_="h2")],
    )
    groups = score_groups(before, after, changed_sections={"s3"})
    (model,) = groups.models
    assert (model.untouched, model.unpaired, [o.item_id for o in model.outcomes]) == (
        1, 1, ["edited"],
    )  # fmt: skip
    assert (groups.removed, groups.dropped, groups.removed_warning) == (0, 1, False)
    # without the diff every one of them counts, as SCORING_PLAN §3.2 says
    unknown = score_groups(before, after)
    assert [o.item_id for o in unknown.models[0].outcomes] == ["edited", "in"]
    assert (unknown.removed, unknown.dropped, unknown.removed_warning) == (1, 0, True)


def test_a_changed_request_without_changed_docs_is_not_part_a() -> None:
    """A deploy between the two runs changed the prompt template or a parameter: every hash
    differs, but the PR changed no section. That is our change, not the PR's effect."""
    items = [item(f"i{n}") for n in range(5)]
    before = RunAnswers(items, [a for i in items for a in rows(i.item_id, [1])])
    after = RunAnswers(items, [a for i in items for a in rows(i.item_id, [0], hash_="h2")])
    (model,) = score_groups(before, after, changed_sections=[]).models
    assert (model.part_a, model.untouched, model.request_changed) == (0, 0, 5)
    # an unknown diff keeps them in part A
    (unknown,) = score_groups(before, after).models
    assert (unknown.part_a, unknown.request_changed) == (5, 0)


def test_an_item_with_an_unknown_chunk_counts_as_changed() -> None:
    unknown = GroupItem("u", "L1", "path", 0.0, None)
    (model,) = score_groups(RunAnswers([], []), RunAnswers([unknown], rows("u", [1])),
                            changed_sections=set()).models  # fmt: skip
    assert model.part_b == 1


@pytest.mark.parametrize(("removed", "warned"), [(1, False), (2, False), (3, True)])
def test_the_removed_warning_is_above_20_percent(removed: int, warned: bool) -> None:
    items = [item(f"i{n}") for n in range(10)]
    before = RunAnswers(items, [a for i in items for a in rows(i.item_id, [1])])
    left = items[removed:]
    after = RunAnswers(left, [a for i in left for a in rows(i.item_id, [1])])
    groups = score_groups(before, after)
    assert (groups.removed, groups.removed_warning) == (removed, warned)


def test_two_different_items_with_one_key_are_refused() -> None:
    with pytest.raises(ValueError, match="identity key a"):
        score_groups(RunAnswers([], []), RunAnswers([item("a"), item("a", "L1")], []))


# --- the docs score of a PR run (SCRUM-112 part 4) -----------------------------------------


def test_run_score_scores_each_model_against_its_own_base_run() -> None:
    from notinspec.scoring import RunScore, level_weights, score_model, score_run
    from notinspec.scoring_groups import run_score

    edited, same = item("edited"), item("same")
    before = RunAnswers(
        [edited, same],
        [*rows("edited", [1, 1, 1]), *rows("same", [1, 1, 1]),
         *rows("edited", [1, 1, 1], model=N), *rows("same", [0, 0, 0], model=N)],
    )  # fmt: skip
    after = RunAnswers(
        [edited, same],
        [*rows("edited", [0, 0, 1], hash_="h2"), *rows("same", [1, 1, 1]),
         *rows("edited", [0, 0, 0], model=N, hash_="h2"), *rows("same", [0, 0, 0], model=N)],
    )  # fmt: skip
    groups = score_groups(before, after, changed_sections={"s-edited"})
    scored = run_score(groups, threshold=10)

    weights = level_weights({m.model: m.references for m in groups.models})
    expected = score_run(
        [score_model(m.model, m.outcomes, m.references, weights) for m in groups.models], 10
    )
    assert scored == expected
    assert isinstance(scored, RunScore)
    assert [(m.model, m.mode, m.count_a, m.count_b) for m in scored.models] == [
        (M, "base", 1, 0),
        (N, "base", 1, 0),
    ]
    assert all(m.z is not None and m.z < 0 for m in scored.models)  # both dropped
    assert scored.score is not None and scored.score < 50 and scored.hard


def test_run_score_without_touched_items_has_no_score() -> None:
    from notinspec.scoring_groups import run_score

    same = item("same")
    answers = RunAnswers([same], rows("same", [1, 1, 1]))
    scored = run_score(score_groups(answers, answers, changed_sections=set()))
    assert (scored.score, scored.z, scored.fails) == (None, None, False)
    assert [m.z for m in scored.models] == [None]


def test_run_score_calibrates_only_models_with_20_steps() -> None:
    from notinspec.scoring import CalibrationStep, calibrated_z, score_run
    from notinspec.scoring_groups import run_score

    edited = item("edited")
    before = RunAnswers([edited], [*rows("edited", [1, 1, 1]), *rows("edited", [1, 1, 1], model=N)])
    after = RunAnswers(
        [edited],
        [*rows("edited", [0, 0, 1], hash_="h2"), *rows("edited", [0, 0, 1], model=N, hash_="h2")],
    )
    groups = score_groups(before, after, changed_sections={"s-edited"})
    base = run_score(groups)
    steps = [CalibrationStep(i, 0.0 if i < 10 else -0.1, 0.1) for i in range(20)]
    # no history, or too little, is base mode: the score of `calibration: off`
    assert run_score(groups, history={}) == base
    assert run_score(groups, history={M: steps[:19]}) == base
    scored = run_score(groups, history={M: steps}, rho=0.2)
    calibrated, plain = scored.models
    assert (calibrated.model, calibrated.mode, plain.mode) == (M, "calibrated", "base")
    assert calibrated.e == base.models[0].e and calibrated.se == base.models[0].se
    assert calibrated.e is not None and calibrated.se is not None
    assert calibrated.z == pytest.approx(calibrated_z(calibrated.e, calibrated.se, steps))
    assert plain == base.models[1]
    assert scored.z == score_run(scored.models, rho=0.2).z


def test_a_calibrated_model_expects_new_items_from_its_window() -> None:
    from notinspec.scoring import CalibrationStep
    from notinspec.scoring_groups import run_score

    new_item = item("new")
    before = RunAnswers([item("old")], rows("old", [1, 1, 1]))
    after = RunAnswers([new_item], rows("new", [1, 1, 1]))
    groups = score_groups(before, after, changed_sections={"s-new"})
    steps = [CalibrationStep(i, 0.0, 0.1) for i in range(20)]
    window = [ReferenceItem("L3", "copy", 0.0, 3, 0.0)] * 5
    own = run_score(groups, history={M: steps})
    from_window = run_score(groups, history={M: steps}, window_references={M: window})
    (a,), (b,) = own.models, from_window.models
    assert a.e == pytest.approx(0.0)  # the base run solved its item: 1 − 1
    assert b.e == pytest.approx(1.0)  # the window solved nothing: 1 − 0
    # without calibration the window is not used
    assert run_score(groups, window_references={M: window}).models == run_score(groups).models


def test_reference_items_of_a_run_per_model() -> None:
    from notinspec.scoring_groups import reference_items

    run = RunAnswers(
        [item("a"), item("b", "L0")],
        [*rows("a", [1, 0, 1]), *rows("b", [1], model=N), *rows("b", [0], status="no-answer")],
    )
    assert reference_items(run) == {
        M: {"a": ReferenceItem("L3", "copy", 2.0, 3, 0.0)},
        N: {"b": ReferenceItem("L0", "copy", 1.0, 1, 0.0)},
    }


@pytest.mark.parametrize(
    ("fails", "warn_only", "expected"),
    [(False, False, "pass"), (True, False, "fail"), (False, True, "pass"), (True, True, "pass")],
)
def test_verdict_fails_only_when_the_score_fails_and_does_not_only_warn(
    fails, warn_only, expected
) -> None:
    from notinspec.scoring_groups import verdict

    assert verdict(fails, warn_only=warn_only) == expected


def test_every_score_only_warns_until_the_backtest() -> None:
    from notinspec.scoring_groups import WARN_ONLY, verdict

    assert WARN_ONLY is True  # SCORING_PLAN §6.2, §10: change it after the backtest
    assert verdict(True) == "pass"
