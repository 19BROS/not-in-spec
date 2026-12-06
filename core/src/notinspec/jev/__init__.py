"""jev, the NLI since 2026-12-03 (SPEC §6.4, §8; docs/JEV_MIGRATION.md): the client for the FIIT
proxy's `/v1/systemone`, `JevNli` (V0), `JevStated` (grounding), `JevGrade` (L2 evaluation,
§6.10), its recorded fake, and the choice between jev and the local cross-encoder
(`NLI_PROVIDER`).

`notinspec.nli` never imports this package; this package imports it.
"""

from notinspec.jev.client import (
    COST_CAP_ENV,
    JEV,
    JEV_MODEL,
    Budget,
    CostCapReached,
    JevAnswer,
    JevAttempt,
    JevClient,
    JevConfig,
    JevError,
)
from notinspec.jev.grade import Grade, JevGrade
from notinspec.jev.nli import JevNli
from notinspec.jev.provider import (
    PROVIDER_ENV,
    PROVIDERS,
    JevNliSource,
    LocalNliSource,
    NliSource,
    Provider,
    nli_provider,
    nli_source,
)
from notinspec.jev.recorded import RecordedJev
from notinspec.jev.stated import JevStated

__all__ = [
    "COST_CAP_ENV",
    "JEV",
    "JEV_MODEL",
    "PROVIDERS",
    "PROVIDER_ENV",
    "Budget",
    "CostCapReached",
    "Grade",
    "JevAnswer",
    "JevAttempt",
    "JevClient",
    "JevConfig",
    "JevError",
    "JevGrade",
    "JevNli",
    "JevNliSource",
    "JevStated",
    "LocalNliSource",
    "NliSource",
    "Provider",
    "RecordedJev",
    "nli_provider",
    "nli_source",
]
