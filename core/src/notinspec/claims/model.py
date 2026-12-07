"""What the claim extractor produces (SPEC §6.4 step 1), before any grounding."""

from dataclasses import dataclass
from typing import Literal

type ClaimType = Literal["fact", "change"]

# why a chunk yielded no claims from one extractor; decided by code, never by a model
type ExtractionCause = Literal[
    "malformed-output",  # not JSON, or not the claims schema
    "truncated",  # the answer was cut off (finish reason `length`) before it was valid JSON
    "refusal",  # the model declined
    "provider-error",  # no answer after the client's retries; after `claims.extract.ERRORS_TO_STOP`
    # such requests in a row the provider counts as down: the rest is not asked, a later run goes on
    "model-unavailable",  # the model is gone; the rest of this extractor's chunks are not asked
    "quota-exhausted",  # the budget ran out; the rest is not asked, a later run continues
    "timed-out",  # no answer in time, also after the retry; after `claims.extract.TIMEOUTS_TO_STOP`
    # such chunks in a row the server counts as stuck: the rest is not asked, a later run continues
]

# bump when the prompt text or the answer schema change; parsing rules have their own version
# (`claims.parse.PARSER_VERSION`). 2: a system message, several chunks per request, rules from
# the audit of runs 009 and 010 (`claims.prompt`)
PROMPT_VERSION = 2


@dataclass(frozen=True)
class ExtractorSpec:
    """One extractor = one model + one prompt version. `name` is what claims record."""

    name: str
    model: str
    prompt_version: int = PROMPT_VERSION
    max_tokens: int | None = None  # None = the provider's default; part of the prompt hash
    # None = the provider's default; part of the prompt hash and of the reuse key
    reasoning_effort: str | None = None
    # False turns a reasoning model's thinking off (`enable_thinking`); None = the default.
    # Part of the prompt hash and of the reuse key
    thinking: bool | None = None


# SPEC §6.4: two extractors with different models behind the FIIT LiteLLM proxy (SPEC §8): qwen, a
# free local model, and GPT-6 Luna (`gpt-6-luna-fiit`, paid, through OpenRouter; measured ~$0.125 /
# $0.50 per million tokens; team decision 2026-12-07). Luna replaced Claude Haiku 5.5 (team decision
# 2026-12-03): from 2026-12-06 every Anthropic model on the proxy answers HTTP 400 "credit balance
# is too low", the proxy's Anthropic account has no credit, so one extractor failed every hosted run
# (#164, #186). Haiku had replaced gemma, the second local model: on run 009 72 % of gemma's kept
# claims had a near-duplicate from qwen in the same chunk (Groq: 44 %), so it added little, and it
# runs on a shared llama.cpp server (queue up to 85 s, ~90 tokens/s, loops when thinking). qwen is a
# reasoning model. Measured 2026-11-21 on `Retry` (the urllib3 chunk Groq cut off at 2048 tokens):
# with thinking off qwen gave 54 claims (21 s of generation) and gemma 57 (62 s); with thinking on
# qwen gave 61 claims in 7.4k tokens, and gemma never finished: it thought 5.5k tokens for one claim
# on a trivial chunk, 16k with effort "low". Haiku has no `thinking` setting (its thinking is off by
# default; `enable_thinking` is for vLLM and llama.cpp).
# Completion limit, not a thinking budget (thinking is off). Run 011: the longest of ~820 answers
# had 6.4k tokens (qwen, 3 chunks), and two gemma answers looped on one unfinished claim until
# the 16384 then in use, ~3 min of gemma each. 8192 halves what a loop costs; a request cut off
# there is asked again chunk by chunk (`claims.extract`).
FIIT_MAX_TOKENS = 8192
# Requests in flight per FIIT extractor (`claims.extract`); both extractors run at once, each on
# its own server. Measured with qwen and gemma, before Haiku (Anthropic's API, not a shared
# server) replaced gemma; not measured with Haiku. Run 011 (hydra-zen, 30 sampled chunks, 16
# requests per extractor): with 1 / 2 / 4 workers qwen (vLLM) finished in 28 / 18 / 15 s, gemma
# (llama.cpp) in 99 / 89 / 86 s. gemma generates one answer at a time (~95 tokens/s), so it set
# the time and more workers only queued on its server, which the team shares; 2 gives most of
# qwen's gain.
FIIT_WORKERS = 2
QWEN_EXTRACTOR = ExtractorSpec(
    "qwen3.8-flash-next", "qwen3.8-flash-next", max_tokens=FIIT_MAX_TOKENS, thinking=False
)
HAIKU_EXTRACTOR = ExtractorSpec(
    "claude-haiku-5.5-fiit", "claude-haiku-5.5-fiit", max_tokens=FIIT_MAX_TOKENS
)
# the second local model, no longer a default; the recordings of runs 009-011 are its
GEMMA_EXTRACTOR = ExtractorSpec(
    "gemma4-26b-a4b-hpc", "gemma4-26b-a4b-hpc", max_tokens=FIIT_MAX_TOKENS, thinking=False
)
# Luna is a reasoning model; its default effort used ~0.7k reasoning tokens of 1.1k on a nox
# request (2026-12-07: 12 chunks, 63 claims, qwen 75, no failed chunk). The completion limit
# counts the reasoning tokens too.
LUNA_EXTRACTOR = ExtractorSpec("gpt-6-luna-fiit", "gpt-6-luna-fiit", max_tokens=FIIT_MAX_TOKENS)
DEFAULT_EXTRACTORS = (QWEN_EXTRACTOR, LUNA_EXTRACTOR)

