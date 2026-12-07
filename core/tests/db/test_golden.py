"""Test items, review decisions and golden-set versions, against a real Postgres."""

from collections import Counter
from dataclasses import replace

import pytest
from sqlalchemy import Engine, func, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from notinspec import tasks
from notinspec.adapters.canonical import content_hash
from notinspec.chunking import Document, chunk_document
from notinspec.db import golden, models, rows, save
from notinspec.inventory import Change, Inventory, Parameter, Signature, Source, Symbol
from notinspec.tasks import (
    ChoiceReference,
    ExistsReference,
    GenerationContext,
    Subject,
    TaskText,
    generate_l0,
    generate_l1,
)
from notinspec.tasks.l0 import balance_l0

CHUNKS = chunk_document(Document("api.md", "# API\nDocumentation."), project="pkg")
SIGNATURE = (Source("signature", CHUNKS[0].section_id),)
CHANGELOG = (Source("changelog", CHUNKS[0].section_id),)
SNAPSHOT = content_hash("snapshot")
CONTEXT = GenerationContext("pkg", "2.0", SNAPSHOT)
INVENTORY = Inventory(
    (
        Symbol(
            "pkg.connect",
            "function",
            SIGNATURE,
            (Signature((Parameter("host", "positional_or_keyword", True, SIGNATURE),), SIGNATURE),),
        ),
    ),
    (),
)


def generate(context: GenerationContext = CONTEXT, **kwargs: object) -> list[tasks.TestItem]:
    l0 = generate_l0(INVENTORY, context=context, chunks=CHUNKS, **kwargs)  # type: ignore[arg-type]
    l1 = generate_l1(INVENTORY, context=context, chunks=CHUNKS, **kwargs)  # type: ignore[arg-type]
    found = [*l0.items, *l1.items]
    # Keep one extra pending item in this shared fixture; real generated changelog
    # removals are exercised separately below.
    pending = replace(
        found[0],
        level="L0",
        question_kind="exists",
        reference=ExistsReference(Subject("pkg.old1"), False),
        sources=CHANGELOG,
    )
    return [*found, pending]


def setup(session: Session, *hashes: str) -> models.Project:
    project = save.project(session, "pkg")
    for input_hash in hashes or (SNAPSHOT,):
        session.add(models.InputSnapshot(project_id=project.id, input_hash=input_hash))
    session.flush()
    return project


def test_items_round_trip_and_trusted_ones_are_approved(engine: Engine) -> None:
    items = generate()
    trusted = {i.id for i in items if any(s.type == "signature" for s in i.sources)}
    assert trusted and trusted != {i.id for i in items}  # both kinds in the fixture
    with Session(engine) as session, session.begin():
        project = setup(session)
        stored = golden.store_items(session, project, items)
        assert [s.new for s in stored] == [True] * len(items)
        assert sorted(golden.existing_items(session, project), key=lambda i: i.id) == sorted(
            items, key=lambda i: i.id
        )
        state = golden.states(session, project)
        assert {k for k, v in state.items() if v == "approved"} == trusted
        assert {v for k, v in state.items() if k not in trusted} == {"candidate"}
        decision = session.scalars(select(models.ReviewDecision)).first()
        assert decision is not None and decision.reviewer == golden.AUTO


def test_an_item_with_the_same_identity_is_reused_with_its_text_and_decisions(
    engine: Engine,
) -> None:
    items = generate()
    candidate = next(i for i in items if not any(s.type == "signature" for s in i.sources))
    with Session(engine) as session, session.begin():
        project = setup(session, SNAPSHOT, content_hash("typo fix"))
        golden.store_items(session, project, items)
        golden.review(session, project, candidate.id, "rejected", "jana", "wrong reference")
        # The same reference from new inputs and another wording: the same identity key.
        again = replace(
            candidate,
            input_snapshot_hash=content_hash("typo fix"),
            wording=TaskText("Another text?", ("Other?", "Third?")),
        )
        assert again.id == candidate.id
        (stored,) = golden.store_items(session, project, [again])
        assert not stored.new
        assert golden.states(session, project)[candidate.id] == "rejected"
        (kept,) = (i for i in golden.existing_items(session, project) if i.id == candidate.id)
        assert kept.wording == candidate.wording  # the frozen task text, not the new one
        count = session.scalar(select(func.count()).select_from(models.TestItem))
        assert count == len(items)


def test_the_latest_decision_counts_and_none_is_changed(engine: Engine) -> None:
    (item, *_) = generate()
    with Session(engine) as session, session.begin():
        project = setup(session)
        golden.store_items(session, project, [item])
        golden.review(session, project, item.id, "rejected", "jana")
        golden.review(session, project, item.id, "approved", "figaro112", "checked again")
        assert golden.states(session, project)[item.id] == "approved"
        with pytest.raises(LookupError, match="no test item"):
            golden.review(session, project, "nope", "approved", "jana")
        with pytest.raises(ValueError, match="reviewer"):
            golden.review(session, project, item.id, "approved", " ")
        with pytest.raises(ValueError, match="decision"):
            golden.review(session, project, item.id, "maybe", "jana")  # type: ignore[arg-type]
    with engine.connect() as conn, pytest.raises(DBAPIError, match="append-only"):
        conn.execute(text("UPDATE review_decision SET decision = 'rejected'"))


