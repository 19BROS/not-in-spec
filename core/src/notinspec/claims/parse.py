"""Parsing the extractor's answer. Deterministic; lenient only where stated here.

An answer is for one request, which carries one or more chunks as sections `s1`, `s2`, ...
(`claims.prompt`). The result has an entry for every section of the request.

Failures of the whole answer fail every section of it:

- A Groq schema rejection (`json_validate_failed`) is `truncated` when Groq says the completion
  limit was reached, else `malformed-output`.
- An answer the provider cut off at the completion limit (`finish_reason` "length") is
  `truncated`, even when its JSON parses: the claims after the cut are missing.
- One Markdown code fence around the whole answer is stripped (models without structured output
  wrap JSON in one), with LF or CRLF line endings.
- The answer must be a JSON object with a `sections` list. Anything else is `malformed-output`.

Per section:

- A section of the request that the answer does not list fails (`malformed-output`, "missing
  from the answer"): a section with no facts is listed with an empty `claims` list, so a missing
  one is a failure, never an empty result.
- A section the request does not have (an unknown or missing `id`) is skipped, with a problem on
  the first section of the request. A section listed again is skipped, with a problem on it.
- A single invalid claim (missing or empty field, unknown type) is skipped with a problem; the
  other claims of the section are kept. Extra fields in a claim are ignored. A claim is numbered
  by its place in its section (`#3` for the third).
- `type` is matched case-insensitively. Claim text is stripped; the citation is kept exactly as
  returned except for surrounding whitespace, because the citation check needs the model's span.
"""

import json
from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Any

from notinspec.claims.model import ClaimType, ExtractionCause, RawClaim
from notinspec.runner.fence import strip_code_fence
from notinspec.runner.openai_compat import SCHEMA_FAILED

# bump when the parsing rules change: stored answers parsed by an older version are asked again
# (`ReuseKey.parser_version`). 2: cut-off answers fail even when their JSON parses, a missing
# `id` gets the claim's position, CRLF code fences. 3: sections (several chunks per answer),
# claims without `id`.
PARSER_VERSION = 3

_TYPES: dict[str, ClaimType] = {"fact": "fact", "change": "change"}


@dataclass(frozen=True)
class ParsedClaims:
    """One section of an answer. `cause` is None when it parsed; then `claims` may be empty."""

    claims: tuple[RawClaim, ...]
    problems: tuple[str, ...] = ()
    cause: ExtractionCause | None = None
    detail: str = ""


def parse_answer(
    content: str | None,
    ids: Sequence[str],
    *,
    refusal: str | None = None,
    finish_reason: str | None = None,
) -> dict[str, ParsedClaims]:
    """Every section of the request (`ids`, in order) with its claims or why it failed."""
    if not ids:
        raise ValueError("a request has at least one section")
    whole = _whole(content, refusal, finish_reason)
    if isinstance(whole, ParsedClaims):
        return dict.fromkeys(ids, whole)
    found: dict[str, tuple[list[RawClaim], list[str]]] = {}
    stray: list[str] = []
    for number, entry in enumerate(whole, 1):
        sid = entry.get("id") if isinstance(entry, dict) else None
        items = entry.get("claims") if isinstance(entry, dict) else None
        if not isinstance(items, list):
            stray.append(f"section entry {number}: no `claims` list")
            continue
        if not isinstance(sid, str) or sid.strip() not in ids:
            stray.append(f"section {sid!r} is not in the request: {len(items)} claims skipped")
            continue
        sid = sid.strip()
        if sid in found:
            found[sid][1].append(f"section answered again: {len(items)} claims skipped")
            continue
        found[sid] = _claims(items)
    out: dict[str, ParsedClaims] = {}
    for sid in ids:
        if sid in found:
            claims, problems = found[sid]
            out[sid] = ParsedClaims(tuple(claims), tuple(problems))
        else:
            out[sid] = ParsedClaims((), cause="malformed-output", detail="missing from the answer")
    if stray:
        # problems of no section of the request: kept with the first one (stored and reused
        # with it), so they are reported once and never lost
        first = out[ids[0]]
        out[ids[0]] = replace(first, problems=first.problems + tuple(stray))
    return out


def _whole(
    content: str | None, refusal: str | None, finish_reason: str | None
) -> ParsedClaims | list[Any]:
    """The answer's `sections` list, or the failure of the whole answer."""
    if refusal:
        return ParsedClaims((), cause="refusal", detail=refusal[:300])
    if finish_reason == SCHEMA_FAILED:
        # Groq rejected the answer against the schema; `content` is its `failed_generation`,
        # which is either the model's output or Groq's own message
        generation = (content or "").strip()
        cut = "max completion tokens" in generation
        return ParsedClaims(
            (),
            cause="truncated" if cut else "malformed-output",
            detail=f"{SCHEMA_FAILED}: {generation[:200] or 'empty'}",
        )
    if finish_reason == "length":
        return ParsedClaims((), cause="truncated", detail="cut off at the completion limit")
    if content is None or not content.strip():
        return ParsedClaims((), cause="malformed-output", detail="empty answer")
    text = strip_code_fence(content.strip())
    try:
        data = json.loads(text)
    except ValueError as e:
        return ParsedClaims((), cause="malformed-output", detail=f"not JSON: {e}")
    if not isinstance(data, dict) or not isinstance(data.get("sections"), list):
        return ParsedClaims((), cause="malformed-output", detail="no `sections` list")
    sections: list[Any] = data["sections"]
    return sections


def _claims(items: list[Any]) -> tuple[list[RawClaim], list[str]]:
    claims: list[RawClaim] = []
    problems: list[str] = []
    for index, item in enumerate(items):
        claim, problem = _claim(item, index)
        if claim is None:
            problems.append(f"claim {index + 1}: {problem}")
        else:
            claims.append(claim)
    return claims, problems


def _claim(item: Any, index: int) -> tuple[RawClaim | None, str]:
    if not isinstance(item, dict):
        return None, "not an object"
    fields: dict[str, str] = {}
    for name in ("claim", "citation", "type"):
        value = item.get(name)
        if not isinstance(value, str) or not value.strip():
            return None, f"missing or empty `{name}`"
        fields[name] = value.strip()
    claim_type = _TYPES.get(fields["type"].lower())
    if claim_type is None:
        return None, f"unknown type {fields['type']!r}"
    text = " ".join(fields["claim"].split())
    return RawClaim(f"#{index + 1}", text, fields["citation"], claim_type), ""
