# Run 012: FIIT proxy decision models as NLI (2026-12-02)

Can the "decision" models on the FIIT LiteLLM proxy replace the NLI cross-encoder (DeBERTa-v3-large wanli, SPEC §6.4), whose CPU speed on the VM (0.88 pairs/s) is the claims bottleneck?

- `decision-local`: `strands_decider/elephant-1-decision-Q8_0`, local on FIIT, no cost in the proxy's model info.
- `jev-openrouter`: `openrouter/~typesafe/jev-latest` (answered as `typesafe/jev-1.14-20261014`), paid through the team key.

Neither answers `/v1/chat/completions`. Both answer LiteLLM's `POST /v1/decisions`: `{"model", "input", "questions": [{"type": "choice", "instructions", "choices": [{"value": ...}]}]}`, and return the chosen value with a probability per choice. Other question types: `predicate`, `score`, `box`.

## Setup

- One request per pair. `input` = `Premise:\n<premise>\n\nHypothesis:\n<claim>`, one `choice` question with entailment / neutral / contradiction (`run.py`, one prompt, not tuned).
- **Human set:** 223 pairs with human labels (`labels-human.csv` 180 pairs from their own section, `labels-human-cross.csv` 43 from another section), with the local-block premise the core uses. DeBERTa's labels are from run 007. This sample was used to choose DeBERTa, so it favours DeBERTa if anything.
- **Reference set:** the 719 pairs of `19BROS/NLI-inference` (`nli_server/data/reference.json`, DeBERTa fp32 scores from our test fixtures). It has no gold labels, so only agreement with DeBERTa is measured.
- **Repeat:** the first 40 human pairs were asked again at the end.
- 4 parallel requests. Cost is taken from `x-litellm-response-cost`, with a hard cap of 1 $ per model. Raw answers are in `responses-*.jsonl`.

## Results (`analyze.py`)

| | DeBERTa wanli (today) | decision-local | jev-openrouter |
|---|---|---|---|
| Human set, 3-way accuracy | 166/223 (74 %) | **181/223 (81 %)**, McNemar p = 0.011 | **187/223 (84 %)**, p = 0.0008 |
| Correct claims kept (gold entailment) | 87/94 | 88/94 | 86/94 |
| Wrong claims kept | 35/129 | 24/129 (p = 0.035) | **14/129** (p < 0.0001) |
| … own section / other section | 12 / 23 | 12 / 12 | 4 / 10 |
| Contradiction recall, precision | 25/27, 25/37 | 25/27, 25/36 | 25/27, 25/39 |
| Same label as DeBERTa (719 pairs) | – | 668/717 (93 %) | 665/719 (92 %) |
| Same answer when asked again (40) | yes | **40/40, identical probabilities** | 39/40, a probability moved by 0.15 |
| Probabilities | soft | soft (no answer ≥ 0.999) | hard (380/982 answers ≥ 0.999) |
| Latency per pair, median / p95 | – | 0.42 / 0.51 s | 0.31 / 0.45 s |
| Throughput, 4 parallel requests | 0.88 pairs/s (VM CPU) | 4.5 pairs/s, two HTTP 429 (max parallel requests of the deployment) | 12.4 pairs/s |
| Cost of 982 pairs | 0 | 0 | 0.016 $ |

The long premise (3 376 characters, over 512 tokens for DeBERTa) was labelled entailment by all three.

## Caveats

- One docs project (urllib3), 223 human labels, one prompt. Check again on another project before switching.
- The decision models are not pinned. FIIT (`decision-local`) or OpenRouter (`jev-latest`) can change the model behind the name. The response names the model, so it could be recorded with each decision, but nothing stops a change.
- `decision-local` shares one FIIT server with other users, and its deployment limits parallel requests (HTTP 429 at 4). Its speed during the demo is unknown.
- `jev` is paid. AGENTS.md allows only the free local FIIT models without a team decision. It sends the docs text to OpenRouter. Its endpoint is an alpha API at OpenRouter.

## Beyond NLI (`beyond.py`, `analyze_beyond.py`)

What can they do that the cross-encoder cannot? DeBERTa was rerun locally (fp32, CPU, the pinned revision) on the same new pairs (`beyond-deberta.jsonl`). `decision-local` had 21 of 485 requests fail with HTTP 429 ("all max_parallel_requests slots in use") even after 5 attempts. The counts below leave those requests out.

