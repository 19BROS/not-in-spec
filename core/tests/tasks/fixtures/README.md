# L2 writer recording

Real answers of the L2 question writer (`notinspec.tasks.l2_writer`), replayed by
`test_l2_writer.py`. The tests never call an LLM (SPEC §13).

| File | What |
|---|---|
| `l2-writer-prompts.json` | the 30 `ClaimPrompt`s that were asked |
| `fiit-l2-writer.json` | the raw answers (`RecordingProvider`), one per prompt |

- **Recorded:** 2026-12-01, `qwen3.8-flash-next` on the FIIT proxy, thinking off, temperature 0,
  writer prompt version 5.
- **Claims:** the first candidate of the first 30 sections that `tasks.l2.sample` picks from
  urllib3 run 009 (`experiments/nli/runs/009-fiit-urllib3-demo/claims.json`).
- **Result:** 25 pass `check_question`, 2 leak the answer, 3 have other right answers in the docs
  text (`other_answers`). The NLI self-check is not part of this recording; with the real model
  20 of the 25 pass it.

The writer is not deterministic, even at temperature 0, so a new recording can give other results.

## Prompt versions

Every call is in `experiments/l2/llm-calls.jsonl` (append-only), in this order:

| Calls | Prompt | Result |
|---|---|---|
| 1–20 | 1 | stopped before it was saved; 17 of 20 pass |
| 21–50 | 1 | 25 of 30 pass, but some questions have other right answers in the docs |
| 51–80 | 2 | 8 of 30: the writer sees the docs text and skips partial claims and guessable answers |
| 81–110 | 3 | 8 of 30: without the rule for guessable answers, with short skip reasons |
| 111–140 | 4 | 26 of 30: the writer lists `other_answers`, and code decides; 20 pass the NLI self-check |
| 141–170 | 5 | 25 of 30: the same rules, and the schema requires every field; 20 pass the NLI self-check. The one less is right: `is_retry()` uses allowlists "and control variables", and prompt 4 did not list them |

With more reasons to skip, the model skipped almost everything, also claims it called valid. So
the writer only lists the other answers, and `check_question` drops a question when one of them
is in the docs text and not in the claim.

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
