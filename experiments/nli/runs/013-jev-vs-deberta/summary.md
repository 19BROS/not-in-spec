# Run 013: jev vs DeBERTa wanli per NLI task, and their combinations (2026-12-03)

The team chose `jev` for NLI; run 012 measured it only on grounding. This run measures it on every
task where `core` uses NLI, against DeBERTa wanli (pinned, on a GPU), with decision rules written
and committed before the data ([PLAN.md](PLAN.md), commit "plan and decision rules, before any
data"). Labels were made blind and committed before E and the synthetic sets were scored.

## Result

| Task | Rule (PLAN.md) | Outcome | Use |
|---|---|---|---|
| A grounding | AND only if wrong kept drop with p < 0.05 and ≤ 2 correct lost | AND: −2 wrong, −2 correct, p = 0.50 | **jev alone** |
| B K2 | jev only if synthetic recall ≥, both known true findings, false ≤ 2× | synthetic 33/33 vs 32/33, false flags 6 vs 10, but jev **misses `is_connection_dropped`** | **DeBERTa** |
| C K5a | jev only if synthetic both-way recall ≥ and false both-way ≤ DeBERTa + 2 | 131/143 vs 89/143; false 6 vs 20 | **jev** |
| C cascade | DeBERTa one-way flag covers ≥ 95 % of jev's synthetic contradictions | 123/131 (94 %) | not adopted |
| D L2 self-check | follows E unless E's model has ≥ 2× the weighted errors | 22 (DeBERTa) vs 14 (jev), not 2× | **follows E: DeBERTa** |
| E L2 evaluation | jev only if ≥ +5 points with p < 0.05, false `correct` ≤, repeat ≤ 1 % | 80 % vs 78 %, p = 0.55 | **DeBERTa (pinned)** |
| F fallback | fp16 = fp32 labels except near ties, probabilities within 0.05 | 1 of 942 differs (a near tie), max 0.006 | **DeBERTa fp16 on GPU is a valid fallback** |

So: **jev for grounding and K5a; DeBERTa for K2, the L2 self-check and L2 evaluation, and as the
fallback for all of them.** After the run, the user decided that K2's one real error is its own
kind of finding, found by code (see B); with that check, K2's NLI part moves to jev too. Every row is provisional: one project (urllib3), labels by Claude
(not checked by a human yet), small truth sets for B and E.

## Setup

- DeBERTa wanli at the pinned revision, fp16 on an RTX 3050 Laptop (4 GB), batch 32, same
  truncation as `TransformersNli`. jev (`jev-openrouter`, answered as `typesafe/jev-1.14-20261014`)
  through `/v1/decisions` with run 012's V0 `choice` question, 8 parallel requests.
- Core's own code made the pairs: `check_claims_against_signatures` (K2), `check_claims_within_chunks`
  (K5a), `generate_l2` with the production writer (D), `comprehension_items` messages and
  `tasks.l2.premise` (E). Only the NLI model differed.
- Data: urllib3 run 009 (853 kept claims; K2 462 pairs, K5a 1 385 pairs, both directions), the 223
  human pairs of runs 006/007 (A), the 719 reference pairs of 19BROS/NLI-inference (F).
- L2 (D, E): 48 items written by FIIT `qwen3.8-flash-next` (thinking off, 445 candidates skipped
  by the writer's text checks); 144 self-check pairs (question + paraphrases). Answers by FIIT
  `gemma4-26b-a4b-hpc` and `qwen3.8-flash-next` (thinking off), modes `none` and `gold`, core's
  executor messages: 192 answers.
- Synthetic sets, built by code from the texts only (no model chose them):
  - K2: 36 pairs whose claim states the fact's value; the fact's value changed (type swapped,
    number changed, seconds → milliseconds). 33 labelled real contradictions.
  - K5a: 223 pairs of near-duplicate claims (word Jaccard ≥ 0.5), claim b changed by a number or a
    negation. 143 labelled real contradictions (a changed condition, type or garbled text is not).
- Labels (`labels/*.json`, sheets beside them): D 144 (strict RTE), E 192 (correct / wrong /
  unclear), K2 24 (every pair any model flagged), K5a 176 (every pair any model calls a
  contradiction in at least one direction, or where the models' relations differ), synthetic 36 +
  223.
- jev: 4 812 requests, 0.076 $, no HTTP 429 or other error, median 0.45 s, p95 0.72 s per request
  at 8 parallel (≈ 18 pairs/s, estimated from latency, not measured as wall time). Repeat of 100
  pairs per task: 0 changed labels on K2, K5a and D, 1 on E.

## A grounding (`a_grounding.py`, no new jev calls)

| | correct kept (of 94) | wrong kept (of 129) | own section / other section |
|---|---|---|---|
| DeBERTa (fp16 GPU) | 87 | 36 | 13 / 23 |
| **jev** | 86 | **14** | 4 / 10 |
| jev AND DeBERTa (primary) | 84 | 12 | 3 / 9 |
| jev unless DeBERTa says contradiction | 86 | 14 | 4 / 10 |
| jev OR DeBERTa | 89 | 38 | 14 / 24 |

AND drops 2 more wrong claims and 2 correct ones (p = 0.50): not worth a second model in the
grounding path. DeBERTa on the GPU keeps 36 wrong claims, run 012's CPU numbers 35: one near tie.

Exploratory (run 012's `predicate` answers, threshold chosen on dev with 2 × wrong kept + correct
lost): ≥ 0.95, on test 37/47 correct and **0/63 wrong** kept, against V0 `choice` 44/47 and 6/63.
Adding DeBERTa (AND) changes V0 by 1 correct and 1 wrong claim, and the predicate rule not at all. Identifier swaps (E3, 67): jev keeps 1, DeBERTa 8.

## B K2 (`bc_cross.py`)

| | flagged pairs (of 462) | true / borderline / false | findings | `is_connection_dropped` | `connect_timeout` | synthetic |
|---|---|---|---|---|---|---|
| DeBERTa | 14 | 3 / 1 / 10 | 9 | found | found | 32/33 |
| jev | 11 | 2 / 3 / 6 | 7 | **missed** | found | 33/33 |

The rule fails on the one real error in the docs (#42): the prose says `HTTPConnection`, the
parameter entry `BaseHTTPConnection`. jev says neutral both ways (contradiction 0.29 and 0.33);
DeBERTa says contradiction from claim to fact (0.95, 0.98). jev's answer is defensible as type
logic (an `HTTPConnection` is a `BaseHTTPConnection`), but finding that mismatch is what K2 is
for. jev's flags are differently wrong: `ssl_minimum_version` "use `ssl.TLSVersion`" vs `int`
(4 pairs; `TLSVersion` is an `IntEnum`), `redirect=False` vs `int`.

**Decision after the run (user, 2026-12-03): option (b).** A claim that names a narrower or
different class than the signature is a problem in the docs, but its own kind of finding, found
by code, not by NLI. Then the NLI part of K2 can use jev (fewer false flags, 33/33 synthetic)
without losing this case. A prototype on the same 462 pairs (a sentence that states the
parameter's class: "is a X object", "is of class X", "accepts a X", compared with the
signature's type names) flags 4 of the 8 pairs that state a class: both `is_connection_dropped`
claims, `history` "each list item … of class RequestHistory" vs `tuple` (the borderline case),
and one pair where K2's prefilter set a parameter claim against the return type (`Self`), which
a check on the parameter's own type would not make. Not in `core` yet.

## C K5a (`bc_cross.py`)

| | both-way contradictions (false) | one way or more | relation right (of 176 labelled) | synthetic both-way (of 143) | synthetic one way or more |
|---|---|---|---|---|---|
| DeBERTa | 20 (20) | 70 | 88 | 89 | 129 |
| **jev** | 6 (6) | 22 | **120** | **131** | 141 |

None of the both-way contradictions is an error in the docs. Of jev's 6, 3 are contradictions
between the texts made by extraction (an extractor lost "previously" or a version condition:
"urllib3 handles certificate verification" vs "can now rely on Python's"); of DeBERTa's 20, 1 is.
The other 19 are list items and before/after pairs, as run 009 found.

Cascade: DeBERTa's one-way flag would have sent 123 of jev's 131 synthetic contradictions to jev
(94 %, rule 95 %). jev on all K5a pairs of urllib3 costs about 0.04 $ (2 770 requests), so the
cascade saves little anyway.

## D L2 self-check (`de_l2.py`)

| | false pass (×2) | false fail | weighted | questions kept (all wordings pass) |
|---|---|---|---|---|
| DeBERTa | 4 | 14 | 22 | 36/48 |
| jev | 3 | 8 | 14 | 36/48 |
| gold | | | | 38/48 |

jev right where DeBERTa is wrong 9 ×, the reverse 2 × (p = 0.065). Not 2×, so D follows E.

## E L2 evaluation (`de_l2.py`)

Gold: 142 correct, 31 wrong, 19 unclear.

| | accuracy | false `correct` | correct → unclear | wrong → unclear | wrong → wrong | none / gold mode |
|---|---|---|---|---|---|---|
| DeBERTa | 150/192 (78 %) | 2 | 21 | 13 | 18 | 67/96, 83/96 |
| jev | 153/192 (80 %) | 1 | 19 | 15 | 16 | 67/96, 86/96 |

jev right where DeBERTa is wrong 7 ×, the reverse 4 × (p = 0.55). The two make the same kind of
error: a right answer that says more or less than the claim ("returns a tuple of two strings")
and a wrong answer that does not contradict the claim's words ("a different reason") both come
out `unclear`. That is a limit of NLI against the claim, not of either model; the LLM judge for
`unclear` (SPEC §6.10) is the step that would fix it. Per answering model: gemma 74 vs 75, qwen
76 vs 78 (qwen also wrote the questions).

## F fallback and speed (`f_parity.py`)

- fp16 vs fp32 on the GPU, 942 pairs: 1 label differs (a near tie), max probability difference
  0.006, mean 0.00014. Passes the NLI-inference parity rule. GPU fp32 vs the CPU fp32 labels of
  run 012: 4 differ.
- RTX 3050 Laptop: fp16 118 pairs/s (batch 8), 134 (batch 32); fp32 51 / 44; peak 3.5 GB. A T4
  differs (more tensor throughput, possibly a shared slice), so this is only an order of
  magnitude: far above the extractors' 2–8 pairs/s.

## Caveats

- **Labels by Claude.** Blind to model outputs, but an LLM; it may agree more with jev than a
  human would. PLAN.md asks for a user-checked sample; until then B–E are provisional. E's
  "correct vs unclear" line (how much a right answer may add or leave out) is the most
  judgement-heavy.
- One project, urllib3. E has 48 questions × 4 answers, so answers are not independent.
- K2 has 4 true contradictions among the real pairs; its decision rests on one of them.
- `responses-jev.jsonl` has 11 broken lines: two processes appended to it at once. Their pairs
  were scored in memory and later runs re-asked them; from then on each task has its own log
  (`responses-jev-<task>.jsonl`). `out/l2-answers.jsonl` lost one line the same way (two threads);
  it was dropped and the answer asked again. The raw answer log `llm-calls-answers.jsonl` is
  complete.
- Not measured: a stronger local NLI model (left open by the user), `predicate` repeatability, jev
  wall-time throughput at more than 8 parallel requests and OpenRouter's limits.

## Files

`PLAN.md` (rules), `common.py`, `f_parity.py`, `a_grounding.py`, `bc_cross.py`, `gen_l2.py`,
`de_l2.py`, `sheets.py`, `analyze.py`; `labels/` (sheets and labels); `out/` (scores per task and
model, findings, synthetic sets, L2 items and answers, printed tables); `responses-jev*.jsonl`
(every jev response, append-only); `llm-calls.jsonl` (L2 writer), `llm-calls-answers.jsonl` (L2
answers).
