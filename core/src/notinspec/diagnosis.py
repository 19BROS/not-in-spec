"""Explain comparable outcomes for the same item, model and question variant."""

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, replace

from notinspec.results import ItemInfo, Mode, Result, RunResults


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
    items = {item.id: item for item in run.items}
    gold_by_symbol: dict[tuple[str, str, int, int], list[tuple[ItemInfo, Result]]] = defaultdict(
        list
    )
    for row in run.results:
        paired[(row.item_id, row.model, row.paraphrase, row.repeat)][row.mode] = row
        item = items[row.item_id]
        if (
            row.mode == "gold"
            and row.passed is not None
            and row.category not in {"invalid-format", "unclear"}
            and item.symbol is not None
        ):
            gold_by_symbol[(item.symbol, row.model, row.paraphrase, row.repeat)].append((item, row))
    diagnoses = []
    for row in run.results:
        if row.passed is not False or row.category == "unclear":
            continue
        modes = paired[(row.item_id, row.model, row.paraphrase, row.repeat)]
        gold = modes.get("gold")
        item = items[row.item_id]
        if row.category == "invalid-format":
            code = "invalid-answer-format"
            explanation = "The answer could not be read in the expected format."
        elif gold is not None and gold.passed and row.mode == "none":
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
        else:
            evidence = gold_by_symbol.get(
                (item.symbol or "", row.model, row.paraphrase, row.repeat), ()
            )
            hint = _usage_diagnosis(item, row, evidence)
            if hint is None:
                code = "unclassified"
                explanation = "The available results do not isolate the cause of this failure."
            else:
                code, explanation = hint
        diagnoses.append(
            Diagnosis(
                row.item_id, row.model, row.mode, row.paraphrase, row.repeat, code, explanation
            )
        )
    return tuple(diagnoses)


def _usage_diagnosis(
    item: ItemInfo, row: Result, gold: Sequence[tuple[ItemInfo, Result]]
) -> tuple[str, str] | None:
    if row.level != "L3" or row.mode != "gold":
        return None

    signature = [r for other, r in gold if other.level == "L1"]
    claims = [r for other, r in gold if other.level == "L2" and other.chunk_id == item.chunk_id]
    if any(not r.passed for r in signature):
        return "unclear-signature", "The model also missed an API signature question with context."
    if item.kind == "variation" and any(
        r.passed for other, r in gold if other.level == "L3" and other.kind == "copy"
    ):
        return "copy-only", "The model solved a copy task with context but failed this variation."
    if signature and claims and all(r.passed for r in (*signature, *claims)):
        return (
            "missing-usage-guidance",
            "The model knew the API and related facts with context but could not use them here.",
        )
    return None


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
