"""The claim extractor's prompt and answer schema (SPEC §6.4 step 1).

Version 2 (runs 009 and 010 audited, measured in run 011). The rules and the example are one
system message, the same for every request, so a server with a prefix cache (vLLM, llama.cpp)
reads them once; the user message has only the project and the sections. One request carries one
or more chunks of one page (`claims.extract` batches them), each a `<section id="s1"
location="...">`; the answer has one entry per section, so a section the model left out is seen
and not taken as "no claims". Claims have no `id`: a claim is numbered by its place in its
section.

Changes from version 1 (ported from `experiments/nli/prompt.md`):

- changelog and release-note claims are all `change` and name the version (#71 turns only
  `change` claims into `Change`);
- only facts about the documented software: not about the docs, tutorials, tests, CI or
  releasing; other software only as the documented software works with it; never a name that
  only an example defines;
- the type in a parameter entry's parentheses is not a claim (the inventory has it: the
  annotation, or this very type); a default or "optional" there still is, because the inventory
  reads defaults only from the signature, and the two disagree (hydra-zen documents
  `save_as_yaml(..., resolve=False)` with `default=None`);
- a changelog claim is still atomic ("adds a() and b()" is two claims);
- typos are copied into the citation, and a citation never comes from code, a signature or a
  table;
- no output section: it repeated the schema, which structured output enforces.

Tried and left out (run 011): a rule that an autosummary location ("acme > acme.Client >
Client") ends with the short name of the part before it (#64). Every wording of it made gemma
write the doubled name it warned against (66 and 43 of ~230 claims on 6 hydra-zen pages; 2
without the rule).

Bump `PROMPT_VERSION` (model.py) with any change here.
"""

from collections.abc import Sequence
from typing import Any

from notinspec.chunking import Chunk
from notinspec.claims.model import PROMPT_VERSION, ExtractorSpec
from notinspec.runner import ChatRequest, Message


def section_ids(count: int) -> tuple[str, ...]:
    """The IDs the sections of one request get, in order: s1, s2, ..."""
    return tuple(f"s{i}" for i in range(1, count + 1))


def claims_schema(ids: Sequence[str]) -> dict[str, Any]:
    """The answer schema of a request with these section IDs."""
    claim = {
        "type": "object",
        "properties": {
            "claim": {"type": "string"},
            "citation": {"type": "string"},
            "type": {"type": "string", "enum": ["fact", "change"]},
        },
        "required": ["claim", "citation", "type"],
        "additionalProperties": False,
    }
    section = {
        "type": "object",
        "properties": {
            "id": {"type": "string", "enum": list(ids)},
            "claims": {"type": "array", "items": claim},
        },
        "required": ["id", "claims"],
        "additionalProperties": False,
    }
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "ExtractedClaims",
        "type": "object",
        "properties": {"sections": {"type": "array", "items": section}},
        "required": ["sections"],
        "additionalProperties": False,
    }


