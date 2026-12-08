import json
from dataclasses import replace
from functools import partial
from pathlib import Path

import httpx2
import pytest

from notinspec.chunking import Document, chunk_document
from notinspec.claims.store import MemoryCallLog
from notinspec.inventory import Source
from notinspec.pipeline import (
    ANSWERS_PER_ITEM,
    GoldContext,
    evaluate,
    recall_items,
    scored_answers,
)
from notinspec.results import MemoryResultStore, ModelRun, dumps, item_info, loads
from notinspec.runner import (
    ChatRequest,
    Completion,
    FakeProvider,
    ModelClient,
    OpenAICompatProvider,
    QuotaExhausted,
)
from notinspec.runner.client import CacheKey
from notinspec.runner.executor import EvaluatorUnavailable, ExecutionItem, answer_variants
from notinspec.runner.openai_compat import GROQ, chat_payload, parse_completion
from notinspec.tasks.models import (
    ChoiceReference,
    DefaultReference,
    ExistsReference,
    Option,
    PathReference,
    RequiredParametersReference,
    Subject,
    TaskText,
)
from notinspec.tasks.models import TestItem as Item
from notinspec.tasks.serialization import loads as load_tasks
from notinspec.verify.recall import evaluate_recall, recall_prompt


def item(chunk, reference, text="Question?") -> Item:
    return Item(
        "sample",
        chunk.id,
        (chunk.id,),
        "L0" if isinstance(reference, (ExistsReference, ChoiceReference)) else "L1",
        reference.kind,
        reference,
        (Source("signature", section_id=chunk.section_id),),
        TaskText(text, ("Alternate question?", "Another phrasing?")),
        "snapshot",
        "1.0",
    )


def test_recall_exact_jaccard_and_wrong_formats() -> None:
    chunk = chunk_document(Document("api.md", "# API\n\nReference"), project="sample")[0]
    symbol = Subject("sample.Api")
    case = [
        (ExistsReference(symbol, True), "Yes", 1.0, "success"),
        (ExistsReference(symbol, True), "Yes.", 1.0, "success"),
        (ExistsReference(symbol, True), "**Yes**", 1.0, "success"),
        (ExistsReference(symbol, True), "**Yes.**", 1.0, "success"),
        (ExistsReference(symbol, True), "Yes..", 0.0, "invalid-format"),
        (ExistsReference(symbol, False), "Yes", 0.0, "wrong-answer"),
        (ExistsReference(symbol, True), "Yes, probably", 0.0, "invalid-format"),
        (PathReference(symbol, "sample.Api"), "sample.API", 0.0, "wrong-answer"),
        (PathReference(symbol, "sample.Api"), "sample.Api", 1.0, "success"),
        (PathReference(symbol, "sample.Api"), "sample.Api.", 1.0, "success"),
        (DefaultReference(Subject("sample.Api", "timeout"), "None"), "None", 1.0, "success"),
        (DefaultReference(Subject("sample.Api", "timeout"), "None"), "null", 0.0, "wrong-answer"),
        (
            RequiredParametersReference(symbol, ("size", "name")),
            '["name", "other"]',
            1 / 3,
            "wrong-answer",
        ),
        (RequiredParametersReference(symbol, ()), "[]", 1.0, "success"),
        (RequiredParametersReference(symbol, ()), "[false]", 0.0, "invalid-format"),
    ]
    for reference, text, score, category in case:
        completion = Completion(text, None, "stop", "sample/qwen", {})
        grade = evaluate_recall(item(chunk, reference), completion, None)
        assert (grade.score, grade.category) == (score, category)
        assert grade.detail["raw_answer"] == text

    options = tuple(Option(key, key) for key in ("a", "b", "c", "d"))
    choice = item(chunk, ChoiceReference(symbol, options, "b"))
    for text in ("B.", "(B)", "**(B)**"):
        grade = evaluate_recall(choice, Completion(text, None, "stop", "sample/qwen", {}), None)
        assert grade.category == "success"
        assert grade.detail["raw_answer"] == text


