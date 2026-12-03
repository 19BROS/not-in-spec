# Run 013: jev vs DeBERTa wanli per NLI task, and their combinations (plan, 2026-12-03)

Written and committed **before** any new data was scored. The decision rules below are fixed
here; the summary reports against them and marks everything else as exploratory.

The team chose `jev` (OpenRouter through the FIIT proxy, run 012) for NLI. Run 012 measured only
grounding. This run asks, per task where `core` uses NLI today, whether `jev`, DeBERTa wanli
(pinned, local; on the faculty T4 later) or a combination should do it.

| Task | Code | What it needs |
|---|---|---|
| A grounding | `claims/pipeline.py` | entailment (claim follows from the NLI premise) |
| B K2 | `crosscheck/k2.py` | contradiction claim ↔ signature fact, either direction |
| C K5a | `crosscheck/k5a.py` | contradiction both directions; duplicates (merge) |
| D L2 writer self-check | `tasks/l2.py:_self_check` | entailment (Q + writer's answer ⇒ claim) |
| E L2 evaluation | `tasks/l2_eval.py` | 3 classes: correct / wrong / unclear |
| F fallback, speed | `nli/local.py`, 19BROS/NLI-inference | DeBERTa fp16 on GPU = fp32 labels; throughput |

## Setup

- DeBERTa wanli at the pinned revision on the user's RTX 3050 Laptop (4 GB), fp16 unless said
  otherwise, same truncation as `TransformersNli` (premise cut, never the hypothesis).
- `jev`: `jev-openrouter` via `POST /v1/decisions`, the run 012 V0 `choice` question, 8 parallel
  requests, a cost cap of 2 $. Every response is appended to `responses-jev.jsonl` (append-only,
  also the cache: a pair is never asked twice except on purpose for the repeat).
- Data: urllib3 run 009 (claims, K2 facts, K5a pairs), the 223 human-labelled grounding pairs,
  the 719 reference pairs of NLI-inference (taken from run 012's responses), and new L2 items:
  questions by the production writer (FIIT `qwen3.8-flash-next`), answers by FIIT
  `gemma4-26b-a4b-hpc` and `qwen3.8-flash-next` (thinking off) in modes `none` and `gold`.
  No Groq key on this machine, and the FIIT local models are free. qwen also wrote the
  questions, so its answers are reported separately too.
- Labels (B, C, D, E) by Claude, **blind**: label sheets show only the texts (claim, fact,
  question, answer), never a model's decision, and are labelled before scoring is looked at.
  For B and C the sheet is the union of pairs any model flags, in random order. A sample can be
  checked by the user; agreement is reported.

## Critical review of the first draft of the rules (what changed and why)

1. **Selection on the same data.** The 223 grounding pairs chose DeBERTa (runs 001–007) and
   run 012 looked at its test half. Several combinations tried on them would overfit. → One
   primary combination (AND) is fixed here; the rest is exploratory. `predicate` thresholds are
   chosen on run 012's dev half and reported on test only.
2. **"≥ 5 fewer and p < 0.05" was inconsistent.** AND can only drop claims jev keeps, so all
   discordant pairs go one way and an exact McNemar needs ≥ 6 of them for p < 0.05. → p < 0.05
   alone, plus a cap on correct claims lost.
3. **K2 rule on 2 true findings is too thin.** Real true findings in run 009: 2. → Add
   synthetic contradictions with known answers; real pairs measure false findings.
4. **K5a cascade measured against jev is circular.** → Recall is measured on synthetic
   contradictions with known answers, not on "what jev finds".
5. **Percentages on tiny counts.** → Counts n/N everywhere; a rule on a rate needs N ≥ 30.
6. **D and E are coupled.** The self-check keeps a question only if the evaluator's own model
   accepts the writer's answer. If D and E use different models, questions pass the check and
   then the right answer is graded `unclear`. → D follows E unless D is clearly worse (below).
7. **Accuracy hides which error is costly.** In E, grading a wrong or empty answer `correct`
   inflates a model's score; grading a right one `unclear` only defers it to the judge. In D a
   false pass freezes a bad reference. → Asymmetric secondary conditions.
8. **Pinning is not a quality question.** jev can win on accuracy and still change under the
   same name. → E has an operational condition (repeatability, version recorded).
9. **LLM labels for an LLM.** Claude's labels may agree more with jev than a human's would. →
   Blind sheets, and a user-checked sample whose agreement is reported; if the user's labels
   disagree with Claude's on ≥ 10 % of the sample, conclusions of B–E are marked provisional.
10. **One project.** urllib3 only (second project deferred by the user). Every conclusion is
    provisional until then; this run does not change that.
11. **Ties.** No significant difference → the simpler or pinned option: grounding stays jev
    (team decision), the other tasks stay with what `core` uses today (DeBERTa).

## Decision rules

Exact two-sided McNemar on paired decisions, α = 0.05. "Repeat": 100 pairs per task asked
again; a conclusion that flips on the repeat is reported as not robust.

- **A grounding.** Primary: jev alone vs **jev AND DeBERTa** (kept only if both say
  entailment) on the 223 human pairs. Adopt AND iff wrong claims kept drop with p < 0.05 **and**
  correct claims lost ≤ 2 of 94. Exploratory: jev unless DeBERTa says contradiction; `predicate`
  thresholds (dev → test).
- **B K2.** Primary: on synthetic contradictions (a signature fact changed so that a claim that
  states it now contradicts it) the recall of a finding, and on real run 009 pairs the number of
  false findings (Claude's labels). jev replaces DeBERTa iff recall ≥ DeBERTa's, both known true
  findings (`is_connection_dropped`, `connect_timeout`) are found, and false findings ≤ 2 ×
  DeBERTa's. Rationale: a K2 finding is reviewed anyway (confidence `low`), so a missed finding
  costs more than a false one, but not without limit.
- **C K5a.** Primary: (1) both-way contradiction recall on synthetic contradictions (one claim
  of a confirmed duplicate pair changed: number, negation); (2) false both-way contradictions on
  the real pairs; (3) duplicate decisions on pairs where the models disagree (labels). jev
  replaces DeBERTa iff (1) ≥ DeBERTa and (2) ≤ DeBERTa + 2. **Cascade** (DeBERTa flags a
  contradiction in at least one direction → only then ask jev): adopt iff that flag covers ≥ 95 %
  of the synthetic contradictions jev catches, N ≥ 30.
- **D self-check.** Errors on labelled pairs (all disagreements + 40 random agreements), a
  false pass counted twice. D uses the model E chooses, unless that model has ≥ 2× the weighted
  errors of the other on D; then the coupling is reported as a problem to solve, not hidden.
- **E L2 evaluation.** Primary: 3-class accuracy against labels, McNemar on right/wrong per
  answer. jev evaluates L2 iff accuracy ≥ DeBERTa + 5 points with p < 0.05 **and** its false
  `correct` (a wrong or unclear answer graded correct) ≤ DeBERTa's **and** ≤ 1 % of the repeat
  changes label. Otherwise DeBERTa (pinned). If fewer than 15 answers are labelled `wrong`, the
  wrong class is reported as underpowered.
- **F fallback.** DeBERTa fp16 on GPU is a valid fallback iff on the 719 + 223 pairs the labels
  equal fp32 except near ties (top two within 0.05 in fp32) and every probability is within
  0.05 (the NLI-inference parity rule). Speed on the 3050 is reported, not judged (the T4
  differs). jev at 8 parallel requests: throughput and HTTP 429s, reported.

## Not in this run

A stronger local NLI model (user undecided; 4 GB VRAM limits it to ~1.5B parameters, and the
encoders that fit were tested in runs 001–007). The perturbation "not in the documentation"
check (not implemented). A second project.
