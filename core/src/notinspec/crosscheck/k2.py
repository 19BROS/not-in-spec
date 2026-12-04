"""K2 · claim vs. signature (SPEC §6.5): does a claim contradict the signature it describes?

Two checks, both reported as `Finding(check="K2")`:

1. **Claim vs. signature fact** (NLI, `check_claims_against_signatures`). Each fact of a
   symbol's signature becomes one sentence (`signature_facts`), the NLI premise:

   | fact | sentence |
   |---|---|
   | default | The default value of the total parameter of Retry is 10. |
   | type | The conn parameter of is_connection_dropped() has type BaseHTTPConnection. |
   | return type | Retry.increment() returns Retry. |
   | attribute / property type | The read_timeout property of Timeout has type float or None. |
   | enum, range, format | The method parameter of request() must be one of 'GET', 'POST'. |
   | unit | The unit of the connect parameter of Timeout is seconds. |

   The unit sentence names the unit, not the value: "The connect parameter of Timeout is given in
   seconds." contradicted "… accepts an int, float, or None" and "… is an integer representing
   the maximum number of seconds" on run 009 (3 contradiction pairs, all false). With "The unit
   of … is seconds." none of its 30 pairs is a contradiction, and "… in milliseconds" still is.

   Facts that are left out, because on urllib3 (run 009) they gave only false contradictions:

   - a default of `None` or `...`, or one that is not a literal (`_TYPE_DEFAULT.token`): `None`
     means "computed inside", so "defaults to `ssl.CERT_REQUIRED`" in the prose is no
     contradiction (with `None` defaults, 14 more contradiction pairs, all false, as many as
     all others);
   - "is required": NLI reads it as "is not None" ("The timeout parameter … accepts None");
   - a value that differs between overloads (`tls_in_tls: Literal[False]` / `bool`).

   Facts come only from the signatures of the claim's own section, and a fact that section's
   signature block disagrees with is left out: the inventory merges every section that
   documents a path.

   **Prefilter:** a claim is compared only with facts of the symbol documented in the claim's
   own section (an API description; guide claims name symbols by short, ambiguous names, so
   they are not compared yet), and only with facts it can be about: a parameter fact when the
   claim names the parameter, a return type when it says "return", an attribute's type always.
   A parameter name that is a plain word (`read`, `method`, `total`) counts only in backticks,
   next to "parameter" / "argument", or as `name=`.

   **Decision:** NLI in both directions (premise = fact, hypothesis = claim, and back), by the
   model's decision rule: jev's V0 question (`JevNli`) or the local model, both argmax. A
   contradiction in **either** direction is a contradiction. Unlike K5, one direction is
   enough: on run 009 the one real error in the docs that K2 finds (urllib3's
   `is_connection_dropped()` prose says `HTTPConnection`, the parameter entry
   `BaseHTTPConnection`) is a contradiction only from claim to fact. A K2 finding still has
   `low` confidence: most of them are not errors in the docs (see SPEC §6.5), so they go to
   review by our team. Facts that quote the same signature text (the default and the type of
   `blocksize: int = 16384`) are one finding, as `Finding.key` sees them.

   **Narrower class** (code, `narrower_class`): a claim that states a class for a parameter or
   return value ("is a `HTTPConnection` object", "accepts a Retry") which the type of the fact
   does not name is its own finding, kind `narrower-class`, also `low`. NLI reads class versus
   subclass as type logic, not as a contradiction (runs 013–014: on three projects jev with
   this check flags all 8 true pairs and 24 false ones, jev alone 6 and 21). A pair that both
   checks flag is reported once, as `narrower-class`, which names the class.

2. **Annotation vs. documented type** (deterministic, `check_documented_types`): within one API
   description, each symbol's annotation and the type its `Parameters` entry or `Return type`
   line states. urllib3's `Timeout.read_timeout: float | None` says `int, float or None` in its
   `Return type`. Types are compared as sets of outer type names (`type_names`): module
   prefixes, type arguments (`dict` / `dict[str, str]` / `dict of str`), `|`, commas and "or",
   `Optional`, `Literal` values and numpydoc's `{'r', 'w'}`, old typing aliases (`List`),
   overloads (their union) and, with numpydoc's "optional", `None` do not count as a
   difference. Text that is not a type name (`file-like object`) is not compared, and one
   symbol of a description that agrees is enough. A finding has `medium` confidence: the
   comparison is code, but type text written by hand is read by heuristics.

Pure: same claims, chunks, inventory and scores ⇒ equal result, in any order of `claims`.
"""

