"""One changed scalar argument of a verified example; references are computed by code."""

from collections.abc import Iterator
from dataclasses import replace

from notinspec.adapters.canonical import canonical_json
from notinspec.inventory import Signature
from notinspec.tasks.generation import trusted
from notinspec.tasks.models import ReferenceCall
from notinspec.tasks.values import Scalar, select_parameter_value


def adaptations(call: ReferenceCall, signature: Signature) -> Iterator[ReferenceCall]:
    """Default, then enum/range candidates: change one already supplied scalar.

    Unsupported or invalid unchanged arguments make the entire base ineligible.
    No unit conversion, invented values, variadic bindings or structured arguments.
    """
    if not trusted(signature.sources):
        return
    parameters = {p.name: p for p in signature.parameters}
    supplied: dict[str, Scalar] = {}
    for name, values in call.args:
        p = parameters.get(name)
        if (
            p is None
            or p.kind in ("var_positional", "var_keyword")
            or len(values) != 1
            or type(values[0]) not in (str, int, float, bool, type(None))
        ):
            return
        value = values[0]
        assert value is None or isinstance(value, (str, int, float, bool))
        # A temporary default view submits this exact candidate to the existing
        # type/constraint checks. Fallback to another candidate is not validation.
        checked = select_parameter_value(
            replace(p, required=False, default=repr(value)), variation=False
        )
        if checked.value is None or canonical_json(checked.value.literal) != canonical_json(value):
            return
        supplied[name] = value
    if any(p.required and p.name not in supplied for p in signature.parameters):
        return
    for name, value in supplied.items():
        selected = select_parameter_value(parameters[name], variation=False, excluding=(value,))
        if selected.value is None:
            continue
        yield replace(
            call,
            args=tuple(
                (key, (selected.value.literal,)) if key == name else (key, values)
                for key, values in call.args
            ),
        )
