"""Frozen task candidates. Answers and model-facing prompts are separate types."""

from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from packaging.utils import canonicalize_version

from notinspec.adapters.canonical import canonical_json
from notinspec.adapters.python.calls import JsonValue
from notinspec.inventory import Source, parse_version
from notinspec.inventory.objects import SOURCE_PRIORITY, source_order

type QuestionKind = Literal[
    "exists", "choice", "required-parameters", "default", "path", "claim", "calls"
]


def nonempty(value: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("expected a non-empty string")


def positive(value: int) -> None:
    if type(value) is not int or value < 1:
        raise ValueError("versions must be positive integers")


@dataclass(frozen=True)
class Subject:
    symbol: str
    parameter: str | None = None

    def __post_init__(self) -> None:
        nonempty(self.symbol)
        if self.parameter is not None:
            nonempty(self.parameter)


def tested_version(value: str | None) -> str | None:
    """Only Change-dependent answers have a semantic version, never a display label."""
    if value is None:
        return None
    nonempty(value)
    if parse_version(value) is None:
        raise ValueError("tested version must be PEP 440")
    return canonicalize_version(value)


def check_subject(subject: Subject, *, whole_symbol: bool = False) -> None:
    if not isinstance(subject, Subject):
        raise ValueError("reference needs a typed Subject")
    if whole_symbol and subject.parameter is not None:
        raise ValueError("this reference must describe a whole symbol")


@dataclass(frozen=True)
class Option:
    id: str
    text: str

    def __post_init__(self) -> None:
        nonempty(self.id)
        nonempty(self.text)


CHOICE_LABELS = ("A", "B", "C", "D")


@dataclass(frozen=True)
class ModelOption:
    """The displayed option. Internal IDs and correctness stay in ChoiceReference."""

    label: str
    text: str


@dataclass(frozen=True)
class ExistsReference:
    subject: Subject
    exists: bool
    tested_version: str | None = None
    kind: Literal["exists"] = field(default="exists", init=False)

    def __post_init__(self) -> None:
        check_subject(self.subject)
        if type(self.exists) is not bool:
            raise ValueError("exists must be boolean")
        object.__setattr__(self, "tested_version", tested_version(self.tested_version))


@dataclass(frozen=True)
class ChoiceReference:
    subject: Subject  # the correct symbol/parameter; all choices are frozen below
    options: tuple[Option, ...]
    correct_id: str
    tested_version: str | None = None
    kind: Literal["choice"] = field(default="choice", init=False)

    def __post_init__(self) -> None:
        check_subject(self.subject)
        if not isinstance(self.options, tuple) or not all(
            isinstance(o, Option) for o in self.options
        ):
            raise ValueError("options must be an immutable tuple of Option objects")
        if len(self.options) != 4:
            raise ValueError("MCQ needs four options")
        if len({o.id for o in self.options}) != 4 or len({o.text for o in self.options}) != 4:
            raise ValueError("MCQ options must have unique IDs and text")
        if sum(o.id == self.correct_id for o in self.options) != 1:
            raise ValueError("MCQ needs exactly one correct option ID")
        object.__setattr__(self, "options", tuple(sorted(self.options, key=lambda o: o.id)))
        object.__setattr__(self, "tested_version", tested_version(self.tested_version))

    def _ordered_options(self, option_order: tuple[str, ...] | None) -> tuple[Option, ...]:
        if option_order is None:
            return self.options
        by_id = {o.id: o for o in self.options}
        if len(option_order) != 4 or set(option_order) != set(by_id):
            raise ValueError("option_order must be a permutation of the four internal IDs")
        return tuple(by_id[key] for key in option_order)

    def model_options(self, option_order: tuple[str, ...] | None = None) -> tuple[ModelOption, ...]:
        return tuple(
            ModelOption(label, option.text)
            for label, option in zip(
                CHOICE_LABELS, self._ordered_options(option_order), strict=True
            )
        )

    def option_id(self, label: str, option_order: tuple[str, ...] | None = None) -> str:
        """Translate the answer using the SAME order sent to the model (not an evaluator)."""
        if label not in CHOICE_LABELS:
            raise ValueError("answer label must be A, B, C or D")
        return self._ordered_options(option_order)[CHOICE_LABELS.index(label)].id


@dataclass(frozen=True)
class RequiredParametersReference:
    subject: Subject
    names: tuple[str, ...]
    kind: Literal["required-parameters"] = field(default="required-parameters", init=False)

    def __post_init__(self) -> None:
        check_subject(self.subject, whole_symbol=True)
        if not isinstance(self.names, tuple):
            raise ValueError("parameter names must be an immutable tuple")
        for name in self.names:
            nonempty(name)
        if len(set(self.names)) != len(self.names):
            raise ValueError("duplicate required parameter")
        object.__setattr__(self, "names", tuple(sorted(self.names)))


@dataclass(frozen=True)
class DefaultReference:
    subject: Subject
    value: str  # as written, like inventory.Parameter.default: "None" != missing
    kind: Literal["default"] = field(default="default", init=False)

    def __post_init__(self) -> None:
        check_subject(self.subject)
        nonempty(self.value)
        if self.subject.parameter is None:
            raise ValueError("default reference needs a parameter")


@dataclass(frozen=True)
class PathReference:
    subject: Subject
    path: str
    kind: Literal["path"] = field(default="path", init=False)

    def __post_init__(self) -> None:
        check_subject(self.subject, whole_symbol=True)
        nonempty(self.path)
        if self.path != self.subject.symbol:
            raise ValueError("path answer must identify the subject")


@dataclass(frozen=True)
class ClaimReference:
    """L2: a grounded fact claim, built by code. The expected answer is the whole claim.

    Which extracted claim it was (`claim_ref`) is in the item's source, outside the identity:
    the same claim extracted again can get another `local_id`."""

    subject: Subject
    claim: str  # the claim text, as extracted
    kind: Literal["claim"] = field(default="claim", init=False)

    def __post_init__(self) -> None:
        check_subject(self.subject)
        nonempty(self.claim)


class FrozenJsonObject(dict[str, JsonValue]):
    """JSON object compatible with canonical serialization and dataclasses.asdict."""

    def __hash__(self) -> int:  # type: ignore[override]
        # Match dict equality: key order is irrelevant and equal numeric leaves
        # must hash alike. Nested objects/arrays have already been frozen.
        return hash(frozenset(self.items()))

    def _immutable(self, *args: Any, **kwargs: Any) -> Any:
        raise TypeError("reference JSON objects are immutable")

    __setitem__ = __delitem__ = clear = pop = popitem = setdefault = update = __ior__ = _immutable


def freeze_literal(value: JsonValue) -> JsonValue:
    if isinstance(value, dict):
        if not all(isinstance(k, str) for k in value):
            raise ValueError("JSON object keys must be strings")
        return FrozenJsonObject({k: freeze_literal(v) for k, v in value.items()})
    if isinstance(value, tuple):
        return tuple(freeze_literal(v) for v in value)
    check_literal(value)
    return value


@dataclass(frozen=True)
class ReferenceCall:
    symbol: str
    args: tuple[tuple[str, tuple[JsonValue, ...]], ...]

    def __post_init__(self) -> None:
        nonempty(self.symbol)
        if not isinstance(self.args, tuple):
            raise ValueError("call arguments must be immutable pairs")
        names = []
        for pair in self.args:
            if not isinstance(pair, tuple) or len(pair) != 2:
                raise ValueError("invalid argument pair")
            name, values = pair
            nonempty(name)
            if not isinstance(values, tuple) or not values:
                raise ValueError("argument values must be a nonempty tuple")
            for value in values:
                freeze_literal(value)
            names.append(name)
        if len(set(names)) != len(names):
            raise ValueError("duplicate argument")
        object.__setattr__(
            self,
            "args",
            tuple(
                sorted(
                    (name, tuple(freeze_literal(v) for v in values)) for name, values in self.args
                )
            ),
        )


def check_literal(value: JsonValue) -> None:
    """Validate scalar JSON leaves before freezing their containers."""
    import math

    if isinstance(value, tuple):
        for child in value:
            check_literal(child)
    elif type(value) not in (str, int, float, bool, type(None)):
        raise ValueError("unsupported mutable or non-JSON literal")
    elif isinstance(value, float) and not math.isfinite(value):
        raise ValueError("non-finite literal")
    elif type(value) is int and not -(2**63) <= value < 2**64:
        raise ValueError("integer outside canonical JSON range")
    canonical_json(value)


@dataclass(frozen=True)
class CallsReference:
    subject: Subject
    calls: tuple[ReferenceCall, ...]
    kind: Literal["calls"] = field(default="calls", init=False)

    def __post_init__(self) -> None:
        check_subject(self.subject, whole_symbol=True)
        if not isinstance(self.calls, tuple) or len(self.calls) != 1:
            raise ValueError("demo reference requires one target call")
        if (
            not isinstance(self.calls[0], ReferenceCall)
            or self.calls[0].symbol != self.subject.symbol
        ):
            raise ValueError("call must identify the target symbol")


type Reference = (
    ExistsReference
    | ChoiceReference
    | RequiredParametersReference
    | DefaultReference
    | PathReference
    | ClaimReference
    | CallsReference
)

LEVEL_OF_KIND: dict[QuestionKind, Literal["L0", "L1", "L2", "L3"]] = {
    "exists": "L0",
    "choice": "L0",
    "required-parameters": "L1",
    "default": "L1",
    "path": "L1",
    "claim": "L2",
    "calls": "L3",
}


@dataclass(frozen=True)
class TaskText:
    text: str
    paraphrases: tuple[str, ...]
    writer: str = "template-v2"
    # L2 only, required there: the phrase of the claim the question asks for, from the writer.
    # Only the checks of the question before it is frozen use it: it must be in the claim and
    # not in the question, and question + answer must entail the whole claim (NLI). It stays
    # for review. It is not reference: it is outside the identity, and evaluation compares the
    # model's answer with the whole claim, never with this phrase
    answer: str | None = None
    # L2 only: the NLI that ran the self-check of this text, `<model>@<revision> <decision rule>`;
    # for jev the revision is the model that answered
    # (`jev-openrouter/nli-v0@typesafe/jev-… argmax`). Not reference, outside the identity; None
    # on items frozen before it was recorded
    self_check: str | None = None

    def __post_init__(self) -> None:
        nonempty(self.text)
        nonempty(self.writer)
        if self.answer is not None:
            nonempty(self.answer)
        if self.self_check is not None:
            nonempty(self.self_check)
        if not isinstance(self.paraphrases, tuple):
            raise ValueError("paraphrases must be an immutable tuple")
        if len(self.paraphrases) not in (2, 3):
            raise ValueError("provide two or three paraphrases")
        for text in self.paraphrases:
            nonempty(text)
        if len(set((self.text, *self.paraphrases))) != len(self.paraphrases) + 1:
            raise ValueError("task text and paraphrases must be distinct")


@dataclass(frozen=True)
class Question:
    """Writer input, with no answer. Display name avoids leaking the qualified path in L1."""

    kind: QuestionKind
    subject: Subject
    display_name: str
    options: tuple[ModelOption, ...] = ()
    tested_version: str | None = None


class TaskTextWriter(Protocol):
    def write(self, question: Question) -> TaskText: ...


@dataclass(frozen=True)
class ModelPrompt:
    text: str
    answer_format: Literal["yes-no", "choice-label", "open"]
    options: tuple[ModelOption, ...] = ()


def _item_source_order(source: Source) -> tuple[int, str, str]:
    """The inventory's order; claim sources, which only test items have, come last."""
    if source.type == "claim":
        return (len(SOURCE_PRIORITY), source.section_id or "", source.pointer or "")
    return source_order(source)


@dataclass(frozen=True)
class TestItem:
    project: str
    chunk_id: str
    chunk_ids: tuple[str, ...]
    level: Literal["L0", "L1", "L2", "L3"]
    question_kind: QuestionKind
    reference: Reference
    sources: tuple[Source, ...]
    wording: TaskText
    input_snapshot_hash: str
    docs_version: str
    generator_version: int = 2
    operator_version: int = 2
    # SPEC's named operators apply to usage/perturbation. Recall is not "copy".
    operator: Literal["copy", "adaptation", "variation"] | None = None
    format: Literal["python"] = "python"
    difficulty: Literal["explicit-single-step"] = "explicit-single-step"
    source_example_id: str | None = None
    status: Literal["candidate"] = "candidate"

    def __post_init__(self) -> None:
        for value in (self.project, self.chunk_id, self.input_snapshot_hash, self.docs_version):
            nonempty(value)
        positive(self.generator_version)
        positive(self.operator_version)
        if not isinstance(self.wording, TaskText):
            raise ValueError("task needs validated TaskText")
        if not isinstance(self.sources, tuple) or not all(
            isinstance(s, Source) for s in self.sources
        ):
            raise ValueError("sources must be an immutable tuple of Source objects")
        if not isinstance(self.chunk_ids, tuple):
            raise ValueError("chunk_ids must be an immutable tuple")
        if self.chunk_id not in self.chunk_ids or not self.sources:
            raise ValueError("a task needs sources and its primary chunk")
        for chunk in self.chunk_ids:
            nonempty(chunk)
        if not isinstance(
            self.reference,
            (
                ExistsReference,
                ChoiceReference,
                RequiredParametersReference,
                DefaultReference,
                PathReference,
                ClaimReference,
                CallsReference,
            ),
        ):
            raise ValueError("unknown reference")
        if self.question_kind != self.reference.kind:
            raise ValueError("question kind and reference disagree")
        if self.level != LEVEL_OF_KIND[self.question_kind]:
            raise ValueError("level and question kind disagree")
        if (self.level == "L2") != (self.wording.answer is not None):
            raise ValueError("an L2 item needs the writer's answer, other levels have none")
        if self.level == "L3":
            if self.operator not in ("copy", "adaptation", "variation"):
                raise ValueError("L3 needs copy, adaptation or variation")
            if self.operator in ("copy", "adaptation") and self.source_example_id is None:
                raise ValueError("copy/adaptation needs its source example")
            if self.source_example_id is not None:
                nonempty(self.source_example_id)
        elif self.operator is not None or self.source_example_id is not None:
            raise ValueError("inventory recall has no usage operator or source example")
        if (self.format, self.difficulty, self.status) != (
            "python",
            "explicit-single-step",
            "candidate",
        ):
            raise ValueError("only Python, explicit single-step candidates are supported")
        object.__setattr__(self, "chunk_ids", tuple(sorted(set(self.chunk_ids))))
        object.__setattr__(
            self, "sources", tuple(sorted(set(self.sources), key=_item_source_order))
        )

    @property
    def id(self) -> str:
        from notinspec.tasks.identity import item_id

        return item_id(self)

    def model_prompt(
        self, *, paraphrase: int | None = None, option_order: tuple[str, ...] | None = None
    ) -> ModelPrompt:
        text = self.wording.text if paraphrase is None else self.wording.paraphrases[paraphrase]
        if isinstance(self.reference, ChoiceReference):
            return ModelPrompt(text, "choice-label", self.reference.model_options(option_order))
        if option_order is not None:
            raise ValueError("only MCQ supports option_order")
        return ModelPrompt(text, "yes-no" if self.question_kind == "exists" else "open")


@dataclass(frozen=True)
class SkippedTask:
    symbol: str
    question_kind: str
    reason: str

    def __post_init__(self) -> None:
        for value in (self.symbol, self.question_kind, self.reason):
            nonempty(value)


@dataclass(frozen=True)
class GenerationResult:
    items: tuple[TestItem, ...]
    skipped: tuple[SkippedTask, ...]
    # why an LLM writer stopped before the end ("quota-exhausted", "model-unavailable"): the
    # items are fine, but there can be more. About this run only, so not in the export.
    stopped: str | None = None