| | DeBERTa | decision-local | jev-openrouter |
|---|---|---|---|
| **E1** whole section as premise: accuracy, correct kept, wrong kept | 66 %, 89/94, **58/129** (81 of 223 premises cut at 512 tokens) | 77 %, 87/92, 32/127 | 78 %, 90/94, 27/129 |
| … the same with the local block (part 1) | 75 %, 85/92, 34/128 | 81 %, 86/92, 23/128 | 84 %, 84/92, 13/128 |
| … other-section claims kept (of 43): section / local block | 32 / 23 | 16 / 11 | 17 / 9 |
| **E1b** all 6 sections (~2.7k tokens), 180 own-section claims: accuracy, wrong kept | – (would be cut at 512) | 79 %, 17/80; median **6.0 s**/request | 79 %, 16/88; median 0.34 s |
| … own section only, same claims | – | 80 %, 17/87 | 82 %, 11/88 |
| **E2** all claims of a section in one request (6 requests, 180 claims) | – (one pair per input) | same label as one by one 117/119; **~1.4 s per claim** (55 s for 38), 2 of 6 requests 429 | same label 171/180, accuracy 78 %; **0.2–0.4 s per request of 21–38 claims** |
| **E3** correct claim with a changed number (11) / version (17) / identifier (39, a sibling from the same section): still entailment | 0 / 0 / **8** | 0 / 0 / 5 | 0 / 0 / **2** |
| **E4** 9 sample pairs in Slovak (translated by Claude) | 9/9 | 9/9 | 9/9 |
| Cost of part 2 | 0 | 0 | 0.035 $ |

- **Longer premises:** both models suffer far less than DeBERTa (wrong kept +9 and +14 against +24). On a whole section they are about as good as DeBERTa on the local block, without the 512-token cut and without the premise rule. The local block is still the best premise for all three. With all 6 sections (2.7k tokens) they lose little compared with the own section.
- **Many claims per request** works on both and gives the same labels. Only jev gets faster with it (~100 claims/s). decision-local answers the questions one after another (~1.4 s each), so it saves no time.
- **Numbers and versions** were never missed by any of the three; these perturbations are easy (a doubled number, 2.8.0 → 2.9.0). **Identifier swaps** with a sibling name from the same section (which the core's identifier check cannot catch, because the name is in the section) fooled DeBERTa 8×, decision-local 5×, jev 2×.
- **Slovak:** all three got 9/9. Too few and too easy pairs to tell them apart.
- **Not measured:** the other question types: `score` (graded, e.g. L2 answers instead of the LLM judge), `predicate` (yes/no filters, e.g. "is this claim about the software, not the docs"), `box`.

## Against the LLM speed (run 011)

The claim extractors set the pace: 14.7–23 chunks/min with gemma and 7.2–10.7 pairs per chunk, i.e. **1.8–4.1 pairs/s**; qwen alone 43–71 chunks/min with 4.5–6.3 pairs, **3.2–7.5 pairs/s**. NLI only has to keep up with that.

- jev with the local block, one pair per request (part 1: 84 %, wrong kept 14/129): 12.4 pairs/s with 4 parallel requests, median 0.31 s per pair, so ~3 pairs/s per parallel request. 3–4 parallel requests keep it ahead of both extractors; no batching and no whole-section premise needed. Cost about 0.016 $ per 1 000 pairs.
- decision-local with the local block: 4.5 pairs/s with 4 parallel requests and some HTTP 429. That keeps up with gemma, not with qwen alone at its fastest.
- Not measured: more than 4 parallel requests, OpenRouter's rate limits, and either model while the extractors load the same proxy.

## Prompt variants for jev (`prompts.py`, `analyze_prompts.py`)

The 223 human pairs (local block) split in half, stratified by gold label and own / other section: `dev` (113) to choose, `test` (110) to check, plus the 67 E3 pairs. 2 030 requests, 0.042 $, no errors. Kept = entailment, or predicate probability ≥ the threshold.

| variant | dev: correct kept / wrong kept | test: correct kept / wrong kept | E3 identifier swaps kept (of 39) |
|---|---|---|---|
| V0 as in part 1 | 42/47, 8/66 | 44/47, 6/63 | 1 |
| V0 again | 42/47, 8/66 | 44/47, 6/63 | 2 |
| V1 a description for each choice | 40/47, 8/66 | 44/47, 6/63 | 1 |
| V2 strict instructions (only the premise; names, numbers, versions must match) | 42/47, 7/66 | 44/47, 7/63 | 1 |
| V3 `predicate` ("does the premise support it?"), ≥ 0.5 | 44/47, 8/66 | 44/47, 10/63 | 4 |
| V4 four invented examples in `input` | 43/47, 8/66 | 44/47, 4/63 | 5 |
| V5 V1 + V2 | 39/47, 8/66 | 44/47, 7/63 | 1 |
| V3 predicate ≥ 0.7 | 42/47, 7/66 | 44/47, 4/63 | 1 |
| V3 predicate ≥ 0.9 | 35/47, 2/66 | 39/47, 2/63 | 1 |
| V3 predicate ≥ 0.95 | 32/47, 0/66 | 37/47, 0/63 | 1 |

- No wording beats V0: every difference is 1–4 pairs, McNemar p ≥ 0.12. The best on dev (V3 at 0.5) is the worst on test; V4, the best on test, misses the most identifier swaps. V0 run twice changed 1 of 290 decisions.
- `predicate` is the one useful change: its probability is soft (no answer ≥ 0.999, against ~37 % for `choice`), so a threshold trades correct claims for wrong ones. ≥ 0.7 keeps as many correct claims as V0 with a few fewer wrong; ≥ 0.95 kept no wrong claim in either half and dropped about a quarter of the correct ones. The threshold was looked at on test too, so these rows are not a clean held-out result.
- Not measured: whether `predicate` is as repeatable as `choice`.
