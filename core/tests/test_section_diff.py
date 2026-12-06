"""Changed sections of a PR run against its baseline, and the PR comment's part about them."""

from notinspec.results import LEVELS, ItemInfo, LevelState, ModelRun, Result, RunResults
from notinspec.section_diff import (
    MAX_LISTED,
    Baseline,
    ChunkState,
    SectionChange,
    changed_chunk_ids,
    changed_sections,
    render_changes,
)

BASE = "c" * 40


def state(chunk: str, section: str, text: str) -> ChunkState:
    return ChunkState(chunk, section, f"hash of {text}", f"lib > {section}")


BEFORE = [
    state("a1", "A", "a, part 1"),
    state("a2", "A", "a, part 2"),
    state("b1", "B", "b"),
    state("c1", "C", "c"),
    state("d1", "D", "d"),
]


def test_sections_are_added_changed_and_removed_by_chunk_hash() -> None:
    after = [
        state("a1", "A", "a, part 1"),
        state("a2", "A", "a, part 2 edited"),  # one part of A changed
        state("b1", "B", "b"),  # unchanged
        state("c1", "C", "c"),
        state("c2", "C", "c, a new part"),  # a part added to C
        state("e1", "E", "e"),  # a new section
    ]  # D is gone
    assert changed_sections(BEFORE, after) == (
        SectionChange("A", "lib > A", "changed", ("a1", "a2")),
        SectionChange("C", "lib > C", "changed", ("c1", "c2")),
        SectionChange("E", "lib > E", "added", ("e1",)),
        SectionChange("D", "lib > D", "removed", ()),
    )


def test_the_same_docs_have_no_changed_section() -> None:
    assert changed_sections(BEFORE, list(BEFORE)) == ()


def test_the_chunks_to_ask_are_every_chunk_of_a_changed_section() -> None:
    after = [
        state("a1", "A", "a, part 1"),
        state("a2", "A", "a, part 2 edited"),
        state("b1", "B", "b"),
        state("c1", "C", "c"),
        state("d1", "D", "d"),
        state("e1", "E", "e"),
    ]
    # a1 did not change, but its section did: the comment lists A, so A gets claims
    assert changed_chunk_ids(BEFORE, after) == {"a1", "a2", "e1"}
    assert changed_chunk_ids(BEFORE, list(BEFORE)) == set()


def test_without_a_baseline_the_comment_says_why() -> None:
    assert render_changes(None, base_sha=BASE) == (
        "No main run of the base commit `ccccccc` yet: the whole documentation was checked."
    )
    assert render_changes(None, base_sha=None) == (
        "No base commit was sent: the whole documentation was checked."
    )


def test_nothing_changed() -> None:
    baseline = Baseline("main-run", BASE, 4, ())
    text = render_changes(baseline, base_sha=BASE, baseline_url="https://x/#/runs/main-run")
    assert text == (
        "No section changed since the [main run](https://x/#/runs/main-run) of the base commit "
        "`ccccccc`: everything was reused from earlier runs."
    )


def _item(item_id: str, level: str, chunk: str) -> ItemInfo:
    return ItemInfo(
        item_id, level, "default", "lib.f", "x", chunk, f"lib > {chunk}", "api", "Task?", (), "ref"
    )  # type: ignore[arg-type]


def _result(item: ItemInfo, mode: str, passed: bool, model: str = "m") -> Result:
    return Result(
        item.id,
        item.level,
        model,
        mode,  # type: ignore[arg-type]
        "evaluated",
        answer="a",
        call=f"hash-{item.id}-{model}-{mode}",
        score=1.0 if passed else 0.0,
        category="success" if passed else "wrong-answer",
        evaluator="e",
        evaluator_version=1,
    )


def test_the_comment_lists_changed_sections_with_what_the_run_found_there() -> None:
    # answers are counted per level, model and mode, never pooled (SPEC §1)
    l1, l2, other = _item("i1", "L1", "a2"), _item("i2", "L2", "a1"), _item("i3", "L1", "b1")
    results = RunResults(
        "pr-run",
        "lib",
        "2026-12-05T10:00:00+00:00",
        "0.0.0",
        ("none", "gold"),
        (ModelRun("m", "groq", {}), ModelRun("n", "groq", {})),
        tuple(
            LevelState(lv, "available") if lv in ("L1", "L2") else LevelState(lv, "no-items", "-")
            for lv in LEVELS
        ),
        (l1, l2, other),
        (
            _result(l1, "none", True),
            _result(l1, "gold", False),
            _result(l2, "none", True),
            _result(l2, "gold", True),
            _result(l1, "none", False, model="n"),
            _result(other, "none", False),
        ),
    )
    claims = [
        {"claim": {"chunk_id": "a1"}, "status": "kept"},
        {"claim": {"chunk_id": "a2"}, "status": "nli_neutral"},
        {"claim": {"chunk_id": "a2"}, "status": "kept"},
        {"claim": {"chunk_id": "b1"}, "status": "kept"},
    ]
    changes = (
        SectionChange("A", "lib > A", "changed", ("a1", "a2")),
        SectionChange("E", "lib > E", "added", ("e1",)),
        SectionChange("D", "lib > D", "removed", ()),
    )
    text = render_changes(
        Baseline("main-run", BASE, 5, changes), base_sha=BASE, claims=claims, results=results
    )
    assert text.splitlines() == [
        "**3 of 5 sections changed** since the main run of the base commit `ccccccc` (1 changed, "
        "1 added, 1 removed). Claims, NLI scores and answers whose inputs did not change were "
        "reused.",
        "",
        "- `lib > A` (changed): 2 claims kept, 1 dropped · answers passed "
        "L1: m (none) 1/1, m (gold) 0/1, n (none) 0/1; L2: m (none) 1/1, m (gold) 1/1",
        "- `lib > E` (added)",
        "- `lib > D` (removed)",
    ]


def test_a_long_list_is_cut() -> None:
    changes = tuple(
        SectionChange(f"S{i}", f"lib > S{i}", "changed", (f"s{i}",)) for i in range(MAX_LISTED + 3)
    )
    lines = render_changes(Baseline("main-run", BASE, 50, changes), base_sha=BASE).splitlines()
    assert len(lines) == 2 + MAX_LISTED + 1
    assert lines[-1] == "- … and 3 more, listed in the run."