def test_items_need_their_project_and_a_stored_snapshot(engine: Engine) -> None:
    items = generate()
    other = generate(GenerationContext("other", "2.0", SNAPSHOT))
    with Session(engine) as session, session.begin():
        project = setup(session, content_hash("something else"))
        with pytest.raises(ValueError, match="input snapshots not stored"):
            golden.store_items(session, project, items)
        with pytest.raises(ValueError, match="belongs to other"):
            golden.store_items(session, project, other)


def test_golden_set_versions(engine: Engine) -> None:
    second = content_hash("second inputs")
    items = generate()
    approved = sorted(i.id for i in items if any(s.type == "signature" for s in i.sources))
    pending = next(i.id for i in items if i.id not in approved)
    keys = [i.id for i in items]
    with Session(engine) as session, session.begin():
        project = setup(session, SNAPSHOT, second)
        golden.store_items(session, project, items)

        first, created = golden.golden_set_version(
            session, project, input_hash=SNAPSHOT, generator_version=2, identity_keys=keys,
            commit_sha="a" * 40,
        )  # fmt: skip
        assert created and first.parent_id is None
        assert [i.id for i in golden.version_items(session, first)] == approved

        # A commit that changed only code: same inputs, same version, one more commit.
        golden.review(session, project, pending, "approved", "jana")
        same, created = golden.golden_set_version(
            session, project, input_hash=SNAPSHOT, generator_version=2, identity_keys=keys,
            commit_sha="b" * 40,
        )  # fmt: skip
        assert not created and same.id == first.id
        assert [i.id for i in golden.version_items(session, same)] == approved  # frozen
        commits = session.scalars(
            select(models.GoldenSetCommit.commit_sha).where(
                models.GoldenSetCommit.version_id == first.id
            )
        )
        assert sorted(commits) == ["a" * 40, "b" * 40]

        # New inputs: a child version, now with the item approved meanwhile.
        child, created = golden.golden_set_version(
            session, project, input_hash=second, generator_version=2, identity_keys=keys
        )
        assert created and child.parent_id == first.id
        expected = balance_l0(i for i in items if i.id in {*approved, pending})
        assert [i.id for i in golden.version_items(session, child)] == [i.id for i in expected]
        # Unchanged items are referenced, not copied.
        assert session.scalar(select(func.count()).select_from(models.TestItem)) == len(items)

        with pytest.raises(ValueError, match="items not stored"):
            golden.golden_set_version(
                session, project, input_hash=second, generator_version=3, identity_keys=["nope"]
            )


def test_item_rows_are_the_export_shape() -> None:
    """Without a database: the row mapper and its way back."""
    (*_, item) = generate()
    row = rows.test_item(rows.item_doc(item), project_id=1, input_snapshot_id=2, origin_run_id=3)
    assert (row.identity_key, row.chunk_key, row.symbol_path) == (
        item.id,
        item.chunk_id,
        item.reference.subject.symbol,
    )
    assert row.reference["kind"] == item.question_kind
    assert rows.item_from_row(row, project="pkg", input_hash=SNAPSHOT) == item
    row.reference = {**row.reference, "exists": True}  # edited by hand: its key no longer fits
    with pytest.raises(ValueError, match="identity"):
        rows.item_from_row(row, project="pkg", input_hash=SNAPSHOT)


def test_a_closed_pr_rejects_only_its_own_open_candidates(engine: Engine) -> None:
    *trusted, pending = generate()

    def candidate(symbol: str) -> tasks.TestItem:
        return replace(pending, reference=ExistsReference(Subject(symbol), False))

    with Session(engine) as session, session.begin():
        project = setup(session)

        def run(public_id: str, trigger: str, pr: int | None) -> models.Run:
            row = models.Run(
                public_id=public_id, project_id=project.id, trigger=trigger, status="done",
                pr_number=pr, tool_version="0",
            )  # fmt: skip
            session.add(row)
            session.flush()
            return row

        pr7, pr8, main = (
            run("pr7", "pull_request", 7),
            run("pr8", "pull_request", 8),
            run("m", "push", None),
        )
        own, kept_by_main, in_golden = candidate("pkg.a"), candidate("pkg.b"), candidate("pkg.c")
        other_pr = candidate("pkg.d")
        # review of #96: the main run answered it (a result row, no run_test_item) ...
        answered_by_main = candidate("pkg.e")
        # ... and an open PR 8 reuses an item PR 7 generated first
        shared_with_pr8 = candidate("pkg.f")
        mine = [*trusted, own, kept_by_main, in_golden, answered_by_main, shared_with_pr8]
        stored = {
            s.identity_key: s.test_item_id
            for s in golden.store_items(session, project, mine, run=pr7)
        }
        golden.store_items(session, project, [other_pr], run=pr8)
        session.add(
            models.RunTestItem(
                run_id=main.id, test_item_id=stored[kept_by_main.id], role="candidate"
            )
        )
        for asking, item in ((main, answered_by_main), (pr8, shared_with_pr8)):
            session.add(
                models.Result(
                    run_id=asking.id,
                    test_item_id=stored[item.id],
                    model="m",
                    mode="gold",
                    status="evaluated",
                    score=1.0,
                    passed=True,
                    error_category="success",
                )  # fmt: skip
            )
        snapshot_id = session.scalars(select(models.InputSnapshot.id)).one()
        version = models.GoldenSetVersion(
            project_id=project.id, input_snapshot_id=snapshot_id, generator_version=2
        )
        session.add(version)
        session.flush()
        session.add(models.GoldenSetItem(version_id=version.id, test_item_id=stored[in_golden.id]))
        session.flush()

        assert golden.reject_pr_candidates(session, project, 7) == 1
        assert golden.reject_pr_candidates(session, project, 7) == 0  # nothing more the second time
        state = golden.states(session, project)
        assert state[own.id] == "rejected"
        kept = (kept_by_main, in_golden, other_pr, answered_by_main, shared_with_pr8)
        assert {state[i.id] for i in kept} == {"candidate"}
        assert {state[i.id] for i in trusted} == {"approved"}  # a decision already stands
        decision = session.scalars(
            select(models.ReviewDecision).where(models.ReviewDecision.reviewer == golden.PR_CLOSED)
        ).one()
        assert decision.reason == "PR #7 closed without merging"


