"""Explain comparable outcomes for the same item, model and question variant."""

from collections import defaultdict
from dataclasses import dataclass, replace

from notinspec.results import Mode, Result, RunResults


@dataclass(frozen=True)
class Diagnosis:
    item_id: str
    model: str
    mode: Mode
    paraphrase: int
    repeat: int
    code: str
    explanation: str


def diagnose(run: RunResults) -> tuple[Diagnosis, ...]:
    """Describe each evaluated failure using the results already present in this run."""
    paired: dict[tuple[str, str, int, int], dict[Mode, Result]] = defaultdict(dict)
    for row in run.results:
        paired[(row.item_id, row.model, row.paraphrase, row.repeat)][row.mode] = row
    diagnoses = []
    for row in run.results:
        if row.passed is not False or row.category == "unclear":
            continue
        modes = paired[(row.item_id, row.model, row.paraphrase, row.repeat)]
        gold = modes.get("gold")
        if gold is not None and gold.passed and row.mode == "none":
            code = "recovered-with-gold"
            explanation = "The model answered correctly when it was given the reference section."
        elif gold is not None and gold.passed and row.mode == "retrieved":
            code = "retrieval-gap"
            explanation = (
                "The model answered correctly with the reference section "
                "and failed with retrieved context."
            )
        elif row.mode == "gold" and row.category == "deprecated-api":
            code = "deprecated-with-gold"
            explanation = "The model used an outdated API even with the reference section."
        elif row.category == "invalid-format":
            code = "invalid-answer-format"
            explanation = "The answer could not be read in the expected format."
        else:
            code = "unclassified"
            explanation = "The available results do not isolate the cause of this failure."
        diagnoses.append(
            Diagnosis(
                row.item_id, row.model, row.mode, row.paraphrase, row.repeat, code, explanation
            )
        )
    return tuple(diagnoses)


def with_diagnoses(run: RunResults) -> RunResults:
    """Add read-time explanations to result details, keeping stored evaluations unchanged."""
    by_key = {
        (d.item_id, d.model, d.mode, d.paraphrase, d.repeat): {
            "code": d.code,
            "explanation": d.explanation,
        }
        for d in diagnose(run)
    }
    if not by_key:
        return run
    return replace(
        run,
        results=tuple(
            replace(row, detail={**row.detail, "diagnosis": by_key[row.key]})
            if row.key in by_key
            else row
            for row in run.results
        ),
    )