@pytest.mark.parametrize(
    ("expected", "answer", "category"),
    [
        ("'class'", '"class"', "success"),  # Sphinx AutoAPI, class_content
        ("()", "( )", "success"),  # NetworkX, edge_attributes
        ("0.0", "0e0", "success"),  # NetworkX, nonedge
        ("0.0", "0", "wrong-answer"),
        ("True", "1", "wrong-answer"),  # nox, log
        ("(1, 2)", "(1,2)", "success"),
        ('{"a": 1, "b": [True]}', '{"b": [True], "a": 1}', "success"),
        ('{"b": [True]}', '{"b": [1]}', "wrong-answer"),
        ("{1, 2}", "{2, 1}", "success"),
        ("(1, 2)", "[1, 2]", "wrong-answer"),
        ("sentinel.MISSING", "sentinel.MISSING", "success"),
        ("sentinel.MISSING", "sentinel.OTHER", "wrong-answer"),
        ("1", "0 + 1", "wrong-answer"),
    ],
)
def test_recall_compares_default_literals(expected: str, answer: str, category: str) -> None:
    chunk = chunk_document(Document("api.md", "# API\n\nReference"), project="sample")[0]
    reference = DefaultReference(Subject("sample.Api", "default"), expected)
    completion = Completion(answer, None, "stop", "sample/qwen", {})
    grade = evaluate_recall(item(chunk, reference), completion, None)
    assert grade.category == category
    assert grade.version == 3
    assert grade.detail == {"expected": expected, "actual": answer, "raw_answer": answer}


def test_matrix_replays_answers_and_can_resume_after_quota() -> None:
    chunks = chunk_document(
        Document("api.md", "# API\n\nfirst part\n\nsecond part\n\n# Other\n\nunrelated"),
        project="sample",
        soft_limit=3,
    )
    primary = chunks[0]
    symbol = Subject("sample.Api")
    opts = tuple(Option(n, n) for n in ("valid", "one", "two", "three"))
    items = recall_items(
        (
            item(primary, ChoiceReference(symbol, opts, "valid"), "Pick here"),
            item(primary, RequiredParametersReference(symbol, ("name", "size")), "List names"),
        ),
        chunks,
    )
    assert "second part" in GoldContext(chunks).render((primary.id,))
    assert "unrelated" not in items[0].gold
    model = ModelRun("sample/qwen", "groq", {"max_tokens": 40})
    # Use the provider's recorded envelope. These task-specific contents are controlled to check
    # the evaluator and the matrix independently of model accuracy.
    path = Path(__file__).parent / "fixtures" / "groq-qwen.json"
    body = json.loads(path.read_text(encoding="utf-8"))[0]["response"]
    recordings = {}
    for execution in items:
        order = execution.option_order(0)
        for mode in ("none", "gold"):
            messages = execution.messages(mode, 0, order, project="sample")
            if mode == "none":
                assert "No documentation is supplied" in messages[0].content
                assert "what you know about sample" in messages[0].content
                assert "Reference documentation:" not in messages[1].content
            else:
                assert "No documentation is supplied" not in messages[0].content
                assert "Reference documentation:" in messages[1].content
            request = ChatRequest(model.model, messages, **model.params)
            assert ("second part" in request.messages[1].content) == (mode == "gold")
            answer = "ABCD"[order.index("valid")] if order else '["name"]'
            choice = dict(body["choices"][0])
            choice["message"] = {"role": "assistant", "content": answer}
            response = body | {"model": model.model, "choices": [choice]}
            recordings[(model.model, request.prompt_hash())] = response
    replay = FakeProvider(recordings)

    class Provider:
        blocked = True

        def complete(self, request: ChatRequest) -> Completion:
            if self.blocked and replay.calls:
                raise QuotaExhausted("used daily quota")
            return replay.complete(request)

    provider = Provider()
    calls, results = MemoryCallLog(), MemoryResultStore()

    def run():
        return evaluate(
            "same-run",
            "sample",
            "2026-11-30T10:00:00+00:00",
            "0.0.0",
            items,
            (model,),
            clients={"groq": ModelClient(provider)},
            results=results,
            calls=calls,
        )

    paused = run()
    assert paused.models[0].state == "stopped"
    assert len(paused.results) == 1
    provider.blocked = False
    done = run()
    assert len(replay.calls) == 4
    assert len(calls.calls) == 5 and sum(call.error is not None for call in calls.calls) == 1
    assert done.models[0].state == "done"
    assert [(c.level, c.mode, c.tally.mean_score) for c in done.cells] == [
        ("L0", "none", 1.0),
        ("L0", "gold", 1.0),
        ("L1", "none", 0.5),
        ("L1", "gold", 0.5),
    ]
    assert all(
        row.option_order == items[0].option_order(0) for row in done.results if row.level == "L0"
    )
    assert loads(dumps(done)) == done == run()
    assert len(replay.calls) == 4