import ast
import re
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from typing import Literal

from notinspec.chunking import Block, Chunk, SignatureParameter
from notinspec.claims import GroundedClaim
from notinspec.crosscheck.k5a import claim_ref
from notinspec.findings import Evidence, EvidenceKind, Finding, FindingKind, NliEvidence
from notinspec.grounding import normalize
from notinspec.inventory import Constraint, Inventory, Parameter, Symbol
from notinspec.nli import NliModel, NliScores

# bump when a result can change for the same input (facts, prefilter, decision, grouping)
# 2: unit sentence "The unit of … is …"; 3: the narrower-class check (SCRUM-102)
K2_VERSION = 3
PREFILTER_RULE = "own-section+names-fact"
PREMISE_RULE = "fact-sentence"  # the templates in `_sentence` and friends
TYPE_RULE = "type-names"  # `type_names`
CLASS_RULE = "states-class"  # `narrower_class`

type FactKind = Literal["default", "type", "returns", "enum", "range", "unit", "format"]

_CALLABLE = frozenset({"function", "method", "classmethod", "staticmethod"})
_CLASS = frozenset({"class", "exception"})
_RETURN = re.compile(r"\breturn(?:s|ed|ing)?\b", re.IGNORECASE)
_PLAIN_WORD = re.compile(r"[a-z]+")
_ARG_WORD = r"(?:parameter|argument|param|arg|keyword)s?"


@dataclass(frozen=True)
class SignatureFact:
    """One fact of a signature, as one sentence for NLI and the docs text it comes from."""

    ref: str  # "urllib3.util.Retry(total).default", "urllib3.util.Timeout.read_timeout.type"
    symbol: str  # `Symbol.path`
    kind: FactKind
    parameter: str | None  # None: about the symbol (return type, attribute type)
    value: str  # as written: "10", "int | None", "'GET', 'POST'"
    sentence: str  # the NLI premise
    quote: str  # docs text the author can find: "total=10", "conn (BaseHTTPConnection)"
    section_id: str
    chunk_id: str  # the chunk with the signature
    evidence: EvidenceKind  # "parameter", "constraint" or "signature"


@dataclass(frozen=True)
class FactPair:
    claim: str  # claim_ref
    fact: str  # SignatureFact.ref, in the claim's section
    fact_to_claim: NliScores  # premise = fact sentence, hypothesis = claim
    claim_to_fact: NliScores
    contradiction: bool  # a contradiction in either direction, by the model's decision rule
    narrower: tuple[str, ...]  # classes the claim states that the fact's type does not name


@dataclass(frozen=True)
class K2Versions:
    check: int  # K2_VERSION
    prefilter: str
    premise: str
    nli_model: str
    nli_revision: str
    decision_rule: str
    class_rule: str = CLASS_RULE

    def pairs(self) -> tuple[tuple[str, str], ...]:
        return (
            ("class_rule", self.class_rule),
            ("decision_rule", self.decision_rule),
            ("k2", str(self.check)),
            ("nli_model", self.nli_model),
            ("nli_revision", self.nli_revision),
            ("premise", self.premise),
            ("prefilter", self.prefilter),
        )


@dataclass(frozen=True)
class K2Result:
    facts: tuple[SignatureFact, ...]  # sections in docs order, then signature order
    pairs: tuple[FactPair, ...]  # input order of the claims, then fact order
    findings: tuple[Finding, ...]  # sorted by key
    # claims in a contradiction or stating a narrower class, sorted: no test material until
    # review (as K5's `contradicted`)
    contradicted: tuple[str, ...]
    versions: K2Versions


# --- facts ------------------------------------------------------------------------------------


def signature_facts(chunks: Sequence[Chunk], inventory: Inventory) -> tuple[SignatureFact, ...]:
    """The facts of every symbol documented in an API description in `chunks`.

    Parameters, defaults, constraints and return types come from the inventory; the type of an
    attribute or property from its signature block (the inventory has no type for them).
    """
    symbols = {s.path: s for s in inventory.symbols}
    out: list[SignatureFact] = []
    for section in _sections(chunks):
        for path, (chunk, blocks) in _documented(section).items():
            symbol = symbols.get(path)
            if symbol is not None:
                out += _facts(symbol, symbols, section, chunk, blocks)
    return tuple(out)


