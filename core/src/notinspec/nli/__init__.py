"""NLI for claim grounding, K2, K5 and L2 (SPEC §6.4): the interface, the local cross-encoder
(the fallback for jev, `notinspec.jev`), its recorded fake and the cache that reuses scores
across runs.

Importing this package never imports torch; only TransformersNli.load() / score() does.
"""

from notinspec.nli.cache import (
    CachedNli,
    CachedNliSource,
    JsonlNliStore,
    MemoryNliStore,
    NliKey,
    NliStore,
    cached_nli,
    nli_reuse,
)
from notinspec.nli.local import (
    MAX_LENGTH,
    MODEL_ID,
    REVISION,
    NliUnavailable,
    TransformersNli,
)
from notinspec.nli.recorded import RecordedNli, RecordingNli
from notinspec.nli.scores import (
    ARGMAX,
    DECISION_RULE,
    LABELS,
    STATED,
    DecisionRule,
    Label,
    NliModel,
    NliScores,
    NliVersion,
    SectionNli,
)

__all__ = [
    "ARGMAX",
    "CachedNli",
    "CachedNliSource",
    "DECISION_RULE",
    "LABELS",
    "MAX_LENGTH",
    "MODEL_ID",
    "REVISION",
    "STATED",
    "DecisionRule",
    "JsonlNliStore",
    "Label",
    "MemoryNliStore",
    "NliKey",
    "NliModel",
    "NliScores",
    "NliStore",
    "NliUnavailable",
    "NliVersion",
    "RecordedNli",
    "RecordingNli",
    "SectionNli",
    "TransformersNli",
    "cached_nli",
    "nli_reuse",
]
