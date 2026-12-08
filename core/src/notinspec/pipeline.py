"""From one snapshot to results of L0–L3: items per level, then items × models × modes.

`plan_items` generates the items of every level the profile asks for. A level whose generator is
missing, crashes or finds nothing gets a `LevelState` that says why, and the run goes on with the
other levels (SPEC §1.1: a level that is not ready is shown as unavailable, never hidden).
`evaluate` asks the models and stores each result as it comes (`notinspec.runner.executor`).
`run_pipeline` does both on an `Ingestion`; the CLI (`notinspec run`) and the worker call it.
`cross_check` runs the cross-checks of SPEC §6.5 on the same input; its K5a result goes to L2.
"""

import logging
from collections import defaultdict
from collections.abc import Callable, Mapping, MutableMapping, Sequence
from dataclasses import dataclass
from functools import partial

from notinspec.adapters.python import ApiIndex
from notinspec.chunking import Chunk
from notinspec.claims import GroundedClaim
from notinspec.claims.store import CallLog
from notinspec.crosscheck import (
    K5aResult,
    check_calls_against_changes,
    check_calls_against_signatures,
    check_claims_against_signatures,
    check_claims_within_chunks,
    check_documented_types,
)
from notinspec.examples import Example, ExampleCallRecords, example_call_records
from notinspec.findings import Finding
from notinspec.ingestion import Ingestion
from notinspec.inventory import Conflict, Inventory, build_inventory
from notinspec.jev.client import CostCapReached
from notinspec.nli import NliModel
from notinspec.results import (
    LEVELS,
    Level,
    LevelState,
    Mode,
    ModelRun,
    ResultStore,
    RunResults,
    item_info,
)
from notinspec.retrieval import BM25
from notinspec.runner import ModelClient
from notinspec.runner.executor import (
    Evaluate,
    EvaluatorUnavailable,
    ExecutionItem,
    Prompt,
    StopReason,
    execute,
)
from notinspec.tasks import GenerationContext, generate_l0, generate_l1
from notinspec.tasks.l2 import (
    PROVIDER_ERROR,
    ClaimPrompt,
    ClaimQuestion,
    ClaimQuestionWriter,
    WriterSkip,
    generate_l2,
)
from notinspec.tasks.l3 import generate_l3
from notinspec.tasks.models import ExistsReference, GenerationResult, TestItem
from notinspec.timing import measure
from notinspec.verify.comprehension import comprehension_prompt, evaluate_comprehension
from notinspec.verify.l3 import evaluate_usage, usage_prompt
from notinspec.verify.recall import evaluate_recall, recall_prompt

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Profile:
    """What one run asks: levels, modes and at most `per_level` items per level (None: all).

    The live demo uses `DEMO`: a whole project in every mode does not fit a live slot (Groq's
    free tier gives a few `gold` items per minute, docs/plans/live-demo-2026-12-09.md, point 4).
    """

    levels: tuple[Level, ...] = ("L0", "L1", "L2", "L3")
    modes: tuple[Mode, ...] = ("none", "gold")
    per_level: int | None = None

    def __post_init__(self) -> None:
        if not self.levels or not set(self.levels) <= set(LEVELS):
            raise ValueError(f"profile levels must be some of {', '.join(LEVELS)}")
        if not self.modes:
            raise ValueError("profile needs at least one mode")
        if self.per_level is not None and self.per_level < 1:
            raise ValueError("per_level must be positive")


DEMO = Profile(per_level=10)

# k of docs/SCORING_PLAN.md §4.1: answers per item in the modes of the docs score (§3.1), so an
# item's result is a share and its noise is measured. Every other mode is asked once.
ANSWERS_PER_ITEM = 3
SCORED_MODES: tuple[Mode, ...] = ("gold",)


def scored_answers(k: int = ANSWERS_PER_ITEM) -> dict[Mode, int]:
    """`evaluate`'s `answers_per_item`: k answers in the scored modes, one in the others."""
    return dict.fromkeys(SCORED_MODES, k)