def test_replay_real_pluggy_recall_answers() -> None:
    path = Path(__file__).parent / "fixtures" / "groq-pluggy-recall.json"
    recorded = json.loads(path.read_bytes())
    tasks = load_tasks(json.dumps(recorded["tasks"]))
    model = ModelRun(**recorded["model"])
    samples = recorded["samples"]
    items = []
    responses = {}
    expected = {}
    for task in tasks.items:
        example = samples[task.id]
        items.append(
            ExecutionItem(
                item_info(task, breadcrumb=example["breadcrumb"], source=example["source"]),
                partial(recall_prompt, task),
                partial(evaluate_recall, task),
                example["gold"],
            )
        )
        for mode, row in example["modes"].items():
            # The public run exports the real answer text, not the raw Groq envelope.
            # Leave out provider metadata unavailable from the historical run.
            responses[(model.model, row["prompt_hash"])] = {
                "choices": [{"message": {"content": row["answer"]}}],
            }
            expected[(task.id, mode)] = row

    replay = FakeProvider(responses)
    result = evaluate(
        "recorded-pluggy",
        "pluggy",
        "2026-12-02T10:30:02+00:00",
        "0.0.0",
        items,
        (model,),
        clients={model.provider: ModelClient(replay)},
        results=MemoryResultStore(),
        calls=MemoryCallLog(),
    )

    assert len(result.results) == len(replay.calls) == len(expected) == 16
    assert {(row.level, row.mode) for row in result.results} == {
        ("L0", "none"),
        ("L0", "gold"),
        ("L1", "none"),
        ("L1", "gold"),
    }
    for actual in result.results:
        row = expected[(actual.item_id, actual.mode)]
        assert (actual.call, actual.answer, actual.category) == (
            row["prompt_hash"],
            row["answer"],
            row["category"],
        )
        assert actual.score == pytest.approx(row["score"])


def test_leave_one_out_removes_only_its_source_block() -> None:
    from notinspec.examples import chunk_examples

    chunk = chunk_document(
        Document(
            "api.md", "# API\n\nExample:\n\n    api.one()\n\nOther example:\n\n    api.two()\n"
        ),
        project="sample",
    )[0]
    first, second = chunk_examples(chunk)
    gold = GoldContext((chunk,)).render((chunk.id,), leave_out=first)
    assert "Example:" in gold and first.code.strip() not in gold
    assert second.code.strip() in gold
    with pytest.raises(ValueError, match="outside"):
        GoldContext((chunk,)).render((chunk.id,), leave_out=replace(first, section_id="another"))


