# L2 writer recording

Real answers of the L2 question writer (`notinspec.tasks.l2_writer`), replayed by
`test_l2_writer.py`. The tests never call an LLM (SPEC §13).

| File | What |
|---|---|
| `l2-writer-prompts.json` | the 30 `ClaimPrompt`s that were asked |
| `fiit-l2-writer.json` | the raw answers (`RecordingProvider`), one per prompt |

- **Recorded:** 2026-11-30, `qwen3.8-flash-next` on the FIIT proxy, thinking off, temperature 0,
  writer prompt version 1.
- **Claims:** the first candidate of the first 30 sections that `tasks.l2.sample` picks from
  urllib3 run 009 (`experiments/nli/runs/009-fiit-urllib3-demo/claims.json`).
- **Result:** 25 pass `check_question`, 2 leak the answer, 3 are skipped by the writer. The NLI
  self-check is not part of this recording.

The writer is not deterministic, even at temperature 0: in an earlier run that stopped after 20
answers, it skipped a claim that passes here. Every call of both runs is in
`experiments/l2/llm-calls.jsonl` (append-only).

## Re-record

Needed when the writer's prompt, schema or model changes: the prompt hash changes, and the
replay fails with "no recording". Delete both files on purpose, then run from the repo root with
`FIIT_API_KEY` set:

```sh
uv run python experiments/l2/record_writer.py
```

The proxy allows 20 requests a minute, so the script waits about a minute after 20 answers with
no output. It saves only at the end: do not stop it. Then update the expected results in
`test_l2_writer.py` and this file.
