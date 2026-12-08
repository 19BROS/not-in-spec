# Web UI design

Target screens for the web UI (`web/`). Follow them where they agree with [SPEC](../SPEC.md); where a screen differs from it, the SPEC wins. Screen 1 is not MVP. The numbers and names in the screens are sample data.

Rules for every screen:
- Every number belongs to one **level, model and mode** (SPEC §1, item 8). A screen that shows one number per level says which model and mode it is, or follows a model and mode selector. Levels, models and modes are never averaged. The only single number is a PR's docs score, always shown with its breakdown per model and level (SPEC §7.1).
- The docs score, its breakdown and pass / fail come from what the run stored (SPEC §7.1, §11.1), never from comparing percentages in the browser. A level that went down never fails a PR by itself; only the score does.
- No fix recommendations ([SPEC §6.11](../SPEC.md#611-diagnosis)).

## 1. Test your docs

![Test your docs](01-test-your-docs.jpg)

The entry page. The user uploads **built** documentation (Sphinx XML from `sphinx-build -b xml`, Markdown, `openapi.yaml`, `CHANGELOG.md`, `llms.txt`) or connects a GitHub repository by URL, branch and docs path, then starts the analysis with **Run analysis**.

*Future state, not MVP.* In the MVP the web UI is read-only and runs start only from the GitHub Action ([SPEC §1.1](../SPEC.md#11-what-we-are-not-building), [§11.1](../SPEC.md#111-upload-api)). Even then, an upload is never a Sphinx project (a zip of sources): our service never builds docs, it only parses built inputs (SPEC §1.1).

## 2. Run progress

![Run progress](02-run-progress.jpg)

A running analysis. It shows the pipeline steps (read & chunk, inventory, cross-checks, test generation, quality control, model runs, evaluation) with counts per step, an overall progress bar, and a live log. Quality control (SPEC §6.8: checks, round-trip solvers, review) runs before items are frozen and can take a while, so it has its own step.

## 3. Dashboard

![Dashboard](03-dashboard.jpg)

Results of one run compared with its baseline (SPEC §7).
- **Level tiles:** L0, L1, L3 and, for OpenAPI docs, L4 (SPEC §16.1), each shown separately. They show **one model and one mode**, chosen with a selector above them (default: the first model of the run, `gold`).
- **L3 by model × context mode** (none, retrieved, gold) and **failure categories** of the selected model and mode.
- **Docs score:** only on PR runs; main runs have none (their trend is the docs index on History, screen 6). The image shows the old pass / fail banner with a p-value: use it for the placement only. The panel shows what the PR comment shows ([SCORING_PLAN §6.3](../SCORING_PLAN.md#63-what-the-pr-comment-shows)):
  - **The score 0–100 and its one-sentence reading**, a percentile among typical PRs ([SCORING_PLAN §6.2](../SCORING_PLAN.md#62-score)): "Docs score 2 / 100: worse than 98 % of typical PRs (fails below 5)". 50 is a typical PR; for an uncalibrated model, typical means "changes nothing".
  - **The fail line:** below `thresholds.fail_below_score` (default 5). Until the backtest is done (SCORING_PLAN §10) every score only warns, so the panel says that a score below the line is a warning, not a failed check. With fewer than 2 models in the score it also only warns.
  - **Single-model guard:** when a model's z is below −3.5, the score is capped at 4 and the panel names that model: "Docs score 4 / 100: capped, model-a dropped (z = −5.0), others +1.0".
  - **A row per model in the score:** its z, its change per level (L3, L2, L1, L0), how many items it was scored on in group A (stable items whose request the PR changed) and group B (new and replacing items) (SCORING_PLAN §3.2), and `uncalibrated` when it was scored in base mode (SCORING_PLAN §5.3). With `calibration: off`, as in the live demo, every model is `uncalibrated` and the header says so instead of "2 of 3 models calibrated". The models' z-scores are combined, never their success rates. A `retired` model (SCORING_PLAN §9) is not in the score and has no row.
  - **Removed items:** their count, listed and never scored, so deleting a hard section cannot raise the score; a warning when a PR removes over 20 % of the project's items.
  - **No score** when the PR has no baseline (no main run to compare with, SPEC §7): the panel says "no baseline: no docs score" and the check only warns.
  - **Built** (`web/src/screens/Score.tsx`, on the results page and the run's dashboard, which the PR comment links): the panel reads the `score` of `GET /api/runs/{run_id}` (SPEC §11.1) and shows its `headline`, `gate` and `notes`, the PR comment's sentences from `notinspec.report.score_texts`; the browser computes no score and writes no score sentence. The model table has a caption that explains z and groups A / B; the model that capped the score is marked in its row. Without a score the panel is the one sentence of its `state`; main runs, CLI runs and the sample data show no panel. The smallest drop the set of models would detect (SCORING_PLAN §9) is not in the API yet, so the panel does not show it.
- **Worst sections first:** sorted by L3 success of the selected model and mode, lowest first, with the change against the baseline and the most common error.

## 4. Test item detail

![Test item detail](04-test-item.jpg)

One test item opened from the dashboard. It shows the task text (written by an LLM), the reference (computed by code), the source section, the model's answer with its verdict, an argument-by-argument comparison, and a diagnosis that says what the failure means. It never recommends a fix ([SPEC §6.11](../SPEC.md#611-diagnosis)); the docs author decides how to fix it.

## 5. Findings

![Findings](05-findings.jpg)

Problems found in the docs by the automatic cross-checks (K1, K4 and K7 in the MVP, SPEC §16.1; more later), each linked to the file where it appears, where there is one: a K6 finding compares model results and has no single file. Selecting one shows the detail: the example from the docs, what the docs say instead, how many test items it affects, and where else it occurs. Findings of NLI checks (K2, K5) appear only after our team reviewed them (SPEC §6.5).

## 6. History

![History](06-history.jpg)

The project over time, from its main runs. Use the image for the layout only: a chart over time with a model selector, and a table of runs. Its data is the **docs index** (SPEC §7.1, [SCORING_PLAN §7](../SCORING_PLAN.md#7-docs-index-over-time)): one line per model and one combined, 100 at the project's first scored main run, with the main runs that changed docs marked. Next to it, each model's state (calibrating, active, retired; SCORING_PLAN §9). The SPEC has no scheduled runs, so there are no per-night bars and no comparison between nights; a model swapped behind a provider alias is caught by sentinel items on main runs (SCORING_PLAN §8.2). The table lists the runs with trigger, docs version, status and, for PR runs, the docs score.

**Built** (`web/src/screens/History.tsx`, `#/projects/<slug>/history`, linked as *History* from every run of the project): it reads `GET /api/projects/{slug}/score-history` (`notinspec.db.reads.score_history`) and draws what it sends, computing nothing: the docs index per model and combined on the main runs that touched items (one line per model in a fixed color, a legend and a name at each line's end), the PR scores as dots on 0–100, the CUSUM of the PRs' Z with its alerts marked (SCORING_PLAN §8.1; an alert also gives a banner that says it only warns), a table of the models with their state, calibration steps, `m` and `s`, and `calibration: on | off` in the header. Each chart has a text alternative: the table *Runs in the history* lists every point with its values. The smallest drop the set of models would detect (SCORING_PLAN §9) is not in the API yet, so the screen does not show it.
