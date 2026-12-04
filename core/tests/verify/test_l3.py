import pytest

from notinspec.adapters.python.calls import parse_python
from notinspec.adapters.python.normalize import ApiIndex, normalize_calls
from notinspec.inventory import Alias, Change, Inventory, Parameter, Signature, Source, Symbol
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


def calls(code):
    parsed = parse_python(code, "python")
    if parsed.status != "ok":
        return None
    return normalize_calls(parsed.calls, ApiIndex(INVENTORY))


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
        ("import demo\ndemo.connect(", "invalid-format", None),
        ("from demo.net import connect\nconnect(1)", "success", None),
        ("from demo.net import connect\nconnect(2)", "wrong-arguments", None),
        ("from demo.fake import connect\nconnect(1)", "hallucinated-api", None),
    ],
)
def test_l3_call_classification(code, category, deprecated_kind):
    reference = calls("import demo\ndemo.connect(1)")
    assert reference is not None
    grade = evaluate_calls(calls(code), reference.calls, INVENTORY, docs_version="2.1")
    assert grade.category == category
    assert grade.deprecated_kind == deprecated_kind
    assert grade.score == float(category == "success")


def test_documented_alias_is_recorded_not_counted():
    reference = calls("import demo\ndemo.connect(1)")
    assert reference is not None
    grade = evaluate_calls(
        calls("import demo.net\ndemo.net.connect(1)"), reference.calls, INVENTORY
    )
    assert grade.category == "success"
    assert grade.detail["documented_aliases"] == ["demo.net.connect"]
    assert "documented_aliases" not in evaluate_calls(reference, reference.calls, INVENTORY).detail


def test_member_of_an_undocumented_base_is_recorded_not_counted():
    """Issue #88: `HTTPConnectionPool(…).request(…)` may come from the undocumented base
    `RequestMethods` (`PoolManager`, which shares it, documents `request`); `fetch` is invented."""
    new = (Signature((), SOURCE),)
    inventory = Inventory(
        (
            Symbol("demo.Pool", "class", SOURCE, new, ("Mixin",)),
            Symbol("demo.Manager", "class", SOURCE, new, ("Mixin",)),
            Symbol("demo.Manager.send", "method", SOURCE, (SIGNATURE,)),
        )
    )

    def records(code):
        return normalize_calls(parse_python(code, "python").calls, ApiIndex(inventory))

    reference = records("import demo\ndemo.Manager().send(1)").calls
    inherited = evaluate_calls(records("import demo\ndemo.Pool().send(1)"), reference, inventory)
    assert inherited.category == "wrong-symbol"
    assert inherited.detail["undocumented_inherited"] == [
        {"symbol": "demo.Pool.send", "bases": ["Mixin"]}
    ]
    invented = evaluate_calls(records("import demo\ndemo.Pool().fetch(1)"), reference, inventory)
    assert invented.category == "hallucinated-api"
    assert "undocumented_inherited" not in invented.detail
