"""`notinspec.results`: the run results contract (executor, evaluators, web)."""

import dataclasses
import json
import os
from pathlib import Path
from typing import Any

import pytest

from notinspec.adapters.canonical import content_hash, short_id
from notinspec.inventory import Source
from notinspec.results import (
    CATEGORIES,
    LEVELS,
    RESULTS_FILE,
    ItemInfo,
    LevelState,
    MemoryResultStore,
    ModelRun,
    Result,
    RunResults,
    Tally,
    describe_reference,
    dumps,
    item_info,
    load,
    loads,
    save,
)
from notinspec.tasks.models import (
    ChoiceReference,
    ClaimReference,
    DefaultReference,
    ExistsReference,
    Option,
    PathReference,
    Reference,
    RequiredParametersReference,
    Subject,
    TaskText,
)
from notinspec.tasks.models import TestItem as Item  # not a pytest class

WEB_SAMPLE = Path(__file__).parents[2] / "web" / "src" / "fixtures" / "run-results.sample.json"
QWEN, GPT_OSS = "qwen/qwen3.8-27b", "openai/gpt-oss-20b"

PAGES = {
    "retry": ("reference/urllib3.util", "urllib3 > API Reference > Utilities > Retry"),
    "timeout": ("reference/urllib3.util", "urllib3 > API Reference > Utilities > Timeout"),
    "headers": ("reference/urllib3.util", "urllib3 > API Reference > Utilities > make_headers"),
    "pool": ("reference/urllib3.poolmanager", "urllib3 > API Reference > Pool Manager"),
    "request": ("reference/urllib3", "urllib3 > API Reference > urllib3.request"),
    "guide": ("user-guide", "urllib3 > User Guide > Making Requests"),
    "retries": ("user-guide", "urllib3 > User Guide > Retrying Requests"),
}


def chunk(page: str) -> str:
    return short_id(["chunk", PAGES[page][1]])


def task_item(
    page: str, level: str, reference: Reference, text: str, paraphrases: tuple[str, str]
) -> Item:
    return Item(
        project="urllib3",
        chunk_id=chunk(page),
        chunk_ids=(chunk(page),),
        level=level,  # type: ignore[arg-type]
        question_kind=reference.kind,
        reference=reference,
        sources=(Source("signature", section_id=short_id(["section", PAGES[page][1]])),),
        wording=TaskText(text, paraphrases),
        input_snapshot_hash="0" * 64,
        docs_version="2.5.0",
    )


def info(page: str, item: Item) -> ItemInfo:
    source, breadcrumb = PAGES[page]
    return item_info(item, breadcrumb=breadcrumb, source=source)


def option_id(name: str) -> str:
    """As real L0 items build them (tasks/l0.py): a hash, not the text, so the web must map it."""
    return content_hash({"name": name})


TIMEOUT_OPTIONS = tuple(  # in the contract's order: by ID
    sorted(
        (Option(option_id(n), n) for n in ("connect", "pool_wait", "read_timeout_s", "timeout_ms")),
        key=lambda o: o.id,
    )
)


