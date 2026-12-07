"""L2 items from grounded fact claims (design: docs/superpowers/specs/2026-11-26-l2-design.md).

A claim becomes a candidate when it is grounding-`kept`, a fact, (K5a-`kept` when a K5a result is
given) and names one inventory symbol or parameter that can be resolved without guessing.
"""

import re
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from typing import Protocol

from notinspec.adapters.canonical import canonical_json, content_hash
from notinspec.chunking import Chunk
from notinspec.claims import GroundedClaim
from notinspec.crosscheck.k5a import K5aResult, claim_ref
from notinspec.grounding import identifiers_in, inventory_names, normalize
from notinspec.inventory import Inventory, Source, Symbol
from notinspec.nli import NliModel, NliScores, NliVersion
from notinspec.tasks.generation import OPERATOR_VERSIONS, GenerationContext
from notinspec.tasks.identity import identity_key
from notinspec.tasks.models import (
    ClaimReference,
    GenerationResult,
    SkippedTask,
    Subject,
    TaskText,
    TestItem,
)

# bump (in OPERATOR_VERSIONS) when a reference or its subject can change for the same claims:
# selection, resolution, and the identifier rules of `grounding.identifiers` the subject is
# found with (their changes bump GROUNDING_VERSION)
# 2: a claim that names no API is about the project, after the API claims (rehearsal 2)
L2_OPERATOR_VERSION = OPERATOR_VERSIONS["L2"]
# a section gets its first candidate and at most this many replacements (design §2)
REPLACEMENTS = 2


@dataclass(frozen=True)
class ClaimPrompt:
    """Writer input: only docs text, never the resolved subject."""

    chunk_id: str  # for the call log only, not sent to the model
    claim: str
    citation: str
    breadcrumb: str
    premise: str  # the docs text the claim was grounded in: shows what the claim leaves out


@dataclass(frozen=True)
class ClaimQuestion:
    question: str
    answer: str  # the phrase of the claim the question asks for
    paraphrases: tuple[str, ...]  # exactly 2
    # other right answers the writer sees in the docs text; `check_question` decides
    other_answers: tuple[str, ...] = ()


# the reason of a `WriterSkip` when no answer came: about the provider, not about the claim
PROVIDER_ERROR = "provider-error"


@dataclass(frozen=True)
class WriterSkip:
    reason: str
    # set when no later call can work either (quota, model gone): `generate_l2` stops asking
    stopped: str | None = None


class ClaimQuestionWriter(Protocol):
    name: str  # stored as TaskText.writer

    def write(self, prompt: ClaimPrompt) -> ClaimQuestion | WriterSkip: ...


def premise(question: str, answer: str) -> str:
    """NLI premise for an answer: with the question, a short answer can entail the claim."""
    return f"Q: {question} A: {answer}"


@dataclass(frozen=True)
class L2Candidate:
    claim: GroundedClaim
    reference: ClaimReference
    sources: tuple[Source, ...]  # (Source("claim", <the claim's section>, claim_ref),)
    chunks: tuple[Chunk, ...]  # all chunks of that section, sorted (section_id, part, id)
    item_id: str
    # False: the claim names no API, so its subject is the project (`_Resolver.about_project`)
    about_api: bool = True


def select_claims(
    claims: Sequence[GroundedClaim],
    inventory: Inventory,
    chunks: Sequence[Chunk],
    *,
    project: str,
    k5a: K5aResult | None = None,
    operator_version: int = L2_OPERATOR_VERSION,
) -> tuple[tuple[L2Candidate, ...], tuple[SkippedTask, ...]]:
    by_id = {c.id: c for c in chunks}
    sections: dict[str, list[Chunk]] = defaultdict(list)
    for chunk in chunks:
        sections[chunk.section_id].append(chunk)
    k5a_status = {c.ref: c.status for c in k5a.claims} if k5a is not None else None
    resolver = _Resolver(inventory, project)
    candidates: list[L2Candidate] = []
    skipped: list[SkippedTask] = []
    seen: set[str] = set()  # item IDs; the first claim_ref of the same claim wins
    for grounded in sorted(claims, key=claim_ref):
        ref = claim_ref(grounded)

        def skip(reason: str, ref: str = ref) -> None:
            skipped.append(SkippedTask(ref, "claim", reason))

        if grounded.status != "kept":
            skip("not-kept")
            continue
        if grounded.claim.type != "fact":
            skip("change-claim")
            continue
        if k5a_status is not None and k5a_status.get(ref) != "kept":
            skip("k5a-not-kept")
            continue
        home = by_id.get(grounded.claim.chunk_id)
        if home is None:
            skip("chunk-missing")
            continue
        subject = resolver.subject(grounded.claim.text, home.section_id)
        about_api = True
        if subject == "no-inventory-name" and resolver.about_project(grounded.claim.text):
            subject, about_api = Subject(project), False
        if isinstance(subject, str):
            skip(subject)
            continue
        section = tuple(sorted(sections[home.section_id], key=lambda c: (c.part, c.id)))
        reference = ClaimReference(subject, grounded.claim.text)
        item_id = content_hash(
            identity_key(project, section[0].id, "L2", operator_version, reference)
        )
        if item_id in seen:
            skip("duplicate-claim")
            continue
        seen.add(item_id)
        candidates.append(
            L2Candidate(
                grounded,
                reference,
                (Source("claim", home.section_id, ref),),
                section,
                item_id,
                about_api,
            )
        )
    return tuple(candidates), tuple(skipped)


