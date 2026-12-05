"""The claim pipeline (SPEC §6.4 steps 1-2): extract, then ground every claim.

extract (each extractor) → citation check → NLI premise → NLI → identifier check. Every claim
comes out with a status, the dropped ones too, with what decided it:

- `citation_not_found`: the citation is not in the chunk;
- `not_checkable`: the citation is only outside prose (code, table, signature);
- `nli_neutral` / `nli_contradiction`: NLI did not find the claim in its premise. On jev's
  `stated` question (`NLI_PROVIDER=jev`, the default) `nli_neutral` means "not stated", and
  `nli_contradiction` does not occur: the question has no contradiction. Only the local model
  (`NLI_PROVIDER=local`) gives it;
- `id_missing`: NLI kept it, but the section never names an identifier, number or version of
  the claim (SPEC §18);
- `kept`: everything passed.

The identifier check runs on every claim that has a premise, also when NLI already dropped it,
so the two checks can be measured separately.

A citation that is in the prose more than once (a docstring repeats sentences across parameter
entries) has one premise per match. Matches inside a parameter entry whose name the claim uses
come first; among the rest, NLI decides: a premise that entails the claim (by the model's
decision rule) wins over one that does not, then the highest entailment, which is `stated` on
jev (on a tie, the earlier one in the chunk).

A model that reads the section and the excerpt apart (`SectionNli`: jev's `JevStated`) gets
them apart; others get the premise text.

Pairs are scored in groups of `NLI_STEP` as claims arrive, so which pairs share a padded NLI
batch depends on timing. A score can then differ in its last float bits between two runs of the
same input, and a decision only where two labels are that close (SPEC §18).
"""

import queue
import re
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Literal

from notinspec.chunking import CHUNKER_VERSION, WINDOWS_VERSION, Chunk
from notinspec.claims.extract import extract_claims
from notinspec.claims.model import ExtractedClaim, ExtractionResult, ExtractorSpec
from notinspec.claims.store import CallLog, ClaimStore
from notinspec.grounding import (
    GROUNDING_VERSION,
    PREMISE_RULE,
    ChunkCitations,
    ChunkPremises,
    Premise,
    inventory_names,
    missing_identifiers,
    section_reference,
)
from notinspec.inventory import Inventory
from notinspec.nli import DecisionRule, NliModel, NliScores, SectionNli
from notinspec.runner import ModelClient

type GroundingStatus = Literal[
    "kept",
    "citation_not_found",
    "not_checkable",
    "nli_neutral",
    "nli_contradiction",
    "id_missing",
]
STATUSES: tuple[GroundingStatus, ...] = (
    "kept",
    "citation_not_found",
    "not_checkable",
    "nli_neutral",
    "nli_contradiction",
    "id_missing",
)


@dataclass(frozen=True)
class GroundingVersions:
    """Everything a grounding decision depends on besides its input (SPEC §6.4)."""

    grounding: int  # GROUNDING_VERSION: citation normalization, premise, identifier rules
    premise_rule: str
    windows: int  # WINDOWS_VERSION: the sentence splitter the premise is cut with
    chunker: int  # CHUNKER_VERSION
    nli_model: str
    nli_revision: str
    decision_rule: str  # DecisionRule.name: argmax, or stated>=0.7 for jev's `stated`

    @classmethod
    def of(cls, nli: NliModel) -> "GroundingVersions":
        return cls(
            grounding=GROUNDING_VERSION,
            premise_rule=PREMISE_RULE,
            windows=WINDOWS_VERSION,
            chunker=CHUNKER_VERSION,
            nli_model=nli.model_id,
            nli_revision=nli.revision,
            decision_rule=nli.decision_rule.name,
        )


@dataclass(frozen=True)
class GroundedClaim:
    claim: ExtractedClaim
    prompt_version: int  # of the extractor that produced the claim
    status: GroundingStatus
    citation_span: tuple[int, int] | None  # the match the premise was built on; offsets in chunk
    citation_matches: int  # matches in prose (found) or outside it (not_checkable: 1)
    premise_candidates: int  # premises NLI chose from; 0 without a premise
    premise: str | None
    premise_span: tuple[int, int] | None
    nli: NliScores | None  # scores of the chosen premise; `truncated` says if it was cut
    missing: tuple[str, ...]  # identifiers, numbers, versions the section lacks; () = passes


@dataclass(frozen=True)
class ClaimsRun:
    results: tuple[ExtractionResult, ...]
    claims: tuple[GroundedClaim, ...]  # extractor order, then chunk order, then answer order
    versions: GroundingVersions


