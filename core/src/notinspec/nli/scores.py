"""What an NLI model returns, how a stage decides on it, and what every decision records
(SPEC §6.4)."""

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Literal, Protocol, runtime_checkable

type Label = Literal["entailment", "neutral", "contradiction"]

LABELS: tuple[Label, ...] = ("entailment", "neutral", "contradiction")


@dataclass(frozen=True)
class NliScores:
    """Probabilities for one (premise, hypothesis) pair."""

    entailment: float
    neutral: float
    contradiction: float
    # the premise did not fit the model's token limit and its end was cut off; the decision was
    # made on less text than the grounding step chose, so record it with the decision
    truncated: bool = False
    # the model that answered, when the model is not pinned (jev: `typesafe/jev-…`); None for
    # a local model, which its revision pins
    answered_model: str | None = None
    # jev: the hash of the request that produced the scores (`llm_call.prompt_hash`), the link
    # to the raw response; None for a local model. Not part of the scores: left out of equality
    prompt_hash: str | None = field(default=None, compare=False)

    @property
    def label(self) -> Label:
        """The label with the highest probability (argmax). Stages decide through their model's
        `decision_rule` instead, which is not always argmax."""
        return ARGMAX.decide(self)


@dataclass(frozen=True)
class DecisionRule:
    """How a stage turns scores into a label. Its name is recorded with every decision.

    `threshold` None: argmax, a tie goes to the earlier label in LABELS. Otherwise entailment
    iff its probability is at least `threshold`, else neutral: for a yes/no question (jev's
    `stated`), whose scores are (p, 1 − p, 0).
    """

    name: str
    threshold: float | None = None

    def decide(self, scores: NliScores) -> Label:
        if self.threshold is None:
            return max(LABELS, key=lambda label: float(getattr(scores, label)))
        return "entailment" if scores.entailment >= self.threshold else "neutral"


ARGMAX = DecisionRule("argmax")
STATED = DecisionRule("stated>=0.7", 0.7)  # jev's `stated` for grounding (SCRUM-102)
# the rule of the local cross-encoder and of jev's 3-way question; kept for older imports
DECISION_RULE = ARGMAX.name


class NliModel(Protocol):
    model_id: str

    @property
    def revision(self) -> str:
        """Pinned Hugging Face commit of the weights; for a model that is not pinned (jev),
        the models that answered so far."""
        ...

    @property
    def decision_rule(self) -> DecisionRule: ...

    def score(self, pairs: Sequence[tuple[str, str]]) -> list[NliScores]:
        """Scores (premise, hypothesis) pairs, in input order."""
        ...


@runtime_checkable
class SectionNli(NliModel, Protocol):
    """A model that reads a grounding premise in two parts: the section it is from (the
    breadcrumb) and the excerpt (jev's `stated`, SCRUM-102). The premise text joins them with
    ": ", and a heading can contain ": " too ("Configs Are Code: Threat Model"), so the
    grounding step hands them over apart when the model has this method."""

    def score_sections(self, items: Sequence[tuple[str, str, str]]) -> list[NliScores]:
        """Scores (section, excerpt, claim) triples, in input order."""
        ...


@dataclass(frozen=True)
class NliVersion:
    """Recorded with every decision, so it can be reproduced (SPEC §6.4)."""

    model_id: str
    revision: str
    decision_rule: str = DECISION_RULE

    @classmethod
    def of(cls, model: NliModel) -> "NliVersion":
        return cls(model.model_id, model.revision, model.decision_rule.name)