def model_under_test(model: str, provider: str) -> ModelRun:
    """Request settings shared by the demo CLI and hosted worker."""
    if provider == "groq" and model == "openai/gpt-oss-20b":
        # The completion cap includes its reasoning as well as the visible answer.
        return ModelRun(
            model, provider, {"max_tokens": 2048, "temperature": 0.0, "reasoning_effort": "low"}
        )
    if provider == "fiit":
        # thinking off, as for the extractors (SPEC §8). Measured through the proxy 2026-12-08:
        # DeepSeek reasons ~400 tokens by default and then ran into a limit of 800
        if model in ("qwen3.8-flash-next", "gemma4-26b-a4b-hpc"):
            return ModelRun(
                model, provider, {"max_tokens": 512, "temperature": 0.0, "thinking": False}
            )
        if model == "deepseek-v4.1-flash-openrouter":
            return ModelRun(
                model, provider, {"max_tokens": 512, "temperature": 0.0, "reasoning_enabled": False}
            )
        if model == "gpt-6-luna-fiit":
            # it reasons at its default effort (76–235 tokens measured), and the cap counts them
            return ModelRun(model, provider, {"max_tokens": 2048, "temperature": 0.0})
    return ModelRun(model, provider, {"max_tokens": 512, "temperature": 0.0})


@dataclass(frozen=True)
class GenerationInput:
    inventory: Inventory
    conflicts: Sequence[Conflict]
    chunks: Sequence[Chunk]
    context: GenerationContext
    existing: Sequence[TestItem] = ()
    # the parsed examples of `chunks`, calls mapped onto `inventory`: what L3 builds on
    examples: Sequence[tuple[Example, ExampleCallRecords]] = ()


class LevelSkipped(Exception):
    """Raised by a generator whose input this run does not have; the text is the reason."""


type Generator = Callable[[GenerationInput], GenerationResult]
type Presenter = Callable[[Sequence[TestItem], Sequence[Chunk]], tuple[ExecutionItem, ...]]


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


def _execution_items(
    items: Sequence[TestItem],
    chunks: Sequence[Chunk],
    ask: Callable[[TestItem], tuple[Prompt, Evaluate | None]],
) -> tuple[ExecutionItem, ...]:
    context = GoldContext(chunks)
    out = []
    for item in items:
        chunk = context.chunks[item.chunk_id]
        prompt, evaluate_answer = ask(item)
        info = item_info(item, breadcrumb=chunk.breadcrumb, source=chunk.source)
        out.append(ExecutionItem(info, prompt, evaluate_answer, context.render(item.chunk_ids)))
    return tuple(out)


def recall_items(items: Sequence[TestItem], chunks: Sequence[Chunk]) -> tuple[ExecutionItem, ...]:
    return _execution_items(
        items, chunks, lambda item: (partial(recall_prompt, item), partial(evaluate_recall, item))
    )


def comprehension_items(
    items: Sequence[TestItem], chunks: Sequence[Chunk], nli: NliModel
) -> tuple[ExecutionItem, ...]:
    """L2 items, evaluated by NLI. `recall_items` is for L0 and L1."""
    return _execution_items(
        items,
        chunks,
        lambda item: (
            partial(comprehension_prompt, item),
            partial(evaluate_comprehension, item, nli),
        ),
    )


def usage_items(items: Sequence[TestItem], chunks: Sequence[Chunk]) -> tuple[ExecutionItem, ...]:
    inventory = build_inventory(chunks).inventory
    api = ApiIndex(inventory)
    return _execution_items(
        items,
        chunks,
        lambda item: (
            partial(usage_prompt, item),
            partial(evaluate_usage, item, api, inventory.changes),
        ),
    )


def _l0_l1(generate: Callable[..., GenerationResult]) -> Generator:
    def run(given: GenerationInput) -> GenerationResult:
        return generate(
            given.inventory,
            context=given.context,
            chunks=given.chunks,
            conflicts=given.conflicts,
            existing=given.existing,
        )

    return run


# after this many provider errors in a row the writer is not asked any more in this run
MAX_WRITER_ERRORS = 3


class _WriterGuard:
    """Stops asking a provider that is down: otherwise L2 would try the claims of every section,
    each with its own retries and timeouts."""

    def __init__(self, writer: ClaimQuestionWriter) -> None:
        self.writer = writer
        self.name = writer.name
        self.errors = 0  # in a row
        self.failed = False

    def write(self, prompt: ClaimPrompt) -> ClaimQuestion | WriterSkip:
        if self.errors >= MAX_WRITER_ERRORS:
            return WriterSkip(PROVIDER_ERROR)
        answer = self.writer.write(prompt)
        if isinstance(answer, WriterSkip) and answer.reason == PROVIDER_ERROR:
            self.errors += 1
            self.failed = True
        else:
            self.errors = 0
        return answer