# Sphinx object types (`Symbol.kind`)
_CLASSES = frozenset({"class", "exception"})
_MEMBERS = frozenset({"method", "attribute", "property"})


class _Resolver:
    """Which inventory symbol (and parameter) a claim is about, or why it can't be told."""

    def __init__(self, inventory: Inventory, project: str) -> None:
        self.names = inventory_names(inventory)
        self.has_api = bool(inventory.symbols)
        self.project = project
        self.prefix = f"{project}."
        # every dotted end of a path, the short name and the path included:
        # `increment`, `Retry.increment`, … → symbols
        self.symbols: dict[str, list[Symbol]] = defaultdict(list)
        self.parameters: dict[str, list[Symbol]] = defaultdict(list)  # parameter → symbols
        self.in_section: dict[str, list[Symbol]] = defaultdict(list)
        for symbol in inventory.symbols:
            parts = symbol.path.split(".")
            for start in range(len(parts)):
                self.symbols[".".join(parts[start:])].append(symbol)
            params = {p.name for sig in symbol.signatures for p in sig.parameters}
            for name in params:
                self.parameters[name].append(symbol)
            for section in {s.section_id for s in symbol.sources if s.section_id}:
                self.in_section[section].append(symbol)

    def matches(self, name: str, among: Sequence[Symbol] | None = None) -> list[Subject]:
        found = self._lookup(name)
        if among is not None:
            paths = {s.path for s in among}
            found = [f for f in found if f.symbol in paths]
        return list(dict.fromkeys(found))

    def _lookup(self, name: str) -> list[Subject]:
        found = [Subject(s.path) for s in self.symbols.get(name, ())]
        found += [Subject(s.path, name) for s in self.parameters.get(name, ())]
        if found or "." not in name:
            return found
        # `Class.parameter`; only classes: `request.headers` is an attribute of some object
        owner, _, parameter = name.rpartition(".")
        owners = {s.path for s in self.symbols.get(owner, ()) if s.kind in _CLASSES}
        found = [
            Subject(s.path, parameter)
            for s in self.parameters.get(parameter, ())
            if s.path in owners
        ]
        if found or not name.startswith(self.prefix):
            return found
        # the claim leaves out a module of the path: `urllib3.Retry` for `urllib3.util.Retry`
        rest = name.removeprefix(self.prefix)
        if "." in rest:
            return self._lookup(rest)
        # a name right under the project is not a member or a parameter: `urllib3.connection`
        return [Subject(s.path) for s in self.symbols.get(rest, ()) if s.kind not in _MEMBERS]

    def subject(self, text: str, section_id: str) -> Subject | str:
        names = identifiers_in(text, self.names)
        known = [n for n in names if self.matches(n)]
        if not known:
            return "no-inventory-name"
        documented = self.in_section.get(section_id, [])
        for name in known:  # 1. the section's own documented symbol
            here = self.matches(name, documented)
            if len(here) == 1:
                return here[0]
        for name in known:  # 2. a name that means exactly one thing in the inventory
            everywhere = self.matches(name)
            if len(everywhere) == 1:
                return everywhere[0]
        return "ambiguous-subject"

    def about_project(self, text: str) -> bool:
        """A claim with no inventory name is about the project itself when the docs have no
        Python API at all, or when it names no identifier but the project's name (`pip`). One
        that names an identifier the inventory lacks (`ssl.SSLContext`) is about some other
        API, so it stays out."""
        named = [n for n in identifiers_in(text, self.names) if n != self.project]
        return not self.has_api or not named


