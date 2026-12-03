# Run 017: L2 evaluation (E) as `noul` questions with the labelling definition (2026-12-03)

Run 014's amendment 2 (A2) grades an L2 answer with two jev requests: `jev-grade` (one `choice` with
E's labelling definition) and, for `correct`, jev NLI (premise Q + A, hypothesis the claim) as a
check. Runs 015 and 016 found that a `noul` with the annotation guideline as true/false criteria
beats a 3-way `choice` on grounding and gives soft probabilities. Does the same help E, with one
request per answer instead of two?

## Setup (`run.py`, `analyze.py`, `analysis.txt`)

- `jev-openrouter` (answered as `typesafe/jev-1.14-20261014`) through `/v1/systemone`. State
  `{question, answer, claim}`, two `noul` questions whose criteria are E's labelling definition and
  its conventions (`014-larger-eval/labels/e.json` `_meta`): `gives_fact` ("does the answer give the
  claim's fact?") and `contradicts` ("does it give a different or incompatible answer?").
- **G**: `gives_fact ≥ 0.7` → `correct`; else `contradicts ≥ 0.7` → `wrong`; else `unclear`.
- Data: run 014's 1 000 labelled answers and run 013's 192 (held out in 014). Labels by Claude,
  blind, as in those runs. Repeat: the same 200 answers as run 014's repeat.
- The rule, committed with `run.py` before any request: G replaces A2 iff on the 1 000 answers its
  accuracy ≥ A2 − 1 point and false `correct` ≤ A2 + 2, on the 192 false `correct` ≤ A2 + 1, and the
  repeat changes ≤ 1 % of grades.
- 1 392 requests, 0.036 $, no errors, median 0.42 s, p95 0.66 s per request (8 parallel).

## Results

| | 1 000: accuracy | false `correct` | correct lost | wrong → wrong (of 229) | 192: accuracy | false `correct` |
|---|---|---|---|---|---|---|
| DeBERTa wanli (NLI) | 72.6 % | 15 | 121 | 98 | 78.1 % | 2 |
| jev NLI | 74.7 % | 6 | 99 | 93 | 79.7 % | 1 |
| jev-grade | 91.7 % | 24 | 18 | 216 | 90.1 % | 8 |
| **A2** (jev-grade, `correct` confirmed by jev NLI) | **84.7 %** | **2** | 101 | 216 | **84.4 %** | **1** |
| G 0.5 | 86.0 % | 13 | 38 | 153 | 87.0 % | 6 |
| **G 0.7** | 81.1 % | 5 | 54 | 108 | 86.5 % | 4 |
| G 0.9 | 69.5 % | 0 | 127 | 55 | 79.2 % | 0 |

G 0.7 against A2: right only G 75, only A2 111 (p = 0.010) on the 1 000; 17 vs 13 (p = 0.58) on the
192. Repeat: 5/200 G grades changed (2.5 %), probabilities moved by at most 0.11.

**Rule: A2 stays.** G fails all four conditions.

1. **`contradicts` is too cautious.** G finds 108 of 229 wrong answers against 216 for jev-grade's
   `choice`. A `noul` "is it incompatible?" sends a wrong value to `unclear`, the same failure as NLI.
   The 3-way grading `choice` is the better question for `wrong`.
2. **`gives_fact` is a good check for `correct`.** Exploratory, designed after seeing the table
   above (not ruled): jev-grade with `correct` confirmed by `gives_fact ≥ 0.7` instead of jev NLI
   (A3) gets 89.1 % with 3 false `correct` on the 1 000 (A2: 84.7 %, 2) and 88.0 % with 4 on the 192
   (A2: 84.4 %, 1). It loses fewer correct answers (56 vs 101). Both questions fit one `/v1/systemone`
   request, so A3 could cost one request per answer instead of A2's two; that was not measured
   (jev-grade here came from run 014's `/v1/decisions` requests).
3. **The repeat is worse than for a `choice`** (2.5 % vs jev-grade's 1 %), as in run 015.

## For the core

E as in run 014's amendment 2. Build the grade so the confirmation question can be swapped: A3 (one
request with the `choice` and `gives_fact`) is the candidate to test once the core path exists,
on these same labels.