def sample_items() -> dict[str, ItemInfo]:
    """Real urllib3 symbols; L0 and L1 through `item_info`, L3 by hand (no L3 items yet)."""
    retry, pool = Subject("urllib3.util.Retry", "backoff_max"), "urllib3.PoolManager"
    items = {
        "exists-yes": info("retry", task_item(
            "retry", "L0", ExistsReference(retry, True),
            "Does urllib3.util.Retry accept a parameter named backoff_max?",
            ("Is backoff_max a parameter of urllib3.util.Retry?",
             "Can you pass backoff_max to urllib3.util.Retry?"),
        )),
        "exists-no": info("pool", task_item(
            "pool", "L0", ExistsReference(Subject(pool, "retries_total"), False),
            "Does urllib3.PoolManager accept a parameter named retries_total?",
            ("Is retries_total a parameter of urllib3.PoolManager?",
             "Can you pass retries_total to urllib3.PoolManager?"),
        )),
        "choice": info("timeout", task_item(
            "timeout", "L0",
            ChoiceReference(
            Subject("urllib3.util.Timeout", "connect"), TIMEOUT_OPTIONS, option_id("connect")
        ),
            "Which of these is a parameter of urllib3.util.Timeout?",
            ("urllib3.util.Timeout takes which of these parameters?",
             "Pick the parameter that urllib3.util.Timeout accepts."),
        )),
        "default": info("pool", task_item(
            "pool", "L1", DefaultReference(Subject(pool, "num_pools"), "10"),
            "What is the default value of num_pools in urllib3.PoolManager?",
            ("If you do not pass num_pools to urllib3.PoolManager, what value does it use?",
             "urllib3.PoolManager: num_pools defaults to what?"),
        )),
        "required": info("request", task_item(
            "request", "L1",
            RequiredParametersReference(Subject("urllib3.request"), ("method", "url")),
            "Which parameters of urllib3.request are required?",
            ("Name every parameter you must pass to urllib3.request.",
             "urllib3.request cannot be called without which parameters?"),
        )),
        "path": info("headers", task_item(
            "headers", "L1",
            PathReference(Subject("urllib3.util.make_headers"), "urllib3.util.make_headers"),
            "What is the full import path of make_headers?",
            ("Where do you import make_headers from? Give the dotted path.",
             "Give the fully qualified name of make_headers."),
        )),
        "copy": ItemInfo(
            id=content_hash(["sample", "L3", "copy"]), level="L3", kind="copy",
            symbol="urllib3.PoolManager.request", parameter=None, chunk_id=chunk("guide"),
            source=PAGES["guide"][0], breadcrumb=PAGES["guide"][1],
            task="Send a GET request to https://httpbin.org/robots.txt with a urllib3 pool "
            "manager.",
            paraphrases=("Use a urllib3 PoolManager to GET https://httpbin.org/robots.txt.",
                         "Fetch https://httpbin.org/robots.txt through urllib3's pool manager."),
            reference="urllib3.PoolManager.request(method='GET', "
            "url='https://httpbin.org/robots.txt')",
        ),
        "variation": ItemInfo(
            id=content_hash(["sample", "L3", "variation"]), level="L3", kind="variation",
            symbol="urllib3.util.Retry", parameter="backoff_factor", chunk_id=chunk("retries"),
            source=PAGES["retries"][0], breadcrumb=PAGES["retries"][1],
            task="Retry a request at most 3 times and wait half a second, doubling, between "
            "retries.",
            paraphrases=("Allow three retries with a backoff starting at 0.5 seconds.",
                         "Up to 3 retries, back off from 500 ms."),
            reference="urllib3.util.Retry(total=3, backoff_factor=0.5)",
        ),
    }  # fmt: skip
    return items


def answer(
    item: ItemInfo,
    model: str,
    mode: str,
    text: str | None,
    category: str | None = None,
    *,
    score: float | None = None,
    reason: str | None = None,
    **extra: Any,
) -> Result:
    """`category` None: not evaluated (with `text`) or no answer (`text` None)."""
    status = "evaluated" if category else "no-answer" if text is None else "not-evaluated"
    evaluated = status == "evaluated"
    return Result(
        item_id=item.id,
        level=item.level,
        model=model,
        mode=mode,  # type: ignore[arg-type]
        status=status,  # type: ignore[arg-type]
        option_order=tuple(
            option_id(name) for name in ("timeout_ms", "connect", "read_timeout_s", "pool_wait")
        )
        if item.options
        else None,
        answer=text,
        call=None if text is None else content_hash([model, item.id, mode]),
        score=(1.0 if category == "success" else 0.0) if evaluated and score is None else score,
        category=category,  # type: ignore[arg-type]
        evaluator=f"{item.level.lower()}-{item.kind}" if evaluated else None,
        evaluator_version=1 if evaluated else None,
        reason=reason,
        tokens_in=None if text is None else 412,
        tokens_out=None if text is None else 9,
        cost_usd=None if text is None else 0.0,
        **extra,
    )


