"""L2 items from grounded fact claims (design: docs/superpowers/specs/2026-11-26-l2-design.md).

A claim becomes a candidate when it is grounding-`kept`, a fact, (K5a-`kept` when a K5a result is
given) and names one inventory symbol or parameter that can be resolved without guessing.
"""

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass

from notinspec.adapters.canonical import content_hash
from notinspec.chunking import Chunk
from notinspec.claims import GroundedClaim
from notinspec.crosscheck.k5a import K5aResult, claim_ref
from notinspec.grounding import identifiers_in, inventory_names
from notinspec.inventory import Inventory, Source, Symbol
from notinspec.tasks.identity import identity_key
from notinspec.tasks.models import ClaimReference, SkippedTask, Subject

# bump when a reference or its subject can change for the same claims (selection, resolution)
L2_OPERATOR_VERSION = 1


@dataclass(frozen=True)
class L2Candidate:
    claim: GroundedClaim
    reference: ClaimReference
    sources: tuple[Source, ...]  # (Source("claim", <the claim chunk's section>),)
    chunks: tuple[Chunk, ...]  # all chunks of that section, sorted (section_id, part, id)
    item_id: str


def select_claims(
    claims: Sequence[GroundedClaim],
    inventory: Inventory,
    chunks: Sequence[Chunk],
    *,
    project: str,
    k5a: K5aResult | None = None,
) -> tuple[tuple[L2Candidate, ...], tuple[SkippedTask, ...]]:
    by_id = {c.id: c for c in chunks}
    sections: dict[str, list[Chunk]] = defaultdict(list)
    for chunk in chunks:
        sections[chunk.section_id].append(chunk)
    k5a_status = {c.ref: c.status for c in k5a.claims} if k5a is not None else None
    resolver = _Resolver(inventory)
    candidates: list[L2Candidate] = []
    skipped: list[SkippedTask] = []
    for grounded in claims:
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
        chunk = by_id.get(grounded.claim.chunk_id)
        if chunk is None:
            skip("chunk-missing")
            continue
        subject = resolver.subject(grounded.claim.text, chunk.section_id)
        if isinstance(subject, str):
            skip(subject)
            continue
        section = tuple(sorted(sections[chunk.section_id], key=lambda c: (c.part, c.id)))
        reference = ClaimReference(subject, grounded.claim.text, ref)
        key = identity_key(project, section[0].id, "L2", L2_OPERATOR_VERSION, reference)
        candidates.append(
            L2Candidate(
                grounded,
                reference,
                (Source("claim", chunk.section_id),),
                section,
                content_hash(key),
            )
        )
    return tuple(candidates), tuple(skipped)


class _Resolver:
    """Which inventory symbol (and parameter) a claim is about, or why it can't be told."""

    def __init__(self, inventory: Inventory) -> None:
        self.names = inventory_names(inventory)
        self.symbols: dict[str, list[Symbol]] = defaultdict(list)  # short name or path → symbols
        self.parameters: dict[str, list[Symbol]] = defaultdict(list)  # parameter → symbols
        self.in_section: dict[str, list[Symbol]] = defaultdict(list)
        for symbol in inventory.symbols:
            for name in {symbol.path, symbol.path.rsplit(".", 1)[-1]}:
                self.symbols[name].append(symbol)
            params = {p.name for sig in symbol.signatures for p in sig.parameters}
            for name in params:
                self.parameters[name].append(symbol)
            for section in {s.section_id for s in symbol.sources if s.section_id}:
                self.in_section[section].append(symbol)

    def matches(self, name: str, among: Sequence[Symbol] | None = None) -> list[Subject]:
        found = [Subject(s.path) for s in self.symbols.get(name, ())]
        found += [Subject(s.path, name) for s in self.parameters.get(name, ())]
        if among is not None:
            paths = {s.path for s in among}
            found = [f for f in found if f.symbol in paths]
        return list(dict.fromkeys(found))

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
