"""L2 claim selection and subject resolution (design §1)."""

from dataclasses import replace

import pytest

from notinspec.adapters.canonical import content_hash
from notinspec.chunking import Document, chunk_document
from notinspec.claims import ExtractedClaim, GroundedClaim
from notinspec.crosscheck.k5a import CheckedClaim, K5aResult, K5aVersions, claim_ref
from notinspec.inventory import Inventory, Parameter, Signature, Source, Symbol
from notinspec.tasks import ClaimReference, Subject, TaskText
from notinspec.tasks import TestItem as Item
from notinspec.tasks.identity import identity_key
from notinspec.tasks.l2 import L2_OPERATOR_VERSION, sample, select_claims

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
        "no-inventory-name": claim("`ssl.SSLContext` is used for TLS.", GUIDE.id, "c4"),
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
    # a dotted `Class.parameter` is looked up as exactly that
    (dotted,), _ = select(claim("`Retry.total` limits the attempts.", RETRY.id))
    assert dotted.reference.subject == Subject("urllib3.util.Retry", "total")


DOTTED = Inventory(
    (
        Symbol("urllib3.util.Retry", "class", (SIG,), (Signature((param("total"),), (SIG,)),)),
        Symbol("urllib3.util.Retry.increment", "method", (SIG,)),
        Symbol("urllib3.HTTPConnectionPool", "class", (SIG,)),
        Symbol("urllib3.HTTPConnectionPool.urlopen", "method", (SIG,)),
        Symbol("urllib3.PoolManager", "class", (SIG,)),
        Symbol("urllib3.PoolManager.urlopen", "method", (SIG,)),
        Symbol("urllib3.response.HTTPResponse", "class", (SIG,)),
        Symbol("urllib3.response.HTTPResponse.connection", "property", (SIG,)),
        Symbol("urllib3.request", "function", (SIG,), (Signature((param("headers"),), (SIG,)),)),
        # two classes with the same name and a member of the same name
        Symbol("urllib3.a.Pool", "class", (SIG,)),
        Symbol("urllib3.a.Pool.close", "method", (SIG,)),
        Symbol("urllib3.b.Pool", "class", (SIG,)),
        Symbol("urllib3.b.Pool.close", "method", (SIG,)),
    )
)


@pytest.mark.parametrize(
    ("text", "subject"),
    [
        ("`Retry.total` defaults to 10.", Subject("urllib3.util.Retry", "total")),
        ("`util.Retry.total` defaults to 10.", Subject("urllib3.util.Retry", "total")),
        ("`urllib3.Retry.total` defaults to 10.", Subject("urllib3.util.Retry", "total")),
        ("`Retry.increment()` returns a new object.", Subject("urllib3.util.Retry.increment")),
        # the documented path has a module that the claim leaves out
        ("`urllib3.HTTPResponse` is a file.", Subject("urllib3.response.HTTPResponse")),
        # the first name is the subject, not the only undotted one
        (
            "`HTTPConnectionPool.urlopen` is lower level than `PoolManager`.",
            Subject("urllib3.HTTPConnectionPool.urlopen"),
        ),
        ("`Pool.close` closes all connections.", "ambiguous-subject"),
        ("`b.Pool.close` closes all connections.", Subject("urllib3.b.Pool.close")),
        # a module of the project is not a property or a parameter with the same name
        ("`urllib3.connection` holds the connections.", "no-inventory-name"),
        ("`urllib3.headers` holds the headers.", "no-inventory-name"),
        # an attribute of some object is not a parameter of the function with its name
        ("`request.headers` holds the headers.", "no-inventory-name"),
        # other packages
        ("`ssl.SSLContext` and `http.client` are used.", "no-inventory-name"),
    ],
)
def test_dotted_names(text: str, subject: Subject | str) -> None:
    """Exact lookups of the name's parts, never a guess (review of #101)."""
    found, skipped = select_claims([claim(text, GUIDE.id)], DOTTED, CHUNKS, project="urllib3")
    if isinstance(subject, str):
        assert [s.reason for s in skipped] == [subject]
    else:
        assert [c.reference.subject for c in found] == [subject]


def test_no_candidates() -> None:
    assert select() == ((), ())
    items, skipped = select(claim("The PoolManager pools.", GUIDE.id, status="nli_neutral"))
    assert items == ()
    assert [s.reason for s in skipped] == ["not-kept"]


# --- claims that name no API (rehearsal 2: narrative docs gave 0-2 L2 items) ---------------

PROSE = (
    "Python environments only allow for one version of a dependency to be installed per "
    "environment."
)


def test_a_claim_that_names_no_identifier_is_about_the_project() -> None:
    (candidate,), skipped = select(claim(PROSE, GUIDE.id))
    assert skipped == ()
    assert candidate.reference.subject == Subject("urllib3")
    assert not candidate.about_api


def test_without_an_api_every_claim_is_about_the_project() -> None:
    claims = [claim("`pooch.retrieve` downloads a file once.", GUIDE.id)]
    (candidate,), skipped = select_claims(claims, Inventory(()), CHUNKS, project="pooch")
    assert skipped == ()
    assert candidate.reference.subject == Subject("pooch")


def test_claims_about_the_api_come_first() -> None:
    candidates, _ = select(
        claim(PROSE, GUIDE.id, "c1"),
        claim("The PoolManager handles connection pooling.", GUIDE.id, "c2"),
        claim("Retries can be turned off entirely in the configuration.", RETRY.id, "c3"),
    )
    by_section = sample(candidates)
    # the section with an API claim first, and it keeps only its API claims (review of #191)
    assert [[c.about_api for c in section] for section in by_section] == [[True], [False]]


def test_the_project_name_alone_is_no_other_api() -> None:
    (candidate,), _ = select(claim("`urllib3` keeps one version per environment.", GUIDE.id))
    assert candidate.reference.subject == Subject("urllib3")
