"""`JevStated`: claim grounding on jev's `stated` question (SPEC §6.4, SCRUM-102).

Run 016 form B (`experiments/nli/runs/016-jev-native-grounding`): one request per claim, the
state a JSON object with the section apart from the excerpt, and one `noul` question whose
criteria are the annotation guideline (`labeling/chatgpt-instructions.md`), word for word as
run 016 sent them. A claim is grounded when `stated ≥ 0.7` (`STATED`, fixed before run 016).
On the 223 human-labelled urllib3 claims it kept 86 of 94 correct and 8 of 129 wrong ones,
where V0's 3-way choice kept 14 wrong.

`stated` is a yes/no question with no "contradiction", so grounding on it never gives
`nli_contradiction`. Its scores are (p, 1 − p, 0). Run 016 sent a second question,
`extra_detail`, in the same request; jev answers each question on its own (as run 015's
fixture relies on too), so its `stated` answers replay this one-question request.
"""

from collections.abc import Sequence
from typing import Any

from notinspec.chunking.chunker import BREADCRUMB_SEPARATOR
from notinspec.jev.client import JevError
from notinspec.jev.nli import JevNli, Key
from notinspec.nli.scores import STATED, NliScores

QUESTION = "stated"
VERSION = "stated-v1"  # the wording below; in `model_id`
# run 016's `stated("`docs_excerpt`", "`claim`")`, word for word
STATED_QUESTION: dict[str, Any] = {
    "type": "noul",
    "instructions": "Does `docs_excerpt` state `claim`?",
    "criteria": {
        "true": (
            "`docs_excerpt` states the claim, or the claim follows directly from "
            "`docs_excerpt`. A faithful paraphrase counts."
        ),
        "false": (
            "`docs_excerpt` does not state the claim: it may well be true but is not written "
            "there, it appears only in a code example, or the claim generalises, strengthens or "
            "weakens what `docs_excerpt` says, or drops a qualifier (can, by default, only, up "
            "to), a number or a unit."
        ),
    },
}


def stated_state(section: str, excerpt: str, claim: str) -> dict[str, str]:
    """Run 016 B's state: the project is the breadcrumb's first part (the docs' title)."""
    return {
        "project": section.split(BREADCRUMB_SEPARATOR, 1)[0],
        "docs_section": section,
        "docs_excerpt": excerpt,
        "claim": claim,
    }


class JevStated(JevNli):
    """`SectionNli` on jev's `stated` question; one request per distinct (section, excerpt,
    claim), logged and charged like `JevNli`."""

    decision_rule = STATED
    question = QUESTION
    version = VERSION
    form_key: Key = ("{section}", "{excerpt}", "{claim}")

    def score_sections(self, items: Sequence[tuple[str, str, str]]) -> list[NliScores]:
        return self._score(items)

    def score(self, pairs: Sequence[tuple[str, str]]) -> list[NliScores]:
        """For callers that have only the premise text: the section ends at its first ": ".
        Exact unless a heading contains ": "; the grounding step uses `score_sections`."""
        return self._score([(*p.partition(": ")[::2], h) for p, h in pairs])

    def _request(self, key: Key) -> tuple[object, dict[str, Any]]:
        section, excerpt, claim = key
        return stated_state(section, excerpt, claim), STATED_QUESTION

    def _scores(self, answer: dict[str, Any], model: str) -> NliScores:
        return stated_scores(answer, model)


def stated_scores(answer: dict[str, Any], model: str) -> NliScores:
    """A `noul` answer as (p, 1 − p, 0)."""
    p = answer.get("noul")
    if isinstance(p, bool) or not isinstance(p, int | float) or not 0.0 <= p <= 1.0:
        raise JevError(f"jev's `stated` answer has no probability: {answer}")
    return NliScores(float(p), 1.0 - float(p), 0.0, answered_model=model)
