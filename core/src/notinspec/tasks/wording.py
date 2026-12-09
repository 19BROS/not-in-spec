"""Strict wording-response schema for the future L0/L1/L3 LLM writer (QC 1).

This module validates text only. It cannot change a reference, create an item,
accept semantic correctness or replace L2's question-and-answer checks.
"""

import json
from typing import Any

from notinspec.runner.fence import strip_code_fence
from notinspec.tasks.models import TaskText

WORDING_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "text": {"type": "string", "minLength": 1},
        "paraphrases": {
            "type": "array",
            "items": {"type": "string", "minLength": 1},
            "minItems": 2,
            "maxItems": 3,
        },
    },
    "required": ["text", "paraphrases"],
    "additionalProperties": False,
}


def _unique_fields(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise ValueError(f"duplicate wording field: {key}")
        out[key] = value
    return out


def parse_wording(content: str | None, *, writer: str) -> TaskText:
    """QC 1 only: reject malformed, empty or repeated text and answer/reference fields.

    The writer identity comes from the caller, never the model's response. Fences
    around a JSON object are presentation and use the runner's shared normalizer.
    """
    data = json.loads(strip_code_fence(content or ""), object_pairs_hook=_unique_fields)
    if not isinstance(data, dict) or set(data) != {"text", "paraphrases"}:
        raise ValueError("expected text and paraphrases only")
    text, paraphrases = data["text"], data["paraphrases"]
    if (
        not isinstance(text, str)
        or not isinstance(paraphrases, list)
        or any(not isinstance(p, str) for p in paraphrases)
    ):
        raise ValueError("wording must contain strings")
    return TaskText(text.strip(), tuple(p.strip() for p in paraphrases), writer)
