# Run 014: a much larger evaluation of the three weak points of run 013, and stronger local NLI (plan, 2026-12-03)

Written and committed **before** any new data was scored. Run 013 left three decisions on thin
data: K2 (4 true contradictions in the docs), the L2 self-check (144 pairs, 48 questions) and the
L2 evaluation (192 answers, 48 questions). The user asked for a much larger dataset, and to
consider a stronger local NLI model now that a GPU (the faculty T4, possibly a share) is there.

## Data

- Projects: run 011's claims of **all of urllib3** (3 382 kept, 404 sections with kept claims),
  **all of hydra-zen** (2 419, 193) and the **trio** sample (323, 38). Run 013 used urllib3 run
  009 (3 pages, 853 kept). Chunk IDs match the current chunker (checked).
- **D, E:** core's `generate_l2` per project with the production writer (FIIT qwen, thinking
  off), one item per section, at most 150 per project. Answers by FIIT gemma and qwen, modes
  `none` and `gold`, core's executor messages. Expected: ~200–300 items, ~600–900 self-check
  pairs, ~800–1 200 answers.
- **B:** core's K2 on all three projects; synthetic contradictions as in run 013 (claim states
  the fact's value, the value changed by code) on all three.
- Labels by Claude, blind, with run 013's definitions (copied into each label file); sheets show
  only texts; labels committed before the scores they judge are looked at. The user does not
  check a sample (decided 2026-12-03).

## Models

- DeBERTa wanli (pinned), fp16 on the RTX 3050 Laptop; jev (run 012 V0 `choice`).
- **Stronger local candidates**, only after the user approves their download:
  `sileod/deberta-v3-large-tasksource-nli` (same size as wanli, trained on many more NLI-like
  tasks) and `microsoft/deberta-v2-xxlarge-mnli` (1.5 B parameters, ~3.5× wanli). Both 3-class,
  so they fit every task where DeBERTa is used. Scored on the same sets, and on the 223 human
  grounding pairs. Binary fact-checkers (MiniCheck, HHEM) and the zero-shot 2-class models are
  out: K2 and L2 need `contradiction`.

## Decision rules

Exact two-sided McNemar on paired decisions, α = 0.05; counts n/N everywhere. Ties → what
`core` uses (DeBERTa) for D and E; for K2 the user's decision (b) of 2026-12-03 is the baseline
to beat or keep.