def _norm(text: str) -> str:
    return normalize(text).casefold()


def _has_phrase(text: str, phrase: str) -> bool:
    """`phrase` as whole words of `text` (both normalized): "int" is not in "pointer"."""
    return re.search(rf"(?<!\w){re.escape(phrase)}(?!\w)", text) is not None


def _gives_away(text: str, answer: str) -> bool:
    """`answer` is in `text` (both normalized) as whole words, or their simple plural. Unlike
    in `_has_phrase`, `_` ends a word: `sslobject_class` gives "SSLObject" away, but "pointer"
    does not give "int" away."""
    pattern = rf"(?<![^\W_]){re.escape(answer)}(?:e?s)?(?![^\W_])"
    return re.search(pattern, text) is not None


def check_question(q: ClaimQuestion, claim: str, citation: str, premise: str) -> str | None:
    """None when the question passes; otherwise why it is dropped (design §4).

    `premise`: the docs text the claim was grounded in. A right answer that is there but not in
    the claim would be scored against the claim and come out wrong or unclear."""
    answer = _norm(q.answer)
    texts = [_norm(t) for t in (q.question, *q.paraphrases)]
    if not answer or answer not in _norm(claim):
        return "writer-answer-not-in-claim"
    if any(_gives_away(t, answer) for t in texts):
        return "writer-leak-answer"
    cited = _norm(citation)
    if cited and any(cited in t for t in texts):
        return "writer-leak-citation"
    docs, stated = _norm(premise), _norm(claim)
    others = [o for o in map(_norm, q.other_answers) if o.strip()]
    if any(_has_phrase(docs, o) and not _has_phrase(stated, o) for o in others):
        return "writer-other-answers"
    return None


def _by_section(candidates: Sequence[L2Candidate]) -> list[list[L2Candidate]]:
    """Sections ordered by the hash of their ID, a section's candidates by item ID. A claim
    about the project only fills a place no API claim can (docs with little or no API
    reference): the sections with an API claim come first and keep only their API claims, so
    when the writer drops those, the next API section is tried, not a project claim."""
    by_section: dict[str, list[L2Candidate]] = defaultdict(list)
    for c in candidates:
        by_section[c.chunks[0].section_id].append(c)
    sections = []
    for s in sorted(by_section, key=content_hash):
        claims = sorted(by_section[s], key=lambda c: c.item_id)
        sections.append([c for c in claims if c.about_api] or claims)
    return sorted(sections, key=lambda section: not section[0].about_api)  # stable


def sample(candidates: Sequence[L2Candidate]) -> list[list[L2Candidate]]:
    """Per section, its first candidate and the replacements, in a fixed order (design §2)."""
    return [section[: 1 + REPLACEMENTS] for section in _by_section(candidates)]


def generate_l2(
    claims: Sequence[GroundedClaim],
    inventory: Inventory,
    chunks: Sequence[Chunk],
    *,
    context: GenerationContext,
    writer: ClaimQuestionWriter,
    nli: NliModel,
    cap: int,
    existing: Iterable[TestItem] = (),
    k5a: K5aResult | None = None,
) -> GenerationResult:
    """At most `cap` L2 items, one per section.

    Frozen items come first, before any writer call: every section that has one keeps it (the
    first by item ID), whatever its place among the candidates, and the writer only fills the
    places that are left. The writer is not deterministic, so otherwise a claim it skipped
    before could now replace a frozen item, of its own section or of one behind the cap.

    When the writer says that no later call can work, it is not asked again. The questions it
    has written so far are still checked and kept, and the result says why it `stopped`.
    """
    operator_version = context.version_for("L2")  # fail before reuse or writer calls
    candidates, selection_skips = select_claims(
        claims,
        inventory,
        chunks,
        project=context.project,
        k5a=k5a,
        operator_version=operator_version,
    )
    frozen = {item.id: item for item in existing}
    skipped = list(selection_skips)
    reused: list[TestItem] = []
    queues: list[list[L2Candidate]] = []  # of the sections without a frozen item
    for section in _by_section(candidates):
        kept = next((c for c in section if c.item_id in frozen), None)
        if kept is not None:
            reused.append(frozen[kept.item_id])
        else:
            queues.append(section[: 1 + REPLACEMENTS])
    items = reused[:cap]
    stopped: str | None = None
    while queues and len(items) < cap and stopped is None:
        # one round: the next candidate of every section that has no item yet
        round_ = [q.pop(0) for q in queues[: cap - len(items)]]
        written: list[tuple[L2Candidate, ClaimQuestion]] = []
        done: set[str] = set()
        for c in round_:
            q = _write(writer, c)
            if isinstance(q, WriterSkip):
                skipped.append(SkippedTask(claim_ref(c.claim), "claim", q.reason))
                if q.stopped is not None:
                    stopped = q.stopped
                    break
            else:
                written.append((c, q))
        for (c, q), (failed, checked_by) in zip(written, _self_check(nli, written), strict=True):
            if failed is not None:
                skipped.append(SkippedTask(claim_ref(c.claim), "claim", failed))
                continue
            items.append(_item(context, c, q, writer.name, checked_by))
            done.add(c.chunks[0].section_id)
        queues = [q for q in queues if q and q[0].chunks[0].section_id not in done]
    return GenerationResult(
        tuple(sorted(items, key=lambda i: i.id)),
        tuple(sorted(set(skipped), key=canonical_json)),
        stopped,
    )


