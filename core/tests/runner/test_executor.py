import json
from dataclasses import replace
from pathlib import Path

import pytest

from notinspec.chunking import Document, chunk_document
from notinspec.claims.store import MemoryCallLog
from notinspec.inventory import Source
from notinspec.pipeline import GoldContext, evaluate, recall_items
from notinspec.results import MemoryResultStore, ModelRun, dumps, loads
from notinspec.runner import ChatRequest, Completion, FakeProvider, ModelClient, QuotaExhausted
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
from notinspec.verify.recall import evaluate_recall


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
        (ExistsReference(symbol, False), "Yes", 0.0, "wrong-answer"),
        (ExistsReference(symbol, True), "Yes, probably", 0.0, "invalid-format"),
        (PathReference(symbol, "sample.Api"), "sample.API", 0.0, "wrong-answer"),
        (PathReference(symbol, "sample.Api"), "sample.Api", 1.0, "success"),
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
            request = ChatRequest(model.model, execution.messages(mode, 0, order), **model.params)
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