def test_closing_the_other_pr_keeps_an_item_this_pr_still_asks(engine: Engine) -> None:
    """PR 8 generated it first, PR 7 asks it too (run_test_item): closing PR 8 keeps it."""
    *_, pending = generate()
    with Session(engine) as session, session.begin():
        project = setup(session)
        runs = {}
        for public_id, pr in (("pr7", 7), ("pr8", 8)):
            runs[pr] = models.Run(
                public_id=public_id, project_id=project.id, trigger="pull_request",
                status="done", pr_number=pr, tool_version="0",
            )  # fmt: skip
            session.add(runs[pr])
        session.flush()
        (stored,) = golden.store_items(session, project, [pending], run=runs[8])
        session.add(
            models.RunTestItem(
                run_id=runs[7].id, test_item_id=stored.test_item_id, role="candidate"
            )
        )
        session.flush()
        assert golden.reject_pr_candidates(session, project, 8) == 0
        assert golden.states(session, project)[pending.id] == "candidate"


def test_generated_changelog_items_wait_for_review_and_golden_balances_after_rejection(
    engine: Engine,
) -> None:
    inventory = replace(
        INVENTORY,
        changes=tuple(Change(f"pkg.old{n}", "removed", "2.0", CHANGELOG) for n in range(3)),
    )
    result = generate_l0(inventory, context=CONTEXT, chunks=CHUNKS)
    pending = tuple(i for i in result.items if i.sources == CHANGELOG)
    assert len(pending) == 3
    with Session(engine) as session, session.begin():
        project = setup(session)
        golden.store_items(session, project, result.items)
        state = golden.states(session, project)
        assert all(state[i.id] == "candidate" for i in pending)
        golden.review(session, project, pending[0].id, "rejected", "reviewer")
        for item in pending[1:]:
            golden.review(session, project, item.id, "approved", "reviewer")
        version, _ = golden.golden_set_version(
            session,
            project,
            input_hash=SNAPSHOT,
            generator_version=CONTEXT.generator_version,
            identity_keys=[i.id for i in result.items],
        )
        frozen = golden.version_items(session, version)
        assert pending[0].id not in {i.id for i in frozen}
        counts = Counter(
            i.reference.exists for i in frozen if isinstance(i.reference, ExistsReference)
        )
        assert counts[True] == counts[False] > 0
        assert all(golden.states(session, project)[i.id] == "approved" for i in frozen)
        assert {i.id for i in pending[1:]} <= {i.id for i in frozen}
        # A later approval does not rewrite the frozen version, but it can license MCQs.
        golden.review(session, project, pending[0].id, "approved", "reviewer")
        # Review reads are explicit: existing frozen text alone never licenses an MCQ removal.
        approved = {
            key for key, value in golden.states(session, project).items() if value == "approved"
        }
        regenerated = generate_l0(
            inventory,
            context=CONTEXT,
            chunks=CHUNKS,
            existing=golden.existing_items(session, project),
            approved_removals=approved,
        )

        choices = [
            i.reference for i in regenerated.items if isinstance(i.reference, ChoiceReference)
        ]
        assert choices and any(
            {o.text for o in ref.options if o.id != ref.correct_id}
            == {f"pkg.old{n}" for n in range(3)}
            for ref in choices
        )
        assert pending[0].id not in {i.id for i in golden.version_items(session, version)}
        stored_pending = golden.store_items(session, project, pending)
        pending_ids = {s.test_item_id for s in stored_pending}
        automatic = session.scalars(
            select(models.ReviewDecision).where(
                models.ReviewDecision.test_item_id.in_(pending_ids),
                models.ReviewDecision.reviewer == golden.AUTO,
            )
        ).all()
        assert automatic == []