@pytest.mark.parametrize(
    ("status", "failed_attempts", "stops"),
    [
        (401, 1, True),
        (403, 1, True),
        (503, 2, True),
        (504, 2, True),
        (400, 1, False),
        (413, 1, False),
        (200, 2, False),  # JSON without a completion
    ],
)
def test_provider_failure_resumes_only_when_the_prompt_can_be_retried(
    status: int, failed_attempts: int, stops: bool
) -> None:
    chunks = chunk_document(Document("api.md", "# API\n\nReference"), project="sample")
    items = recall_items((item(chunks[0], ExistsReference(Subject("sample.Api"), True)),), chunks)
    model = ModelRun("sample/qwen", "groq", {})
    results, calls = MemoryResultStore(), MemoryCallLog()
    recovering = False

    def send(_: httpx2.Request) -> httpx2.Response:
        if recovering or not calls.calls:
            return httpx2.Response(
                200,
                json={
                    "choices": [{"message": {"content": "yes"}, "finish_reason": "stop"}],
                },
            )
        return httpx2.Response(
            status,
            json=({"choices": []} if status == 200 else {"error": {"message": "test failure"}}),
        )

    provider = OpenAICompatProvider(GROQ, "sk-test", transport=httpx2.MockTransport(send))
    client = ModelClient(provider, max_attempts=2, sleep=lambda _: None)

    def run():
        return evaluate(
            "same-run",
            "sample",
            "2026-11-30T10:00:00+00:00",
            "0.0.0",
            items,
            (model,),
            clients={"groq": client},
            results=results,
            calls=calls,
        )

    initial = run()
    assert len(calls.calls) == 1 + failed_attempts
    assert [row.status for row in initial.results] == (
        ["evaluated"] if stops else ["evaluated", "no-answer"]
    )
    assert initial.models[0].state == ("stopped" if stops else "done")
    if stops:
        assert f"HTTP {status}" in (initial.models[0].reason or "")

    recovering = True
    resumed = run()
    assert resumed.models[0].state == "done"
    assert resumed.results[0] == initial.results[0]
    assert resumed.results[1].status == ("evaluated" if stops else "no-answer")
    assert len(calls.calls) == 1 + failed_attempts + int(stops)


def _one_item_each(chunks, evaluators):  # type: ignore[no-untyped-def]
    subjects = [Subject(f"sample.Api{n}") for n in range(len(evaluators))]
    # different texts: the client answers the same prompt from its cache
    items = recall_items(
        [item(chunks[0], ExistsReference(s, True), f"Is {s.symbol} there?") for s in subjects],
        chunks,
    )
    return tuple(
        replace(i, evaluate=e or i.evaluate) for i, e in zip(items, evaluators, strict=True)
    )


def _run_yes(items, results, asked):  # type: ignore[no-untyped-def]
    class Yes:
        def complete(self, request: ChatRequest) -> Completion:
            asked.append(request)
            return Completion("yes", None, "stop", request.model, {"content": "yes"})

    return evaluate(
        "same-run",
        "sample",
        "2026-12-01T10:00:00+00:00",
        "0.0.0",
        items,
        (ModelRun("sample/qwen", "groq", {}),),
        clients={"groq": ModelClient(Yes())},
        results=results,
        calls=MemoryCallLog(),
        modes=("none",),
    )


def test_evaluator_error_is_one_result_not_the_run(caplog: pytest.LogCaptureFixture) -> None:
    chunks = chunk_document(Document("api.md", "# API\n\nReference"), project="sample")

    def broken(completion, order, paraphrase):  # type: ignore[no-untyped-def]
        raise MemoryError("/srv/private/model.bin does not fit")

    items = _one_item_each(chunks, [broken, None])
    asked: list[ChatRequest] = []
    run = _run_yes(items, MemoryResultStore(), asked)
    by_item = {r.item_id: r for r in run.results}
    failed, good = (by_item[i.info.id] for i in items)
    assert (failed.status, failed.answer, failed.category) == ("not-evaluated", "yes", None)
    assert failed.reason == "evaluation failed: MemoryError"  # public: no message, no paths
    assert failed.call is not None  # the raw answer is kept
    assert "/srv/private/model.bin" in caplog.text
    assert good.category == "success"
    assert (run.models[0].state, len(asked)) == ("done", 2)