SYSTEM_PROMPT = """\
You are a claim extractor for a documentation-quality tool. You read sections of one software \
project's documentation and list, for each section, the atomic facts its prose states about the \
software.

## What a claim is

A claim is one atomic, self-contained statement of fact that the **prose** of a section makes \
about the behaviour, API or configuration of the documented software: what a function, class, \
parameter or option does, defaults, units, value ranges, allowed values, when an error is \
raised, what changed between versions.

## Rules

1. **Atomic.** One fact per claim. "retries 3 times and follows up to 3 redirects" is two claims.
2. **Self-contained.** A claim must be understandable without the section. Name the subject \
explicitly (library, class, function, parameter); no "it", "this", "the class", "the \
parameter". Use the section's location to resolve what it is about.
3. **Faithful.** State only what the prose says. Add nothing from your own knowledge of the \
software, do not generalise, and do not weaken or strengthen the statement. Keep qualifiers \
("can", "by default", "up to", "only"), negations, numbers and units exactly.
4. **Prose only.** Code blocks, signatures and tables are shown for context only. A fact that \
appears only in code, a code comment, a signature or a table is not a claim. In a parameter \
entry "- `name` (type) – text", the type in the parentheses is not a claim; a default or \
"optional" there is, and so is the text after the dash.
5. **The documented software only.** Skip statements about the documentation itself, \
tutorials, the website, tests, CI, or how the project is packaged and released. A fact about \
other software is a claim only when it says how the documented software behaves with it. Names \
that only an example defines (the reader's own functions, classes and variables, such as `foo` \
or `MyModel`) are never the subject of a claim.
6. **Type.** In a changelog or release notes, every claim is `change`, and its text names the \
version from the location: "In version 2.0, ...". Rule 1 holds there too: "adds `a()` and \
`b()`" is two claims. Elsewhere a claim is `change` if it says something was added, removed, \
renamed, replaced or deprecated in some version; otherwise `fact`.
7. **Citation.** For every claim, copy the shortest contiguous span of the section's prose that \
supports it, character for character: keep backticks, punctuation, spelling and typos ("Your \
must" stays "Your must"); fix nothing, no "...". It may be part of a sentence but must contain \
the evidence, and it comes from the prose of the claim's own section, never from a code block, \
a signature or a table.
8. **Skip** navigation and lead-ins ("see X", "for example:", "the following code"), opinions \
and marketing. An instruction that implies a fact *is* a claim: "To disable redirects, specify \
`redirect=False`" → "Passing redirect=False disables redirects."
9. No duplicates within a section.

## Input and answer

The user message names the project and gives one or more sections as \
<section id="…" location="…">. Read each section whole. Each claim belongs to the section it \
comes from. Answer every section once, in the given order, under its id; a section whose prose \
states no facts gets an empty "claims" list.

## Example (a different project)

<section id="s1" location="acme > Changelog > 2.0.0">
- `connect()` no longer takes `retries`; use `retry_policy` instead.
</section>
<section id="s2" location="acme > acme.connect > connect()">
`acme.connect(host, timeout=30)`

**Parameters:**

- `timeout` (float, default 30) – Seconds to wait for the server. Your can pass `None` to wait \
forever.
</section>

{"sections": [
  {"id": "s1", "claims": [
    {"claim": "In version 2.0.0, the retries parameter of acme.connect() was removed.", \
"citation": "`connect()` no longer takes `retries`", "type": "change"},
    {"claim": "In version 2.0.0, the retry_policy parameter of acme.connect() replaces the \
retries parameter.", "citation": "use `retry_policy` instead", "type": "change"}
  ]},
  {"id": "s2", "claims": [
    {"claim": "The default value of the timeout parameter of acme.connect() is 30.", \
"citation": "default 30", "type": "fact"},
    {"claim": "The timeout parameter of acme.connect() is given in seconds.", "citation": \
"Seconds to wait for the server", "type": "fact"},
    {"claim": "Passing None as the timeout parameter of acme.connect() makes it wait \
forever.", "citation": "Your can pass `None` to wait forever", "type": "fact"}
  ]}
]}
"""


def project_of(chunk: Chunk) -> str:
    """The breadcrumb starts with the project, which never contains '>' (config check)."""
    return chunk.breadcrumb.split(" > ", 1)[0]


def render_sections(chunks: Sequence[Chunk]) -> str:
    """The user message: the project, then each chunk whole as a section with ID and location."""
    if not chunks:
        raise ValueError("a request needs at least one chunk")
    parts = [f"Project: {project_of(chunks[0])}"]
    for sid, chunk in zip(section_ids(len(chunks)), chunks, strict=True):
        location = chunk.breadcrumb.replace('"', "&quot;")
        text = chunk.text.strip("\n")
        parts.append(f'<section id="{sid}" location="{location}">\n{text}\n</section>')
    return "\n\n".join(parts) + "\n"


def build_request(chunks: Sequence[Chunk], spec: ExtractorSpec) -> ChatRequest:
    """One request for one or more chunks of one page; they are sections s1, s2, ... in order."""
    if spec.prompt_version != PROMPT_VERSION:
        raise ValueError(
            f"extractor {spec.name}: prompt version {spec.prompt_version} is not available "
            f"(this code has version {PROMPT_VERSION})"
        )
    return ChatRequest(
        model=spec.model,
        messages=(Message("system", SYSTEM_PROMPT), Message("user", render_sections(chunks))),
        temperature=0.0,
        max_tokens=spec.max_tokens,
        response_schema=claims_schema(section_ids(len(chunks))),
        reasoning_effort=spec.reasoning_effort,
        thinking=spec.thinking,
    )