def _facts(
    symbol: Symbol,
    symbols: dict[str, Symbol],
    section: Sequence[Chunk],
    chunk: Chunk,
    blocks: Sequence[Block],
) -> list[SignatureFact]:
    name = _display(symbol, symbols)
    owner = _owner(symbol, symbols)
    section_id = chunk.section_id
    fields = _field_types(section)
    # the inventory merges every section that documents the path: only this section's
    # signatures, so no fact (or overload) comes from text the section does not have
    symbol = replace(
        symbol,
        signatures=tuple(
            s for s in symbol.signatures if any(src.section_id == section_id for src in s.sources)
        ),
    )
    out: list[SignatureFact] = []

    def fact(kind: FactKind, parameter: str | None, value: str, sentence: str, quote: str) -> None:
        evidence: EvidenceKind = (
            "signature"
            if parameter is None
            else "parameter"
            if kind in ("default", "type")
            else "constraint"
        )
        suffix = f"({parameter}).{kind}" if parameter else f".{kind}"
        out.append(
            SignatureFact(
                f"{symbol.path}{suffix}",
                symbol.path,
                kind,
                parameter,
                value,
                sentence,
                quote,
                section_id,
                chunk.id,
                evidence,
            )
        )

    if not symbol.signatures:
        typed = next((b for b in blocks if b.parameters is None and b.type), None)
        if typed is not None and typed.type:
            what = f"The {_short(symbol.path)} {symbol.kind} of {owner}" if owner else name
            short = _short(symbol.path)
            fact(
                "type",
                None,
                typed.type,
                f"{what} has type {_render(typed.type, owner)}.",
                f"{short}: {typed.type}",
            )
        return out

    for param in _parameters(symbol):
        p = param.name
        # the parameter as this section's signature blocks show it (one per overload); a fact
        # they disagree with is left out
        shown = _shown(blocks, p)
        written = _parameter_text(shown[0]) if shown else None
        default = _same(s.default for s in _overloads(symbol, p))
        if (
            default is not None
            and default not in ("None", "...")  # "computed inside", like a sentinel
            and _literal(default)
            and all(s.default == default for s in shown)
        ):
            fact(
                "default",
                p,
                default,
                f"The default value of the {p} parameter of {name} is {default}.",
                written or f"{p}={default}",
            )
        type_ = _same(s.type for s in _overloads(symbol, p))
        constraints = _same(s.constraints for s in _overloads(symbol, p))
        enum = any(c.kind == "enum" for c in constraints or ())
        # a `Literal[...]` annotation is an enum fact, which says more than the type
        if type_ and not enum and all(s.annotation in (None, type_) for s in shown):
            if written and shown[0].annotation:
                quote = written
            else:
                quote = f"{p} ({type_})" if fields.get(p) == type_ else f"{p}: {type_}"
            fact(
                "type",
                p,
                type_,
                f"The {p} parameter of {name} has type {_render(type_, owner)}.",
                quote,
            )
        for c in constraints or ():
            sentence = _constraint_sentence(c, p, name)
            if sentence:
                fact(c.kind, p, _constraint_value(c), sentence, written or p)

    if symbol.kind not in _CLASS:
        returns = _same(sig.returns.type if sig.returns else None for sig in symbol.signatures)
        if returns:
            sentence = f"{name} returns {_render(returns, owner)}."
            fact("returns", None, returns, sentence, _return_quote(section, blocks, returns))
    return out


def _return_quote(section: Sequence[Chunk], blocks: Sequence[Block], returns: str) -> str:
    """Where the docs show the return type: `-> X`, the `Return type` line, or the type of the
    `Returns` entry (shown as "(X)")."""
    arrow = next((b.type for b in blocks if b.parameters is not None and b.type), None)
    if arrow == returns:
        return f"-> {arrow}"
    fields = [b for c in section for b in c.blocks if b.type == returns]
    if any(b.field == "return-type" for b in fields) or not any(
        b.field == "returns" for b in fields
    ):
        return f"Return type: {returns}"
    return f"({returns})"


def _constraint_sentence(c: Constraint, p: str, name: str) -> str | None:
    subject = f"The {p} parameter of {name}"
    if c.kind == "enum" and c.values:
        return f"{subject} must be one of {', '.join(c.values)}."
    if c.kind == "range" and (c.minimum is not None or c.maximum is not None):
        low = f"greater than {c.minimum}" if c.exclusive_minimum else f"at least {c.minimum}"
        high = f"less than {c.maximum}" if c.exclusive_maximum else f"at most {c.maximum}"
        if c.minimum is not None and c.maximum is not None:
            return f"{subject} must be {low} and {high}."
        return f"{subject} must be {low if c.minimum is not None else high}."
    if c.kind == "unit" and c.unit:
        return f"The unit of the {p} parameter of {name} is {c.unit}."
    if c.kind == "format" and c.format:
        return f"{subject} has the format {c.format}."
    return None