def sample() -> RunResults:
    """The web's sample: two models (one ran out of quota), L0, L1 and L3 with every result
    status, L2 not implemented and L4 out of scope."""
    i = sample_items()
    copy_record = {
        "symbol": "urllib3.PoolManager.request",
        "args": {"method": ["GET"], "url": ["https://httpbin.org/robots.txt"]},
    }
    results = [
        answer(i["exists-yes"], QWEN, "none", "Yes.", "success"),
        answer(i["exists-yes"], QWEN, "gold", "Yes.", "success"),
        answer(i["exists-no"], QWEN, "none",
               "Yes, retries_total sets the total number of retries.", "wrong-answer"),
        answer(i["exists-no"], QWEN, "gold", "No.", "success"),
        answer(i["choice"], QWEN, "none", "B", "success"),
        answer(i["choice"], QWEN, "gold", "B", "success"),
        answer(i["default"], QWEN, "none", "None", "wrong-answer",
               detail={"expected": "10", "answered": "None"}),
        answer(i["default"], QWEN, "gold", "10", "success"),
        answer(i["required"], QWEN, "none", "method, url, body", "wrong-answer", score=2 / 3,
               detail={"expected": ["method", "url"], "answered": ["body", "method", "url"],
                       "jaccard": 2 / 3}),
        answer(i["required"], QWEN, "gold", "method, url", "success",
               detail={"expected": ["method", "url"], "answered": ["method", "url"],
                       "jaccard": 1.0}),
        answer(i["path"], QWEN, "none", "urllib3.util.make_headers", "success"),
        answer(i["path"], QWEN, "gold", "", "invalid-format"),
        answer(i["copy"], QWEN, "none",
               "import requests\nrequests.get('https://httpbin.org/robots.txt')", "wrong-symbol",
               detail={"call_record": {"symbol": "requests.get",
                                       "args": {"url": ["https://httpbin.org/robots.txt"]}}}),
        answer(i["copy"], QWEN, "gold",
               "import urllib3\nhttp = urllib3.PoolManager()\n"
               "http.request('GET', 'https://httpbin.org/robots.txt')", "success",
               detail={"call_record": copy_record}),
        answer(i["variation"], QWEN, "none",
               "from urllib3.util import Retry\n"
               "Retry(total=3, backoff_factor=0.5, method_whitelist=['GET'])",
               "deprecated-api", deprecated_kind="removed",
               detail={"parameter": "method_whitelist", "removed_in": "2.0",
                       "replacement": "allowed_methods"}),
        answer(i["variation"], QWEN, "gold",
               "from urllib3.util import Retry\nRetry(total=3, backoff_factor=500)",
               reason="L3 evaluator not ready for the variation operator"),
        answer(i["exists-yes"], GPT_OSS, "none", "Yes", "success"),
        answer(i["exists-no"], GPT_OSS, "none", "No", "success"),
        answer(i["choice"], GPT_OSS, "none", None,
               reason="quota-exhausted: Groq rate limited for 3600s"),
    ]  # fmt: skip
    return RunResults(
        run_id="20261202T1000Z-urllib3-ab12",
        project="urllib3",
        created_at="2026-12-02T10:20:00+00:00",
        tool_version="0.0.0",
        modes=("none", "gold"),
        models=(
            ModelRun(QWEN, "groq", {"temperature": 0.0, "max_tokens": 1024}),
            ModelRun(
                GPT_OSS,
                "groq",
                {"temperature": 0.0, "max_tokens": 8192, "reasoning_effort": "low"},
                state="stopped",
                reason="Groq: 1 000 requests/day used up; run again to continue",
            ),
        ),
        levels=(
            LevelState("L0", "available"),
            LevelState("L1", "available"),
            LevelState("L2", "not-implemented", "L2 questions from claims are not built yet"),
            LevelState("L3", "available"),
            LevelState("L4", "out-of-scope", "L4 needs an OpenAPI spec; not in the MVP"),
        ),
        items=tuple(i.values()),
        results=tuple(results),
    )