def l2_generator(
    claims: Sequence[GroundedClaim] | None,
    writer: ClaimQuestionWriter,
    nli: NliModel,
    *,
    cap: int | None,
    k5a: K5aResult | None = None,
) -> Generator:
    """L2 needs the run's claims, so it is built per run: `{**GENERATORS, "L2": l2_generator(…)}`.

    `claims`: None when the run has none (claims are off). `cap`: the profile's `per_level`. The
    generator must get it too: `plan_items` cuts the list only after every question was written
    by the LLM. It can take minutes, so never call it inside a database transaction. `k5a`: the
    run's K5a result (`cross_check`); L2 then skips the claims K5a did not keep. None: no filter.
    """

    def run(given: GenerationInput) -> GenerationResult:
        if claims is None:
            raise LevelSkipped("This run has no grounded claims")
        guard = _WriterGuard(writer)
        result = generate_l2(
            claims,
            given.inventory,
            given.chunks,
            context=given.context,
            writer=guard,
            nli=nli,
            cap=len(claims) if cap is None else cap,  # at most one item per section anyway
            existing=given.existing,
            k5a=k5a,
        )
        if guard.failed:
            # in the log: an `available` level has no reason
            if result.stopped is not None:  # `skipped` does not have the claims left
                log.warning(
                    "L2: the question writer stopped (%s), the claims left were not asked, "
                    "%d items",
                    result.stopped,
                    len(result.items),
                )
            else:
                lost = sum(s.reason == f"writer-skip: {PROVIDER_ERROR}" for s in result.skipped)
                log.warning(
                    "L2: the question writer did not answer, %d claims skipped, %d items",
                    lost,
                    len(result.items),
                )
            if not result.items:  # not "the docs give no question"
                raise RuntimeError("the question writer did not answer")
        return result

    return run


def l2_presenter(nli: NliModel | None) -> Presenter:
    """None: a started run has L2 items, but NLI is off now. The items stay in the run. At the
    first one without a result the run pauses, before the model is asked, and goes on when NLI
    is back."""
    if nli is None:
        return _paused_l2_items
    return partial(comprehension_items, nli=nli)


def _paused_l2_items(
    items: Sequence[TestItem], chunks: Sequence[Chunk]
) -> tuple[ExecutionItem, ...]:
    def prompt(paraphrase: int, option_order: tuple[str, ...] | None) -> str:
        raise EvaluatorUnavailable("L2 needs the NLI model, and it is off on this server")

    return _execution_items(items, chunks, lambda item: (prompt, None))


# A level without a generator is `not-implemented`; L3 joins when its generator is merged.
# L2 needs inputs of the run: add it with `l2_generator` and `l2_presenter`.
GENERATORS: Mapping[Level, Generator] = {
    "L0": _l0_l1(generate_l0),
    "L1": _l0_l1(generate_l1),
    "L3": generate_l3,
}
# How the executor asks and evaluates the items of a level.
PRESENTERS: Mapping[Level, Presenter] = {
    "L0": recall_items,
    "L1": recall_items,
    "L3": usage_items,
}


@dataclass(frozen=True)
class Plan:
    items: tuple[TestItem, ...]
    levels: tuple[LevelState, ...]  # L0–L4; `available` exactly for the levels with items


def _group(item: TestItem) -> str:
    reference = item.reference
    if isinstance(reference, ExistsReference):
        return f"exists-{'yes' if reference.exists else 'no'}"
    return item.question_kind


def capped(items: Sequence[TestItem], cap: int | None) -> tuple[TestItem, ...]:
    """At most `cap` items, taken in turn from each group, so the sample keeps the generator's mix.

    A group is a question kind, and for yes/no questions the answer: the generator balances yes
    and no over all its items, but a plain prefix of its (hash-ordered) list does not, and a model
    that always says "no" would look good on a skewed sample. Groups take turns in the order they
    first appear; inside a group the generator's order stays, so the same input gives the same
    sample.
    """
    if cap is None or len(items) <= cap:
        return tuple(items)
    groups: dict[str, list[TestItem]] = defaultdict(list)
    for item in items:
        groups[_group(item)].append(item)
    queues = list(groups.values())
    chosen: list[TestItem] = []
    for turn in range(max(len(q) for q in queues)):
        chosen.extend(q[turn] for q in queues if turn < len(q))
    keep = {id(item) for item in chosen[:cap]}
    return tuple(item for item in items if id(item) in keep)


