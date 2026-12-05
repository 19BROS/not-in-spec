"""Conservative scalar values for L3 variation (SPEC §6.7–6.8).

No execution, random values or inferred placeholders. This is parameter-level
selection, not validation of a complete call or a generated TestItem.
"""

import ast
import math
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from notinspec.adapters.python.calls import JsonValue
from notinspec.crosscheck.k2 import type_names
from notinspec.inventory import Parameter
from notinspec.tasks.generation import trusted

type Scalar = str | int | float | bool | None


@dataclass(frozen=True)
class SelectedValue:
    literal: JsonValue
    origin: Literal["default", "enum", "range", "bool-flip"]

    @property
    def expression(self) -> str:
        return repr(self.literal)


@dataclass(frozen=True)
class ValueSelection:
    value: SelectedValue | None
    reason: str


def _literal(text: str) -> Scalar:
    if len(text) > 1024:
        raise ValueError("literal too long")
    try:
        value = ast.literal_eval(text.strip())
    except (SyntaxError, ValueError, TypeError, RecursionError) as error:
        raise ValueError("unsupported literal") from error
    if type(value) not in (str, int, float, bool, type(None)):
        raise ValueError("not a scalar")
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError("non-finite literal")
    return value  # type: ignore[no-any-return]


def _numeric(value: Scalar) -> bool:
    return type(value) in (int, float)


def _same(left: Scalar, right: Scalar) -> bool:
    # Python's True == 1 is not an enum type match. int values are valid floats.
    return (type(left) is type(right) or (_numeric(left) and _numeric(right))) and left == right


def select_parameter_value(
    parameter: Parameter, *, variation: bool = True, excluding: Sequence[Scalar] = ()
) -> ValueSelection:
    """Variation: bool flip, enum values, then numeric inclusive endpoints, excluding default.

    Every candidate must satisfy every supplied constraint. Supported annotations
    are scalar names and their PEP 604 unions; unknown annotations/constraints skip.
    Units are retained on Parameter and never converted here. A missing annotation
    permits a documented scalar but does not infer a type from its spelling.
    """

    def skip(reason: str) -> ValueSelection:
        return ValueSelection(None, reason)

    if parameter.kind in ("var_positional", "var_keyword"):
        return skip("variadic-parameter")
    if not trusted(parameter.sources) or any(not trusted(c.sources) for c in parameter.constraints):
        return skip("unreliable-value-evidence")
    type_text = re.sub(r",?\s*optional\s*\(default\s*=.*\)\s*$", "", parameter.type or "")
    types = None if parameter.type is None else type_names(type_text)
    if types is not None and (not types or not types <= {"str", "int", "float", "bool", "None"}):
        return skip("unsupported-parameter-type")

    enums: list[tuple[Scalar, ...]] = []
    ranges: list[tuple[int | float | None, int | float | None, bool, bool]] = []
    enum_candidates: set[str] = set()
    range_candidates: set[str] = set()
    for constraint in parameter.constraints:
        try:
            if constraint.kind == "enum":
                values = tuple(_literal(v) for v in constraint.values)
                if not values:
                    return skip("invalid-enum")
                enums.append(values)
                enum_candidates.update(repr(v) for v in values)
            elif constraint.kind == "range":
                lower = _literal(constraint.minimum) if constraint.minimum is not None else None
                upper = _literal(constraint.maximum) if constraint.maximum is not None else None
                # None is absence only when no bound was documented.
                for text, value in ((constraint.minimum, lower), (constraint.maximum, upper)):
                    if text is not None and (
                        not isinstance(value, (int, float)) or isinstance(value, bool)
                    ):
                        return skip("invalid-range")
                if lower is None and upper is None:
                    return skip("invalid-range")
                assert lower is None or isinstance(lower, (int, float))
                assert upper is None or isinstance(upper, (int, float))
                if (
                    lower is not None
                    and upper is not None
                    and (
                        lower > upper
                        or (
                            lower == upper
                            and (constraint.exclusive_minimum or constraint.exclusive_maximum)
                        )
                    )
                ):
                    return skip("invalid-range")
                ranges.append(
                    (lower, upper, constraint.exclusive_minimum, constraint.exclusive_maximum)
                )
                if lower is not None and not constraint.exclusive_minimum:
                    range_candidates.add(repr(lower))
                if upper is not None and not constraint.exclusive_maximum:
                    range_candidates.add(repr(upper))
            elif constraint.kind == "unit":
                if not constraint.unit or not constraint.unit.strip():
                    return skip("invalid-unit")
            else:
                return skip("unsupported-constraint")
        except ValueError:
            return skip("unsupported-constraint-value")

    # Type-name extraction deliberately loses Literal/enum value restrictions. Restore
    # them here instead of turning Literal[False] into an unrestricted bool.
    if parameter.type is not None:
        annotation = parameter.type.strip().removeprefix("typing.")
        if "Literal[" in annotation and not (
            annotation.startswith("Literal[") and annotation.endswith("]") and "|" not in annotation
        ):
            return skip("unsupported-parameter-type")
        try:
            if annotation.startswith("Literal[") and annotation.endswith("]"):
                tree = ast.parse(annotation[8:-1], mode="eval").body
                nodes = tree.elts if isinstance(tree, ast.Tuple) else [tree]
                enums.append(tuple(_literal(ast.unparse(n)) for n in nodes))
            elif annotation.startswith("{"):
                end = annotation.index("}")
                tree = ast.parse(annotation[: end + 1], mode="eval").body
                if not isinstance(tree, ast.Set):
                    return skip("unsupported-parameter-type")
                enums.append(tuple(_literal(ast.unparse(n)) for n in tree.elts))
        except (ValueError, SyntaxError):
            return skip("unsupported-parameter-type")
    default: Scalar = None
    has_default = False
    if parameter.default is not None:
        try:
            default = _literal(parameter.default)
            has_default = True
        except ValueError:
            pass
    candidates: list[tuple[str, Literal["default", "enum", "range", "bool-flip"]]] = []
    if variation and types == frozenset({"bool"}) and has_default and type(default) is bool:
        candidates.append((repr(not default), "bool-flip"))
    if not variation and parameter.default is not None:
        candidates.append((parameter.default, "default"))
    candidates.extend((text, "enum") for text in sorted(enum_candidates))
    candidates.extend((text, "range") for text in sorted(range_candidates, key=lambda s: float(s)))
    for text, origin in candidates:
        try:
            value = _literal(text)
        except ValueError:
            continue
        if variation and has_default and _same(value, default):
            continue
        if any(_same(value, previous) for previous in excluding):
            continue
        name = "None" if value is None else type(value).__name__
        if types is not None and name not in types and not (name == "int" and "float" in types):
            continue
        if any(not any(_same(value, allowed) for allowed in enum) for enum in enums):
            continue
        if ranges and _numeric(value):
            assert isinstance(value, (int, float))
            if any(
                (lo is not None and (value < lo or (exclusive_lo and value == lo)))
                or (hi is not None and (value > hi or (exclusive_hi and value == hi)))
                for lo, hi, exclusive_lo, exclusive_hi in ranges
            ):
                continue
        return ValueSelection(SelectedValue(value, origin), "documented-value")
    return skip(
        "only-default-value" if variation and has_default else "no-supported-documented-value"
    )