def _constraint_value(c: Constraint) -> str:
    if c.kind == "enum":
        return ", ".join(c.values)
    if c.kind == "range":
        return f"{c.minimum or ''}..{c.maximum or ''}"
    return c.unit or c.format or ""


def _parameters(symbol: Symbol) -> list[Parameter]:
    """Each parameter once, in the order of its first signature; `*args` / `**kwargs` skipped."""
    seen: dict[str, Parameter] = {}
    for sig in symbol.signatures:
        for p in sig.parameters:
            if p.kind not in ("var_positional", "var_keyword"):
                seen.setdefault(p.name, p)
    return list(seen.values())


def _overloads(symbol: Symbol, name: str) -> list[Parameter]:
    return [p for sig in symbol.signatures for p in sig.parameters if p.name == name]


def _same[T](values: Iterable[T]) -> T | None:
    """The value if every overload has the same one, else None (it depends on the overload)."""
    distinct = list(dict.fromkeys(values))
    return distinct[0] if len(distinct) == 1 else None


def _literal(value: str) -> bool:
    """A Python literal as written (`10`, `'latin-1'`, `frozenset({'GET'})`), not a name."""
    try:
        node = ast.parse(value, mode="eval").body
    except SyntaxError:
        return False
    return _literal_node(node)


def _literal_node(node: ast.expr) -> bool:
    match node:
        case ast.Constant():
            return True
        case ast.UnaryOp(op=ast.USub() | ast.UAdd(), operand=ast.Constant()):
            return True
        case ast.Tuple(elts=items) | ast.List(elts=items) | ast.Set(elts=items):
            return all(_literal_node(i) for i in items)
        case ast.Dict(keys=keys, values=values):
            return all(k is not None and _literal_node(k) for k in keys) and all(
                _literal_node(v) for v in values
            )
        case ast.Call(func=ast.Name(id="frozenset" | "set" | "tuple" | "list"), args=args):
            return not node.keywords and all(_literal_node(a) for a in args)
    return False


def _render(type_: str, owner: str | None) -> str:
    """`bool | int | None` → "bool, int or None"; `Self` → the class; numpydoc's `, optional`
    and `, default 3` are left out (they are not the type)."""
    kept = [p for p in _split_top(type_, ",") if p != "optional" and not re.match(r"default\b", p)]
    parts = _split_top(", ".join(kept), "|")
    text = parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " or " + parts[-1]
    return re.sub(r"\bSelf\b", owner, text) if owner else text


def _display(symbol: Symbol, symbols: dict[str, Symbol]) -> str:
    short = _short(symbol.path)
    owner = _owner(symbol, symbols)
    name = f"{owner}.{short}" if owner and symbol.kind not in _CLASS else short
    return f"{name}()" if symbol.kind in _CALLABLE else name


def _owner(symbol: Symbol, symbols: dict[str, Symbol]) -> str | None:
    """Short name of the class the symbol is in, None for a module-level symbol."""
    parent = symbols.get(symbol.path.rsplit(".", 1)[0])
    if parent is not None and parent.kind in _CLASS:
        return _short(parent.path)
    return _short(symbol.path) if symbol.kind in _CLASS else None


def _short(path: str) -> str:
    return path.rsplit(".", 1)[-1]


def _shown(blocks: Sequence[Block], name: str) -> list[SignatureParameter]:
    """The parameter in each signature block that has it."""
    return [p for b in blocks for p in b.parameters or () if p.name.lstrip("*") == name]


def _parameter_text(p: SignatureParameter) -> str:
    """The parameter as the signature shows it: `total=10`, `keyfile: str | None = None`."""
    out = p.name + (f": {p.annotation}" if p.annotation else "")
    if p.default is not None:
        out += f" = {p.default}" if p.annotation else f"={p.default}"
    return out


def _field_types(section: Sequence[Chunk]) -> dict[str, str]:
    types: dict[str, str] = {}
    for chunk in section:
        for b in chunk.blocks:
            if b.kind == "field" and b.field == "param" and b.name and b.type:
                types.setdefault(b.name.lstrip("*"), b.type)
    return types


def _sections(chunks: Sequence[Chunk]) -> list[list[Chunk]]:
    """All parts of each section, in docs order (first appearance, then part)."""
    by_id: dict[str, list[Chunk]] = defaultdict(list)
    for chunk in chunks:
        by_id[chunk.section_id].append(chunk)
    return [sorted(parts, key=lambda c: c.part) for parts in by_id.values()]