# The extractors on Groq until 2026-11-21, kept for `--provider groq` and its recordings.
# gpt-oss-20b is a reasoning model: with Groq's default completion limit it often ran out
# before the JSON (`json_validate_failed`, "max completion tokens reached"; 4 of 11 recorded
# chunks), with 8192 the same chunk passed (1632 of 1877 completion tokens were reasoning).
# With Groq's default effort ("medium") it used ~3.5k tokens per chunk, so the urllib3 demo
# pages would not fit one day's 200k tokens; "low" took 2.6k instead of 5.8k tokens on
# User Guide > Using Timeouts (739 vs 4086 reasoning tokens). qwen runs at Groq's default
# completion limit (2048): our free tier allows qwen only 1000 output tokens per minute, and
# Groq rejects a request it expects to answer with more ("Request too large").
GROQ_EXTRACTORS = (
    ExtractorSpec("qwen/qwen3.8-27b", "qwen/qwen3.8-27b"),
    ExtractorSpec(
        "openai/gpt-oss-20b", "openai/gpt-oss-20b", max_tokens=8192, reasoning_effort="low"
    ),
)

# the settings of a model when only its ID is given (`--extractor MODEL`)
KNOWN_EXTRACTORS: dict[str, ExtractorSpec] = {
    s.model: s
    for s in (
        *DEFAULT_EXTRACTORS,
        HAIKU_EXTRACTOR,
        GEMMA_EXTRACTOR,
        *GROQ_EXTRACTORS,
        ExtractorSpec("openai/gpt-oss-120b", "openai/gpt-oss-120b", max_tokens=8192),
    )
}


def extractor_for(model: str) -> ExtractorSpec:
    """The extractor for a model ID from the config or the command line."""
    return KNOWN_EXTRACTORS.get(model) or ExtractorSpec(model, model)


@dataclass(frozen=True)
class RawClaim:
    """One claim as the model returned it, after validation; not bound to a chunk yet."""

    local_id: str  # "c1" from the answer
    text: str
    citation: str  # exactly as returned; the citation check (grounding) normalizes it
    type: ClaimType


@dataclass(frozen=True)
class ExtractedClaim:
    chunk_id: str
    extractor: str  # ExtractorSpec.name
    local_id: str
    text: str
    citation: str
    type: ClaimType
    # the LLM call that produced the claim, (run_id, prompt_hash) = its `LlmCall`; a reused
    # claim keeps the values of the original call
    run_id: str
    prompt_hash: str
    model: str  # exact model ID that answered, as the provider reported it


@dataclass(frozen=True)
class ExtractionFailure:
    chunk_id: str
    extractor: str
    cause: ExtractionCause
    detail: str


@dataclass(frozen=True)
class ExtractionProblem:
    """A single claim of an otherwise valid answer that was skipped, and why."""

    chunk_id: str
    extractor: str
    detail: str


@dataclass(frozen=True)
class ExtractionResult:
    extractor: ExtractorSpec
    claims: tuple[ExtractedClaim, ...]  # chunk order, then answer order
    failures: tuple[ExtractionFailure, ...]
    problems: tuple[ExtractionProblem, ...]
    asked: int  # chunks sent to the model in this run (a chunk asked twice counts once)
    reused: int  # chunks whose claims came from the store
    without_prose: int  # chunks skipped because they have no prose (nothing to claim)
    stopped: ExtractionCause | None = None  # set when the run stopped early
    requests: int = 0  # requests sent; one carries several chunks (`claims.extract`)