def cell(results: RunResults, level: str, model: str, mode: str) -> Tally:
    (found,) = [
        c.tally for c in results.cells if (c.level, c.model, c.mode) == (level, model, mode)
    ]
    return found


# --- the web sample ---------------------------------------------------------------------------


def test_web_sample_is_current() -> None:
    """The web builds on this file; regenerate it with UPDATE_GOLDEN=1 when the contract changes."""
    expected = dumps(sample())
    if os.environ.get("UPDATE_GOLDEN") == "1":
        WEB_SAMPLE.write_bytes(expected)
    assert WEB_SAMPLE.read_bytes() == expected, "rerun with UPDATE_GOLDEN=1"
    assert loads(WEB_SAMPLE.read_bytes()) == sample()


def test_round_trip() -> None:
    results = sample()
    assert loads(dumps(results)) == results
    assert dumps(loads(dumps(results))) == dumps(results)


def test_order_of_arguments_does_not_matter() -> None:
    results = sample()
    shuffled = dataclasses.replace(
        results,
        modes=("gold", "none"),
        models=results.models[::-1],
        levels=results.levels[::-1],
        items=results.items[::-1],
        results=results.results[::-1],
    )
    assert dumps(shuffled) == dumps(results)


# --- summaries --------------------------------------------------------------------------------


def test_cells_are_a_full_grid_of_available_levels() -> None:
    results = sample()
    keys = [(c.level, c.model, c.mode) for c in results.cells]
    assert keys == [
        (level, model, mode)
        for level in ("L0", "L1", "L3")
        for model in (GPT_OSS, QWEN)
        for mode in ("none", "gold")
    ]
    assert cell(results, "L1", GPT_OSS, "gold") == Tally.of(())  # stopped before L1: empty


def test_cell_counts() -> None:
    results = sample()
    l0 = cell(results, "L0", QWEN, "none")
    assert (l0.results, l0.items, l0.evaluated, l0.passed) == (3, 3, 3, 2)
    assert l0.success_rate == pytest.approx(2 / 3)
    assert l0.categories == {"success": 2, "wrong-answer": 1}

    l1 = cell(results, "L1", QWEN, "none")
    assert l1.success_rate == pytest.approx(1 / 3)
    assert l1.mean_score == pytest.approx((0 + 2 / 3 + 1) / 3)  # partial credit for Jaccard

    l3 = cell(results, "L3", QWEN, "gold")
    assert (l3.evaluated, l3.passed, l3.not_evaluated, l3.success_rate) == (1, 1, 1, 1.0)

    stopped = cell(results, "L0", GPT_OSS, "none")
    assert (stopped.results, stopped.evaluated, stopped.no_answer) == (3, 2, 1)
    assert stopped.success_rate == 1.0


def test_empty_tally_has_no_rates() -> None:
    assert Tally.of(()) == Tally(0, 0, 0, 0, 0, 0, None, None, {})


def test_sections_group_by_chunk() -> None:
    results = sample()
    pool = [s for s in results.sections if s.chunk_id == chunk("pool")]
    assert {(s.level, s.model, s.mode) for s in pool} == {
        ("L0", QWEN, "none"),
        ("L0", QWEN, "gold"),
        ("L1", QWEN, "none"),
        ("L1", QWEN, "gold"),
        ("L0", GPT_OSS, "none"),
    }
    (failing,) = [s for s in pool if (s.level, s.model, s.mode) == ("L1", QWEN, "none")]
    assert failing.breadcrumb == PAGES["pool"][1]
    assert failing.tally.success_rate == 0.0


