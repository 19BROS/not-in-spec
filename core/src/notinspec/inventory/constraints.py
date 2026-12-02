"""Constraints from a parameter entry: component B (SPEC §6.3). Deterministic, no LLM.

A parameter entry (`field` block of a `Parameters` list) is ``- `name` (type) – text``. Its type
and text give `Constraint`s only in a few fixed shapes, found on urllib3, trio, hydra-zen and a
corpus of unseen Sphinx projects (networkx, python-telegram-bot, pydicom, nox):

| kind | shape | example |
|---|---|---|
| enum | numpydoc type `{...}`, `str in {...}` | `order ({'C', 'F'}, optional)` |
| enum | "One of", "..., one of", "must be one of", "either" | `One of "random" or "lazy".` |
| enum | "Supported / Valid values / options: ..." | `Supported options: 'kou', 'mehlhorn'.` |
| range | "Must be (a) positive / non-negative ..." | `Must be a non-negative integer.` |
| range | "A positive / non-negative integer ..." | `A non-negative integer giving ...` |
| range | "Must be greater than zero / at least 2" | `Must be at least 2.` |
| range | "Must be between 1 and 360", "in the interval [0, 1]" | `Must be between 1 and 360.` |
| unit | "(in seconds)", "in bytes" (first two sentences) | `Timeout (in seconds).` |
| unit | "Number of seconds", "How many seconds" (first sentence) | `Number of bytes to read.` |

Precision over recall: a wrong constraint is a false K2 contradiction and a wrong L3 value, a
missing one is only a task less. So:

- enum values must all be Python scalar literals (`'csr'`, `"GET"`, `1`); a list with a name in
  it (`PRIVATE`, `ForumIconColor.BLUE`, numpydoc's bare `{sum, min, max}`) gives no enum.
  Sphinx's smart quotes (‘ ’ “ ”) are written back as `'` and `"`; otherwise values are kept as
  written.
- a range comes only from "must" (not "should"), only from a sentence whose subject is the
  parameter itself (it starts with the rule, or with "It" / "This value"), and only when the
  rule ends the sentence ("Must be a positive integer or None" gives nothing).
- a unit is one of `UNITS`, never for a parameter typed only as `str`, `bool` or `bytes`; two
  different units in one entry give none.
- one enum per parameter: a `Literal[...]` annotation wins over the entry (in `build`), the
  entry's type over its text.

Not read (later, SPEC §18): rules between parameters ("Exactly one of this and `min_degree`",
"must not exceed `max_tip_amount`"), lengths ("1-4096 characters"), ranges written with a dash
("0-`1500`") or with a bound that is a name ("[0, n]"), `format`.
"""

import ast
import re

from notinspec.inventory.objects import Constraint, Source