def run_claims(
    chunks: Sequence[Chunk],
    specs: Sequence[ExtractorSpec],
    client: ModelClient,
    nli: NliModel,
    run_id: str,
    calls: CallLog,
    *,
    sections: Sequence[Chunk],
    inventory: Inventory,
    project: str,
    store: ClaimStore | None = None,
    reuse: bool = True,
    on_extracted: Callable[[ExtractionResult], None] | None = None,
    workers: int = 1,
) -> ClaimsRun:
    """Extracts claims from `chunks` and grounds them.

    `sections` are all chunks of the docs, so a section split into parts is checked whole by
    the identifier check even when only some of its parts are extracted.

    The extractors run at the same time, each in its own thread with up to `workers` requests
    in flight. They wait on the network, so meanwhile this thread grounds the claims that have
    arrived. The result is the same as extracting first and grounding after: claims in
    extractor order, then chunk order, then answer order.
    """
    grounder = _Grounder(sections, inventory, nli, project=project)
    events: queue.Queue[_Event] = queue.Queue()
    cancel = threading.Event()

    def extract(index: int, spec: ExtractorSpec) -> None:
        def arrived(chunk: Chunk, claims: tuple[ExtractedClaim, ...]) -> None:
            events.put(("claims", spec.prompt_version, claims))

        try:
            result = extract_claims(
                chunks, spec, client, run_id, calls, store=store, reuse=reuse, workers=workers,
                on_chunk=arrived, cancel=cancel,
            )  # fmt: skip
        except BaseException as e:  # handed to the main thread, which raises it
            events.put(("error", index, e))
        else:
            events.put(("done", index, result))

    threads = [
        threading.Thread(target=extract, args=(i, s), name=f"claims-{s.name}", daemon=True)
        for i, s in enumerate(specs)
    ]
    results: dict[int, ExtractionResult] = {}
    error: BaseException | None = None
    try:
        for thread in threads:
            thread.start()
        running = len(threads)
        while running:
            try:
                event = events.get_nowait() if grounder.waiting else events.get()
            except queue.Empty:
                grounder.score(limit=NLI_STEP)  # nothing new: NLI works while the extractors wait
                continue
            kind, first, second = event
            if kind == "claims":
                assert isinstance(first, int) and isinstance(second, tuple)
                for claim in second:
                    grounder.add(claim, first)
            elif kind == "done":
                assert isinstance(first, int) and isinstance(second, ExtractionResult)
                running -= 1
                results[first] = second
                if on_extracted is not None:
                    on_extracted(second)
            else:
                assert isinstance(second, BaseException)
                running -= 1
                cancel.set()  # the other extractors start no new request
                error = error or second
        for thread in threads:
            thread.join()
    finally:
        # also when this thread raises (grounding, NLI, `on_extracted`, Ctrl+C): the extractors
        # start no new request; the ones in flight finish in their daemon threads
        cancel.set()
    if error is not None:
        raise error
    grounder.score()
    ordered = tuple(results[i] for i in range(len(specs)))
    grounded = tuple(grounder.result(c) for r in ordered for c in r.claims)
    return ClaimsRun(ordered, grounded, GroundingVersions.of(nli))


# pairs NLI scores at a time while extractors still run, so claims that arrive meanwhile are
# taken in between; a multiple of the NLI batch size (8)
NLI_STEP = 64

type _Event = tuple[str, object, object]


@dataclass
class _Pending:
    claim: ExtractedClaim
    prompt_version: int
    chunk: Chunk
    matches: int
    candidates: list[tuple[tuple[int, int], Premise]]  # (citation span, premise)
    missing: tuple[str, ...]


def ground_claims(
    results: Sequence[ExtractionResult],
    sections: Sequence[Chunk],
    inventory: Inventory,
    nli: NliModel,
    *,
    project: str,
) -> tuple[GroundedClaim, ...]:
    """Grounds every claim of `results`.

    `sections` must be all chunks of the docs, not only the extracted ones: the identifier check
    reads a section split into parts whole, and every claim's chunk has to be among them.
    """
    grounder = _Grounder(sections, inventory, nli, project=project)
    for result in results:
        for claim in result.claims:
            grounder.add(claim, result.extractor.prompt_version)
    grounder.score()
    return tuple(grounder.result(c) for r in results for c in r.claims)


