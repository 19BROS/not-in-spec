# Night test 2026-12-08: docs score with calibration on demo-pluggy

For Damián (DevOps), after `feat/docs-score` is merged into `main` and deployed. Goal: build a calibration history of 20+ steps on `19BROS/demo-pluggy` (project `pluggy`), switch calibration on, and see a calibrated docs score on a bad and a neutral PR. Then a timed run on a project never run before.

Background: [SCORING_PLAN.md](../SCORING_PLAN.md) §5.2–§5.3 (steps, calibration, the switch), §9 (model states), §12 (what is built); [DEPLOY.md](../DEPLOY.md) (deploy, `.env`, rollback, demo forks).

- A **step** is a main run (`workflow_dispatch` on `main` of the fork) that touched at least one asked item against the previous main run. A model is **calibrated from 20 steps** with `calibration: on`.
- Items are capped per level (`NOTINSPEC_EVALUATION_ITEMS_PER_LEVEL=10`), so an edit makes a step only when it changes a section that holds an asked item. The 22 edits in [deploy/demo/calibration-edits/](../../deploy/demo/calibration-edits/) each change one such section (from the breadcrumbs of run `gh-1479563978-48110872861-1`); 22 gives a margin of 2 over 20.
- The fork's workflow runs only on `workflow_dispatch` and `pull_request`, with one run per ref at a time (`cancel-in-progress`), so the script runs the steps one after another and waits for each.

Everything below runs from the repo root of an up-to-date `main` checkout on a laptop with `gh` (member of 19BROS, scopes `repo` and `workflow`), `uv` and `ssh notinspec`. VM commands run on the VM as `ubuntu`.

## 0. Before the merge

On the VM:

```sh
# the version running now (the last good tag to roll back to), write it down
sudo docker inspect notinspec-api-1 --format '{{.Config.Image}}'
# a dump before migrations 0008–0010 (DEPLOY.md, Database)
sudo docker exec notinspec-postgres-1 pg_dump -U notinspec -Fc -f /tmp/before-docs-score.dump notinspec
sudo docker cp notinspec-postgres-1:/tmp/before-docs-score.dump /data/backups/
ls -lh /data/backups/before-docs-score.dump
```

A rollback across a migration does not work (DEPLOY.md, *Rollback*): if the new version is broken, fix forward, or restore this dump and re-run the old Deploy run.

### `.env` on the VM

Edit `/opt/notinspec/.env` (owned by `deploy`, mode 600): `sudo nano /opt/notinspec/.env`. Do it **before** the merge, so the merge's Deploy picks it up; a change after needs *Re-run all jobs* on the Deploy run of the version running now (DEPLOY.md, *What the worker does with an upload*; never `docker compose up -d worker` by hand). Names checked against [deploy/.env.example](../../deploy/.env.example):

```sh
# already on (runs happen today); check they are 1
NOTINSPEC_UPLOADS_ENABLED=1
NOTINSPEC_HOSTED_CLAIMS=1
NOTINSPEC_HOSTED_EVALUATION=1
# two models under test, without Luna (the slow one, ~5 s per answer); 2 models are enough for a hard fail
NOTINSPEC_EVALUATION_MODELS=qwen3.8-flash-next,deepseek-v4.1-flash-openrouter
# k answers per item in gold; empty = 3 (keep it; 1 is the fallback below)
NOTINSPEC_ANSWERS_PER_ITEM=
NOTINSPEC_EVALUATION_ITEMS_PER_LEVEL=10
# per run, paid models under test (DeepSeek), $; empty = 1
NOTINSPEC_EVALUATION_COST_CAP_USD=1
# per calibration replay job (one model on one project), $; empty = 2
NOTINSPEC_REPLAY_COST_CAP_USD=1
# docs score alerts (model drift, CUSUM); empty = off. The old SLACK_WEBHOOK_URL still works (compose falls back to it)
NOTINSPEC_SLACK_WEBHOOK_URL=https://hooks.slack.com/services/…
```

## 1. Merge and deploy

