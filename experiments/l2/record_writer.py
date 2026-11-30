"""Record the L2 question writer once on real claims, for the replay tests (no LLM in CI).

Needs FIIT_API_KEY (free local model `qwen3.8-flash-next` only). From the repo root:

    uv run python experiments/l2/record_writer.py

Writes, and refuses to overwrite:
- core/tests/tasks/fixtures/fiit-l2-writer.json   the raw FIIT answers (`RecordingProvider`)
- core/tests/tasks/fixtures/l2-writer-prompts.json the 30 ClaimPrompts that were asked
and appends every call to experiments/l2/llm-calls.jsonl.

The claims are the first candidate of the first 30 sections that `tasks.l2.sample` picks from
urllib3 run 009 (experiments/nli/runs/009-fiit-urllib3-demo/claims.json).
"""

import json
from dataclasses import asdict
from pathlib import Path

from notinspec.chunking import chunk_blocks
from notinspec.claims import JsonlCallLog, load_grounded_claims
from notinspec.inventory import build_inventory
from notinspec.runner import ModelClient
from notinspec.runner.fake import RecordingProvider
from notinspec.runner.openai_compat import FIIT, OpenAICompatProvider
from notinspec.sphinx import read_sphinx_xml
from notinspec.tasks.l2 import ClaimPrompt, WriterSkip, check_question, sample, select_claims
from notinspec.tasks.l2_writer import LlmClaimQuestionWriter

ROOT = Path(__file__).parents[2]
XML = ROOT / "core/examples/sphinx/urllib3/xml"
CLAIMS = ROOT / "experiments/nli/runs/009-fiit-urllib3-demo/claims.json"
FIXTURES = ROOT / "core/tests/tasks/fixtures"
RECORDING = FIXTURES / "fiit-l2-writer.json"
PROMPTS = FIXTURES / "l2-writer-prompts.json"
HOW_MANY = 30


def main() -> None:
    for path in (RECORDING, PROMPTS):
        if path.exists():
            raise SystemExit(f"{path} exists; delete it on purpose to re-record")
    xml = read_sphinx_xml(XML)
    chunks = tuple(c for d in xml.documents for c in chunk_blocks(d, project="urllib3"))
    inventory = build_inventory(chunks).inventory
    candidates, _ = select_claims(
        load_grounded_claims(CLAIMS), inventory, chunks, project="urllib3"
    )
    picked = [section[0] for section in sample(candidates)[:HOW_MANY]]
    prompts = []
    for c in picked:
        home = next(ch for ch in c.chunks if ch.id == c.claim.claim.chunk_id)
        prompts.append(
            ClaimPrompt(
                home.id,
                c.reference.claim,
                c.claim.claim.citation,
                home.breadcrumb,
                c.claim.premise or "",
            )
        )

    provider = RecordingProvider(OpenAICompatProvider.from_env(FIIT))
    client = ModelClient(provider, limits=FIIT.limiters())
    calls = JsonlCallLog(Path(__file__).with_name("llm-calls.jsonl"))
    writer = LlmClaimQuestionWriter(client, run_id="record-l2-writer", calls=calls)
    passed = 0
    for prompt in prompts:
        q = writer.write(prompt)
        verdict = (
            f"skip: {q.reason}"
            if isinstance(q, WriterSkip)
            else check_question(q, prompt.claim, prompt.citation, prompt.premise)
        )
        passed += verdict is None
        print(f"{'ok ' if verdict is None else verdict:28} {prompt.claim[:70]}")

    FIXTURES.mkdir(parents=True, exist_ok=True)
    provider.save(RECORDING)
    PROMPTS.write_text(
        json.dumps([asdict(p) for p in prompts], indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    print(f"{passed} of {len(prompts)} pass the checks; saved {RECORDING.name}, {PROMPTS.name}")


if __name__ == "__main__":
    main()
