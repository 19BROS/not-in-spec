# Run 011-fiit-batching

- note: prompt v2, several chunks of one page per request, both extractors at once and NLI while they run (#35, SCRUM-37), on **all of hydra-zen and all of urllib3**, plus a 40-chunk sample of trio as the project nothing was tuned on; not human-labelled
- date: 2026-11-28, final pass 23:12–23:49 UTC (hydra-zen 15.7 min, urllib3 18.7 min, trio sample 2.2 min); two tuning passes before it (below)
- docs: Sphinx XML in `core/examples/sphinx/` — hydra-zen v0.17.2 (236 chunks, 229 with prose), urllib3 (481 chunks, 430 with prose; run 009 had 81 of them), trio (`--sample-chunks 40` of 673)
- commands: `notinspec claims run --config core/examples/sphinx/<project>/notinspec.yaml --out <fresh folder> --run-id fiit-<project>-011` (provider `fiit`, default extractors, `--workers` default 2); trio with `--sample-chunks 40` and the NLI on 3 threads (`OMP_NUM_THREADS=3`)
- replay without the proxy: copy a `claims-store.jsonl` into a fresh output folder and point `--out` at it (trio: also `--sample-chunks 40`). Checked: every answer is reused, nothing is asked.
- extractors: `qwen3.8-flash-next` and `gemma4-26b-a4b-hpc`, max tokens 16384, thinking off, **prompt v2**, claims parser v3, at most 2 000 chunk tokens and 4 chunks per request, 2 requests in flight per extractor. Only these two free models were called (checked in `llm-calls.jsonl`).
- NLI: `MoritzLaurer/DeBERTa-v3-large-mnli-fever-anli-ling-wanli` @ `b3546ea6b034`, fp32, argmax; grounding v2, premise `cited±1-in-block+lead-in`, windows v1, chunker v3 (as in run 010)
- git: `824e9ad` on `core/claims-batching`; Windows laptop, Python 3.12.10, torch 2.15 on 6 threads
- files: `<project>/claims.json`, `<project>/claims-store.jsonl`; scripts `summarize.py` (the tables below), `compare.py` (claims per chunk against an older run, by request size), `pairs.py` (exact NLI pairs of a run, from its store), `singles.py` (the batching control). The raw `llm-calls.jsonl` (2.6 + 3.0 MB) are not committed.

## Time

| | chunks | requests (qwen / gemma) | qwen done | gemma done | whole run (extraction + NLI) |
|---|---|---|---|---|---|
| run 010, hydra-zen, v1 | 229 | 229 / 229 | | | 56 min (30 extraction, then 26 NLI) |
| run 009, urllib3, v1 | 81 | 81 / 81 | | | 27 min |
| **011 hydra-zen** | 229 | 90 / 90 | 5.3 min | 15.6 min | **15.7 min** |
| **011 urllib3** | 430 | 116 / 116 | 6.0 min | 18.6 min | **18.7 min** |
| **011 trio, sample 40** | 40 | 13 / 13 | 0.7 min | 2.2 min | **2.2 min** |

- **gemma sets the time.** It generates one answer at a time at ~95 tokens/s (llama.cpp on the HPC node), so its time follows the number of claims, not of requests: 14.7 chunks/min on hydra-zen, 23 on urllib3, 18.5 on the trio sample. qwen (vLLM) did 43–71 chunks/min.
- **NLI no longer adds time on this laptop:** it runs while the extractors wait and was done when gemma's last answer came (2 453 pairs on hydra-zen, 3 111 on urllib3, 331 on the trio sample).
- Prefix cache: the proxy reported 37–63 % of prompt tokens as cached (the system message), which v1's single user message could not use.
- In tuning pass B, two gemma answers on urllib3 (one request of 4 chunks, one single chunk, both about `urllib3.request()`) looped until the 16 384-token limit, repeating the same unfinished claim. The chunks were asked again alone and answered; each loop cost gemma ~3 min. Not seen in the final pass. The longest answer that did not loop had 6 359 tokens, so after this run the FIIT completion limit went to **8 192** (`FIIT_MAX_TOKENS`): a loop costs half as much, and a request cut off there is asked again chunk by chunk.

### Workers (requests in flight per extractor)

30 sampled hydra-zen chunks, extraction only, 16 requests per extractor (this was before the 4-chunk limit):

| workers | qwen done | gemma done | whole |
|---|---|---|---|
| 1 | 28 s | 99 s | 102 s |
| 2 | 18 s | 89 s | 91 s |
| 4 | 15 s | 86 s | 88 s |

More workers only queue on gemma's server, which the team shares; `FIIT_WORKERS = 2`.

### Throughput for the demo (SCRUM-61)

Measured here: extraction 14.7–23 chunks/min (gemma), qwen alone 43–71. NLI pairs per prose chunk (exact, from the stores, `pairs.py`): hydra-zen 10.7, urllib3 7.2, trio sample 8.3; with qwen alone 6.3, 4.5 and 5.0 (about 40 % fewer). NLI on this laptop: 2 351 pairs in 739 s with 6 threads (3.2 pairs/s), 843 s with 3 threads (2.8 pairs/s), model load included.

On the VM the NLI is the limit: **0.88 pairs/s** in the worker (3 CPU, measured 2026-11-18, SPEC §6.4), i.e. 8–12 s per chunk, **5–7 chunks/min**, slower than gemma; with qwen alone **8–12 chunks/min**, still slower than qwen's extraction. Projection for a demo run on the VM, NLI while extracting (qwen alone in brackets):

| claims budget | chunks (docs like hydra-zen, 10.7 / 6.3 pairs per chunk) | (like trio, 8.3 / 5.0) | (like urllib3, 7.2 / 4.5) |
|---|---|---|---|
| 5 min | ~25 (~40) | ~30 (~50) | ~35 (~60) |
| 10 min | ~50 (~85) | ~65 (~105) | ~75 (~115) |
| 15 min | ~75 (~125) | ~95 (~160) | ~110 (~175) |

Not measured on the VM itself: the 0.88 pairs/s is the VM bench, the rest is this laptop. With a 40-chunk sample the trio run took 2.2 min here; on the VM its 331 pairs would take ~6 min, 201 with qwen alone ~4 min.

## Extraction

| project | extractor | claims | requests | chunks failed | claims skipped |
|---|---|---|---|---|---|
| hydra-zen | qwen3.8-flash-next | 1508 | 90 | 0 | 0 |
| hydra-zen | gemma4-26b-a4b-hpc | 1227 | 90 | 0 | 0 |
| urllib3 | qwen3.8-flash-next | 1929 | 116 | 0 | 0 |
| urllib3 | gemma4-26b-a4b-hpc | 1600 | 116 | 0 | 0 |
| trio sample | qwen3.8-flash-next | 205 | 13 | 0 | 0 |
| trio sample | gemma4-26b-a4b-hpc | 158 | 13 | 0 | 0 |

Every answer ended with `stop`; the longest had 6 171 completion tokens (qwen, urllib3).

## Grounding

| project | extractor | kept | citation_not_found | not_checkable | nli_neutral | nli_contradiction | id_missing |
|---|---|---|---|---|---|---|---|
| hydra-zen | qwen3.8-flash-next | 1349 (89 %) | 37 | 55 | 59 | 3 | 5 |
| hydra-zen | gemma4-26b-a4b-hpc | 1070 (87 %) | 11 | 74 | 53 | 2 | 17 |
| urllib3 | qwen3.8-flash-next | 1848 (96 %) | 8 | 15 | 37 | 5 | 16 |
| urllib3 | gemma4-26b-a4b-hpc | 1534 (96 %) | 9 | 18 | 23 | 7 | 9 |
| trio sample | qwen3.8-flash-next | 181 (88 %) | 2 | 2 | 15 | 4 | 1 |
| trio sample | gemma4-26b-a4b-hpc | 142 (90 %) | 6 | 1 | 5 | 3 | 1 |

hydra-zen by page type (kept / claims; run 010 in brackets):

| pages | qwen | gemma |
|---|---|---|
| API reference | 90 % of 862 (91 % of 842) | 88 % of 751 (87 % of 745) |
| changelog | 95 % of 369 (92 % of 483) | 95 % of 269 (95 % of 396) |
| tutorials | 75 % of 107 (87 % of 215) | 64 % of 85 (84 % of 129) |
| explanation | 84 % of 81 (79 % of 105) | 83 % of 53 (91 % of 78) |
| how-to | 89 % of 46 (89 % of 88) | 65 % of 48 (92 % of 51) |

28 of qwen's 37 `citation_not_found` on hydra-zen are the known list pattern of run 010 (a lead-in quoted with one list item, "…of the following types:\n\n- `complex`"); in tutorials and how-tos gemma quotes example code more often than in run 010 (`not_checkable`), which drops the claim as designed.

## Prompt v2 against v1 (`tmp/prompts/audit.py`)

| | hydra-zen run 010 (v1) | hydra-zen 011 | urllib3 run 009 (v1, 81 chunks) | urllib3 011, the same 81 chunks |
|---|---|---|---|---|
| claims (kept) | 3216 (2883, 90 %) | 2735 (2419, 88 %) | 891 (853, 96 %) | 695 (652, 94 %) |
| kept changelog claims typed `fact` without a version word | 262 | 49 | 7 | 5 |
| kept claims about the docs, tutorial, examples (regex) | 88 | 6 | 3 | 1 |
| kept claims whose citation is only a field's name and type | 93 | 34 | 89 | 0 |
| kept claims naming an example's own objects (`foo`, `DNN`, …) | 6 | 3 | 0 | 0 |
| kept claims without a named subject | 44 | 23 | 11 | 3 |
| `id_missing` (qwen + gemma) | 41 | 22 | 1 | 10 |
| chunks where one extractor gave nothing and the other something | 16 | 15 | 4 | 4 |

- Changelog: 605 kept changelog claims, 55 typed `fact` (run 010: 820 and 326). The CI and release section of 0.17.0 ("Release & Supply-Chain Hardening") gives qwen no claims now and gemma 6 (run 010: 9 and 8): gemma follows rule 5 only partly.
- On urllib3's 81 chunks the 196 fewer claims are the 89 type-only field claims, plus fewer claims from batched requests (below).
- The empty-answer pattern of run 010 (gemma `[]`, qwen 1–7 facts): 15 chunks (run 010: 16), 2 of them now the other way round. Only 1 of them is one of run 010's 16, and all 15 were in requests of 2–4 chunks, so here it is mostly a batching effect: a model leaves a section of a request empty.

## Tuning passes (same day, not kept as files)

**Pass A** (prompt draft, up to 16 chunks per request) and a **control** that asked the same 197 hydra-zen chunks one per request with the same prompt. Claims per chunk, batched / alone:

| request size | qwen | gemma |
|---|---|---|
| 2–4 chunks | 0.98 | 0.91 |
| 5–8 chunks | 0.85 | 1.06 |
| 9–16 chunks | 0.83 | 0.72 |

The time hardly changed for gemma: 14.4 min for all 229 chunks batched (pass A) vs 14.7 min for the 197 alone; qwen 3.6 vs 9.4 min (qwen pays per request, gemma per token). So at most **4 chunks per request** (`MAX_SECTIONS`).

**Pass B** (4 chunks, the draft's autosummary rule: "the last part of a location may be the short name of the part before it … never `acme.Client.Client`"): gemma's `id_missing` went from 32 (run 010) to 79, nearly all doubled names (`hydra_zen.launch.launch` 23×, `hydra_zen.instantiate.instantiate` 16×). On 6 hydra-zen pages (31 chunks), gemma wrote a doubled name in 66 of 230 claims with that rule, 43 of 232 with a positive wording, and 2 of 240 without any such rule. The rule is out (#64 stays a grounding item). The same test showed slightly fewer code citations with "the citation comes from prose, never from a code block, a signature or a table" (27 `not_checkable` and 0 not found vs 31 and 1), which is in. Pass B also showed changelog claims merging facts ("adds `a()` and `b()`"); rule 6 now repeats rule 1.

## What this means

- The whole of hydra-zen or urllib3 takes 16–19 min on the FIIT proxy, against ~1 h before. On the VM the NLI (0.88 pairs/s) is slower than extraction: a whole project of this size is ~45–60 min there, so the demo needs the sample, about **5 chunks per minute of claims budget** with both extractors.
- Prompt v2 does what the audit asked: changelog claims are `change` with a version, claims about the docs and type-only claims are nearly gone, kept rates stay at 88–96 %.
- Batching costs some claims; at 4 chunks per request 2–9 %. Recall is not measured against labels (#52).
- **The live demo runs qwen alone** (decided 2026-11-29, for the demo only; SPEC §6.4 keeps two extractors): about 40 % fewer NLI pairs, so ~1.7× the chunks in the same time, about **8 chunks per minute of claims budget** on the VM (docs like hydra-zen; 10–12 on docs like trio or urllib3). The sample size is set in the demo profile (SCRUM-61).
