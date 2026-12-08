# Docs score: plan

*Proposal of 2026-12-08. [SPEC §7.1](SPEC.md#71-docs-score) is the summary; this document has the details. Every number below is a **starting value**: the backtest ([§10](#10-validation-backtest)) tunes them, and a change bumps the scoring version. Decisions taken so far are in [§13](#13-decisions-and-open-questions).*

## 1. Goal

One number per PR that people can rely on: **did this PR make the docs harder for language models to use?**

- **Fair to weak and strong models.** A weak model that goes from 30 % to 45 % and a strong one that goes from 95 % to 96 % are both judged against themselves, not against each other.
- **Aware of noise.** Models answer differently from run to run. A drop the size of a model's usual noise never fails a build.
- **Works from day one.** With nothing but a base run the score is already computed (base mode). Calibration on history is a switch that makes it fairer, not a precondition.
- **Models change.** Models can be added, replaced and retired at any time without the score jumping.
- **Explainable.** The number always comes with its breakdown per model and level, and the PR comment names what drove it.

## 2. Overview

For each PR run and each model of the project:

1. Split the project's items into groups by what the PR did to them ([§3](#3-modes-and-item-groups)).
2. Compute the model's **PR effect** `e` on the touched items and its uncertainty `SE` ([§4](#4-pr-effect-per-model)).
3. Turn it into a **z-score** ([§5](#5-z-score-base-mode-and-calibration)): in **base mode** against "no change", or, when calibration is on and the model has it, against the model's **calibration**.

Then, for the PR:

4. Combine the z-scores of all models into one `Z` and turn it into the **docs score** 0–100 ([§6](#6-one-docs-score-per-pr)).
5. Apply the **single-model guard**, decide pass / fail, update the **docs index** and the **drift checks** ([§7](#7-docs-index-over-time), [§8](#8-drift)).

Steps 1, 2, 4 and 5 are the same in both modes. Only step 3 differs.

## 3. Modes and item groups

### 3.1 Which modes enter the score

The score is about the docs, so only answers that saw the docs count:

- **`gold`**: in the score. Its context is the item's own section, so the docs the model saw changed exactly when the request changed.
- **`retrieved`**: in the score once the hosted worker runs it. An edit in one section can change which sections BM25 returns for items elsewhere, so their requests change too. That is why "touched" below means **the request changed**, not the chunk.
- **`none`**: never in the score. Its prompt has no docs: a stable item gets the same request back and adds 0, and a new item measures what the model already knows. It stays in the breakdown per mode.

Every formula below is per model and per mode in the score; `e`, `SE` and `z` of a model are over its `gold` items (and later its `retrieved` items, as more items of the same sum).

### 3.2 Item groups

Per PR and mode, the worker compares each item's request (its prompt hash, [SPEC §7](SPEC.md#7-ci-behaviour-and-repeated-runs)) and its reference with the baseline. Every item falls into one group:

| Group | What it is | Share in a typical PR | Used how |
|---|---|---|---|
| **Untouched** | the same request as in the baseline: same question, same context, same answer | ~90–95 % | **left out.** Its answers are reused, so its change is exactly 0 and would only dilute the effect. It counts in the docs index weight ([§7](#7-docs-index-over-time)). |
| **Stable, touched** | the request changed (the docs in its context changed), the correct answer did not | few | **part A**, paired: after − before. The cleanest signal: same question, same answer, only the docs differ. |
| **Superseded → replacement** | the correct answer changed (a renamed parameter); the old item ends, a new one starts | few | the old item is left out; the replacement is a **new** item (part B). From the next PR on it is an ordinary stable item. |
| **New** | new content, new questions | few | **part B**: result − expectation ([§4.2](#42-expectation-for-new-items)). |
| **Removed** | the content is gone | few | **never scored**, so deleting a hard section cannot raise the score. Listed in the PR comment; a warning when a PR removes over 20 % of the project's items. |

An item can also enter or leave a run although its docs did not change: the per-level cap (`NOTINSPEC_EVALUATION_ITEMS_PER_LEVEL`) and L0's balance of yes and no are taken over all items of a level, so an edit in one section shifts which items of other sections are kept. An operator version bump does the same. So "new" and "removed" also need a changed section: an item of the baseline that the PR run does not ask, in sections the PR did not change, is **dropped** (counted, no warning), and an item without a baseline answer in unchanged sections is **unpaired** (counted, out of the score). Part A needs a changed section too: an item whose request changed but whose sections did not (a deploy changed the prompt template or a parameter) is **request changed** (counted, out of the score), so our own changes never count as the PR's effect. All three are in `notinspec.scoring_groups`, with the rules for what counts as an answer.

## 4. PR effect per model

### 4.1 Item values

- Each item is asked **k = 3** times: its paraphrases first ([SPEC §6.7](SPEC.md#67-tasks-and-operators)), then template variants or repeats. Each answer is its own request (paraphrase or repeat index in the prompt hash), so reuse never merges them. At temperature 0 plain repeats are nearly identical and would hide the noise, so paraphrases matter.
- An item's value is its share of correct answers, `p ∈ {0, 1/3, 2/3, 1}` (`x` correct of `k`). L1 uses its partial score (path + Jaccard) instead of 0 / 1, and `x` is the sum of the scores.
- **Guessing is corrected:** `p' = (p − c) / (1 − c)`, where `c` is the chance of guessing the answer: 0.5 for yes / no, 0.25 for 4 options (L0); 0 for L1–L3.
- **Noise of one item**, from its own answers, with pseudo-counts so that 3 of 3 does not claim zero noise: `p̃ = (x + 1) / (k + 2)`, `σ²_i = p̃ (1 − p̃) / k / (1 − c)²`. For 3/3 or 0/3 that is 0.053, for 1/3 or 2/3 0.080 (without guessing correction).

### 4.2 Expectation for new items

A new item has no "before", so it is compared with what the model usually achieves on **similar** items: the same **level** and the same **operator** (the kind of task: copy, adaptation, variation, …). Level alone is too coarse: L3 adaptation is much harder than L3 copy, so a PR that adds harder kinds of tasks would look like bad docs.

Small groups are shrunk toward the level as a whole:

```
expectation = (n · p_cell + 20 · p_level) / (n + 20)
```

- `p_cell`: the model's mean `p'` on items of this level and operator in the **reference set**, `n` of them; `p_level`: the same for the whole level;
- the reference set is the calibration window ([§5.2](#52-calibrated)) for a calibrated model, otherwise the **base run** of the PR (base mode);
- `τ²_cell`: the spread of `p'` between items of the cell in the same reference set (shrunk the same way). A new item can simply be a harder one, so this spread is part of its uncertainty.

The section is not part of the expectation: a new section has no history, a section has few items, and a section's low history would hide its bad docs. After the backtest we check whether the residuals cluster by section.

### 4.3 Level weights

`w_L ∝ max(1 − mean p'_L, 0.05)`, over all models, normalised to sum to 1. The floor keeps a weight for a level every model solves in the base run: without it a drop there (L0 from 3/3 to 0/3) would not count. The weights are **frozen** in the scoring version. The first scoring version computes them from the main runs of the pilot projects (urllib3, trio, hydra-zen). Until that exists (the live demo), they come from the PR's base run, over its models. L3 is expected to weigh most because it is the hardest, but the data decides.

### 4.4 Effect and uncertainty

For each touched item `i` (parts A and B together), with `d_i` its difference and `v_i` its variance:

- part A: `d_i = p'_after − p'_before`, `v_i = σ²_after + σ²_before`;
- part B: `d_i = p'_i − expectation`, `v_i = σ²_i + τ²_cell`.

```
e  = Σ w_L(i) · d_i  /  Σ w_L(i)
SE = sqrt( Σ w_L(i)² · v_i )  /  Σ w_L(i)
```

A PR with 3 touched items has a large `SE`, one with 40 items a small one. `SE` comes from this run and its base only, so it is the same in both modes.

**Example** (one model, all L3): a PR rewrites the section *Retries*. 4 stable items went from 3/4 to 1/4 correct (A: −0.50 each); 2 new adaptation items got 0/2 where the model usually gets 0.60 (B: −0.60 each); 1 item was removed (listed only); 300 untouched items are left out. `e = (4 · −0.50 + 2 · −0.60) / 6 = −0.53`.

## 5. z-score: base mode and calibration

### 5.1 Base mode (uncalibrated)

Needs nothing but the PR run and its base (the main run of the base commit, [SPEC §7](SPEC.md#7-ci-behaviour-and-repeated-runs)):

```
z = e / SE
```

It assumes that a typical PR changes nothing (`m = 0`) and that the only noise is that of the answers themselves (`s = 0`). It is stricter than the calibrated z: variation from run to run beyond the paraphrases (the provider, small changes in the prompt) is not in `SE`, so it can give more false alarms. The PR comment marks the model *uncalibrated*.

**Example:** 12 stable L3 items, all 3/3 before; after the PR, 2 of them are 1/3, the rest still 3/3. `e = 2 · (−2/3) / 12 = −0.111`; `v` is 0.133 for the 2 changed items and 0.107 for the other 10, so `SE = sqrt(1.33) / 12 = 0.096`, `z = −1.15`. With one model, score `100 · Φ(−1.15) = 12`: a pass, with a visible drop.

### 5.2 Calibrated

A model's calibration on a project is its history of PR effects:

- **A step** is a main run that touched at least one item against the main run before it. A push that changed no docs item has no `e` and is not a step.
- **When a model is added** (UC3): the worker replays the project's main runs with the model, newest first, from their stored inputs (no Sphinx build): each main run is treated as a PR against the one before (`e_t`, `SE_t`, with k answers), until it has **30 steps** or reaches the project's first main run (at most 100 main runs). Reuse makes each step cost only its touched items.
- **After that**, every merged PR (its main run) that touched items adds one step.
- The model is **calibrated from 20 steps** on; the window grows to the **latest 30 steps** and then slides. (EWMA with a half-life instead of a fixed window is an option for the backtest.)
- From the window: `m = median(e)`, `s = 1.4826 · MAD(e)` (robust: one odd PR does not move them), and the expectation cells of [§4.2](#42-expectation-for-new-items).

```
z = (e − m) / sqrt(s² + SE²)
```

`z = 0` is a typical PR for this model; `z = −2` is a PR clearly worse than usual. The PR's own `SE` widens the denominator, so a PR touching few items cannot reach an extreme z. How well `s` is known: for a standard deviation the relative error is `1 / sqrt(2(n − 1))`; the MAD is about 37 % as efficient at the normal, so its error is about 1.65× larger: **±31 % at 15 steps, ±27 % at 20, ±22 % at 30**. With ±31 % a true z of −2 could read anywhere from −1.5 to −2.9, too loose to fail builds, so a model counts as calibrated from 20 steps (until then base mode covers it, so waiting costs little). The backtest checks this number. The same rule holds for every model: a noisier model needs more answers per item, not a longer window.

### 5.3 The switch

`calibration: on | off`, a project setting our team sets with the project's limits ([SPEC §11](SPEC.md#11-github-action)), **`off` until the backtest is done**. The live demo runs with `off`.

| | `off` | `on` |
|---|---|---|
| replay job of a new model, calibration window | no | yes |
| a model with ≥ 20 calibration steps | base mode | calibrated |
| a model with fewer steps (new, or back after drift) | base mode | base mode |
| expectation and `τ²` for new items | base run | calibration window, or base run in base mode |
| sentinel items ([§8.2](#82-model-drift-at-the-provider)) | no | yes |
| everything else (§3, §4, §6, §7, §8.1) | the same | the same |

So the score always works with nothing but a base, and turning calibration on later changes only how each model's z is computed. With no base at all the PR gets no score and the check only warns ([SPEC §7](SPEC.md#7-ci-behaviour-and-repeated-runs)).

## 6. One docs score per PR

### 6.1 Combining models

The models are not independent: a bad text change hurts all of them at once. Plain Stouffer would count the same evidence several times, so the correlation is taken into account:

```
Z = Σ z_i  /  sqrt( n + n(n − 1) · ρ̄ )
```

- `n`: models in the score; `ρ̄`: mean pairwise correlation of their z over shared calibration steps.
- `ρ̄ = 0` gives Stouffer (independent witnesses), `ρ̄ = 1` the plain mean (all say the same).
- In base mode, or for a model without shared history yet, `ρ̄ = 0.5` (or the mean of the other pairs, when there are any).
- Each step's z is against the model's own window (`(e_t − m) / sqrt(s² + SE_t²)`); a pair counts from **20 shared steps** within both windows, and `ρ̄` is kept within [0, 1].
- Every model weighs the same; reliability is already in each z (through `s` and `SE`). Base-mode and calibrated z are combined the same way.

### 6.2 Score

```
score = round( 100 · Φ(Z) )
```

`Φ` is the standard normal CDF, so the score is a **percentile among typical PRs**: 50 is typical, 90 is better than 90 % of them, 3 is worse than 97 % of them. Each value reads as one sentence. In base mode "typical" means "changes nothing".

- **Fail** when `score < thresholds.fail_below_score` (default **5**, about `Z < −1.65`).
- **Single-model guard:** if any model in the score has `z < −3.5`, the score is capped at **4**, below the default threshold. Averaging would otherwise hide a PR that breaks the docs for one model while the others improve slightly (z = −5.0, +1.0, +1.0 → Z = −1.22 → score 11, a pass). The bound is stricter than the combined one because with several models one of them is more likely to look bad by chance: at −1.65 one of 5 models would fall below in ~22 % of PRs; at −3.5 in about 0.1 % (more with real, heavier tails; the backtest says how much). A threshold set in the config below 5 lowers the cap to one less than it.
- With **fewer than 2 models** in the score it is shown, but the check only warns.
- Until the backtest is done ([§10](#10-validation-backtest)), every score only warns, in both modes.

**Example:** z = −0.4, −2.8, −1.9, `ρ̄ = 0.5` → `Z = −5.1 / sqrt(3 + 3) = −2.08` → score 2 → fail. No model is below −3.5, so the guard did not fire.

### 6.3 What the PR comment shows

```text
✗ Docs score 2 / 100: worse than 98 % of typical PRs (fails below 5) · 2 of 3 models calibrated
  model-a  z = −2.8   L3 −0.45 · L2 −0.10 · L1 0.00 · L0 0.00   (A: 12 items, B: 3)
  model-b  z = −1.9   L3 −0.30 · L2 0.00 · L1 0.00 · L0 0.00
  model-c  z = −0.4   uncalibrated (base mode)
  removed: 2 items
```

When the guard fires: `Docs score 4 / 100: capped, model-a dropped (z = −5.0), others +1.0`. With `calibration: off` the header says `uncalibrated` instead of the count.

## 7. Docs index over time

A level over time for the web UI (the PR score is about one change, the index about the state). Per model:

```
r_t = share_t · e_t / p̄_{t−1}          share = touched items / all items
I_t = I_{t−1} · (1 + r_t)              I = 100 at the project's first scored main run
```

`p̄` is the model's weighted mean `p'` over all items. The **combined index** multiplies by the geometric mean of `(1 + r_t)` over the models present at both `t − 1` and `t`. This is a **chained index**, like a price index with a changing basket: each step compares only items and models present on both sides, so new items, removed items, an added model or a replaced one never make it jump. It needs no calibration, so it works with the switch off.

## 8. Drift

### 8.1 Slow drift of the docs

Many PRs that each lower the docs a little never fail the build, and a calibration window slowly gets used to it. A CUSUM over the combined Z of merged PRs catches it, in both modes:

```
C_t = min(0, C_{t−1} + Z_t + 0.5)      alert when C_t < −5, then C = 0
```

It **warns** (PR comment and Slack) and never fails the build.

### 8.2 Model drift at the provider

A provider can swap the model behind a name (Groq previews, the FIIT proxy's aliases, [SPEC §18](SPEC.md#18-open-items)). A calibrated score would then blame the docs. To catch this, with `calibration: on` **every main run asks 20 fixed untouched items per model again, without reuse** (sentinel items). On unchanged docs their results should not move. When they drop significantly (`z < −3` against their own history), a Slack alert goes out. Whether the model also goes back to base mode on its own is open ([§13](#13-decisions-and-open-questions)).

## 9. Models over time

Each project and model has a state, stored append-only:

| State | In the score | When |
|---|---|---|
| `calibrating` | yes, in base mode | added to `models.pr`, or after model drift; with `calibration: off` every model stays here |
| `active` | yes, calibrated | `calibration: on` and ≥ 20 calibration steps |
| `retired` | no | removed from `models.pr`, or the provider withdrew it (a normal state, [SPEC §8](SPEC.md#8-models)) |

- Each model is compared only with itself (its base or its history), so **adding, removing or replacing models does not shift the meaning of the score**. What changes is its **sensitivity**: strong models near 100 % have less to lose and detect smaller drops less often. The run page shows the smallest drop this set of models would detect.
- A **new version** of a model (qwen3.8 → qwen3.9) is a new model with its own calibration. Running both for a few PRs is optional; it gives `ρ̄` and shows that the new one behaves.
- The models come from the project's `models.pr`, within the project's allowed models, which our team sets ([SPEC §11](SPEC.md#11-github-action)).
- Each score stores the models, their modes and versions, and the scoring version. Old scores are never recomputed.

## 10. Validation (backtest)

Before the score can fail a build, it runs on history:

- **False alarms:** the latest ~30 merged PRs of the pilot projects (urllib3, trio, hydra-zen) and of the demo repo. Most real PRs do not break the docs, so the fail rate is the false-alarm rate. Target: under 5 %. Measured in both modes: the difference shows how much calibration buys.
- **Detection:** synthetic bad PRs on the same projects: remove an example, drop a unit from a parameter's description, rename a parameter in the docs only, turn a parameter list into a table. Target: most of them fail; we report how many.
- The backtest tunes the starting values ([§11](#11-starting-values)), computes the level weights of the first scoring version and checks the residuals of [§4.2](#42-expectation-for-new-items) by section.
- Until the backtest is done, the score is shown and only warns.

## 11. Starting values

| Parameter | Value | Where |
|---|---|---|
| calibration switch | `off` until the backtest | §5.3 |
| answers per item `k` | 3 | §4.1 |
| pseudo-counts of an item's noise | +1 correct, +2 answers | §4.1 |
| shrinkage of the expectation | 20 | §4.2 |
| level weights | from the base run until the first scoring version | §4.3 |
| calibrated from / window | 20 / 30 steps (main runs that touched items; replay at most 100 main runs) | §5.2 |
| modes in the score | `gold` (`retrieved` once the hosted worker runs it), never `none` | §3.1 |
| fail threshold | score < 5 (`thresholds.fail_below_score`) | §6.2 |
| single-model guard | z < −3.5 → cap 4 | §6.2 |
| `ρ̄` without shared history | 0.5 | §6.1 |
| models for a hard fail | 2 | §6.2 |
| warning on removed items | > 20 % of the items | §3 |
| CUSUM | k = 0.5, h = 5 | §8.1 |
| sentinel items | 20 per model and main run, alert at z < −3 | §8.2 |

All but the fail threshold live on our service, versioned as the **scoring version** (like the generator version), and stored with each score. The fail threshold is in the project's config, the switch in the project's settings.

## 12. Implementation

All logic in `core` ([AGENTS.md](../AGENTS.md)). Base mode first, so it works without any history; calibration after:

1. **`notinspec.scoring`**: pure functions over numbers: item values and noise, expectation, PR effect and `SE`, base-mode z, combination, score, guard, docs index, CUSUM. Unit tests on fixed inputs with known results; no LLM, no DB.
2. **Repeated answers**: k answers per item in the executor, with the repeat in the prompt hash. **Built (SCRUM-112 part 1):** the hosted run asks every item k = 3 times in `gold` and once in `none` (`pipeline.ANSWERS_PER_ITEM`, `SCORED_MODES`). The k answers are the task text, then the paraphrases, then repeats of them in the same order (`runner.executor.answer_variants`); every item of L0–L3 has 2 paraphrases today, so no repeat is asked yet. A repeat sends the same messages, and `ChatRequest.repeat` (only in the hash, never sent) keeps it a request of its own. Each answer of a choice question shows the options in another order. The first answer of an item keeps the request it had before, so earlier answers are still reused.
3. **DB** (`notinspec.db`, migration 0008): `model_state`, `score_point` (run × model: mode, e, SE, z, effect per level, counts of A / B / removed), `run_score` (run: Z, score, guard, hard or warn only, fails, the fail threshold, the baseline's item count for the warning on removed items, models, scoring version); all append-only. The project setting `calibration` (`off` by default). The same migration removed the trigger value of the old scheduled runs from `run.trigger`, and the worker's scheduled job is gone.
4. **Verdict and PR comment** (base mode): `verdict` from the score and the findings; the comment of [§6.3](#63-what-the-pr-comment-shows). A `score` field in `GET /api/runs/{run_id}` is a change of the upload API contract ([SPEC §11.1](SPEC.md#111-upload-api)). **Built (SCRUM-112 part 4): the score step and the verdict.** The worker's `score` step, after `models` on a PR run with a baseline (`notinspec.db.hosted_score`), stores one `run_score` (with the config's threshold and the baseline's item count) and a `score_point` per model, once per run, and a `calibrating` state for a model new to the project; its failure fails only the step. `verdict` is `fail` only when the score fails and `scoring_groups.WARN_ONLY` is off; it is on until the backtest, so a failing score gives `pass` and `reads.run_score` reports the warning. No baseline: no rows and `verdict` `null`. The findings do not enter the verdict yet. **Built (part 5): the comment, the `score` field and the report.** `notinspec.report.render_score_comment` writes the block of §6.3 at the top of the comment's results (the guard's line without the others' z), the same table is in `report.html`, and `GET /api/runs/{run_id}` has `score`.
5. **Web**: the score with its breakdown on the run page, the docs index chart per model and combined, model states and modes. **Built:** the docs score panel on the run page (`web/src/screens/Score.tsx`, its sentences from `notinspec.report.score_texts` in the `score` of `GET /api/runs/{run_id}`) and the project's History (`web/src/screens/History.tsx`, from `GET /api/projects/{slug}/score-history`, i.e. `reads.score_history`): the index per model and combined, the PR scores, the CUSUM with its alerts and the models' states ([docs/design](design/README.md) screens 3 and 6). Not built: the smallest drop the set of models would detect (§9), which no API gives yet.
6. **Calibration** (`calibration: on`): calibrated z and calibration statistics from `score_point`; the worker's replay job for a new model; sentinel items on main runs; Slack alerts. **Built (SCRUM-120 part 1): the math**, in `notinspec.scoring.calibration`: `calibration_stats` (m and s of the latest 30 steps), `calibrated_z` (from 20 steps), `rho` for `score_run(..., rho=)`, and `window_reference` (the window's main runs as the reference set for new items). **Built (part A): the run wiring**, steps, calibrated z, `ρ̄`, model states, index and CUSUM:
   - **Steps.** The worker's `score` step on a main run (`notinspec.db.hosted_score.store_step`) compares it, per model, with the project's latest earlier main run (by run ID: the order the uploads came in; same ref, `done`, inputs read) where that model finished (`done`) and has stored `gold` answers, using the PR's groups (`db.score_groups.score_groups_between`). A run where the model was `unavailable` or `stopped` is skipped, so its docs change is in the model's next step instead of lost. A model that did not finish in this run has no step here, and neither has a model whose step a later main run already has (a run that paused and finished after a later one): the later step spans the change, so it is never counted twice. When a model has a touched item, it appends a base-mode `score_point` per compared model (`e` NULL for a model without one, which is not a step for it); otherwise nothing ("no calibration step"). No `run_score`, no verdict; a failure fails only the step. Steps are stored with the switch off too: the docs index needs them.
   - **Calibrated z.** With `calibration: on`, a PR's model with ≥ 20 steps (main-run points with `e`, this scoring version) gets `m`, `s` from its latest 30 and `z = (e − m) / sqrt(s² + SE²)` (`calibrated_z`), `mode = calibrated`, with `m`, `s` and the step count stored on its point. The expectation of its new items comes from `window_reference` over its items in the runs of its window (the level weights stay from the base run). Fewer steps, or `off`: base mode, exactly as before.
   - **`ρ̄`**: `rho` over the PR's models' steps, into `score_run(…, rho=)`; only with `on` (with `off` 0.5, so the score is unchanged).
   - **States** (`db.calibration.update_states`, append-only, a row only on a change): a model in a run without a state or `retired` → `calibrating`; with `on` and ≥ 20 steps → `active`, with `off` back to `calibrating`; a main run retires every model not among its models (PR runs never retire).
   - **Index and CUSUM** in `notinspec.db.reads.score_history(engine, project_slug, *, limit=200)`: the project's switch, each model's state, steps, `m` and `s`, and a timeline of main-run steps (index per model and combined, §7, chained over the whole history) and scored PR runs (Z, score, CUSUM §8.1 over the latest scored run of each PR not closed without merging). Migration 0009 adds `previous_run_id`, `items`, `mean_before` (for the index), `m`, `s`, `steps` to `score_point`.
   - **Replay of a new model (part B)** (`db.calibration_replay.CalibrationReplay`, the worker's `calibration_replays` job, every 60 s): with `calibration: on`, a job (`calibration_replay`, mutable) is queued when a model is new on the project (or back from `retired`) and, for every current model, when `db add-project --calibration on` switches calibration on. A pass replays at most 5 main runs, newest first (default branch, `done`, with `gold` answers): the model answers each run's items in `gold` from the run folder's ingestion.json (`HostedEvaluation.replay`, its results added to that run, no Sphinx build, a cost cap counting only that model's spend there), and the run gets the model's point against the run before (`hosted_score.store_replay_step`). It ends at 30 steps or after 100 main runs. Reuse makes a step cost only its changed requests. A main run counts as replayed only when the model ended `done` in it. A stop (quota, the provider is down) waits 15 min; an unavailable model (a cost cap, the proxy refused it) and an error back off and fail the job after 5 attempts. The job stops at its own cost cap (`NOTINSPEC_REPLAY_COST_CAP_USD`, default 2 $, `spent_usd`). It runs only while no run waits, under one lock with the run queue (they share the evaluation), so a run waits at most for one replayed main run.
   - **Sentinel items (part B)** (`db.sentinels`, `notinspec.sentinel`): with `calibration: on`, after a main run's step each model gets its 20 fixed items again (the untouched ones since its previous main run with the smallest hash of their identity key; no L2), once in `gold` with `ChatRequest.sentinel` set to the run (only in the prompt hash, never sent, so nothing is reused and no stored hash changes). A `sentinel_point` (append-only, migration 0010) stores their share and its z against the model's earlier points (median and 1.4826 · MAD of the latest 30, widened by the run's own binomial SE; from 5 earlier points). Below −3 a Slack alert goes out; the model is not moved back to base mode.
   - **Slack alerts (part B)** (`notinspec.alerts`, `NOTINSPEC_SLACK_WEBHOOK_URL`, empty = off): model drift from the sentinel items, and the CUSUM alert of a scored PR (§8.1). An alert only warns; a failed send is logged.
7. **Backtest** in `experiments/` ([§10](#10-validation-backtest)), before the score may fail builds.

## 13. Decisions and open questions

**Decided 2026-12-08** (starting values; the backtest may still move the numbers):

- **Fail threshold: score < 5.** About Z < −1.65, a one-sided 5 % test, the usual starting point. 2 would let real regressions pass on small PRs.
- **Single-model guard fails** (z < −3.5 caps the score at 4). No separate warn-only phase: until the backtest every score only warns anyway.
- **Shrinkage constant: 20.** A cell needs about 20 items before its own mean outweighs the level's; tuned in the backtest.
- **Removed items never affect the score.** Otherwise deleting hard content would raise it. They are listed, with a warning above 20 % of the items.
- **At least 2 models for a hard fail.** One model cannot tell docs from its own noise.
- **Calibration: calibrated from 20 steps, window grows to 30**; a step is a main run that touched items. The MAD's spread is known within ±27 % at 20 steps (±31 % at 15 was too loose), and base mode covers the model until then.
- **Modes:** the score uses `gold` only; `retrieved` joins once the hosted worker runs it, with "touched" meaning the request changed; `none` never enters the score and stays in the breakdown.
- **Overlap of model versions: optional.** Each model is compared only with itself, so an overlap is not needed for the score; it only helps to estimate `ρ̄`.
- **Who changes the models:** the project in `models.pr`, within the project's allowed models, which our team sets (as for every other limit).
- **Calibration is a switch**, `off` until the backtest; base mode always works with nothing but a base.

**Still open:**

- Model drift: does a model go back to base mode on its own, or only a Slack alert and a person decides? It depends on how often the sentinel items alarm falsely, which we do not know yet.
- Do k = 3 answers per item with the three models under test on the FIIT proxy fit its limits and the PR budget? To be measured on the pilot.
