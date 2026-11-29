"""L2 claim selection and subject resolution (design §1)."""

from dataclasses import replace

from notinspec.adapters.canonical import content_hash
from notinspec.chunking import Document, chunk_document
from notinspec.claims import ExtractedClaim, GroundedClaim
from notinspec.crosscheck.k5a import CheckedClaim, K5aResult, K5aVersions, claim_ref
from notinspec.inventory import Inventory, Parameter, Signature, Source, Symbol
from notinspec.tasks import ClaimReference, Subject, TaskText
from notinspec.tasks import TestItem as Item
from notinspec.tasks.identity import identity_key
from notinspec.tasks.l2 import L2_OPERATOR_VERSION, select_claims

CHUNKS = chunk_document(
    Document(
        "docs.md",
        "# Retry\nRetry configuration. Set `total` to False to disable retries.\n\n"
        "# Using timeouts\nTimeouts and pools. The PoolManager handles pooling.\n",
    ),
    project="urllib3",
)
RETRY, GUIDE = CHUNKS
SIG = Source("signature", RETRY.section_id)


def param(name: str) -> Parameter:
    return Parameter(name, "positional_or_keyword", False, (SIG,))


INVENTORY = Inventory(
    (
        Symbol("urllib3.util.Retry", "class", (SIG,), (Signature((param("total"),), (SIG,)),)),
        Symbol("urllib3.PoolManager", "class", (Source("signature", "elsewhere"),)),
        # `total` and `timeout` also belong to other symbols, documented elsewhere
        Symbol(
            "urllib3.util.Timeout",
            "class",
            (Source("signature", "elsewhere"),),
            (Signature((param("total"), param("timeout")), (Source("signature", "elsewhere"),)),),
        ),
        Symbol(
            "urllib3.request",
            "function",
            (Source("signature", "elsewhere"),),
            (Signature((param("timeout"),), (Source("signature", "elsewhere"),)),),
        ),
    )
)


def claim(text: str, chunk: str, local_id: str = "c1", **changes: object) -> GroundedClaim:
    grounded = GroundedClaim(
        claim=ExtractedClaim(
            chunk, "qwen3.8-flash-next", local_id, text, text, "fact", "run", "hash", "qwen"
        ),
        prompt_version=1,
        status="kept",
        citation_span=(0, 10),
        citation_matches=1,
        premise_candidates=1,
        premise="premise",
        premise_span=(0, 10),
        nli=None,
        missing=(),
    )
    return replace(grounded, **changes) if changes else grounded


def select(*claims: GroundedClaim, k5a: K5aResult | None = None):  # type: ignore[no-untyped-def]
    return select_claims(claims, INVENTORY, CHUNKS, project="urllib3", k5a=k5a)


def test_section_symbol_wins() -> None:
    (candidate,), _ = select(claim("Setting `total` to False disables retries.", RETRY.id))
    assert candidate.reference.subject == Subject("urllib3.util.Retry", "total")
    ref = f"{RETRY.id}/qwen3.8-flash-next/c1"
    assert candidate.sources == (Source("claim", RETRY.section_id, ref),)
    assert candidate.chunks == (RETRY,)


def test_unique_name_elsewhere() -> None:
    (candidate,), _ = select(claim("The PoolManager handles connection pooling.", GUIDE.id))
    assert candidate.reference.subject == Subject("urllib3.PoolManager")


def test_ambiguous_name_skipped() -> None:
    items, skipped = select(claim("A `timeout` of None waits forever.", GUIDE.id))
    assert items == ()
    assert [s.reason for s in skipped] == ["ambiguous-subject"]


def test_filters() -> None:
    cases = {
        "not-kept": claim("The PoolManager pools.", GUIDE.id, "c2", status="nli_neutral"),
        "change-claim": claim(
            "The PoolManager was added in 2.0.",
            GUIDE.id,
            "c3",
            claim=replace(claim("x", GUIDE.id).claim, local_id="c3", type="change"),
        ),
        "no-inventory-name": claim(
            "Python environments only allow for one version of a dependency to be installed "
            "per environment.",
            GUIDE.id,
            "c4",
        ),
        "chunk-missing": claim("The PoolManager pools.", "no-such-chunk", "c5"),
    }
    _, skipped = select(*cases.values())
    assert sorted(s.reason for s in skipped) == sorted(cases)
    assert {s.question_kind for s in skipped} == {"claim"}


def test_k5a_only_kept() -> None:
    merged = claim("The PoolManager is thread safe.", GUIDE.id, "c8")
    kept = claim("The PoolManager handles pooling.", GUIDE.id, "c9")
    versions = K5aVersions(1, "premise-overlap", "m", "r", "argmax")
    k5a = K5aResult(
        (
            CheckedClaim(merged, claim_ref(merged), "merged", claim_ref(kept), ()),
            CheckedClaim(kept, claim_ref(kept), "kept", None, ("qwen3.8-flash-next",)),
        ),
        (),
        (),
        versions,
    )
    items, skipped = select(merged, kept, k5a=k5a)
    assert [c.claim for c in items] == [kept]
    assert [s.reason for s in skipped] == ["k5a-not-kept"]


def test_candidate_identity() -> None:
    (candidate,), _ = select(claim("Setting `total` to False disables retries.", RETRY.id))
    item = Item(
        project="urllib3",
        chunk_id=candidate.chunks[0].id,
        chunk_ids=tuple(c.id for c in candidate.chunks),
        level="L2",
        question_kind="claim",
        reference=candidate.reference,
        sources=candidate.sources,
        wording=TaskText("Q?", ("Q1?", "Q2?"), "w", answer="disables retries"),
        input_snapshot_hash="h",
        docs_version="latest",
        operator_version=L2_OPERATOR_VERSION,
    )
    assert candidate.item_id == item.id
    expected = identity_key("urllib3", RETRY.id, "L2", L2_OPERATOR_VERSION, candidate.reference)
    assert candidate.item_id == content_hash(expected)
    assert isinstance(candidate.reference, ClaimReference)


def test_same_claim_is_one_candidate() -> None:
    """Both extractors, or a new extraction, may give the same claim: one item, not two."""
    text = "Setting `total` to False disables retries."
    qwen = claim(text, RETRY.id, "c3")
    gemma = replace(qwen, claim=replace(qwen.claim, extractor="gemma4-26b-a4b-hpc"))
    first, skipped = select(qwen, gemma)
    assert [c.claim for c in first] == [gemma]  # the first claim_ref, in any input order
    assert [(s.symbol, s.reason) for s in skipped] == [(claim_ref(qwen), "duplicate-claim")]
    assert select(gemma, qwen) == (first, skipped)

    (again,), _ = select(claim(text, RETRY.id, "c4"))
    assert again.item_id == first[0].item_id


def test_identifiers_map_to_inventory() -> None:
    """What `identifiers_in` returns is not always a subject (review of #84)."""
    # "Retry", "total" and "urllib3": the section's own symbol is named first
    (call,), _ = select(claim("`Retry(total=3)` retries; urllib3 2.0 changed it.", RETRY.id))
    assert call.reference.subject == Subject("urllib3.util.Retry")
    # a dotted `Class.parameter` stays one name and is never split by guessing
    items, skipped = select(claim("`Retry.total` limits the attempts.", RETRY.id))
    assert items == ()
    assert [s.reason for s in skipped] == ["no-inventory-name"]


def test_no_candidates() -> None:
    assert select() == ((), ())
    items, skipped = select(claim("The PoolManager pools.", GUIDE.id, status="nli_neutral"))
    assert items == ()
    assert [s.reason for s in skipped] == ["not-kept"]