def _documented(section: Sequence[Chunk]) -> dict[str, tuple[Chunk, list[Block]]]:
    """Symbol path → the chunk with its first signature block and all its signature blocks."""
    out: dict[str, tuple[Chunk, list[Block]]] = {}
    for chunk in section:
        for b in chunk.blocks:
            if b.kind == "signature" and b.objtype and b.name:
                out.setdefault(b.name, (chunk, []))[1].append(b)
    return out


# --- claims vs. facts -------------------------------------------------------------------------


def names_fact(claim: str, fact: SignatureFact) -> bool:
    """Prefilter: can the claim be about this fact?"""
    if fact.parameter is not None:
        return names_parameter(claim, fact.parameter)
    if fact.kind == "returns":
        return _RETURN.search(claim) is not None
    return True  # the type of an attribute or property: every claim of its section


def names_parameter(claim: str, name: str) -> bool:
    """Does the claim name the parameter? A plain word (`read`, `total`) only in backticks,
    next to "parameter" / "argument", or as `name=`; other names (`backoff_factor`) anywhere."""
    if re.search(rf"`{re.escape(name)}(?:=[^`]*)?`", claim):
        return True
    text = claim.replace("`", "")
    n = re.escape(name)
    if _PLAIN_WORD.fullmatch(name) is None:
        return re.search(rf"(?<!\w){n}(?!\w)", text) is not None
    return (
        re.search(rf"(?<![\w.]){n}\s+{_ARG_WORD}\b", text, re.IGNORECASE) is not None
        or re.search(rf"\b{_ARG_WORD}\s+{n}(?![\w.])", text, re.IGNORECASE) is not None
        or re.search(rf"(?<![\w.]){n}=", text) is not None
    )


# a class as the prose names one: `urllib3.connection.HTTPConnection`, Retry (capitalised)
_STATED_CLASS = r"`?((?:[a-z_]\w*\.)*[A-Z]\w*)`?"
_STATES_CLASS = tuple(
    re.compile(p)
    for p in (
        rf"\b(?:is|are) (?:a|an) {_STATED_CLASS} (?:object|instance)",
        rf"\bof (?:class|type) {_STATED_CLASS}",
        rf"\baccepts? (?:a|an) {_STATED_CLASS}(?:\s+(?:object|instance))?\b",
        rf"\breturns? (?:a|an) {_STATED_CLASS} (?:object|instance)",
    )
)


def narrower_class(claim: str, fact: SignatureFact) -> tuple[str, ...]:
    """The classes the claim states for the fact's parameter or return value that the fact's
    type does not name, sorted; () when it states none, or one the type names. Compared by
    the class's last name (`urllib3.connection.HTTPConnection` = `HTTPConnection`). The
    patterns are run 014's (`experiments/nli/runs/014-larger-eval/k2.py`); new is only that
    `Self` names the method's class ("returns a Retry object" for `-> Self` of `Retry`)."""
    if fact.kind not in ("type", "returns"):
        return ()
    stated = {m.rsplit(".", 1)[-1] for p in _STATES_CLASS for m in p.findall(claim)}
    names = _class_names(fact.value)
    if "Self" in names and fact.symbol.count(".") >= 2:
        names.add(fact.symbol.rsplit(".", 2)[-2])
    if not stated or stated & names:
        return ()
    return tuple(sorted(stated))


def _class_names(value: str) -> set[str]:
    """The last names of the types in a type text, type arguments dropped."""
    return {
        t.strip().strip("`").split(".")[-1].split("[")[0]
        for t in re.split(r"\s*(?:\||,|\bor\b)\s*", value)
        if t.strip()
    }