def plan_items(
    given: GenerationInput,
    profile: Profile,
    *,
    generators: Mapping[Level, Generator] = GENERATORS,
) -> Plan:
    """Items of each level in the profile, capped. One level failing never stops the others,
    a spent jev budget (`CostCapReached`, in the L2 self-check) included."""
    items: list[TestItem] = []
    states: list[LevelState] = []
    for level in LEVELS:
        if level == "L4":
            states.append(LevelState(level, "out-of-scope", "L4 needs an OpenAPI mock"))
            continue
        if level not in profile.levels:
            states.append(LevelState(level, "skipped", "Left out by the run profile"))
            continue
        generate = generators.get(level)
        if generate is None:
            states.append(LevelState(level, "not-implemented", _no_generator(level)))
            continue
        try:
            batch = capped(generate(given).items, profile.per_level)
        except LevelSkipped as reason:
            states.append(LevelState(level, "skipped", str(reason)))
            continue
        except CostCapReached as error:
            # the run's jev budget is spent (L2 self-check): only L2 fails. L0, L1 and L3 never
            # call jev, and a failed L2 has no items for L2 evaluation to grade
            log.warning("%s generation stopped: %s", level, error)
            states.append(LevelState(level, "failed", _cap_reached(level, error)))
            continue
        except Exception as error:
            log.exception("%s generation failed", level)
            states.append(LevelState(level, "failed", _one_line(f"{level} generation", error)))
            continue
        if not batch:
            states.append(LevelState(level, "no-items", _no_items(level)))
            continue
        items.extend(batch)
        states.append(LevelState(level, "available"))
    return Plan(tuple(items), tuple(states))


def execution_items(
    plan: Plan,
    chunks: Sequence[Chunk],
    *,
    presenters: Mapping[Level, Presenter] = PRESENTERS,
) -> tuple[tuple[ExecutionItem, ...], tuple[LevelState, ...]]:
    """Present each available level; a level that cannot be presented becomes unavailable."""
    out: list[ExecutionItem] = []
    states: list[LevelState] = []
    for state in plan.levels:
        if state.availability != "available":
            states.append(state)
            continue
        level = state.level
        present = presenters.get(level)
        if present is None:
            states.append(LevelState(level, "not-implemented", f"No {level} evaluator yet"))
            continue
        try:
            out.extend(present([i for i in plan.items if i.level == level], chunks))
        except Exception as error:
            log.exception("%s presentation failed", level)
            states.append(LevelState(level, "failed", _one_line(f"{level} evaluation", error)))
            continue
        states.append(state)
    return tuple(out), tuple(states)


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
    answers_per_item: Mapping[Mode, int] | None = None,
    levels: tuple[LevelState, ...] | None = None,
    modes: tuple[Mode, ...] = ("none", "gold"),
    on_stop: Callable[[StopReason], None] | None = None,
    retrieve: Callable[[str], str] | None = None,
    timings: MutableMapping[str, float] | None = None,
    parallel: bool = False,
    serial_grading: bool = True,
) -> RunResults:
    """Run items × models × modes. `levels` (from `execution_items`) says why a level is empty.
    `answers_per_item`: answers per item in a mode, the rest get one; `parallel`: the models at
    the same time (`runner.executor.execute`)."""
    if levels is None:
        present = {item.info.level for item in items}
        levels = tuple(_level_state(level, available=level in present) for level in LEVELS)
    run = RunResults(
        run_id,
        project,
        created_at,
        tool_version,
        modes,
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
        answers_per_item=answers_per_item,
        on_stop=on_stop,
        retrieve=retrieve,
        timings=timings,
        parallel=parallel,
        serial_grading=serial_grading,
    )


def run_pipeline(
    ingestion: Ingestion,
    run_id: str,
    created_at: str,
    tool_version: str,
    models: tuple[ModelRun, ...],
    *,
    clients: dict[str, ModelClient],
    results: ResultStore,
    calls: CallLog,
    profile: Profile = DEMO,
    existing: Sequence[TestItem] = (),
    generators: Mapping[Level, Generator] = GENERATORS,
    presenters: Mapping[Level, Presenter] = PRESENTERS,
    timings: MutableMapping[str, float] | None = None,
) -> tuple[Plan, RunResults]:
    """One snapshot to results: generate items per level, then ask and evaluate them.

    Returns the plan too: its items are what the golden set freezes (SPEC §6.1).
    """
    with measure(timings, "generation"):
        given = generation_input(
            ingestion.inventory,
            ingestion.conflicts,
            ingestion.chunks,
            ingestion.project,
            ingestion.input_hash,
            existing,
        )
        plan = plan_items(given, profile, generators=generators)
    with measure(timings, "presentation"):
        items, levels = execution_items(plan, ingestion.chunks, presenters=presenters)
        retrieve = BM25(ingestion.chunks).context if "retrieved" in profile.modes else None
    return plan, evaluate(
        run_id,
        ingestion.project,
        created_at,
        tool_version,
        items,
        models,
        clients=clients,
        results=results,
        calls=calls,
        levels=levels,
        modes=profile.modes,
        retrieve=retrieve,
        timings=timings,
    )


