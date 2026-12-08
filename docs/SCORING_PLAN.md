# Docs score: plan

*Proposal of 2026-12-08, for after the live demo. [SPEC §7.1](SPEC.md#71-docs-score) is the summary; this document has the details. Every number below is a **starting value**: the backtest ([§10](#10-validation-backtest)) tunes them, and a change bumps the scoring version.*

## 1. Goal

One number per PR that people can rely on: **did this PR make the docs harder for language models to use?**

- **Fair to weak and strong models.** A weak model that goes from 30 % to 45 % and a strong one that goes from 95 % to 96 % are both judged against their own history, not against each other.
- **Aware of noise.** Models answer differently from run to run. A drop the size of a model's usual noise never fails a build.
- **Models change.** Models can be added, replaced and retired at any time without the score jumping.
- **Explainable.** The number always comes with its breakdown per model and level, and the PR comment names what drove it.

## 2. Overview

For each PR run and each calibrated model:

1. Split the project's items into groups by what the PR did to them ([§3](#3-item-groups)).
2. Compute the model's **PR effect** `e` on the touched items and its uncertainty `SE` ([§4](#4-pr-effect-per-model)).
3. Turn it into a **z-score** against the model's **calibration** ([§5](#5-calibration-and-z-score)).

Then, for the PR:

4. Combine the z-scores of all calibrated models into one `Z` and turn it into the **docs score** 0–100 ([§6](#6-one-docs-score-per-pr)).
5. Apply the **single-model guard**, decide pass / fail, update the **docs index** and the **drift checks** ([§7](#7-docs-index-over-time), [§8](#8-drift)).

## 3. Item groups

The worker already knows, per PR, which chunks changed and whether each item's reference changed ([SPEC §7](SPEC.md#7-ci-behaviour-and-repeated-runs)). Every item of the project falls into one group:

| Group | What it is | Share in a typical PR | Used how |
|---|---|---|---|
| **Untouched** | its chunk did not change: same question, same answer | ~90–95 % | **left out.** Its answers are reused, so its change is exactly 0 and would only dilute the effect. It counts in the docs index weight ([§7](#7-docs-index-over-time)). |
| **Stable in a changed chunk** | the text changed, the correct answer did not | few | **part A**, paired: after − before. The cleanest signal: same question, same answer, only the docs differ. |
| **Superseded → replacement** | the correct answer changed (a renamed parameter); the old item ends, a new one starts | few | the old item is left out; the replacement is a **new** item (part B). From the next PR on it is an ordinary stable item. |
| **New** | new content, new questions | few | **part B**: result − expectation ([§4.2](#42-expectation-for-new-items)). |
| **Removed** | the content is gone | few | **never scored**, so deleting a hard section cannot raise the score. Listed in the PR comment; a warning when a PR removes over 20 % of the project's items. |

## 4. PR effect per model

### 4.1 Item values

- Each item is asked **k = 3** times: its paraphrases first ([SPEC §6.7](SPEC.md#67-tasks-and-operators)), then template variants or repeats. Each answer is its own request (paraphrase or repeat index in the prompt hash), so reuse never merges them. At temperature 0 plain repeats are nearly identical and would hide the noise, so paraphrases matter.
- An item's value is its share of correct answers, `p ∈ {0, 1/3, 2/3, 1}`. L1 uses its partial score (path + Jaccard) instead of 0 / 1.
- **Guessing is corrected:** `p' = (p − c) / (1 − c)`, where `c` is the chance of guessing the answer: 0.5 for yes / no, 0.25 for 4 options (L0); 0 for L1–L3.

### 4.2 Expectation for new items

A new item has no "before", so it is compared with what the model usually achieves on **similar** items: the same **level** and the same **operator** (the kind of task: copy, adaptation, variation, …). Level alone is too coarse: L3 adaptation is much harder than L3 copy, so a PR that adds harder kinds of tasks would look like bad docs.

Small groups are shrunk toward the level as a whole:

```
expectation = (n · p_cell + 20 · p_level) / (n + 20)
```

- `p_cell`: the model's mean `p'` on items of this level and operator within the calibration window ([§5](#5-calibration-and-z-score)), `n` of them;
- `p_level`: the same for the whole level.

A cell with 100 items mostly keeps its own mean; a cell with 5 takes 80 % from the level. The section is not part of the expectation: a new section has no history, a section has few items, and a section's low history would hide its bad docs. After the backtest we check whether the residuals cluster by section.

### 4.3 Level weights

`w_L ∝ 1 − mean p'_L`, over all models and the calibration data of the pilot projects, normalised to sum to 1 and **frozen** in the scoring version. L3 is expected to weigh most because it is the hardest, but the data decides. The weights do not change between two PRs of the same scoring version.

### 4.4 Effect and uncertainty

For each touched item `i` (parts A and B together), with `d_i` its difference (A: `p'_after − p'_before`; B: `p'_i − expectation`):

```
e  = Σ w_L(i) · d_i  /  Σ w_L(i)
SE = sqrt( Σ w_L(i)² · σ²_L(i) )  /  Σ w_L(i)
```

`σ²_L` is the model's per-item noise variance at level `L` (between the k answers of one item, and for part B also the spread around the expectation), from the calibration. A PR with 3 touched items has a large `SE`, one with 40 items a small one.

**Example** (one model, all L3): a PR rewrites the section *Retries*. 4 stable items went from 3/4 to 1/4 correct (A: −0.50 each); 2 new adaptation items got 0/2 where the model usually gets 0.60 (B: −0.60 each); 1 item was removed (listed only); 300 untouched items are left out. `e = (4 · −0.50 + 2 · −0.60) / 6 = −0.53`.

## 5. Calibration and z-score

### 5.1 Calibration

A model's calibration on a project is its history of PR effects:

- **When a model is added** (UC3): the worker replays the project's **latest 30 main runs** with the model, from their stored inputs (no Sphinx build): the oldest is the base, then each next main run is treated as a PR against the one before (`e_t`, `SE_t`, with k answers). Reuse makes each step cost only its touched items.
- **After that**, every merged PR (its main run) adds one step. The window is the **latest 30 steps**. (EWMA with a half-life instead of a fixed window is an option for the backtest.)
- From the window: `m = median(e)`, `s = 1.4826 · MAD(e)` (robust: one odd PR does not move them), `σ²_L` and the expectation cells of [§4.2](#42-expectation-for-new-items).

30 steps give the spread within about ±15 % (`s / sqrt(2(n − 1))`), and the same rule holds for every model. A noisier model needs more answers per item, not a longer window.

### 5.2 z-score

```
z = (e − m) / sqrt(s² + SE²)
```

`z = 0` is a typical PR for this model; `z = −2` is a PR clearly worse than usual. The PR's own `SE` widens the denominator, so a PR touching few items cannot reach an extreme z.

## 6. One docs score per PR

### 6.1 Combining models

The models are not independent: a bad text change hurts all of them at once. Plain Stouffer would count the same evidence several times, so the correlation is taken into account:

```
Z = Σ z_i  /  sqrt( n + n(n − 1) · ρ̄ )
```

- `n`: calibrated models in this PR; `ρ̄`: mean pairwise correlation of their z over shared calibration steps.
- `ρ̄ = 0` gives Stouffer (independent witnesses), `ρ̄ = 1` the plain mean (all say the same).
- A model without shared history yet takes the mean `ρ̄` of the others; with no pair at all `ρ̄ = 0.5`.
- Every model weighs the same; reliability is already in each z (through `s` and `SE`).

### 6.2 Score

```
score = round( 100 · Φ(Z) )
```

`Φ` is the standard normal CDF, so the score is a **percentile among this project's typical PRs**: 50 is typical, 90 is better than 90 % of them, 3 is worse than 97 % of them. Each value reads as one sentence.

- **Fail** when `score < thresholds.fail_below_score` (default **5**, about `Z < −1.65`).
- **Single-model guard:** if any calibrated model has `z < −3.5`, the score is capped at **4**, below the default threshold. Averaging would otherwise hide a PR that breaks the docs for one model while the others improve slightly (z = −5.0, +1.0, +1.0 → Z = −1.22 → score 11, a pass). The bound is stricter than the combined one because with several models one of them is more likely to look bad by chance: at −1.65 one of 5 models would fall below in ~22 % of PRs; at −3.5 in about 0.1 % (more with real, heavier tails; the backtest says how much). A threshold set in the config below 5 lowers the cap to one less than it.
- With **fewer than 2 calibrated models** the score is shown, but the check only warns.

**Example:** z = −0.4, −2.8, −1.9, `ρ̄ = 0.5` → `Z = −5.1 / sqrt(3 + 3) = −2.08` → score 2 → fail. No model is below −3.5, so the guard did not fire.

### 6.3 What the PR comment shows

```text
✗ Docs score 2 / 100: worse than 98 % of this project's PRs (fails below 5)
  model-a  z = −2.8   L3 −0.45 · L2 −0.10 · L1 0.00 · L0 0.00   (A: 12 items, B: 3)
  model-b  z = −1.9   L3 −0.30 · L2 0.00 · L1 0.00 · L0 0.00
  model-c  calibrating (shown only)
  removed: 2 items
```

When the guard fires: `Docs score 4 / 100: capped, model-a dropped (z = −5.0), others +1.0`.

## 7. Docs index over time

A level over time for the web UI (the PR score is about one change, the index about the state). Per model:

```
r_t = share_t · e_t / p̄_{t−1}          share = touched items / all items
I_t = I_{t−1} · (1 + r_t)              I = 100 at the model's first calibrated main run
```

`p̄` is the model's weighted mean `p'` over all items. The **combined index** multiplies by the geometric mean of `(1 + r_t)` over the models calibrated at both `t − 1` and `t`. This is a **chained index**, like a price index with a changing basket: each step compares only items and models present on both sides, so new items, removed items, an added model or a replaced one never make it jump.

## 8. Drift

### 8.1 Slow drift of the docs

Many PRs that each lower the docs a little never fail the build, and the window slowly gets used to it. A CUSUM over the combined Z of merged PRs catches it:

```
C_t = min(0, C_{t−1} + Z_t + 0.5)      alert when C_t < −5, then C = 0
```

It **warns** (PR comment and Slack) and never fails the build.

### 8.2 Model drift at the provider

A provider can swap the model behind a name (Groq previews, the FIIT proxy's aliases, [SPEC §18](SPEC.md#18-open-items)). The score would then blame the docs. Nightly runs used to catch this; they are gone, so instead **every main run asks 20 fixed untouched items per calibrated model again, without reuse** (sentinel items). On unchanged docs their results should not move. When they drop significantly (`z < −3` against their own history), a Slack alert goes out and the model goes back to **calibrating** (shown only) until it is calibrated again.

## 9. Models over time

Each project and model has a state, stored append-only:

| State | In the score | When |
|---|---|---|
| `calibrating` | no, shown only | added to `models.pr`, or after model drift |
| `active` | yes | the calibration has its 30 steps |
| `retired` | no | removed from `models.pr`, or the provider withdrew it (a normal state, [SPEC §8](SPEC.md#8-models)) |

- The score is relative to each model's own history, so **adding, removing or replacing models does not shift its meaning**. What changes is its **sensitivity**: strong models near 100 % have less to lose and detect smaller drops less often. The run page shows the smallest drop this set of models would detect.
- A **new version** of a model (qwen3.8 → qwen3.9) is a new model with its own calibration. Running both for a few PRs is recommended: it gives `ρ̄` and shows the new one behaves.
- Each score stores the models, their versions and states, and the scoring version. Old scores are never recomputed.

## 10. Validation (backtest)

Before the score can fail a build, it runs on history:

- **False alarms:** the latest ~30 merged PRs of the pilot projects (urllib3, trio, hydra-zen) and of the demo repo. Most real PRs do not break the docs, so the fail rate is the false-alarm rate. Target: under 5 %.
- **Detection:** synthetic bad PRs on the same projects: remove an example, drop a unit from a parameter's description, rename a parameter in the docs only, turn a parameter list into a table. Target: most of them fail; we report how many.
- The backtest tunes the starting values ([§11](#11-starting-values)) and checks the residuals of [§4.2](#42-expectation-for-new-items) by section.
- Until the backtest is done, the score is shown and only warns.

## 11. Starting values

| Parameter | Value | Where |
|---|---|---|
| answers per item `k` | 3 | §4.1 |
| shrinkage of the expectation | 20 | §4.2 |
| calibration window | 30 steps (main runs) | §5.1 |
| fail threshold | score < 5 (`thresholds.fail_below_score`) | §6.2 |
| single-model guard | z < −3.5 → cap 4 | §6.2 |
| `ρ̄` without shared history | 0.5 | §6.1 |
| calibrated models for a hard fail | 2 | §6.2 |
| warning on removed items | > 20 % of the items | §3 |
| CUSUM | k = 0.5, h = 5 | §8.1 |
| sentinel items | 20 per model and main run, alert at z < −3 | §8.2 |

All but the fail threshold live on our service, versioned as the **scoring version** (like the generator version), and stored with each score. The fail threshold is in the project's config.

## 12. Implementation

All logic in `core` ([AGENTS.md](../AGENTS.md)):

1. **`notinspec.scoring`**: pure functions over numbers: item values, expectation, PR effect and `SE`, calibration statistics, z, combination, score, guard, docs index, CUSUM. Unit tests on fixed inputs with known results; no LLM, no DB.
2. **Repeated answers**: k answers per item in the executor, with the repeat in the prompt hash.
3. **DB** (`notinspec.db`, migration): `model_state`, `score_point` (run × model: e, SE, z, counts of A / B / removed), `run_score` (run: Z, score, guard, models, scoring version); all append-only. Calibration statistics are derived from `score_point`.
4. **Worker**: the scoring step after the evaluation of a PR run and of a main run; the calibration job of a new model (replay of stored main runs); sentinel items on main runs; Slack alerts.
5. **Verdict and PR comment**: `verdict` from the score and the findings; the comment of [§6.3](#63-what-the-pr-comment-shows). A `score` field in `GET /api/runs/{run_id}` is a change of the upload API contract ([SPEC §11.1](SPEC.md#111-upload-api)).
6. **Web**: the score with its breakdown on the run page, the docs index chart per model and combined, model states.
7. **Backtest** in `experiments/` ([§10](#10-validation-backtest)), before the score may fail builds.

Still in the code from the nightly runs: the `nightly` value of `run.trigger` and the worker's empty `nightly_runs` job. They go in a follow-up PR.

## 13. Open questions

- Fail threshold: score < 5, or stricter, < 2?
- Single-model guard: fail at z < −3.5, or only warn until we see how often it fires?
- Shrinkage constant 20: keep, or tune in the backtest?
- May removing many items ever affect the score, or only warn?
- Calibrated models for a hard fail: 2 or 3?
- Calibration length for a new model: 30 main runs, or 15 and the rest while it runs?
- Replacing a model version: a required overlap of N PRs, or optional?
- Who may change `models.pr`: anyone in a PR of the project, or only our team?
- Model drift: back to `calibrating` on its own (proposed), or only a Slack alert and a person decides?
- k = 3 answers per item on every PR: does it fit Groq's limits and the PR budget?