UNITS = (
    "seconds",
    "milliseconds",
    "microseconds",
    "nanoseconds",
    "minutes",
    "hours",
    "days",
    "bytes",
    "kilobytes",
    "megabytes",
    "bits",
    "meters",
    "pixels",
    "degrees",
    "radians",
)
_SMART_QUOTES = str.maketrans({"‘": "'", "’": "'", "“": '"', "”": '"'})
_SEPARATOR = re.compile(r"\s–(?:\s|$)")  # between `name` (type) and the text, as `sphinx.fields`
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[A-Z`'\"(])")

_NUMBER = r"-?\d+(?:\.\d+)?"
_ITEM = rf"(?:`[^`]+`|'[^']*'|\"[^\"]*\"|{_NUMBER})"
_LIST = rf"({_ITEM}(?:\s*,\s*(?:or\s+|and\s+)?{_ITEM}|\s+(?:or|and)\s+{_ITEM})+)"
_LIST_SPLIT = re.compile(r"\s*,\s*(?:or\s+|and\s+)?|\s+(?:or|and)\s+")
_END = r"\s*[.;]?$"
_IT = r"(?:(?:it|this|this value|the value|currently,?\s+it|currently,?)\s+)?"
_ONE_OF = r"(?:one\s+of|either)(?:\s+the\s+following)?(?:\s+values)?:?"
_ENUM_TEXT = (
    # the sentence is the rule: "One of ...", "It can be one of ...", "Must be one of ..."
    re.compile(rf"^{_IT}(?:(?:must|can|may)\s+be\s+)?{_ONE_OF}\s+{_LIST}{_END}", re.I),
    # after a clause about the parameter: "The implementation to use, one of ..."
    re.compile(rf"^[^,;]+[,;]\s+(?:(?:must|can)\s+be\s+)?{_ONE_OF}\s+{_LIST}{_END}", re.I),
    re.compile(
        rf"^(?:supported|valid|allowed|possible|accepted)\s+(?:values|options)\s*(?:are|:)\s*"
        rf"{_LIST}{_END}",
        re.I,
    ),
)
_BRACES = re.compile(r"^(?:\w+\s+in\s+)?\{([^{}]*)\}(?:\s*,\s*(?:optional|default\b.*))?$")

_MUST = rf"^{_IT}must\s+"
_SIGN = (
    re.compile(
        rf"{_MUST}be\s+(?:an?\s+)?(strictly\s+positive|positive|non-?negative)"
        rf"(?:\s+(?:integer|int|number|float|value))?{_END}",
        re.I,
    ),
    # "A non-negative integer giving ...", first sentence only
    re.compile(
        r"^an?\s+(strictly\s+positive|positive|non-?negative)\s+(?:integer|int|number|float)\b"
        r"(?!\s+or\b)",
        re.I,
    ),
)
_COMPARE = re.compile(
    rf"{_MUST}(?:be\s+)?(greater\s+than\s+or\s+equal\s+to|greater\s+than|at\s+least|"
    rf"no\s+less\s+than|less\s+than\s+or\s+equal\s+to|less\s+than|at\s+most|"
    rf"no\s+greater\s+than|not\s+exceed)\s+`?({_NUMBER}|zero|one)`?{_END}",
    re.I,
)
_BETWEEN = re.compile(
    rf"{_MUST}be\s+between\s+`?({_NUMBER})`?\s+and\s+`?({_NUMBER})`?"
    rf"(?:\s*,?\s*inclusive)?(?:\s+if\s+specified)?{_END}",
    re.I,
)
_INTERVAL = re.compile(
    rf"{_MUST}be\s+in\s+(?:the\s+)?(?:interval|range)\s+"
    rf"([\[(])\s*({_NUMBER})\s*,\s*({_NUMBER})\s*([\])]){_END}",
    re.I,
)
_UNIT_NAMES = "|".join(UNITS)
_UNIT_IN = re.compile(
    rf"\(in\s+({_UNIT_NAMES})\)|\bin\s+({_UNIT_NAMES})\b(?!\s+(?:of|per)\b)", re.I
)
_UNIT_COUNT = re.compile(
    rf"^(?:the\s+|a\s+)?(?:maximum\s+|minimum\s+|total\s+)?(?:number|amount)\s+of\s+"
    rf"({_UNIT_NAMES})\b|^how\s+many\s+({_UNIT_NAMES})\b",
    re.I,
)
_NOT_A_QUANTITY = frozenset({"str", "string", "bool", "bytes", "bytearray", "none", "optional"})
_WORDS = {"zero": "0", "one": "1"}


def entry_text(lines: str) -> str:
    """The text of a rendered parameter entry, on one line, smart quotes written back:
    ``- `timeout` (float) – Timeout in seconds.`` → `Timeout in seconds.`"""
    first, _, rest = lines.partition("\n")
    match = _SEPARATOR.search(first)
    if match is None:
        return ""
    text = " ".join([first[match.end() :], *(line.strip() for line in rest.split("\n"))])
    return re.sub(r"\s+", " ", text).strip().translate(_SMART_QUOTES)


def entry_constraints(
    type_: str | None, text: str, source: tuple[Source, ...]
) -> tuple[Constraint, ...]:
    """Constraints of one parameter entry: its documented type and its text (`entry_text`)."""
    sentences = [s for s in _SENTENCE_END.split(text.translate(_SMART_QUOTES)) if s]
    out: list[Constraint] = []
    values = _type_enum(type_) or _text_enum(sentences)
    if values:
        out.append(Constraint("enum", source, values=values))
    out += _ranges(sentences, source)
    unit = _unit(type_, sentences)
    if unit:
        out.append(Constraint("unit", source, unit=unit))
    return tuple(out)


def _type_enum(type_: str | None) -> tuple[str, ...] | None:
    match = _BRACES.match((type_ or "").translate(_SMART_QUOTES).strip())
    return _literals(match[1].split(",")) if match else None


def _text_enum(sentences: list[str]) -> tuple[str, ...] | None:
    for sentence in sentences:
        for pattern in _ENUM_TEXT:
            match = pattern.search(sentence)
            if match:
                values = _literals(_LIST_SPLIT.split(match[1]))
                if values:
                    return values
    return None


def _literals(items: list[str]) -> tuple[str, ...] | None:
    """Each item as written (backticks off), or None unless all are Python scalar literals."""
    out: list[str] = []
    for item in items:
        item = item.strip()
        if len(item) > 1 and item[0] == item[-1] == "`":
            item = item[1:-1].strip()
        try:
            value = ast.literal_eval(item)
        except (ValueError, SyntaxError, TypeError, MemoryError, RecursionError):
            return None
        if type(value) not in (str, int, float, bool):
            return None
        out.append(item)
    if len(out) < 2 or len(set(out)) != len(out):
        return None
    return tuple(out)


def _ranges(sentences: list[str], source: tuple[Source, ...]) -> list[Constraint]:
    out: list[Constraint] = []
    for i, sentence in enumerate(sentences):
        for pattern in _SIGN if i == 0 else _SIGN[:1]:
            if match := pattern.search(sentence):
                sign = re.sub(r"\s+", " ", match[1].lower())
                exclusive = sign != "non-negative" and sign != "nonnegative"
                out.append(Constraint("range", source, minimum="0", exclusive_minimum=exclusive))
                break
        if match := _COMPARE.search(sentence):
            relation = re.sub(r"\s+", " ", match[1].lower())
            bound = _WORDS.get(match[2].lower(), match[2])
            if relation in ("greater than", "at least", "no less than", "greater than or equal to"):
                out.append(
                    Constraint(
                        "range",
                        source,
                        minimum=bound,
                        exclusive_minimum=relation == "greater than",
                    )
                )
            else:
                out.append(
                    Constraint(
                        "range", source, maximum=bound, exclusive_maximum=relation == "less than"
                    )
                )
        if match := _BETWEEN.search(sentence):
            out.append(Constraint("range", source, minimum=match[1], maximum=match[2]))
        if match := _INTERVAL.search(sentence):
            out.append(
                Constraint(
                    "range",
                    source,
                    minimum=match[2],
                    maximum=match[3],
                    exclusive_minimum=match[1] == "(",
                    exclusive_maximum=match[4] == ")",
                )
            )
    return out


def _unit(type_: str | None, sentences: list[str]) -> str | None:
    words = {w.lower() for w in re.findall(r"[A-Za-z_][\w.]*", type_ or "")}
    if words and words <= _NOT_A_QUANTITY:
        return None
    units: set[str] = set()
    for i, sentence in enumerate(sentences[:2]):
        units.update(u.lower() for m in _UNIT_IN.finditer(sentence) for u in m.groups() if u)
        if i == 0 and (match := _UNIT_COUNT.search(sentence)):
            units.add((match[1] or match[2]).lower())
    return units.pop() if len(units) == 1 else None
