"""Two runs of the fixture project, a main run and a PR that edits the docs: the PR's items fall
into the groups of SCORING_PLAN §3.2. The real generators, presenters and executor; the model is
a stub that always answers "yes" (no LLM)."""

import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

from notinspec.chunking import Chunk, chunk_blocks
from notinspec.claims.store import MemoryCallLog
from notinspec.inventory import build_inventory
from notinspec.pipeline import (
    Profile,
    evaluate,
    execution_items,
    generation_input,
    model_under_test,
    plan_items,
    scored_answers,
)
from notinspec.results import MemoryResultStore
from notinspec.runner import ChatRequest, Completion, ModelClient
from notinspec.runner.openai_compat import parse_completion
from notinspec.scoring_groups import Answer, GroupItem, RunAnswers, chance, score_groups
from notinspec.section_diff import ChunkState, changed_sections
from notinspec.sphinx import read_sphinx_xml
from notinspec.tasks import TestItem as Item

FIXTURE = Path(__file__).parent / "fixtures" / "sphinx" / "xml-plain"
PROJECT = "fixturelib"
MODEL = model_under_test("test/model", "stub")

INDEX = "                    <index entries=\"['single',\\ '{name}()\\ (Pool\\ method)'"
ACQUIRE = (
    INDEX.format(name="acquire")
    + """,\\ 'Pool.acquire',\\ '',\\ None]"></index>
                    <desc classes="py method" desctype="method" domain="py" no-contents-entry="0" \
no-index="0" no-index-entry="0" no-typesetting="0" nocontentsentry="0" noindex="0" \
noindexentry="0" objtype="method">
                        <desc_signature _toc_name="Pool.acquire()" _toc_parts="Pool acquire" \
class="Pool" classes="sig sig-object py" fullname="Pool.acquire" ids="Pool.acquire" \
module="True"><desc_name classes="sig-name descname" xml:space="preserve">acquire</desc_name>\
<desc_parameterlist xml:space="preserve"></desc_parameterlist></desc_signature>
                        <desc_content>
                            <paragraph>Take a connection.</paragraph>
                        </desc_content>
                    </desc>
"""
)
SIZE = "                    <index entries=\"['single',\\ 'size\\ (Pool"


def pr_edit(guide: str) -> str:
    """A changed paragraph (ping), a renamed parameter (Pool.release: conn → connection), a new
    section (Pool.drain) and a deleted one (Pool.acquire)."""
    assert ACQUIRE in guide and SIZE in guide
    drain = ACQUIRE.replace("acquire", "drain").replace(
        "Take a connection.", "Close every idle connection."
    )
    edits = [
        ("<paragraph>Send pings.</paragraph>", "<paragraph>Send ICMP echo pings.</paragraph>"),
        (">conn</desc_sig_name>", ">connection</desc_sig_name>"),
        (ACQUIRE, ""),
        (SIZE, drain + SIZE),
    ]
    for old, new in edits:
        assert guide.count(old) == 1, old
        guide = guide.replace(old, new)
    return guide


class YesModel:
    """Answers "yes" to everything; the answers only need to be stable, not right."""

    def complete(self, request: ChatRequest) -> Completion:
        body = {"choices": [{"message": {"content": "yes"}, "finish_reason": "stop"}]}
        return parse_completion(body, request.model)


def run(
    tmp: Path, name: str, edit: Callable[[str], str], per_level: int | None = None
) -> tuple[list[Chunk], tuple[Item, ...], Any]:
    xml = tmp / name
    shutil.copytree(FIXTURE, xml)
    guide = xml / "guide.xml"
    guide.write_text(edit(guide.read_text(encoding="utf-8")), encoding="utf-8")
    chunks = [c for d in read_sphinx_xml(xml).documents for c in chunk_blocks(d, project=PROJECT)]
    built = build_inventory(chunks)
    given = generation_input(built.inventory, built.conflicts, chunks, PROJECT, "0" * 64)
    plan = plan_items(given, Profile(levels=("L0", "L1", "L3"), per_level=per_level))
    items, levels = execution_items(plan, chunks)
    results = evaluate(
        name,
        PROJECT,
        "2026-12-08T10:00:00+00:00",
        "0.0.0",
        items,
        (MODEL,),
        clients={"stub": ModelClient(YesModel())},
        results=MemoryResultStore(),
        calls=MemoryCallLog(),
        answers_per_item=scored_answers(),  # k answers per item in gold (#210)
        levels=levels,
    )
    return chunks, plan.items, results


