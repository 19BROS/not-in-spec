from dataclasses import replace

import pytest

from notinspec.inventory import Constraint, Parameter, Source
from notinspec.tasks.values import SelectedValue
from notinspec.tasks.values import select_parameter_value as select


def select_parameter_value(p):
    return select(p, variation=False)


SOURCE = (Source("signature", "api"),)


def parameter(default=None, annotation="int", constraints=()):
    return Parameter(
        "timeout",
        "keyword_only",
        default is None,
        SOURCE,
        type=annotation,
        default=default,
        constraints=constraints,
    )


def test_default_precedes_enum_and_range():
    constraints = (
        Constraint("enum", SOURCE, values=("1", "3")),
        Constraint("range", SOURCE, minimum="0", maximum="10"),
    )
    result = select_parameter_value(parameter("3", constraints=constraints))
    assert result.value == SelectedValue(3, "default")


@pytest.mark.parametrize(
    "default,annotation,expected",
    [
        ("None", "int | None", "None"),
        ("True", "bool", "True"),
        ('"hello"', "str", "'hello'"),
        ("-3", "int", "-3"),
        ("2", "float", "2"),
        ("2.5", "float", "2.5"),
        ("'documented'", None, "'documented'"),
    ],
)
def test_supported_scalars(default, annotation, expected):
    assert select_parameter_value(parameter(default, annotation)).value.expression == expected


@pytest.mark.parametrize(
    "default,annotation",
    [
        ("True", "int"),
        ("1", "bool"),
        ("None", "str"),
        ("1.5", "int"),
        ("'3'", "int"),
        ("[1, 2]", None),
        ("1e999", "float"),
        ("object()", None),
        ("'x' * 100", "str"),
        ("x" * 1025, "str"),
    ],
)
def test_unsupported_default_does_not_invent_replacement(default, annotation):
    result = select_parameter_value(parameter(default, annotation))
    assert result.value is None
    assert result.reason == "no-supported-documented-value"


def test_enum_intersection_is_deterministic_and_does_not_conflate_bool_int():
    one = Constraint("enum", SOURCE, values=("3", "True", "2", "1"))
    two = Constraint("enum", SOURCE, values=("1", "2"))
    p = parameter(constraints=(one, two))
    assert select_parameter_value(p).value == SelectedValue(1, "enum")
    assert select_parameter_value(
        replace(p, constraints=(two, replace(one, values=tuple(reversed(one.values)))))
    ) == select_parameter_value(p)
    assert select_parameter_value(parameter("True", "bool", (two,))).value is None


def test_incompatible_default_falls_back_to_documented_enum():
    constraint = Constraint("enum", SOURCE, values=("'safe'",))
    assert select_parameter_value(
        parameter("'wrong'", "str", (constraint,))
    ).value == SelectedValue("safe", "enum")


def test_range_endpoints_and_exclusive_bounds():
    c = Constraint("range", SOURCE, minimum="1", maximum="5", exclusive_minimum=True)
    assert select_parameter_value(parameter(constraints=(c,))).value == SelectedValue(5, "range")
    exclusive = replace(c, exclusive_maximum=True)
    assert select_parameter_value(parameter(constraints=(exclusive,))).value is None
    assert select_parameter_value(parameter("3", constraints=(exclusive,))).value == SelectedValue(
        3, "default"
    )


def test_all_ranges_and_enum_must_hold():
    cs = (
        Constraint("range", SOURCE, minimum="1", maximum="3"),
        Constraint("range", SOURCE, minimum="2", maximum="5"),
        Constraint("enum", SOURCE, values=("1", "2", "5")),
    )
    assert select_parameter_value(parameter("5", constraints=cs)).value == SelectedValue(2, "enum")


@pytest.mark.parametrize(
    "constraint,reason",
    [
        (Constraint("range", SOURCE), "invalid-range"),
        (Constraint("range", SOURCE, minimum="None"), "invalid-range"),
        (Constraint("range", SOURCE, minimum="True"), "invalid-range"),
        (Constraint("range", SOURCE, minimum="'a'"), "invalid-range"),
        (Constraint("range", SOURCE, minimum="4", maximum="2"), "invalid-range"),
        (
            Constraint("range", SOURCE, minimum="2", maximum="2", exclusive_maximum=True),
            "invalid-range",
        ),
        (Constraint("enum", SOURCE), "invalid-enum"),
        (Constraint("enum", SOURCE, values=("sentinel",)), "unsupported-constraint-value"),
        (Constraint("format", SOURCE, format="uri"), "unsupported-constraint"),
        (Constraint("unit", SOURCE, unit=""), "invalid-unit"),
    ],
)
def test_unknown_or_invalid_constraints_fail_closed(constraint, reason):
    result = select_parameter_value(parameter("2", constraints=(constraint,)))
    assert result.value is None
    assert result.reason == reason


@pytest.mark.parametrize("annotation", ["list[int]", "Timeout", "Any", ""])
def test_unknown_types_are_explicit_skips(annotation):
    assert select_parameter_value(parameter("1", annotation)).reason == "unsupported-parameter-type"


def test_units_are_not_converted_and_input_is_unchanged():
    p = parameter("60", constraints=(Constraint("unit", SOURCE, unit="seconds"),))
    assert select_parameter_value(p).value == SelectedValue(60, "default")
    assert p.constraints[0].unit == "seconds"


def test_weak_evidence_and_variadic_parameters_are_skipped():
    weak = (Source("example", "guide"),)
    assert (
        select_parameter_value(replace(parameter("1"), sources=weak)).reason
        == "unreliable-value-evidence"
    )
    c = Constraint("enum", weak, values=("1",))
    assert (
        select_parameter_value(parameter("1", constraints=(c,))).reason
        == "unreliable-value-evidence"
    )
    p = Parameter("kwargs", "var_keyword", False, SOURCE)
    assert select_parameter_value(p).reason == "variadic-parameter"


def test_missing_values_never_generate_type_based_placeholders():
    assert select_parameter_value(parameter()).reason == "no-supported-documented-value"


def test_review_type_spellings_and_nullable_range():
    c = Constraint("range", SOURCE, minimum="0", exclusive_minimum=True)
    assert (
        select(parameter("None", "int, float, or None", (c,)), variation=False).value.literal
        is None
    )
    c = Constraint("enum", SOURCE, values=("'dijkstra'", "'bellman-ford'"))
    assert (
        select(
            parameter("'dijkstra'", "string, optional (default = 'dijkstra')", (c,))
        ).value.literal
        == "bellman-ford"
    )
    c = Constraint("enum", SOURCE, values=("'C'", "'F'", "'X'"))
    assert select(parameter("'C'", "{'C', 'F'}, optional", (c,))).value.literal == "F"


def test_variation_never_uses_default_and_ranges_sort_numerically():
    c = Constraint("range", SOURCE, minimum="9", maximum="10")
    assert select(parameter(constraints=(c,))).value.literal == 9
    assert select(parameter("9", constraints=(c,))).value.literal == 10
    assert select(parameter("1")).reason == "only-default-value"
