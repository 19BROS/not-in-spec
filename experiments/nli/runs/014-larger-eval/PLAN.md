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