- **B K2.** Compared: DeBERTa NLI; **jev NLI + the code check** for a prose class narrower than
  the signature (run 013's prototype, unchanged, written as a function before scoring);
  candidates. Truth: every real pair any model or the code check flags (labelled), synthetic
  contradictions. jev + code is confirmed iff it finds ≥ the real true contradictions DeBERTa
  finds, its synthetic recall ≥ DeBERTa's − 1, and its false flags ≤ DeBERTa's. Otherwise K2's
  NLI stays on DeBERTa (the code check is kept either way if it finds a true one).
- **D self-check.** False pass counts twice. D follows E unless E's model has ≥ 2× the other's
  weighted errors. Reported per project.
- **E L2 evaluation.** jev evaluates L2 iff accuracy ≥ DeBERTa + 5 points with p < 0.05, its
  false `correct` ≤ DeBERTa's, and ≤ 1 % of a 200-answer repeat changes. Otherwise DeBERTa.
  Reported per project, answering model and mode; questions cluster answers, so the item-level
  bootstrap 95 % interval of the accuracy difference is reported too (secondary).
- **Stronger local model.** A candidate replaces DeBERTa wanli as the local model iff, on the
  primary metric of at least one of A (grounding, wrong kept at ≤ 2 more correct lost), D or E it
  is better with p < 0.05, it is not worse with p < 0.05 on any of A, B (synthetic recall,
  false flags), D, E, and fp16 on the RTX 3050 does ≥ 30 pairs/s (a margin for a shared T4; the
  extractors need 2–8). The same candidate against jev is reported, not ruled on.

## Not in this run

K5a and grounding with jev (settled in run 013 with clear margins), the perturbation check (not
implemented), a second labelled grounding set.

## Amendment 1 (2026-12-03, before any D or E label or score): where NLI does not fit

The user approved downloading both candidates, and asked to reconsider for which purposes NLI
does not fit at all, and to use only jev there. Written before D and E were labelled or scored
(B was already scored; nothing below changes B's rule or its outcome).

A 3-class NLI cross-encoder answers one question: does a short text P entail, contradict or say
neither about a short text H. It was trained on everyday English (MNLI and similar) and sees 512
tokens. A task can use it only if (1) the task's question is that question, (2) its texts fit the
window, (3) its typical errors do not turn into findings or verdicts. Per task:

| Task | (1) the question is NLI? | (2) fits? | (3) measured errors | Decision |
|---|---|---|---|---|
| A grounding | yes (does the premise support the claim) | yes, the premise is cut to ±1 sentence (SPEC §6.1) | wrong kept 36 vs jev 14 (run 013) | jev; local model only as a fallback if it passes the bar below |
| B K2 | no: type logic between prose and code (`HTTPConnection` is a `BaseHTTPConnection`, `TLSVersion` is an `IntEnum`), facts rendered from code | yes | false flags 112 vs jev + code 24 (this run) | **jev + code only, no local fallback** |
| C K5a | partly: "cannot both be true" between two claims of one section; list items and before/after pairs are not contradictions, which NLI does not know | yes | false both-way 20 vs 6 (run 013) | **jev only, no local fallback** |
| D L2 self-check | yes (does the claim follow from Q + A) | yes | 22 vs 14 weighted (run 013) | by the rule of D (below) |
| E L2 evaluation | **no**: a grade of an answer against a reference. A wrong answer gives another value, which usually does not contradict the claim's words; an answer that adds to the claim is `neutral` but correct. Run 013: 13–15 of 31 wrong answers came out `unclear` with **both** models, a limit of NLI itself | yes | 78 % vs 80 % (run 013) | **new variant `jev-grade`**: jev asked the grading question itself, not NLI |

**`jev-grade` (E).** `/v1/decisions`, one `choice` question. Input: `Question:\n<question>\n\n
Answer:\n<answer>\n\nReference claim:\n<claim>`. Instructions and choices are the labelling
definition of E, word for word (fixed in `common.py` `JevGrade` before scoring): correct = it
gives the claim's fact; wrong = it gives a different or incompatible answer; unclear = no real
answer (refusal, docs do not say, evasive, incomplete or not judgeable from the claim). Scored on
this run's E labels and, as a second set, on run 013's 192 labelled answers (labels committed
there before).

**Rules added.**

- **E:** `jev-grade` replaces NLI for L2 evaluation iff its accuracy is higher than the better of
  DeBERTa and jev (NLI) with McNemar p < 0.05, its false `correct` is ≤ that model's, and ≤ 1 %
  of a 200-answer repeat changes. Otherwise E is ruled as before. Caveat kept in the summary:
  labels by an LLM with the same definition, so `jev-grade` may agree with them more than a human
  would.
- **D:** unchanged ("follows E unless E's model has ≥ 2× the other's weighted errors"); when E
  goes to `jev-grade`, E's model for this rule is jev (NLI framing, D is an NLI question).
- **Local fallback bar.** Where jev is the primary model, a local model may stand in when jev is
  unavailable only if, on that task's labelled set, its errors that reach a user (A: wrong kept;
  D: weighted errors; E: errors) are ≤ 1.5× jev's and it loses ≤ 5 % more of the true ones (A:
  correct kept; E: accuracy points). B and C have no local fallback (above). A task without a
  valid fallback does not run when jev is unavailable, and the run records that it did not; a
  silently worse result is not an option.
- **Stronger local candidates** are ruled only on A, D and E (the tasks where a local model can
  still have a role); B is scored and reported, not ruled. The rest of their rule is unchanged.
- **Exploratory, not ruled:** jev grounding with the whole section as the premise (no 512-token
  limit) on the 223 human pairs, against the ±1-sentence premise. If it is clearly better, that is
  a reason the premise rule was made for the local model and could change; a decision would need
  its own run.

## Amendment 2 (2026-12-03, after E was scored): E uses jev-grade confirmed by jev NLI

Decided by the user after seeing the results (not a rule fixed in advance). L2 evaluation: jev is
asked the grading question (`jev-grade`). A `correct` grade stands only if jev NLI (premise Q + A,
hypothesis the claim) also says entailment; otherwise the answer is `unclear` and goes to the LLM
judge. `wrong` and `unclear` grades stand as they are. Measured: 847/1000 with 2 false `correct` (this
run), 162/192 with 1 false `correct` on run 013's answers, which were not used to design it.
D (self-check) follows E's model: jev.
