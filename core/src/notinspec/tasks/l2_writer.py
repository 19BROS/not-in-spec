"""The L2 question writer: an LLM turns one grounded claim into one open question (design §3).

It runs on the FIIT proxy (`qwen3.8-flash-next`, thinking off) through `ModelClient`. Every call
goes to the call log (role `task-writer`), answer or not. The code checks in `tasks.l2` decide
whether a question is used; this module only asks and parses.
"""

import json
from dataclasses import asdict
from datetime import UTC, datetime
from typing import Any

from notinspec.claims import CallLog, LlmCall
from notinspec.runner import ModelClient
from notinspec.runner.fence import strip_code_fence
from notinspec.runner.provider import ChatRequest, Message, ProviderError
from notinspec.tasks.l2 import ClaimPrompt, ClaimQuestion, WriterSkip

# bump when the prompt text or the answer schema change; part of the prompt hash
L2_WRITER_PROMPT_VERSION = 1
L2_WRITER_MODEL = "qwen3.8-flash-next"
ROLE = "task-writer"  # SPEC §8 LLM roles

SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "question": {"type": "string"},
        "answer": {"type": "string"},
        "paraphrases": {
            "type": "array",
            "items": {"type": "string"},
            "minItems": 2,
            "maxItems": 2,
        },
        "skip": {"type": "string"},
    },
    "additionalProperties": False,
}

SYSTEM = f"""You write quiz questions about software documentation.
Prompt version {L2_WRITER_PROMPT_VERSION}.

You get one claim taken from the documentation, the sentence it was cited from, and where in
the documentation it is. Write ONE open question whose correct answer is that claim.

Rules:
- The question must be answerable from the claim alone, and ask for one fact of it.
- "answer" is the shortest phrase COPIED WORD FOR WORD from the claim that answers the question.
- The question must NOT contain the answer phrase, and must not quote the cited sentence.
- Name the class, function or parameter the claim is about, so the question is unambiguous.
- Give two "paraphrases": the same question in other words, also without the answer phrase.
- If the claim holds no single checkable fact, return only {{"skip": "<why>"}}.

Answer with JSON only: {{"question": ..., "answer": ..., "paraphrases": [..., ...]}}."""


class LlmClaimQuestionWriter:
    def __init__(
        self, client: ModelClient, *, run_id: str, calls: CallLog, model: str = L2_WRITER_MODEL
    ) -> None:
        self.client = client
        self.run_id = run_id
        self.calls = calls
        self.model = model
        self.name = f"llm-{model}-v{L2_WRITER_PROMPT_VERSION}"

    @staticmethod
    def request(prompt: ClaimPrompt, model: str = L2_WRITER_MODEL) -> ChatRequest:
        user = (
            f"Where: {prompt.breadcrumb}\nCited sentence: {prompt.citation}\nClaim: {prompt.claim}"
        )
        return ChatRequest(
            model=model,
            messages=(Message("system", SYSTEM), Message("user", user)),
            temperature=0.0,
            response_schema=SCHEMA,
            thinking=False,
        )

    def write(self, prompt: ClaimPrompt) -> ClaimQuestion | WriterSkip:
        request = self.request(prompt, self.model)
        try:
            completion = self.client.ask(self.run_id, request)
        except ProviderError as e:
            self._log(prompt, request, None, f"{type(e).__name__}: {e}")
            return WriterSkip("provider-error")
        self._log(prompt, request, completion.raw, None)
        if completion.refusal:
            return WriterSkip("refusal")
        return parse_question(completion.content)

    def _log(
        self,
        prompt: ClaimPrompt,
        request: ChatRequest,
        response: dict[str, Any] | None,
        error: str | None,
    ) -> None:
        self.calls.append(
            LlmCall(
                run_id=self.run_id,
                role=ROLE,
                extractor=self.name,
                chunk_id=prompt.chunk_id,
                model=request.model,
                prompt_hash=request.prompt_hash(),
                request=asdict(request),
                response=response,
                error=error,
                time=datetime.now(UTC).isoformat(),
            )
        )


def parse_question(content: str | None) -> ClaimQuestion | WriterSkip:
    """The writer's JSON answer, or `malformed-output` when it is not the schema."""
    try:
        data = json.loads(strip_code_fence(content or ""))
    except json.JSONDecodeError:
        return WriterSkip("malformed-output")
    if not isinstance(data, dict):
        return WriterSkip("malformed-output")
    if isinstance(data.get("skip"), str) and data["skip"].strip() and "question" not in data:
        return WriterSkip(data["skip"].strip())
    question, answer, paraphrases = (data.get(k) for k in ("question", "answer", "paraphrases"))
    if not (
        isinstance(question, str)
        and isinstance(answer, str)
        and isinstance(paraphrases, list)
        and len(paraphrases) == 2
        and all(isinstance(p, str) for p in paraphrases)
    ):
        return WriterSkip("malformed-output")
    return ClaimQuestion(question.strip(), answer.strip(), tuple(p.strip() for p in paraphrases))