def test_unavailable_evaluator_stops_the_model_and_a_later_pass_goes_on() -> None:
    chunks = chunk_document(Document("api.md", "# API\n\nReference"), project="sample")

    def off(completion, order, paraphrase):  # type: ignore[no-untyped-def]
        raise EvaluatorUnavailable("NLI is off")

    results, asked = MemoryResultStore(), []
    first = _run_yes(_one_item_each(chunks, [off, off]), results, asked)
    assert (first.models[0].state, first.models[0].reason) == ("stopped", "NLI is off")
    assert first.results == ()  # nothing append-only that a later pass could not replace
    again = _run_yes(_one_item_each(chunks, [None, None]), results, asked)
    assert again.models[0].state == "done"
    assert [r.category for r in again.results] == ["success", "success"]


# --- k answers per item in the scored modes (docs/SCORING_PLAN.md §4.1) ----------------------


def _choice_and_list() -> tuple[ExecutionItem, ...]:
    chunks = chunk_document(Document("api.md", "# API\n\nReference"), project="sample")
    symbol = Subject("sample.Api")
    options = tuple(Option(n, n) for n in ("valid", "one", "two", "three"))
    return recall_items(
        (
            item(chunks[0], ChoiceReference(symbol, options, "valid"), "Pick here"),
            item(chunks[0], RequiredParametersReference(symbol, ("name",)), "List names"),
        ),
        chunks,
    )


class _Correct:
    """Groq's recorded envelope (fixtures/groq-qwen.json) with the correct answer of the two
    items above: the letter of `valid` in the order asked, or the list."""

    def __init__(self) -> None:
        path = Path(__file__).parent / "fixtures" / "groq-qwen.json"
        self.body = json.loads(path.read_text(encoding="utf-8"))[0]["response"]
        self.calls: list[ChatRequest] = []

    def complete(self, request: ChatRequest) -> Completion:
        self.calls.append(request)
        task = request.messages[-1].content
        answer = '["name"]'
        for letter in "ABCD":
            if f"{letter}. valid" in task or f"{letter}) valid" in task:
                answer = letter
        choice = dict(self.body["choices"][0], message={"role": "assistant", "content": answer})
        return parse_completion(self.body | {"model": request.model, "choices": [choice]}, "m")


class _EarlierRuns:
    """Like `db.stores.DbResponseCache`: any run's answer to the same request, `reused`."""

    def __init__(self) -> None:
        self.answers: dict[tuple[str, str], Completion] = {}

    def get(self, key: CacheKey) -> Completion | None:
        found = self.answers.get((key.model, key.prompt_hash))
        return None if found is None else replace(found, reused=True)

    def put(self, key: CacheKey, completion: Completion) -> None:
        self.answers[(key.model, key.prompt_hash)] = completion


def _scored_run(run_id, items, client, k=3):  # type: ignore[no-untyped-def]
    return evaluate(
        run_id,
        "sample",
        "2026-12-08T10:00:00+00:00",
        "0.0.0",
        items,
        (ModelRun("sample/qwen", "groq", {"max_tokens": 40}),),
        clients={"groq": client},
        results=MemoryResultStore(),
        calls=MemoryCallLog(),
        answers_per_item=scored_answers(k),
    )


def test_answer_variants_take_the_paraphrases_first_then_repeats() -> None:
    assert answer_variants(2, 1) == ((0, 0),)
    assert answer_variants(2, 3) == ((0, 0), (1, 0), (2, 0))
    assert answer_variants(2, 5) == ((0, 0), (1, 0), (2, 0), (0, 1), (1, 1))
    assert answer_variants(0, 3) == ((0, 0), (0, 1), (0, 2))
    with pytest.raises(ValueError, match="at least one"):
        answer_variants(2, 0)