def check_claims_against_signatures(
    claims: Sequence[GroundedClaim],
    chunks: Sequence[Chunk],
    inventory: Inventory,
    nli: NliModel,
) -> K2Result:
    """K2 with NLI on the `kept` claims of `claims` (other statuses are ignored).

    `chunks` are all chunks of the docs: a claim's section is found through its chunk, and a
    section split into parts has its signature in the first part only.
    """
    kept = [c for c in claims if c.status == "kept"]
    refs = [claim_ref(c) for c in kept]
    if len(set(refs)) != len(refs):
        raise ValueError("two kept claims have the same chunk, extractor and local id")
    by_id = {c.id: c for c in chunks}
    facts = signature_facts(chunks, inventory)
    by_section: dict[str, list[SignatureFact]] = defaultdict(list)
    for f in facts:
        by_section[f.section_id].append(f)

    candidates: list[tuple[int, SignatureFact]] = []
    for i, c in enumerate(kept):
        chunk = by_id.get(c.claim.chunk_id)
        if chunk is None:
            raise ValueError(f"claim {refs[i]} is in chunk {c.claim.chunk_id}, not in `chunks`")
        candidates += [
            (i, f) for f in by_section.get(chunk.section_id, ()) if names_fact(c.claim.text, f)
        ]
    texts: list[tuple[str, str]] = []
    for i, f in candidates:
        texts += [(f.sentence, kept[i].claim.text), (kept[i].claim.text, f.sentence)]
    texts = list(dict.fromkeys(texts))
    scores = dict(zip(texts, nli.score(texts), strict=True)) if texts else {}
    rule = nli.decision_rule
    decide = rule.decide
    pairs = []
    for i, f in candidates:
        forward = scores[(f.sentence, kept[i].claim.text)]
        back = scores[(kept[i].claim.text, f.sentence)]
        contradiction = "contradiction" in (decide(forward), decide(back))
        narrower = narrower_class(kept[i].claim.text, f)
        pairs.append(FactPair(refs[i], f.ref, forward, back, contradiction, narrower))

    versions = K2Versions(
        K2_VERSION, PREFILTER_RULE, PREMISE_RULE, nli.model_id, nli.revision, rule.name
    )
    findings = _findings(kept, refs, by_id, candidates, pairs, versions)
    contradicted = tuple(sorted({p.claim for p in pairs if p.contradiction or p.narrower}))
    return K2Result(facts, tuple(pairs), findings, contradicted, versions)


def _findings(
    kept: Sequence[GroundedClaim],
    refs: Sequence[str],
    by_id: dict[str, Chunk],
    candidates: Sequence[tuple[int, SignatureFact]],
    pairs: Sequence[FactPair],
    versions: K2Versions,
) -> tuple[Finding, ...]:
    """One finding per kind, quoted signature text and docs text: claims that contradict facts
    with the same quote (the default and the type of `blocksize: int = 16384`) and quote the
    same text, or overlapping text of one chunk, are one problem in the docs, so one
    `Finding.key`. On run 009, qwen quoted ":param conn: `…HTTPConnection` object." and gemma
    "`param conn: …`", and one of them ended a quote with a full stop where the other did not.
    A pair with a narrower class is a `narrower-class` finding, also when NLI found a
    contradiction in it; the other pairs NLI flags are `contradiction` findings."""
    type Member = tuple[int, SignatureFact, FactPair]
    by_quote: dict[tuple[FindingKind, str, str, str], list[Member]] = {}
    for (i, f), p in zip(candidates, pairs, strict=True):
        if p.narrower or p.contradiction:
            kind: FindingKind = "narrower-class" if p.narrower else "contradiction"
            side = (kind, f.section_id, f.evidence, normalize(f.quote))
            by_quote.setdefault(side, []).append((i, f, p))
    groups: list[tuple[FindingKind, list[Member]]] = []
    for (kind, *_), members in by_quote.items():
        groups += [(kind, group) for group in _same_text(kept, members)]
    findings = []
    for kind, group in groups:
        # the message names the claim that comes first in the docs, in any input order
        def place(k: int) -> tuple[int, tuple[int, int], str]:
            span = kept[k].citation_span or (-1, -1)
            return (by_id[kept[k].claim.chunk_id].part, span, refs[k])

        members = sorted(group, key=lambda m: (place(m[0]), m[1].ref))
        i, f, first = members[0]
        facts = {m[1].ref: m[1] for m in sorted(members, key=lambda m: m[1].ref)}
        order = list(dict.fromkeys(k for k, _, _ in members))
        claims = [_claim_evidence(kept[k], refs[k], by_id[kept[k].claim.chunk_id]) for k in order]
        more = f" (+{len(order) - 1} more claims)" if len(order) > 1 else ""
        claim = kept[i].claim.text
        if kind == "narrower-class":
            message = (
                f"a claim names a class the signature of {f.symbol} does not give "
                f"({', '.join(first.narrower)}): “{claim}” vs `{f.quote}`{more}"
            )
        else:
            message = f"a claim contradicts the signature of {f.symbol}: “{claim}” vs `{f.quote}`"
            message += more
        findings.append(
            Finding(
                check="K2",
                kind=kind,
                subject=f.symbol,
                message=message,
                confidence="low",
                evidence=(*(_fact_evidence(x) for x in facts.values()), *claims),
                nli=tuple(
                    n
                    for _, _, p in members
                    for n in (
                        NliEvidence(p.fact, p.claim, p.fact_to_claim),
                        NliEvidence(p.claim, p.fact, p.claim_to_fact),
                    )
                ),
                versions=versions.pairs(),
            )
        )
    return tuple(sorted(findings, key=lambda x: x.key))