class _Grounder:
    """Grounds claims as they come: `add` checks the citation and the identifiers, `score` runs
    NLI on the premise / claim pairs not scored yet (each pair once), `result` decides."""

    def __init__(
        self, sections: Sequence[Chunk], inventory: Inventory, nli: NliModel, *, project: str
    ) -> None:
        self.by_id = {c.id: c for c in sections}
        self.by_section: dict[str, list[Chunk]] = {}
        for part in sections:
            self.by_section.setdefault(part.section_id, []).append(part)
        self.inventory, self.nli, self.project = inventory, nli, project
        self.names = inventory_names(inventory)
        self.references: dict[str, str] = {}
        self.citations: dict[str, ChunkCitations] = {}
        self.premises: dict[str, ChunkPremises] = {}
        self.claims: dict[ExtractedClaim, GroundedClaim | _Pending] = {}
        self.scores: dict[tuple[str, str], NliScores] = {}
        # pairs to score, in arrival order, with what a `SectionNli` reads: (section, excerpt,
        # claim)
        self.queued: dict[tuple[str, str], tuple[str, str, str]] = {}

    @property
    def waiting(self) -> bool:
        return bool(self.queued)

    def add(self, claim: ExtractedClaim, version: int) -> None:
        chunk = self.by_id.get(claim.chunk_id)
        if chunk is None:
            raise ValueError(
                f"claim {claim.local_id} of {claim.extractor} is in chunk {claim.chunk_id}, "
                "which is not in `sections`"
            )
        if chunk.id not in self.citations:
            self.citations[chunk.id] = ChunkCitations(chunk)
        check = self.citations[chunk.id].check(claim.citation)
        if check.status != "found":
            status: GroundingStatus = (
                "not_checkable" if check.status == "not_checkable" else "citation_not_found"
            )
            self.claims[claim] = _unchecked(claim, version, status, check.span, len(check.spans))
            return
        if chunk.section_id not in self.references:
            self.references[chunk.section_id] = section_reference(
                self.by_section[chunk.section_id], self.inventory
            )
        missing = missing_identifiers(
            claim.text,
            self.references[chunk.section_id],
            project=self.project,
            known_names=self.names,
        )
        if chunk.id not in self.premises:
            self.premises[chunk.id] = ChunkPremises(chunk, self.citations[chunk.id].sentences)
        candidates = _candidates(self.premises[chunk.id], claim.text, check.spans)
        self.claims[claim] = _Pending(claim, version, chunk, len(check.spans), candidates, missing)
        for _, premise in candidates:
            pair = (premise.text, claim.text)
            if pair not in self.scores:
                self.queued[pair] = (premise.section, premise.excerpt, claim.text)

    def score(self, limit: int | None = None) -> None:
        """Scores the queued pairs, at most `limit` of them (None: all)."""
        pairs = list(self.queued)[:limit]
        if not pairs:
            return
        if isinstance(self.nli, SectionNli):
            scores = self.nli.score_sections([self.queued[p] for p in pairs])
        else:
            scores = self.nli.score(pairs)
        self.scores.update(zip(pairs, scores, strict=True))
        for pair in pairs:
            del self.queued[pair]

    def result(self, claim: ExtractedClaim) -> GroundedClaim:
        prepared = self.claims[claim]
        if not isinstance(prepared, _Pending):
            return prepared
        return _decide(prepared, self.scores, self.nli.decision_rule)


def _unchecked(
    claim: ExtractedClaim,
    version: int,
    status: GroundingStatus,
    span: tuple[int, int] | None,
    matches: int,
) -> GroundedClaim:
    return GroundedClaim(
        claim=claim,
        prompt_version=version,
        status=status,
        citation_span=span,
        citation_matches=matches,
        premise_candidates=0,
        premise=None,
        premise_span=None,
        nli=None,
        missing=(),
    )


def _candidates(
    chunk: ChunkPremises, claim: str, spans: Sequence[tuple[int, int]]
) -> list[tuple[tuple[int, int], Premise]]:
    """One premise per match (the same premise once); parameter entries the claim names first."""
    seen: set[str] = set()
    premises: list[tuple[tuple[int, int], Premise]] = []
    for span in spans:
        premise = chunk.premise(span)
        if premise.text not in seen:
            seen.add(premise.text)
            premises.append((span, premise))
    named = [
        (span, premise)
        for span, premise in premises
        if premise.parameter is not None
        and re.search(rf"(?<!\w){re.escape(premise.parameter)}(?!\w)", claim)
    ]
    return named or premises


def _decide(
    pending: _Pending, scores: dict[tuple[str, str], NliScores], rule: DecisionRule
) -> GroundedClaim:
    def rank(candidate: tuple[tuple[int, int], Premise]) -> tuple[bool, float]:
        nli = scores[(candidate[1].text, pending.claim.text)]
        # the rule decides: a premise labelled entailment beats a higher entailment probability
        # under a neutral label
        return rule.decide(nli) == "entailment", nli.entailment

    best = max(pending.candidates, key=rank)  # max keeps the first of equal ones (earlier match)
    span, premise = best
    nli = scores[(premise.text, pending.claim.text)]
    status: GroundingStatus
    label = rule.decide(nli)
    if label != "entailment":
        status = "nli_neutral" if label == "neutral" else "nli_contradiction"
    elif pending.missing:
        status = "id_missing"
    else:
        status = "kept"
    return GroundedClaim(
        claim=pending.claim,
        prompt_version=pending.prompt_version,
        status=status,
        citation_span=span,
        citation_matches=pending.matches,
        premise_candidates=len(pending.candidates),
        premise=premise.text,
        premise_span=premise.span,
        nli=nli,
        missing=pending.missing,
    )