def test_gold_gets_k_answers_with_their_own_hashes_and_none_one() -> None:
    items = _choice_and_list()
    provider = _Correct()
    run = _scored_run("run-1", items, ModelClient(provider, cache=_EarlierRuns()))

    assert run.models[0].state == "done"
    for execution in items:
        rows = [r for r in run.results if r.item_id == execution.info.id]
        assert sorted((r.mode, r.paraphrase, r.repeat) for r in rows) == [
            ("gold", 0, 0), ("gold", 1, 0), ("gold", 2, 0), ("none", 0, 0),
        ]  # fmt: skip
        assert all(r.status == "evaluated" and r.category == "success" for r in rows)
        assert len({r.call for r in rows}) == 4  # one request each, never merged
    assert len(provider.calls) == 8
    assert {c.repeat for c in provider.calls} == {None}  # 2 paraphrases cover k = 3
    tallies = {(c.level, c.mode): (c.tally.results, c.tally.items) for c in run.cells}
    assert tallies == {
        ("L0", "none"): (1, 1), ("L0", "gold"): (3, 1),
        ("L1", "none"): (1, 1), ("L1", "gold"): (3, 1),
    }  # fmt: skip


def test_the_first_answer_keeps_its_hash_from_before_repeats() -> None:
    items = _choice_and_list()
    run = _scored_run("run-1", items, ModelClient(_Correct()))
    model = run.models[0]
    for execution in items:
        for mode in ("none", "gold"):
            # how the executor built the one answer per item and mode before k answers existed
            order = execution.option_order(0)
            messages = execution.messages(mode, 0, order, project="sample")
            before = ChatRequest(model.model, messages, **model.params).prompt_hash()
            (row,) = (
                r
                for r in run.results
                if (r.item_id, r.mode, r.paraphrase, r.repeat) == (execution.info.id, mode, 0, 0)
            )
            assert row.call == before and row.option_order == order


def test_choice_options_come_in_another_order_for_each_answer_and_every_run() -> None:
    items = _choice_and_list()
    first = _scored_run("run-1", items, ModelClient(_Correct()), k=5)
    again = _scored_run("run-2", items, ModelClient(_Correct()), k=5)
    orders = {
        (r.mode, r.paraphrase, r.repeat): r.option_order for r in first.results if r.level == "L0"
    }
    gold = [order for (mode, *_), order in orders.items() if mode == "gold"]
    assert len(gold) == 5 and len(set(gold)) == 5
    assert orders[("none", 0, 0)] == orders[("gold", 0, 0)] == items[0].option_order(0)
    assert orders == {
        (r.mode, r.paraphrase, r.repeat): r.option_order for r in again.results if r.level == "L0"
    }


def test_option_orders_stop_looking_when_every_order_is_taken() -> None:
    choice = _choice_and_list()[0]
    orders = choice.option_orders(answer_variants(2, 30))
    assert len(orders) == 30 and len(set(orders.values())) == 24  # 4! orders of 4 options


def test_a_repeat_differs_from_its_wording_only_in_the_hash() -> None:
    (_, listing) = _choice_and_list()
    provider = _Correct()
    run = _scored_run("run-1", (listing,), ModelClient(provider), k=4)
    rows = {(r.mode, r.paraphrase, r.repeat): r for r in run.results}
    assert set(rows) == {("none", 0, 0), ("gold", 0, 0), ("gold", 1, 0), ("gold", 2, 0),
                         ("gold", 0, 1)}  # fmt: skip
    assert rows[("gold", 0, 1)].call != rows[("gold", 0, 0)].call
    repeat = next(c for c in provider.calls if c.repeat == 1)
    first = next(c for c in provider.calls if c.messages == repeat.messages and c is not repeat)
    assert first.repeat is None
    assert chat_payload(repeat) == chat_payload(first)  # the provider sees the same request
    assert "repeat" not in chat_payload(repeat)