def _same_text[T](
    kept: Sequence[GroundedClaim], members: list[tuple[int, SignatureFact, T]]
) -> list[list[tuple[int, SignatureFact, T]]]:
    """Members grouped (transitively) by equal normalized citation or overlapping citation
    span in one chunk; groups in the order of their first member."""
    parent = list(range(len(members)))

    def find(x: int) -> int:
        while parent[x] != x:
            x = parent[x]
        return x

    for x, (i, _, _) in enumerate(members):
        for y in range(x):
            a, b = kept[i].claim, kept[members[y][0]].claim
            sa, sb = kept[i].citation_span, kept[members[y][0]].citation_span
            overlap = (
                a.chunk_id == b.chunk_id
                and sa is not None
                and sb is not None
                and sa[0] < sb[1]
                and sb[0] < sa[1]
            )
            if overlap or normalize(a.citation) == normalize(b.citation):
                parent[find(x)] = find(y)
    groups: dict[int, list[tuple[int, SignatureFact, T]]] = {}
    for x, member in enumerate(members):
        groups.setdefault(find(x), []).append(member)
    return list(groups.values())


def _fact_evidence(f: SignatureFact) -> Evidence:
    return Evidence(
        kind=f.evidence,
        ref=f.ref,
        text=f.sentence,
        section_id=f.section_id,
        chunk_id=f.chunk_id,
        quote=f.quote,
    )


def _claim_evidence(claim: GroundedClaim, ref: str, chunk: Chunk) -> Evidence:
    return Evidence(
        kind="claim",
        ref=ref,
        text=claim.claim.text,
        section_id=chunk.section_id,
        chunk_id=chunk.id,
        quote=claim.claim.citation,
        span=claim.citation_span,
    )


# --- annotation vs. documented type -----------------------------------------------------------


def check_documented_types(chunks: Sequence[Chunk]) -> tuple[Finding, ...]:
    """Deterministic K2: annotation vs. the type the `Parameters` entry or `Return type` states,
    within one API description. Sorted by key."""
    findings: list[Finding] = []
    versions = (("k2", str(K2_VERSION)), ("type_rule", TYPE_RULE))
    for section in _sections(chunks):
        documented = _documented(section)
        if not documented:
            continue
        for field_chunk, field in _fields(section):
            # per symbol of the description (`.. py:function:: a(x)` / `b(y)` is two), the
            # annotations of all its overloads
            if field.field == "param" and field.name and field.type:
                name = field.name.lstrip("*")
                by_symbol = {
                    path: [p.annotation for p in _shown(blocks, name) if p.annotation]
                    for path, (_, blocks) in documented.items()
                }
            elif field.field == "return-type" and field.type:
                by_symbol = {
                    path: [b.type for b in blocks if b.type]
                    for path, (_, blocks) in documented.items()
                }
            else:
                continue
            by_symbol = {path: a for path, a in by_symbol.items() if a}
            # one symbol that agrees, or a type text that cannot be read: no finding
            if not by_symbol or any(_agree(a, field.type) is not False for a in by_symbol.values()):
                continue
            path, annotations = next(iter(by_symbol.items()))
            chunk, blocks = documented[path]
            if field.field == "param":
                written = f"{name} ({field.type})"
                ref = f"{path}({name})"
                what = f"the {name} parameter"
            else:
                written = f"Return type: {field.type}"
                ref = path
                what = "the return type" if blocks[0].parameters is not None else "the type"
            shown = " / ".join(dict.fromkeys(annotations))
            kind: EvidenceKind = "parameter" if field.field == "param" else "signature"
            findings.append(
                Finding(
                    check="K2",
                    kind="type-mismatch",
                    subject=path,
                    message=(
                        f"{path}: the signature gives {what} as `{shown}`, "
                        f"the docs text as `{field.type}`"
                    ),
                    confidence="medium",
                    evidence=(
                        Evidence(
                            kind,
                            f"{ref}.annotation",
                            shown,
                            chunk.section_id,
                            chunk_id=chunk.id,
                            quote=shown,
                        ),
                        Evidence(
                            kind,
                            f"{ref}.documented",
                            field.type,
                            field_chunk.section_id,
                            chunk_id=field_chunk.id,
                            quote=written,
                        ),
                    ),
                    versions=versions,
                )
            )
    return tuple(sorted(findings, key=lambda f: f.key))