1. Jakub opens the final PR `feat/docs-score` → `main`. When CI is green and it is approved, merge it.
2. GitHub → Actions: `CI` on `main`, then `Deploy`. Wait for both to be green.
3. On the VM, the migrations ran in `migrate`:

   ```sh
   sudo docker logs notinspec-migrate-1    # "the database is at the latest migration"
   sudo docker compose -f deploy/docker-compose.yml --env-file /opt/notinspec/.env run --rm --entrypoint notinspec migrate db current   # 0010 (head)
   sudo docker exec notinspec-worker-1 env | grep -E 'NOTINSPEC_(EVALUATION|ANSWERS|REPLAY)'   # the values above
   ```

   (Run the `compose` line from the runner's checkout of the deployed commit, e.g. `cd /home/deploy/actions-runner/_work/not-in-spec/not-in-spec`.)
4. From the laptop: `curl -s https://147-175-151-17.sslip.io/api/health` and `curl -s https://147-175-151-17.sslip.io/api/projects/pluggy/score-history` (200, `"calibration": "off"`).

## 2. Check the script (no push, nothing started)

```sh
uv run python deploy/demo/calibration_history.py --dry-run steps     # applies the 22 edits to a temp clone, git diff --stat each
uv run python deploy/demo/calibration_history.py --dry-run prs       # the bad and the neutral PR on top of them
```

Both must end without `error:`. If an edit no longer applies (someone pushed to the fork), stop and tell Jakub.

## 3. Baseline: one main run (~20 min)

```sh
uv run python deploy/demo/calibration_history.py baseline
```

It starts `workflow_dispatch` on `main`, waits for the GitHub run, then polls `GET /api/runs/gh-1479563978-<run id>-<attempt>` until `done`, and prints the time and the `models` and `score` steps. The first run on the new version asks every item again with k = 3 (new prompt hashes), so it is the slow one. Its `score` step may already say `calibration step · 2 models · …` (it compares with the last main run before the deploy) or `no calibration step: …`; both are fine.

## 4. Steps: 22 edits, one main run each (~3–4 min each, ~1.5 h)

```sh
uv run python deploy/demo/calibration_history.py steps          # = steps 22
```

Per edit: commit `docs: …` on `main` of the fork (with the trailer `Calibration-edit: NN-name`), push (never forced), `workflow_dispatch`, wait until the server run is `done`, print run ID, duration and the `score` step. Expect per step:

```
score:  done: calibration step · 2 models · 7 touched items since gh-1479563978-…
```

`no calibration step: no item touched since …` means the edit touched no asked item (see *What can go wrong*). At the end it prints `status`: each model's state and steps. Check any time:

```sh
uv run python deploy/demo/calibration_history.py status
```

**Resumable.** Stopped (Ctrl+C, laptop asleep, an `error` run)? Run the same command again: edits already on `main` are skipped, and a pushed edit whose run never started is started first. The work clone is `~/.cache/notinspec-night/demo-pluggy` (`NIS_NIGHT_DIR` to change it).

## 5. Calibration on

On the VM, when `status` shows ≥ 20 steps for both models (the same form as `deploy/demo-project.sh`; it replaces the allowed models, so list them all):

```sh
sudo docker exec notinspec-worker-1 notinspec db add-project pluggy \
  --repository 19BROS/demo-pluggy --repository-id 1479563978 --workflow notinspec.yml \
  --allowed-model qwen3.8-flash-next --allowed-model gpt-6-luna-fiit --allowed-model deepseek-v4.1-flash-openrouter \
  --calibration on
# expect: "updated pluggy: … calibration on" and "calibration replay queued for N models"
```

Switching on queues a replay job per current model (SCORING_PLAN §12, part B): it replays older main runs until the model has 30 steps, capped at `NOTINSPEC_REPLAY_COST_CAP_USD`. Watch it: `sudo docker logs -f --tail 50 notinspec-worker-1 | grep -i replay`. With 22 steps it has little left to do; it pauses whenever a run waits.

The state moves to `active` only on the next run's score step (states are written by runs, not by `add-project`). So `status` still says `calibrating` here; it says `active` after the PRs below.

## 6. PRs: a bad one and a neutral one (~5 min each)

```sh
uv run python deploy/demo/calibration_history.py prs
```

Opens two PRs in the fork from [deploy/demo/calibration-prs/](../../deploy/demo/calibration-prs/):

- **bad** (`docs/registration-and-calls`): `register()` documents a parameter that does not exist (`plugin_name`), a wrong default name and wrong behaviour; `subset_hook_caller` names `keep_plugins` instead of `remove_plugins`; *Calling with extras* points at `call_historic`; the code example of *Implementations* is removed.
- **neutral** (`docs/result-wording`): rewording of two `Result` docstrings.

It waits for both server runs and prints the score lines of their PR comments. Then:

```sh
uv run python deploy/demo/calibration_history.py status   # both models active
uv run python deploy/demo/calibration_history.py rerun    # re-runs the bad PR: models "… reused · 0 new"
```

What to check:

- The PR comment's score header says `2 of 2 models calibrated` and each model's line says `calibrated` (not `uncalibrated (base mode)`). The bad PR should score low (a fail would say `below 5 (warns only)`: every score only warns until the backtest), the neutral one around 50.
- The project's **History** page (web → pluggy → History): the index per model over the 22 steps, both PR scores, the models `active`.
- The rerun of the same PR: `models` step `… reused · 0 new`, the same score.

## 7. Timed run on a project never run before (Damián's request)

Projects already on the server: pluggy, urllib3, hydra-zen, more-itertools, click, attrs, trio. Pick one that builds (DEPLOY.md, *Sphinx XML of any project*: e.g. `hynek/structlog` or `marshmallow-code/marshmallow`):

```sh
date; sh deploy/demo-project.sh hynek/structlog
```

Note the start time; the GitHub run (build + upload) is at `https://github.com/19BROS/demo-structlog/actions`; the server run is `gh-<fork id>-<run id>-1`, its `started_at`, `finished_at` and step times in `GET /api/runs/<id>`. Record: the build job, upload, server run and the total, as in [live-demo-2026-12-09.md](live-demo-2026-12-09.md) (Rehearsal 1 table). The project stays `calibration: off` (the demo runs with `off`, SCORING_PLAN §5.3).

## Durations and cost

| | Time | Cost |
|---|---|---|
| baseline | ~20 min | up to ~0.20 $ (DeepSeek answers every item again; claims and jev reused) |
| one step | ~3–4 min | ~1–3 cents (only the touched items: DeepSeek answers, claims of the changed chunks, jev) |
| 22 steps | ~1.5 h | ~0.20–0.70 $ |
| replay after `--calibration on` | minutes | at most `NOTINSPEC_REPLAY_COST_CAP_USD` per paid model |
| two PRs + rerun | ~15 min | a few cents (rerun: 0) |
| timed run on a new project | ~20–30 min | ~0.10–0.20 $ per paid model, plus claims and jev |

qwen is free; DeepSeek, Luna (claim extractor) and jev are paid from the team's FIIT key. Each run's cost is on its page.

## What can go wrong

| Symptom | What to do |
|---|---|
| `score: … no calibration step: no item touched since …` | The edit touched no asked item (the item set changed). Nothing to fix: the 22 edits have a margin of 2. If `status` stays below 20 after 22, write one more small edit in a section from the run's results (`GET /api/runs/<id>/results`, `breadcrumb`), as `23-name.patch` in the same format, and run `steps 23`. |
| A run ends `error` | The script stops and prints the error. Read `sudo docker logs --tail 200 notinspec-worker-1`; fix or wait, then run the same command again (it continues). |
| FIIT proxy 429 / 503 / timeouts | The run pauses and resumes on its own (`retry_at` in the step); the script keeps waiting (90 min per run). If it keeps failing: `NOTINSPEC_ANSWERS_PER_ITEM=1` (2 requests per item instead of 4), or one model only (`NOTINSPEC_EVALUATION_MODELS=qwen3.8-flash-next`; one model has no hard fail, the score only warns), then re-run Deploy. Changing k or the models changes the prompts: the next run asks everything again, and the steps before the change count for the old setting. |
| A model `unavailable` (cost cap) | Its step is not stored for that run; the next run's step spans the change. Raise `NOTINSPEC_EVALUATION_COST_CAP_USD` if it repeats. |
| Replay job `failed` / `done` at the cap | `detail` in `calibration_replay`: `sudo docker exec notinspec-postgres-1 psql -U notinspec -d notinspec -c "select model, status, spent_usd, detail from calibration_replay"`. The models keep their 22 steps from the night, so this does not block the test. |
| GitHub run fails (build) | The script prints the run URL. Re-run it from GitHub, then the same command again. |
| `branch … exists in 19BROS/demo-pluggy without a PR` | Delete that branch in the fork, run `prs` again. |
| Something else is wrong with the new version | Stop. Roll forward with a fix PR, or restore the dump of step 0 and re-run the old Deploy run (DEPLOY.md, *Backups*, *Rollback*). |

The project of the live demo (a random one, `deploy/demo-project.sh`) stays `calibration: off`. Only `pluggy` is switched on.