def test_no_number_spans_levels() -> None:
    """SPEC §1.1: no overall score and no average of levels anywhere in the file."""
    data = json.loads(dumps(sample()))
    assert set(data) == {
        "schema", "schema_version", "run_id", "project", "created_at", "tool_version",
        "modes", "models", "levels", "items", "results", "cells", "sections",
    }  # fmt: skip
    for group in (*data["cells"], *data["sections"]):
        assert group["level"] in LEVELS


# --- validation -------------------------------------------------------------------------------


def test_passed_follows_category() -> None:
    results = {r.category: r for r in sample().results if r.model == QWEN}
    assert results["success"].passed is True
    assert results["wrong-answer"].passed is False
    assert results[None].passed is None


def bad_result(**changes: Any) -> None:
    item = sample_items()["exists-yes"]
    base = answer(item, QWEN, "none", "Yes.", "success")
    with pytest.raises(ValueError):
        dataclasses.replace(base, **changes)


@pytest.mark.parametrize(
    "changes",
    [
        {"category": "wrong-symbol"},  # an L3 category on L0
        {"category": "deprecated-api"},  # also needs deprecated_kind, and is L3 only
        {"deprecated_kind": "removed"},
        {"score": 1.5},
        {"score": True},
        {"score": None},
        {"evaluator": None},
        {"evaluator_version": 0},
        {"answer": None},  # evaluated, but no answer
        {"call": None},
        {"reason": "why"},  # evaluated results need no reason
        {"status": "not-evaluated"},  # still has a score and a category
        {"status": "no-answer"},
        {"mode": "closed-book"},
        {"level": "L5"},
        {"paraphrase": -1},
        {"repeat": True},
        {"tokens_in": -3},
        {"cost_usd": -0.1},
        {"cost_usd": float("inf")},
        {"score": float("nan")},
        {"option_order": ["a", "b"]},
        {"option_order": ("a", "a")},
        {"model": " "},
        {"detail": []},
    ],
)
def test_invalid_result(changes: dict[str, Any]) -> None:
    bad_result(**changes)


def test_categories_per_level() -> None:
    assert set(CATEGORIES["L3"]) == {
        "success", "wrong-symbol", "wrong-arguments", "hallucinated-api", "deprecated-api",
        "api-bypass", "invalid-format",
    }  # fmt: skip
    assert "invented" in CATEGORIES["L2"] and "invented" not in CATEGORIES["L0"]
    assert [level for level in LEVELS if "unclear" in CATEGORIES[level]] == ["L2"]
    for level in LEVELS:
        assert "success" in CATEGORIES[level] and "invalid-format" in CATEGORIES[level]


def test_unclear_is_counted_apart_and_not_passed() -> None:
    """L2, NLI `neutral`: evaluated, so it stays in the denominator, but it is no success."""
    base = answer(sample_items()["exists-yes"], QWEN, "none", "Yes.", "success")
    good = dataclasses.replace(base, level="L2")
    unclear = dataclasses.replace(good, repeat=1, category="unclear", score=0.0)
    assert unclear.passed is False
    tally = Tally.of([good, unclear])
    assert (tally.evaluated, tally.passed, tally.success_rate) == (2, 1, 0.5)
    assert tally.categories == {"success": 1, "unclear": 1}
    with pytest.raises(ValueError, match="score 0"):
        dataclasses.replace(unclear, score=0.5)


def test_not_evaluated_and_no_answer_need_a_reason() -> None:
    item = sample_items()["exists-yes"]
    with pytest.raises(ValueError, match="reason"):
        answer(item, QWEN, "none", "Yes.")
    with pytest.raises(ValueError, match="reason"):
        answer(item, QWEN, "none", None)


