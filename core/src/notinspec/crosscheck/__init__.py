"""Cross-checks K1–K7 (SPEC §6.5): comparisons of two sources; a contradiction is a `Finding`.

So far K1 (call record vs. signature, `k1`), K2 (claim vs. signature, `k2`), K4 (call record vs.
`Change`, `k4`) and K5a (claim vs. claim within a chunk, `k5a`). The others go here too and
report in the same `notinspec.findings.Finding` shape.
"""

from notinspec.crosscheck.k1 import (
    K1_VERSION,
    ApiDescription,
    api_descriptions,
    check_calls_against_signatures,
)
from notinspec.crosscheck.k2 import (
    K2_VERSION,
    FactKind,
    FactPair,
    K2Result,
    K2Versions,
    SignatureFact,
    check_claims_against_signatures,
    check_documented_types,
    names_parameter,
    narrower_class,
    signature_facts,
    type_names,
)
from notinspec.crosscheck.k4 import K4_VERSION, check_calls_against_changes
from notinspec.crosscheck.k5a import (
    K5A_VERSION,
    PREFILTER_RULE,
    CheckedClaim,
    ClaimPair,
    K5aResult,
    K5aStatus,
    K5aVersions,
    Relation,
    check_claims_within_chunks,
    claim_ref,
    relation,
)

__all__ = [
    "K1_VERSION",
    "K2_VERSION",
    "K4_VERSION",
    "K5A_VERSION",
    "PREFILTER_RULE",
    "ApiDescription",
    "CheckedClaim",
    "ClaimPair",
    "FactKind",
    "FactPair",
    "K2Result",
    "K2Versions",
    "K5aResult",
    "K5aStatus",
    "K5aVersions",
    "Relation",
    "SignatureFact",
    "check_calls_against_changes",
    "check_calls_against_signatures",
    "check_claims_against_signatures",
    "check_claims_within_chunks",
    "check_documented_types",
    "api_descriptions",
    "claim_ref",
    "names_parameter",
    "narrower_class",
    "relation",
    "signature_facts",
    "type_names",
]