def test_a_rerun_of_the_same_items_asks_no_model() -> None:
    items = _choice_and_list()
    provider, cache = _Correct(), _EarlierRuns()
    first = _scored_run("run-1", items, ModelClient(provider, cache=cache), k=4)
    asked = len(provider.calls)
    assert asked == len(first.results) == 2 * (1 + 4)
    second = _scored_run("run-2", items, ModelClient(provider, cache=cache), k=4)
    assert len(provider.calls) == asked  # every answer reused, none merged
    assert [(r.key, r.call, r.answer) for r in second.results] == [
        (r.key, r.call, r.answer) for r in first.results
    ]
    assert all(r.cost_usd == 0.0 for r in second.results)


def test_recorded_pluggy_answers_keep_their_hashes_with_k_answers() -> None:
    """The real Groq answers of a public run (one per item and mode) are still the first answer
    of each item: the new answers are new requests next to them."""
    path = Path(__file__).parent / "fixtures" / "groq-pluggy-recall.json"
    recorded = json.loads(path.read_bytes())
    tasks = load_tasks(json.dumps(recorded["tasks"]))
    model = ModelRun(**recorded["model"])
    items, responses, expected = [], {}, {}
    for task in tasks.items:
        example = recorded["samples"][task.id]
        items.append(
            ExecutionItem(
                item_info(task, breadcrumb=example["breadcrumb"], source=example["source"]),
                partial(recall_prompt, task),
                partial(evaluate_recall, task),
                example["gold"],
            )
        )
        for mode, row in example["modes"].items():
            responses[(model.model, row["prompt_hash"])] = {
                "choices": [{"message": {"content": row["answer"]}}],
            }
            expected[(task.id, mode)] = row["prompt_hash"]

    class Replay:
        """The recordings, and "no" for the paraphrases they do not have."""

        def __init__(self) -> None:
            self.recorded = FakeProvider(responses)

        def complete(self, request: ChatRequest) -> Completion:
            try:
                return self.recorded.complete(request)
            except LookupError:
                body = {"choices": [{"message": {"content": "no"}}]}
                return parse_completion(body, request.model)

    result = evaluate(
        "recorded-pluggy",
        "pluggy",
        "2026-12-02T10:30:02+00:00",
        "0.0.0",
        items,
        (model,),
        clients={model.provider: ModelClient(Replay())},
        results=MemoryResultStore(),
        calls=MemoryCallLog(),
        answers_per_item=scored_answers(),
    )
    firsts = {
        (r.item_id, r.mode): r.call for r in result.results if (r.paraphrase, r.repeat) == (0, 0)
    }
    assert firsts == expected
    assert len(result.results) == len(items) * (1 + ANSWERS_PER_ITEM)


def test_answers_store_what_the_provider_charged() -> None:
    """The FIIT proxy's price header (`Completion.cost_usd`) reaches the call and the result."""
    chunks = chunk_document(Document("api.md", "# API\n\nReference"), project="sample")
    (only,) = _one_item_each(chunks, [None])

    class Priced:
        def complete(self, request: ChatRequest) -> Completion:
            return Completion("yes", None, "stop", request.model, {"content": "yes"}, cost_usd=3e-4)

    calls = MemoryCallLog()
    run = evaluate(
        "priced", "sample", "2026-12-01T10:00:00+00:00", "0.0.0", (only,),
        (ModelRun("sample/qwen", "groq", {}),), clients={"groq": ModelClient(Priced())},
        results=MemoryResultStore(), calls=calls, modes=("none",),
    )  # fmt: skip
    assert [c.cost_usd for c in calls.calls] == [3e-4]
    assert [r.cost_usd for r in run.results] == [3e-4]