def _fields(section: Sequence[Chunk]) -> list[tuple[Chunk, Block]]:
    """The first `Return type` line and every typed `Parameters` entry of the section."""
    out: list[tuple[Chunk, Block]] = []
    seen_return = False
    for chunk in section:
        for b in chunk.blocks:
            if b.field == "param" and b.kind == "field" and b.type:
                out.append((chunk, b))
            elif b.field == "return-type" and b.type and not seen_return:
                seen_return = True
                out.append((chunk, b))
    return out


def _agree(annotations: Iterable[str], documented: str) -> bool | None:
    """Do the annotations (of all overloads, as their union) and the documented type allow the
    same types? None when a name on either side is not a type name (`file-like object`,
    `array-like`): such text is not compared. numpydoc's "optional" says the parameter has a
    default, often `None`, so with it `None` on either side does not count."""
    signature: set[str] = set()
    for a in annotations:
        signature |= type_names(a)
    docs = set(type_names(documented))
    if not all(_IDENTIFIER.fullmatch(n) for n in signature | docs):
        return None
    if "optional" in _split_top(documented, "|", ",", " or "):
        signature.discard("None")
        docs.discard("None")
    return signature == docs


_IDENTIFIER = re.compile(r"[A-Za-z_]\w*")
# words and old typing aliases for the same type: case-sensitive first, then lower case
_ALIASES = {"List": "list", "Dict": "dict", "Tuple": "tuple", "Set": "set", "Type": "type"}
_ALIASES |= {"FrozenSet": "frozenset", "Text": "str"}
_WORDS = {"integer": "int", "string": "str", "boolean": "bool", "none": "None"}
_WORDS |= {w.lower(): w for w in ("Callable", "Sequence", "Iterable", "Iterator", "Mapping")}


def type_names(text: str) -> frozenset[str]:
    """The types a type text allows, as names of their outer type: `int, float, or None` →
    {int, float, None}, `Optional[ssl.SSLSocket]` → {SSLSocket, None}, `Literal[False]` →
    {bool}, `dict[str, str]`, `dict` and `dict of str` → {dict}, numpydoc's `{'r', 'w'}` →
    {str}. Type arguments are not compared: docs often leave them out or write them in prose.
    numpydoc's "optional" and "default …" (`int, optional`) are not types and are skipped."""
    out: set[str] = set()
    for part in _split_top(text, "|", ",", " or "):
        part = re.sub(r"^or\s+", "", part).strip()
        if part == "optional" or re.match(r"default\b", part):
            continue
        part = re.sub(r"\btyping(?:_extensions)?\.", "", part)
        if part.startswith("{") and part.endswith("}"):  # numpydoc: one of these values
            out |= {_literal_type(v) for v in _split_top(part[1:-1], ",")}
            continue
        head, bracket, rest = part.partition("[")
        inner = rest[:-1] if bracket and rest.endswith("]") else None
        if head in ("Optional", "Union") and inner is not None:
            out |= type_names(inner)
            if head == "Optional":
                out.add("None")
        elif head == "Literal" and inner is not None:
            out |= {_literal_type(v) for v in _split_top(inner, ",")}
        elif part:
            of = re.match(r"([\w.]+)\s+of\b", head)  # "list of str"
            name = (of[1] if of else head).strip().rsplit(".", 1)[-1]
            out.add(_ALIASES.get(name) or _WORDS.get(name.lower(), name))
    return frozenset(out)


def _literal_type(value: str) -> str:
    """The type of a `Literal` value: `'r'` → str, `Mode.READ` → Mode."""
    try:
        literal = ast.literal_eval(value)
    except (ValueError, SyntaxError):
        dotted = re.fullmatch(r"([\w.]+)\.\w+", value.strip())
        return dotted[1].rsplit(".", 1)[-1] if dotted else value
    return "None" if literal is None else type(literal).__name__


def _split_top(text: str, *separators: str) -> list[str]:
    """Split at separators outside brackets; empty parts are dropped, the others stripped."""
    parts: list[str] = []
    depth, start, i = 0, 0, 0
    while i < len(text):
        char = text[i]
        if char in "([{":
            depth += 1
        elif char in ")]}":
            depth -= 1
        elif depth == 0:
            sep = next((s for s in separators if text.startswith(s, i)), None)
            if sep is not None:
                parts.append(text[start:i])
                i += len(sep)
                start = i
                continue
        i += 1
    parts.append(text[start:])
    return [p.strip() for p in parts if p.strip()]
