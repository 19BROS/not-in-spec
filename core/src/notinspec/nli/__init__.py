"""NLI for claim grounding and K5 (SPEC §6.4): the cross-encoder on the remote GPU server or
locally on CPU, and its recorded fake. `load_nli()` picks one from the environment.

Importing this package never imports torch; only TransformersNli.load() / score() does.
"""

from notinspec.nli.local import (
    MAX_LENGTH,
    MODEL_ID,
    REVISION,
    NliUnavailable,
    TransformersNli,
)
from notinspec.nli.recorded import RecordedNli, RecordingNli
from notinspec.nli.remote import RemoteNli, load_nli
from notinspec.nli.scores import DECISION_RULE, LABELS, Label, NliModel, NliScores, NliVersion

__all__ = [
    "DECISION_RULE",
    "LABELS",
    "MAX_LENGTH",
    "MODEL_ID",
    "REVISION",
    "Label",
    "NliModel",
    "NliScores",
    "NliUnavailable",
    "NliVersion",
    "RecordedNli",
    "RecordingNli",
    "RemoteNli",
    "TransformersNli",
    "load_nli",
]