def test_parallel_models_answer_at_the_same_time_with_the_same_results() -> None:
    """Hosted runs ask their models in parallel threads (SPEC §8): the results are those of
    asking them one after another."""
    import threading

    items = _choice_and_list()
    names = ("m/one", "m/two", "m/three")
    # every model's first request waits until all three have sent one: only threads get past it
    started = threading.Barrier(len(names), timeout=10)

    class Together(_Correct):
        def __init__(self) -> None:
            super().__init__()
            self.first: set[str] = set()
            self.lock = threading.Lock()

        def complete(self, request: ChatRequest) -> Completion:
            with self.lock:
                first = request.model not in self.first
                self.first.add(request.model)
            if first:
                started.wait()
            with self.lock:
                return super().complete(request)

    def run(provider, parallel):  # type: ignore[no-untyped-def]
        calls = MemoryCallLog()
        result = evaluate(
            "run-1", "sample", "2026-12-08T10:00:00+00:00", "0.0.0", items,
            tuple(ModelRun(name, "groq", {"max_tokens": 40}) for name in names),
            clients={"groq": ModelClient(provider)}, results=MemoryResultStore(), calls=calls,
            answers_per_item=scored_answers(3), parallel=parallel,
        )  # fmt: skip
        return result, calls

    together, calls = run(Together(), parallel=True)
    alone, _ = run(_Correct(), parallel=False)
    assert {m.model: m.state for m in together.models} == dict.fromkeys(names, "done")
    assert sorted(together.results, key=lambda r: r.key) == sorted(
        alone.results, key=lambda r: r.key
    )
    assert len(calls.calls) == len(together.results) == 3 * 2 * 4


def test_the_models_under_test_on_the_fiit_proxy_answer_as_recorded() -> None:
    """Real answers of the three models (fixtures/fiit-models-under-test.json, recorded through
    the proxy 2026-12-08 with `model_under_test`'s settings, no docs: `none`)."""
    from notinspec.pipeline import model_under_test
    from notinspec.runner import FakeProvider
    from notinspec.runner.openai_compat import FIIT_MODELS_UNDER_TEST

    fake = FakeProvider.load(Path(__file__).parent / "fixtures" / "fiit-models-under-test.json")
    run = evaluate(
        "replay", "sample", "2026-12-08T20:00:00+00:00", "0.0.0", _choice_and_list(),
        tuple(model_under_test(m, "fiit") for m in FIIT_MODELS_UNDER_TEST),
        clients={"fiit": ModelClient(fake)}, results=MemoryResultStore(), calls=MemoryCallLog(),
        modes=("none",), parallel=True,
    )  # fmt: skip
    assert {m.model: m.state for m in run.models} == dict.fromkeys(FIIT_MODELS_UNDER_TEST, "done")
    got = {(r.model, r.level): (r.status, r.category, r.answer) for r in run.results}
    assert got == {
        ("qwen3.8-flash-next", "L0"): ("evaluated", "wrong-answer", "A"),
        ("qwen3.8-flash-next", "L1"): ("evaluated", "wrong-answer", "[]"),
        ("gpt-6-luna-fiit", "L0"): ("evaluated", "success", "D"),
        ("gpt-6-luna-fiit", "L1"): ("evaluated", "wrong-answer", "[]"),
        ("deepseek-v4.1-flash-openrouter", "L0"): ("evaluated", "success", "D"),
        ("deepseek-v4.1-flash-openrouter", "L1"): ("evaluated", "wrong-answer", "[]"),
    }
    # thinking off: two output tokens each; Luna reasons and pays for it
    out = {(r.model, r.level): r.tokens_out for r in run.results}
    assert {out[(m, lvl)] for m in FIIT_MODELS_UNDER_TEST[::2] for lvl in ("L0", "L1")} == {2}
    assert all(out[("gpt-6-luna-fiit", lvl)] > 100 for lvl in ("L0", "L1"))
