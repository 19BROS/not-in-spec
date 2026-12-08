"""Base-mode docs score (docs/SCORING_PLAN.md §4–§6). Interface only; SCRUM-109 fills it in."""

from collections.abc import Mapping, Sequence

from notinspec.scoring.model import ItemOutcome, ModelScore, ReferenceItem, RunScore


def level_weights(reference: Mapping[str, Sequence[ReferenceItem]]) -> dict[str, float]:
    """Weight per level from the reference sets of all models (plan §4.3), summing to 1."""
    raise NotImplementedError("SCRUM-109")


def score_model(
    model: str,
    outcomes: Sequence[ItemOutcome],
    reference: Sequence[ReferenceItem],
    weights: Mapping[str, float],
) -> ModelScore:
    """PR effect `e`, its `SE` and the base-mode z of one model (plan §4.4, §5.1)."""
    raise NotImplementedError("SCRUM-109")


def score_run(models: Sequence[ModelScore], threshold: int = 5) -> RunScore:
    """One docs score for the PR from the models' z-scores, with the guard (plan §6)."""
    raise NotImplementedError("SCRUM-109")
