"""Run evaluation on the frozen tasks and chunks prepared by the earlier stages."""

from collections import defaultdict
from collections.abc import Sequence
from functools import partial

from notinspec.chunking import Chunk
from notinspec.claims.store import CallLog
from notinspec.examples import Example
from notinspec.nli import NliModel
from notinspec.results import (
    LEVELS,
    Level,
    LevelState,
    ModelRun,
    ResultStore,
    RunResults,
    item_info,
)
from notinspec.runner import ModelClient
from notinspec.runner.executor import ExecutionItem, execute
from notinspec.tasks.models import TestItem
from notinspec.verify.comprehension import comprehension_prompt, evaluate_comprehension
from notinspec.verify.recall import evaluate_recall, recall_prompt


class GoldContext:
    """Index whole sections once and preserve part order when they are split."""

    def __init__(self, chunks: Sequence[Chunk]) -> None:
        self.chunks = {chunk.id: chunk for chunk in chunks}
        self._sections: dict[str, list[Chunk]] = defaultdict(list)
        for chunk in sorted(chunks, key=lambda c: (c.section_id, c.part)):
            self._sections[chunk.section_id].append(chunk)

    def render(self, chunk_ids: Sequence[str], *, leave_out: Example | None = None) -> str:
        sources = [self.chunks[key] for key in chunk_ids]
        section_ids = {chunk.section_id for chunk in sources}
        if leave_out is not None and leave_out.section_id not in section_ids:
            raise ValueError("leave-one-out example is outside the gold context")
        sections = sorted(
            (self._sections[key] for key in section_ids),
            key=lambda parts: (parts[0].source, parts[0].start_line),
        )
        return "\n\n".join(
            "\n\n".join(_without_example(chunk, leave_out) for chunk in parts) for parts in sections
        )


def _without_example(chunk: Chunk, example: Example | None) -> str:
    if example is None or example.chunk_id != chunk.id:
        return chunk.text
    start = example.start_line - chunk.start_line
    end = example.end_line - chunk.start_line + 1
    lines = chunk.text.split("\n")
    if not 0 <= start < end <= len(lines):
        raise ValueError("example line range is outside its chunk")
    return "\n".join(lines[:start] + lines[end:])


def recall_items(items: Sequence[TestItem], chunks: Sequence[Chunk]) -> tuple[ExecutionItem, ...]:
    context = GoldContext(chunks)
    return tuple(
        ExecutionItem(
            info=item_info(
                item,
                breadcrumb=context.chunks[item.chunk_id].breadcrumb,
                source=context.chunks[item.chunk_id].source,
            ),
            prompt=partial(recall_prompt, item),
            evaluate=partial(evaluate_recall, item),
            gold=context.render(item.chunk_ids),
        )
        for item in items
    )


def comprehension_items(
    items: Sequence[TestItem], chunks: Sequence[Chunk], nli: NliModel
) -> tuple[ExecutionItem, ...]:
    """L2 items, evaluated by NLI. `recall_items` is for L0 and L1."""
    context = GoldContext(chunks)
    return tuple(
        ExecutionItem(
            info=item_info(
                item,
                breadcrumb=context.chunks[item.chunk_id].breadcrumb,
                source=context.chunks[item.chunk_id].source,
            ),
            prompt=partial(comprehension_prompt, item),
            evaluate=partial(evaluate_comprehension, item, nli),
            gold=context.render(item.chunk_ids),
        )
        for item in items
    )


def evaluate(
    run_id: str,
    project: str,
    created_at: str,
    tool_version: str,
    items: Sequence[ExecutionItem],
    models: tuple[ModelRun, ...],
    *,
    clients: dict[str, ModelClient],
    results: ResultStore,
    calls: CallLog,
    include_paraphrases: bool = False,
) -> RunResults:
    """Run the MVP's none/gold matrix. Later levels supply their own ExecutionItems."""
    present = {item.info.level for item in items}
    levels = tuple(_level_state(level, available=level in present) for level in LEVELS)
    run = RunResults(
        run_id,
        project,
        created_at,
        tool_version,
        ("none", "gold"),
        models,
        levels,
        tuple(item.info for item in items),
        (),
    )
    return execute(
        run,
        items,
        clients=clients,
        store=results,
        calls=calls,
        include_paraphrases=include_paraphrases,
    )


def _level_state(level: Level, *, available: bool) -> LevelState:
    if available:
        return LevelState(level, "available")
    if level in ("L0", "L1"):
        return LevelState(level, "no-items", "No eligible tasks for this snapshot")
    if level == "L4":
        return LevelState(level, "out-of-scope", "L4 requires an OpenAPI mock")
    return LevelState(level, "not-implemented", "This stage has no enabled evaluator for the level")