def answers(items: tuple[Item, ...], results: Any, sections: dict[str, str]) -> RunAnswers:
    return RunAnswers(
        [
            GroupItem(
                i.id,
                i.level,
                i.operator or i.question_kind,
                chance(i.question_kind),
                frozenset(sections[c] for c in i.chunk_ids),
            )
            for i in items
        ],
        [
            Answer(
                r.item_id,
                r.model,
                r.mode,
                r.paraphrase,
                r.repeat,
                r.call,
                r.status,
                r.score,
                r.category,
            )  # fmt: skip
            for r in results.results
        ],
    )


def states(chunks: list[Chunk]) -> list[ChunkState]:
    return [ChunkState(c.id, c.section_id, c.content_hash, c.breadcrumb) for c in chunks]


def subject(item: Item) -> str:
    s = item.reference.subject  # type: ignore[union-attr]
    return f"{item.question_kind} {s.symbol}{'.' + s.parameter if s.parameter else ''}"


def two_runs(tmp: Path, per_level: int | None = None, *, diff: bool = True) -> Any:
    base_chunks, base_items, base = run(tmp, "main", lambda guide: guide, per_level)
    pr_chunks, pr_items, pr = run(tmp, "pr", pr_edit, per_level)
    changed = {c.section_id for c in changed_sections(states(base_chunks), states(pr_chunks))}
    sections = {c.id: c.section_id for c in [*base_chunks, *pr_chunks]}
    groups = score_groups(
        answers(base_items, base, sections),
        answers(pr_items, pr, sections),
        changed_sections=changed if diff else None,
    )
    return base_items, pr_items, groups


def test_a_pr_that_edits_the_docs_splits_its_items_into_groups(tmp_path: Path) -> None:
    base_items, pr_items, groups = two_runs(tmp_path)
    by_id = {i.id: i for i in (*base_items, *pr_items)}
    (model,) = groups.models
    parts = {
        part: sorted(subject(by_id[o.item_id]) for o in model.outcomes if o.part == part)
        for part in ("A", "B")
    }
    # the changed paragraph and the renamed parameter's section: same items, new requests
    assert parts["A"] == [
        "default ping.count",
        "exists Pool.release",
        "exists Pool.releases",
        "exists ping",
        "exists ping.count",
        "exists ping.counts",
        "exists ping.host",
        "exists ping.hosts",
        "path Pool.release",
        "required-parameters ping",
    ]
    # the new section, and the renamed parameter's replacement
    assert parts["B"] == [
        "exists Pool.drains",
        "path Pool.drain",
        "required-parameters Pool.drain",
        "required-parameters Pool.release",
    ]
    # L0 balances yes and no over all its items: the new section's "no" question pulls in a
    # "yes" from a section the PR did not touch. Not new content, so out of the score
    assert model.unpaired == 1
    assert model.untouched == len(pr_items) - 10 - 4 - 1
    assert model.unanswered == 0
    # every A item was answered k times in both runs, and paired
    assert all(o.answers == o.before_answers > 1 for o in model.outcomes if o.part == "A")
    # the deleted section (4 items) and the renamed parameter's old items (3): listed only
    assert (groups.removed, groups.dropped) == (7, 0)
    assert groups.baseline_items == len(base_items) and not groups.removed_warning
    assert len(model.references) == len(base_items)


def test_the_cap_shifts_items_of_unchanged_sections_out_of_the_score(tmp_path: Path) -> None:
    """With 10 items per level (the demo cap), the PR's edits shift which items of unchanged
    sections the cap keeps. Without the section diff they would count as removed and new; with
    it they are dropped and unpaired, out of the score."""
    _, _, groups = two_runs(tmp_path / "diff", 10)
    (model,) = groups.models
    assert (model.part_b, model.unpaired, groups.removed, groups.dropped) == (1, 1, 1, 1)
    _, _, blind = two_runs(tmp_path / "blind", 10, diff=False)
    assert (blind.models[0].part_b, blind.models[0].unpaired, blind.removed) == (2, 0, 2)