def generation_input(
    inventory: Inventory,
    conflicts: Sequence[Conflict],
    chunks: Sequence[Chunk],
    project: str,
    snapshot: str,
    existing: Sequence[TestItem] = (),
) -> GenerationInput:
    context = GenerationContext(project, f"snapshot-{snapshot[:12]}", snapshot)
    examples = example_call_records(chunks, inventory)
    return GenerationInput(inventory, conflicts, chunks, context, existing, examples)


@dataclass(frozen=True)
class CrossChecks:
    findings: tuple[Finding, ...]  # of every check that ran, sorted by key, one per key
    k5a: K5aResult | None  # None: K5a did not run (no claims or no NLI) or failed
    failed: tuple[str, ...] = ()  # one line per check that raised


def cross_check(
    given: GenerationInput,
    claims: Sequence[GroundedClaim] | None,
    nli: NliModel | None,
) -> CrossChecks:
    """The cross-checks a run can do now (SPEC §6.5): K1 and K4 on the examples' call records,
    K2's type check on the chunks, and with claims and NLI K2 on the claims and K5a. K1 and K4
    take their defaults: the inventory's changes (version directives), no docs version. Change
    claims would add only `low` K4 findings, which the author does not see before review.

    A check that raises is logged and left out, the others still run: a failing check fails
    only itself, never the run. NLI runs here, so never call it inside a database transaction.
    """
    failed: list[str] = []

    def attempt[T](name: str, check: Callable[[], T]) -> T | None:
        try:
            return check()
        except Exception as error:
            log.exception("cross-check %s failed", name)
            failed.append(_one_line(name, error))
            return None

    examples, chunks, inventory = given.examples, given.chunks, given.inventory
    found = [
        attempt("K1", lambda: check_calls_against_signatures(examples, chunks, inventory)),
        attempt("K4", lambda: check_calls_against_changes(examples, chunks, inventory)),
        attempt("K2 types", lambda: check_documented_types(chunks)),
    ]
    k5a: K5aResult | None = None
    if claims is not None and nli is not None:
        k2 = attempt(
            "K2",
            lambda: check_claims_against_signatures(claims, given.chunks, given.inventory, nli),
        )
        k5a = attempt("K5a", lambda: check_claims_within_chunks(claims, given.chunks, nli))
        found += [k2.findings if k2 else None, k5a.findings if k5a else None]
    by_key: dict[str, Finding] = {}
    for findings in found:
        for finding in findings or ():
            by_key.setdefault(finding.key, finding)  # the first check's, as the DB keeps it
    return CrossChecks(tuple(by_key[k] for k in sorted(by_key)), k5a, tuple(failed))


def _level_state(level: Level, *, available: bool) -> LevelState:
    if available:
        return LevelState(level, "available")
    if level in ("L0", "L1"):
        return LevelState(level, "no-items", "No eligible tasks for this snapshot")
    if level == "L4":
        return LevelState(level, "out-of-scope", "L4 needs an OpenAPI mock")
    return LevelState(level, "not-implemented", "This stage has no enabled evaluator for the level")


def _no_generator(level: Level) -> str:
    if level == "L2":  # needs the claims of the run; `notinspec run` has none yet (SCRUM-65)
        return "L2 runs only in the hosted worker for now"
    return f"No {level} generator yet"


def _no_items(level: Level) -> str:
    if level in ("L1", "L3"):
        return "The documentation has no API signatures to ask about"
    if level == "L2":
        return "No claim of this documentation gives a question"
    return "No eligible tasks in this documentation"


def _cap_reached(level: Level, error: CostCapReached) -> str:
    """Public reason of a level stopped by the run's jev cost cap; the error names the cap."""
    text = " ".join(str(error).split())[:200] or "the run's jev cost cap was reached"
    return f"{level} generation stopped: {text}"


def _one_line(stage: str, error: Exception) -> str:
    text = " ".join(str(error).split())[:200]
    return f"{stage} failed: {type(error).__name__}" + (f": {text}" if text else "")