@pytest.mark.parametrize(
    ("make", "message"),
    [
        (lambda: LevelState("L2", "not-implemented"), "reason"),
        (lambda: LevelState("L2", "available", "why"), "needs no reason"),
        (lambda: LevelState("L2", "later", "why"), "availability"),  # type: ignore[arg-type]
        (lambda: ModelRun(QWEN, "groq", {}, state="stopped"), "reason"),
        (lambda: ModelRun(QWEN, "groq", {}, reason="why"), "needs no reason"),
        (lambda: ModelRun(QWEN, "groq", {}, state="gone", reason="x"), "state"),  # type: ignore[arg-type]
    ],
)
def test_invalid_states(make: Any, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        make()


def test_invalid_item() -> None:
    item = sample_items()["exists-yes"]
    with pytest.raises(ValueError, match="parameter needs its symbol"):
        dataclasses.replace(item, symbol=None)
    with pytest.raises(ValueError, match="option IDs repeat"):
        dataclasses.replace(item, options=(Option("a", "x"), Option("a", "y")))
    with pytest.raises(ValueError, match="breadcrumb"):
        dataclasses.replace(item, breadcrumb="")


def bad_run(match: str, **changes: Any) -> None:
    with pytest.raises(ValueError, match=match):
        dataclasses.replace(sample(), **changes)


def test_invalid_runs() -> None:
    results, items = sample(), sample_items()
    first = results.results[0]
    bad_run("levels must list", levels=results.levels[:4])
    bad_run("levels must list", levels=(*results.levels[:4], LevelState("L3", "available")))
    bad_run("models must be", models=())
    bad_run("models must be", models=(results.models[0], results.models[0]))
    bad_run("modes must be", modes=())
    bad_run("mode must be", modes=("none", "offline"))
    bad_run("item IDs repeat", items=(*results.items, results.items[0]))
    bad_run("unknown item", items=results.items[1:])
    bad_run("result repeats", results=(*results.results, first))
    bad_run("not in the run", results=(dataclasses.replace(first, model="other/model"),))
    bad_run("not in the run", results=(dataclasses.replace(first, mode="retrieved"),))
    bad_run("level L1 differs", results=(dataclasses.replace(first, level="L1"),))
    bad_run("no paraphrase 3", results=(dataclasses.replace(first, paraphrase=3),))
    choice = next(r for r in results.results if r.item_id == items["choice"].id)
    bad_run("option_order", results=(dataclasses.replace(choice, option_order=None),))
    bad_run("option_order", results=(dataclasses.replace(choice, option_order=("a", "b")),))
    bad_run("option_order", results=(dataclasses.replace(first, option_order=("a",)),))
    l2 = LevelState("L2", "available")
    bad_run("L2 is available exactly", levels=(*results.levels[:2], l2, *results.levels[3:]))
    no_l3 = LevelState("L3", "no-items", "no API reference")
    bad_run("L3 is available exactly", levels=(*results.levels[:3], no_l3, results.levels[4]))


# --- loading ----------------------------------------------------------------------------------


def edited(edit: Any) -> bytes:
    data = json.loads(dumps(sample()))
    edit(data)
    return json.dumps(data).encode()


@pytest.mark.parametrize(
    ("edit", "message"),
    [
        (lambda d: d.update(schema="notinspec-demo-run"), "not a notinspec-run-results"),
        (lambda d: d.update(schema_version=2), "unsupported schema_version"),
        (lambda d: d.update(schema_version="1"), "unsupported schema_version"),
        (lambda d: d.update(overall=0.8), "invalid RunResults fields"),
        (lambda d: d.pop("sections"), "invalid RunResults fields"),
        (lambda d: d["results"][0].update(extra=1), "invalid Result fields"),
        (lambda d: d["results"][0].update(detail=[]), "detail must be an object"),
        (lambda d: d["items"][0].update(paraphrases="x"), "expected a JSON array"),
        (lambda d: d["cells"][0]["tally"].update(passed=99), "cells do not match"),
        (lambda d: d["sections"].pop(), "sections do not match"),
        (lambda d: d["models"][0].update(params=None), "params must be a mapping"),
    ],
)
def test_loads_rejects(edit: Any, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        loads(edited(edit))


def test_loads_rejects_duplicate_keys() -> None:
    with pytest.raises(ValueError, match="duplicate JSON key"):
        loads('{"schema": "a", "schema": "b"}')


def test_save_replaces_atomically(tmp_path: Path) -> None:
    results = sample()
    path = save(tmp_path / "run", results)
    assert path == tmp_path / "run" / RESULTS_FILE
    assert load(tmp_path / "run") == results
    fewer = dataclasses.replace(results, results=results.results[:1])
    save(tmp_path / "run", fewer)  # a resumed run writes the file again
    assert load(tmp_path / "run") == fewer
    assert [p.name for p in (tmp_path / "run").iterdir()] == [RESULTS_FILE]


def test_save_leaves_no_partial_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*_: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr("notinspec.results.os.replace", broken)
    with pytest.raises(OSError, match="disk full"):
        save(tmp_path, sample())
    assert list(tmp_path.iterdir()) == []


# --- from generated items ---------------------------------------------------------------------


def test_item_info_from_a_generated_item() -> None:
    item = task_item(
        "timeout",
        "L0",
        ChoiceReference(
            Subject("urllib3.util.Timeout", "connect"), TIMEOUT_OPTIONS, option_id("connect")
        ),
        "Which of these is a parameter of urllib3.util.Timeout?",
        ("urllib3.util.Timeout takes which?", "Pick the parameter of urllib3.util.Timeout."),
    )
    shown = info("timeout", item)
    assert shown.id == item.id
    assert (shown.level, shown.kind, shown.symbol, shown.parameter) == (
        "L0",
        "choice",
        "urllib3.util.Timeout",
        "connect",
    )
    assert (shown.chunk_id, shown.source) == (item.chunk_id, "reference/urllib3.util")
    assert shown.options == TIMEOUT_OPTIONS
    assert shown.reference == "connect"


@pytest.mark.parametrize(
    ("reference", "text"),
    [
        (ExistsReference(Subject("a.f"), True), "yes"),
        (ExistsReference(Subject("a.f"), False, "2.5"), "no (in version 2.5)"),
        (RequiredParametersReference(Subject("a.f"), ("y", "x")), "x, y"),
        (RequiredParametersReference(Subject("a.f"), ()), "no required parameters"),
        (DefaultReference(Subject("a.f", "x"), "None"), "None"),
        (PathReference(Subject("a.f"), "a.f"), "a.f"),
        (ClaimReference(Subject("a.f"), "`f` returns None."), "`f` returns None."),
    ],
)
def test_describe_reference(reference: Reference, text: str) -> None:
    assert describe_reference(reference) == text


def test_describe_unknown_reference_as_json() -> None:
    @dataclasses.dataclass(frozen=True)
    class CallReference:
        symbol: str
        args: tuple[str, ...]

    assert describe_reference(CallReference("a.f", ("x",))) == '{"args":["x"],"symbol":"a.f"}'
    with pytest.raises(ValueError, match="not a reference"):
        describe_reference("yes")


# --- the memory store -------------------------------------------------------------------------


def test_memory_store_collects_results_as_they_come() -> None:
    full = sample()
    store = MemoryResultStore()
    store.begin(dataclasses.replace(full, results=full.results[:2]))
    assert store.keys() == {r.key for r in full.results[:2]}
    assert store.add(full.results) == len(full.results) - 2  # stored keys are skipped
    assert store.add(full.results) == 0
    assert store.load() == full


def test_memory_store_updates_states() -> None:
    store = MemoryResultStore()
    store.begin(sample())
    store.update_model(ModelRun(GPT_OSS, "groq", {}))
    store.update_level(LevelState("L2", "failed", "L2 generation crashed"))
    loaded = store.load()
    assert {m.model: m.state for m in loaded.models}[GPT_OSS] == "done"
    assert loaded.levels[2].availability == "failed"
    with pytest.raises(ValueError, match="not in the run"):
        store.update_model(ModelRun("other/model", "groq", {}))


def test_memory_store_checks_results() -> None:
    store = MemoryResultStore()
    with pytest.raises(RuntimeError, match="begin"):
        store.load()
    store.begin(dataclasses.replace(sample(), results=()))
    first = sample().results[0]
    with pytest.raises(ValueError, match="not in the run"):
        store.add([dataclasses.replace(first, item_id="unknown")])
    with pytest.raises(ValueError, match="not in the run"):
        store.add([dataclasses.replace(first, level="L1")])


def test_diagnosis_pairs_only_the_same_model_item_and_variant() -> None:
    from notinspec.diagnosis import diagnose

    run = sample()
    base = next(
        row for row in run.results if row.level == "L0" and row.passed and row.paraphrase == 0
    )
    gold = dataclasses.replace(base, mode="gold")
    no_context = dataclasses.replace(base, mode="none", score=0.0, category="wrong-answer")
    retrieved = dataclasses.replace(no_context, mode="retrieved")
    different_variant = dataclasses.replace(no_context, paraphrase=1)
    report = diagnose(
        dataclasses.replace(
            run,
            modes=("none", "gold", "retrieved"),
            results=(gold, no_context, retrieved, different_variant),
        )
    )
    assert {(row.mode, row.paraphrase): row.code for row in report} == {
        ("none", base.paraphrase): "recovered-with-gold",
        ("retrieved", base.paraphrase): "retrieval-gap",
        ("none", 1): "unclassified",
    }


def test_invalid_format_takes_precedence_over_a_successful_gold_pair() -> None:
    from notinspec.diagnosis import diagnose

    run = sample()
    copy = sample_items()["copy"]
    failed = answer(copy, QWEN, "none", "", "invalid-format")
    passed = answer(copy, QWEN, "gold", "Python code", "success")
    findings = diagnose(dataclasses.replace(run, results=(failed, passed)))
    assert [row.code for row in findings] == ["invalid-answer-format"]


@pytest.mark.parametrize(
    ("signature_category", "copy_model", "claim_model", "expected"),
    [
        ("wrong-answer", QWEN, QWEN, "unclear-signature"),
        ("success", QWEN, QWEN, "copy-only"),
        ("success", GPT_OSS, QWEN, "missing-usage-guidance"),
        ("success", GPT_OSS, GPT_OSS, "unclassified"),
    ],
)
def test_l3_diagnosis_needs_evidence_for_the_same_model_and_symbol(
    signature_category, copy_model, claim_model, expected
) -> None:
    from notinspec.diagnosis import diagnose

    run = sample()
    items = sample_items()
    use = items["copy"]
    variation = dataclasses.replace(items["variation"], symbol=use.symbol, chunk_id=use.chunk_id)
    signature = dataclasses.replace(items["required"], symbol=use.symbol)
    claim = dataclasses.replace(
        use, id="claim", level="L2", kind="claim", reference="Related claim from the section"
    )
    rows = (
        answer(use, copy_model, "gold", "Python code", "success"),
        answer(variation, QWEN, "gold", "Python code", "wrong-arguments"),
        answer(signature, QWEN, "gold", "method, url", signature_category),
        answer(claim, claim_model, "gold", "Yes", "success"),
    )
    other_items = tuple(i for i in run.items if i.id not in {variation.id, signature.id})
    levels = tuple(LevelState("L2", "available") if lv.level == "L2" else lv for lv in run.levels)
    result = dataclasses.replace(
        run, levels=levels, items=(*other_items, variation, signature, claim), results=rows
    )
    assert [d.code for d in diagnose(result) if d.item_id == variation.id] == [expected]