def _self_check(
    nli: NliModel, written: Sequence[tuple[L2Candidate, ClaimQuestion]]
) -> list[tuple[str | None, str]]:
    """Per question, why it is dropped (or None), and which NLI decided (`TaskText.self_check`).
    The writer's own answer must entail the claim with the main question and with every
    paraphrase: the model can be asked any of them, and the text is frozen. One NLI batch for
    all of them."""
    pairs = [
        (premise(text, q.answer), c.reference.claim)
        for c, q in written
        for text in (q.question, *q.paraphrases)
    ]
    scores = iter(nli.score(pairs) if pairs else [])
    decide = nli.decision_rule.decide
    version = NliVersion.of(nli)  # after the answers: jev's revision names who answered
    out: list[tuple[str | None, str]] = []
    for _, q in written:
        given = [next(scores) for _ in (q.question, *q.paraphrases)]
        main, *others = (decide(s) for s in given)
        bad = next((label for label in others if label != "entailment"), None)
        checked_by = _checked_by(version, given)
        if main != "entailment":
            out.append((f"writer-self-check-{main}", checked_by))
        elif bad is not None:
            out.append((f"writer-self-check-paraphrase-{bad}", checked_by))
        else:
            out.append((None, checked_by))
    return out


def _checked_by(version: NliVersion, scores: Sequence[NliScores]) -> str:
    """`<model>@<revision> <rule>`; a model that is not pinned (jev) gives the models that
    answered these pairs instead of its revision."""
    answered = ",".join(dict.fromkeys(s.answered_model for s in scores if s.answered_model))
    return f"{version.model_id}@{answered or version.revision} {version.decision_rule}"


def _write(writer: ClaimQuestionWriter, c: L2Candidate) -> ClaimQuestion | WriterSkip:
    """A question that passes the text checks, or the reason of its `SkippedTask`."""
    home = next(ch for ch in c.chunks if ch.id == c.claim.claim.chunk_id)
    answer = writer.write(
        ClaimPrompt(
            home.id,
            c.reference.claim,
            c.claim.claim.citation,
            home.breadcrumb,
            c.claim.premise or "",
        )
    )
    if isinstance(answer, WriterSkip):
        return replace(answer, reason=f"writer-skip: {answer.reason}")
    reason = check_question(
        answer, c.reference.claim, c.claim.claim.citation, c.claim.premise or ""
    )
    if reason is not None:
        return WriterSkip(reason)
    try:
        TaskText(answer.question, answer.paraphrases, "check", answer=answer.answer)
    except ValueError:
        return WriterSkip("writer-invalid")
    return answer


def _item(
    context: GenerationContext, c: L2Candidate, q: ClaimQuestion, writer: str, checked_by: str
) -> TestItem:
    return TestItem(
        project=context.project,
        chunk_id=c.chunks[0].id,
        chunk_ids=tuple(ch.id for ch in c.chunks),
        level="L2",
        question_kind="claim",
        reference=c.reference,
        sources=c.sources,
        wording=TaskText(q.question, q.paraphrases, writer, answer=q.answer, self_check=checked_by),
        input_snapshot_hash=context.input_snapshot_hash,
        docs_version=context.docs_version,
        generator_version=context.generator_version,
        operator_version=context.version_for("L2"),
    )
