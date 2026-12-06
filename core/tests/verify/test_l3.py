import pytest

from notinspec.adapters.python import ApiIndex, read_answer
from notinspec.inventory import Alias, Change, Inventory, Parameter, Signature, Source, Symbol
from notinspec.tasks.models import ReferenceCall
from notinspec.verify.l3 import evaluate_calls

SOURCE = (Source("signature", section_id="functions"),)
SIGNATURE = Signature((Parameter("timeout", "positional_or_keyword", True, SOURCE),), SOURCE)
INVENTORY = Inventory(
    tuple(
        Symbol(f"demo.{name}", "function", SOURCE, (SIGNATURE,))
        for name in ("connect", "other", "old")
    ),
    (
        Change("demo.old", "deprecated", "2.0", SOURCE),
        Change("demo.removed", "removed", "2.0", SOURCE),
    ),
    # a cross-reference title names `demo.net.connect` (issue #87)
    (Alias("demo.net.connect", "demo.connect", (Source("xref", section_id="guide"),)),),
)


API = ApiIndex(INVENTORY)
EXPECTED = ReferenceCall("demo.connect", (("timeout", (1,)),))


def grade_answer(text, *, docs_version="2.1"):
    return evaluate_calls(
        read_answer(text, API), EXPECTED, API, INVENTORY.changes, docs_version=docs_version
    )


@pytest.mark.parametrize(
    ("code", "category", "deprecated_kind"),
    [
        ("import demo\ndemo.connect(timeout=1)", "success", None),
        ("import demo\nprint('start')\ndemo.connect(1)", "success", None),
        ("import demo\ndemo.other(1)", "wrong-symbol", None),
        ("import demo\ndemo.connect(2)", "wrong-arguments", None),
        ("import demo\ndemo.connect()", "wrong-arguments", None),
        ("import demo\ndemo.connect(unknown=1)", "hallucinated-api", None),
        ("import demo\ndemo.imaginary(1)", "hallucinated-api", None),
        ("import demo\ndemo.old(1)", "deprecated-api", "deprecated"),
        ("import demo\ndemo.removed(1)", "deprecated-api", "removed"),
        ("print(1)", "api-bypass", None),
        ("```python\nimport demo\ndemo.connect(\n```", "invalid-format", None),
        ("from demo.net import connect\nconnect(1)", "success", None),
        ("from demo.net import connect\nconnect(2)", "wrong-arguments", None),
        ("from demo.fake import connect\nconnect(1)", "hallucinated-api", None),
    ],
)
def test_l3_call_classification(code, category, deprecated_kind):
    grade = grade_answer(code)
    assert grade.category == category
    assert grade.deprecated_kind == deprecated_kind
    assert grade.score == float(category == "success")


def test_documented_alias_is_recorded_not_counted():
    grade = grade_answer("import demo.net\ndemo.net.connect(1)")
    assert grade.category == "success"
    assert grade.detail["documented_aliases"] == ["demo.net.connect"]
    assert "documented_aliases" not in grade_answer("import demo\ndemo.connect(1)").detail


@pytest.mark.parametrize("first", ["demo.connect(1)", "demo.connect(2)", "demo.other(1)"])
def test_a_matching_alternative_solves_the_task(first):
    grade = grade_answer(
        f"```python\nimport demo\n{first}\n```\n\n"
        "```python\nimport demo\ndemo.connect(\n    1\n)\n```"
    )
    assert grade.category == "success"
    assert grade.detail["matching_block"] == (1 if first == "demo.connect(1)" else 2)


def test_hallucinations_in_other_blocks_are_deduplicated_and_keep_first_location():
    snippet = "```python\nimport demo\ndemo.imaginary(1)\ndemo.connect(made_up=1)\n```"
    grade = grade_answer(f"```python\nimport demo\ndemo.connect(1)\n```\n{snippet}\n{snippet}")
    assert grade.category == "hallucinated-api"
    assert [(h["kind"], h["symbol"], h["detail"]) for h in grade.detail["hallucinations"]] == [
        ("symbol", "demo.imaginary", "demo.imaginary"),
        ("parameter", "demo.connect", "made_up"),
    ]
    assert [h["line"] for h in grade.detail["hallucinations"]] == [4, 5]


def test_an_api_removed_after_the_tested_version_is_only_an_unknown_symbol():
    grade = grade_answer("import demo\ndemo.removed(1)", docs_version="1.9")
    assert grade.category == "hallucinated-api"
    assert grade.deprecated_kind is None


def test_member_of_an_undocumented_base_is_recorded_not_counted():
    constructor = (Signature((), SOURCE),)
    api = ApiIndex(
        Inventory(
            (
                Symbol("demo.Pool", "class", SOURCE, constructor, ("Mixin",)),
                Symbol("demo.Manager", "class", SOURCE, constructor, ("Mixin",)),
                Symbol("demo.Manager.send", "method", SOURCE, (SIGNATURE,)),
            )
        )
    )
    expected = ReferenceCall("demo.Manager.send", (("timeout", (1,)),))
    inherited = evaluate_calls(read_answer("import demo\ndemo.Pool().send(1)", api), expected, api)
    assert inherited.category == "wrong-symbol"
    assert inherited.detail["undocumented_inherited"] == [
        {"symbol": "demo.Pool.send", "bases": ["Mixin"]}
    ]
    invented = evaluate_calls(read_answer("import demo\ndemo.Pool().fetch(1)", api), expected, api)
    assert invented.category == "hallucinated-api"
    assert "undocumented_inherited" not in invented.detail


def test_a_deprecated_name_in_the_reference_can_still_pass():
    expected = ReferenceCall("demo.old", (("timeout", (1,)),))
    changes = (*INVENTORY.changes, Change("demo.old", "deprecated", "2.0", SOURCE, "timeout"))
    grade = evaluate_calls(
        read_answer("import demo\ndemo.old(timeout=1)", API), expected, API, changes
    )
    assert grade.category == "success"


def test_an_extra_deprecated_parameter_still_fails():
    changes = (Change("demo.connect", "deprecated", "2.0", SOURCE, "legacy"),)
    grade = evaluate_calls(
        read_answer("import demo\ndemo.connect(1, legacy=True)", API), EXPECTED, API, changes
    )
    assert grade.category == "deprecated-api"
    assert grade.deprecated_kind == "deprecated"
