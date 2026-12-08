# NOT-IN-SPEC — Deployment runbook

How production runs, and what to do when something breaks. For the design behind it, see [SPEC.md §8](SPEC.md#8-devops).

## At a glance

| | |
|---|---|
| Site | https://147-175-151-17.sslip.io (API: `/api/health`) — **public**: 80 and 443 reachable from the internet, SSH (22) only from the STU network / VPN (checked 2026-11-05 from outside STU). [sslip.io](https://sslip.io) resolves the name to the IP, so Let's Encrypt can issue a cert without our own domain. |
| VM | OpenStack project `fiit-tp2026-team19`, instance `notinspec`, Ubuntu 24.04, 4 vCPU / 16 GB |
| Login | `ssh notinspec` with the SSH config below (key-only, `ubuntu` has passwordless sudo) |
| Expires | **2027-06-30** — request an extension from FIIT before then, or the VM is blocked and later deleted |
| Open ports (FIIT firewall) | 22, 80, 443, 3389, 5432, 8000–10000 |

Add this to `~/.ssh/config` (Windows: `C:\Users\<you>\.ssh\config`) so `ssh notinspec` just works:

```
Host notinspec
    HostName 147.175.151.17
    User ubuntu
    IdentityFile ~/.ssh/fiit_vm
```

`IdentityFile` is whichever private key the VM knows for you (see *Giving a teammate SSH access*).

## How a deploy happens

Nobody deploys by hand. Merging a PR into `main` does it:

1. `CI` runs on the push to `main`: lint, tests, Compose smoke test, then pushes `api`, `worker`, `web`, `cli` images to GHCR tagged with the commit SHA.
2. When CI succeeds, `Deploy` runs on the **self-hosted runner on the VM** (label `notinspec-deploy`, environment `production`), but only if that commit is still the tip of `main`. Otherwise its deploy is skipped (a notice in the run), so a manual re-run of CI on an older commit never rolls production back. When PRs are merged in a row, only the last one deploys.
3. It checks out that commit, pulls the images for that SHA, makes sure the NLI model is on its volume (see *NLI model* below) and runs `docker compose up -d --remove-orphans` with `/opt/notinspec/.env`: every service of that commit's compose file starts (plus the `backup` profile), and services it no longer has are stopped.
4. Before that `up`, the deploy runs the one-shot `migrate` service, and `api` and `worker` start only after it exits 0 (see *Database* below).

Pull requests, forks included, never run on the VM.

## What lives where on the VM

| Path | What |
|---|---|
| `/data` | 60 GB data volume (`vdb`, label `notinspec-data`), mounted via `/etc/fstab` |
| `/data/docker` | Docker root: images, containers, **the Postgres volume** |
| `/data/backups` | daily database dumps and a copy of the `uploads` volume in `uploads/` (see below) |
| `/opt/notinspec/.env` | production secrets (Postgres password, API keys), owned by `deploy`, mode 600. **Never in git.** |
| `/home/deploy/actions-runner` | GitHub Actions runner, systemd service `actions.runner.19BROS-not-in-spec.notinspec-vm` |

The runner runs as user `deploy`: in the `docker` group, no password, no sudo.

## Everyday commands (on the VM, as `ubuntu`)

```sh
sudo docker ps                                    # what is running
sudo docker logs -f --tail 100 notinspec-api-1    # logs of one service (api, worker, web, proxy, postgres, backup)
sudo systemctl status 'actions.runner.*'          # is the runner alive?
sudo systemctl restart 'actions.runner.*'         # restart it
df -h / /data                                     # disk space
```

## Rollback / redeploy

- **Redeploy the current version:** GitHub → Actions → *Deploy* → latest run → *Re-run jobs*.
- **Roll back:** GitHub → Actions → *Deploy* → open an older **successful** run → *Re-run all jobs*. It redeploys that run's commit and images. A re-run always deploys: it skips the tip-of-`main` check, also for a run whose deploy was skipped. Not *Re-run* of the `deploy` job alone: it reuses the first attempt's check and is skipped again.
- Better long-term: revert the bad PR on `main`. That deploys automatically.
- **Not across a migration.** An older commit's `migrate` doesn't know the newer revision and fails, so that deploy changes nothing (old containers keep running). Fix forward with a PR instead.

## NLI model (SPEC §6.4, §12)

Since 2026-12-03 the worker asks **jev** on the FIIT proxy (`NLI_PROVIDER=jev`, the default; `FIIT_API_KEY`; at most `NOTINSPEC_JEV_COST_CAP_USD` per run, 1 $ when empty). The local model below is the fallback: set `NLI_PROVIDER=local` in `/opt/notinspec/.env`, then *Re-run all jobs* on the Deploy run of the version that is running now ([Rollback / redeploy](#rollback--redeploy): the same commit and images). Not `docker compose up -d worker` by hand: without `TAG` it pulls `:latest`, not the deployed version. The worker never switches on its own; a run already started finishes on its provider or fails. When to switch: [JEV_MIGRATION.md](JEV_MIGRATION.md#fallback-for-the-live-demo). Keep the model fetched, so the switch works.

With `NLI_PROVIDER=local` the worker scores claims with a local cross-encoder (`MoritzLaurer/DeBERTa-v3-large-mnli-fever-anli-ling-wanli` at the revision pinned in `core/src/notinspec/nli/local.py`, ~870 MB of weights, ~3 GB peak RAM in fp32). It is not in the image:

- The weights live on the named volume `hf-models` (mounted at `/models`, `HF_HOME`), so under `/data/docker`.
- The worker image runs with `HF_HUB_OFFLINE=1`: a run never downloads anything, and a missing model is an error that names the fix.
- Every deploy runs `python -m notinspec.nli fetch` once before `up`. It downloads the pinned revision the first time and after a revision bump, and is an offline no-op otherwise.

```sh
sudo docker compose -f deploy/docker-compose.yml --env-file /opt/notinspec/.env run --rm --no-deps   -e HF_HUB_OFFLINE=0 worker python -m notinspec.nli fetch     # by hand, e.g. after deleting the volume
sudo docker compose -f deploy/docker-compose.yml --env-file /opt/notinspec/.env run --rm --no-deps   worker python -m notinspec.nli bench --pairs 64            # speed on the VM (pairs/s = claims/s)
```

Old revisions stay on the volume after a bump. Free the space with `sudo docker volume rm notinspec_hf-models` (the next deploy fetches again).

## Mock service (Prism, SPEC §12)

`mock` runs Prism on uploaded specs, which are untrusted. It sits only on the `sandbox` network (`internal: true`, no internet) and has no secrets. It reads the `specs` volume read-only, and the worker writes to it. The worker picks the spec with `POST http://mock:4011/serve` ([deploy/mock/control.js](../deploy/mock/control.js)).

```sh
sudo docker exec notinspec-mock-1 wget -qO- http://127.0.0.1:4011/health   # {"serving": …}
sudo docker logs notinspec-mock-1   # Prism's output, also why a spec failed to load
```

## Database (SPEC §10)

Postgres holds everything (queue, results, raw LLM calls). Two roles:

- `notinspec`: the owner (`POSTGRES_PASSWORD`). Only `migrate` and `backup` connect as it.
- `notinspec_app` (`NOTINSPEC_APP_PASSWORD`): what `api` and `worker` connect as. It reads and inserts everywhere, updates and deletes only mutable tables, and cannot change the schema or UPDATE/DELETE append-only tables such as `llm_call` (privileges from [grants.py](../core/src/notinspec/db/grants.py), plus a trigger from migration 0001).

**Every deploy** runs the one-shot `migrate` service before `up` (and `up` waits for it again before `api` and `worker`): it creates `notinspec_app` if it is missing and sets its password from `.env`, then runs `notinspec db upgrade` as the owner, which migrates to the newest revision and refreshes the role's privileges. With nothing to migrate it is a no-op. To rotate the app password, change `NOTINSPEC_APP_PASSWORD` in `/opt/notinspec/.env` and redeploy.

```sh
sudo docker logs notinspec-migrate-1     # expect "role notinspec_app is ready", "the database is at the latest migration", "privileges ... up to date"
sudo docker compose -f deploy/docker-compose.yml --env-file /opt/notinspec/.env run --rm --entrypoint notinspec migrate db current   # which revision (as the owner)
```

**When `migrate` fails**, the deploy stops before `up`: the previous `api` and `worker` keep running. Postgres runs DDL in a transaction, so a failed migration leaves the schema as it was. (A bare `docker compose up` behaves differently: it removes the old `api` and `worker` first and leaves them stopped when `migrate` fails, so on the VM run `migrate` on its own first, as the deploy does.) Read `sudo docker logs notinspec-migrate-1`, fix it in a PR, and merge. Before merging a PR with a migration, take a dump by hand (see *Backups*):

```sh
sudo docker exec notinspec-postgres-1 pg_dump -U notinspec -Fc -f /tmp/before-migration.dump notinspec
sudo docker cp notinspec-postgres-1:/tmp/before-migration.dump /data/backups/
```

## What the worker does with an upload

Three switches in `/opt/notinspec/.env`, all off by default. Change one, then *Re-run all jobs* on the Deploy run of the version that is running now ([Rollback / redeploy](#rollback--redeploy): the same commit and images). Not `docker compose up -d worker` by hand: without `TAG` it pulls `:latest`, not the deployed version.

| Variable | `1` means |
|---|---|
| `NOTINSPEC_UPLOADS_ENABLED` | `api` takes uploads and `worker` ingests them ([hosted-ci.md](hosted-ci.md)) |
| `NOTINSPEC_HOSTED_CLAIMS` | claims with the FIIT extractors and NLI after ingestion (needs `FIIT_API_KEY`); L2 needs it |
| `NOTINSPEC_HOSTED_EVALUATION` | the models under test answer the test items and the answers are evaluated (needs `FIIT_API_KEY`) |

`NOTINSPEC_EVALUATION_ITEMS_PER_LEVEL` caps the items per level in hosted evaluation; empty means all.

`NOTINSPEC_ANSWERS_PER_ITEM` is k, the answers of each item in `gold` (its paraphrases first, [SCORING_PLAN.md](SCORING_PLAN.md) §4.1); `none` is asked once. Empty means 3, so an item takes 4 requests per model. Set `1` to ask each item once per mode (2 requests, as before k), for example when the proxy returns 429 too often: change `deploy/.env` and re-run Deploy. A value that is not an integer ≥ 1 stops hosted evaluation with an error naming the variable.

The models under test of a hosted run are on the FIIT proxy (SPEC §8): `qwen3.8-flash-next`, `gpt-6-luna-fiit` and `deepseek-v4.1-flash-openrouter`. Luna and DeepSeek are paid from the team's key. `NOTINSPEC_EVALUATION_MODELS` (comma-separated) picks some of them for new runs, for example `qwen3.8-flash-next` alone to spend nothing; empty means all three. A model outside `FIIT.allowed_models` is left out with an error in the worker's log; if none is left, hosted evaluation is off (uploads, ingestion and claims go on). `NOTINSPEC_EVALUATION_COST_CAP_USD` caps what one run spends on the paid models, in dollars; empty means 1 $ (a 40-item run costs ~0.10–0.20 $ per paid model). Past the cap Luna and DeepSeek are `unavailable` with the reason, qwen (free) answers the rest, and the run ends normally; a resumed run counts what it spent before. A project whose `allowed_models` is configured runs only the models it lists; `deploy/demo-project.sh` lists all three. A paused run resumes with the models it started with; one paused on Groq before the move (the old `NOTINSPEC_EVALUATION_MODEL`, now gone) is not resumed and ends without models. The models answer at the same time, one thread each. With jev the answers are graded in parallel too; with the local NLI model one at a time. There is no fallback provider: when the proxy is down, the models stop like on any provider error. Groq stays for the CLI (`--provider groq`).

`NOTINSPEC_SLACK_WEBHOOK_URL` is a Slack incoming webhook (`https://hooks.slack.com/…`) for the docs score's alerts ([SCORING_PLAN.md](SCORING_PLAN.md) §8): model drift (a model's sentinel items dropped, z < −3, only with `calibration: on`) and slow docs drift (the CUSUM over merged PRs). Empty means off: the worker only logs the alert. An alert only warns, and a failed send never fails a run. A URL that is not `https://` is logged as an error and turns alerts off; the worker goes on. It replaces the unused `SLACK_WEBHOOK_URL`, which compose still reads when the new name is unset, so a `.env` with the old name keeps working.

With `calibration: on` (`notinspec db add-project … --calibration on`) the worker also replays a new model over the project's latest main runs (at most 100, until it has 30 steps), a few main runs per minute on its own timer, from the stored run folders (`NOTINSPEC_RUNS_DIR`; no Sphinx build). Each step costs the model's answers to the items that changed; paid models count against `NOTINSPEC_EVALUATION_COST_CAP_USD` per replayed run, and the whole job against `NOTINSPEC_REPLAY_COST_CAP_USD` (empty means 2 $; `calibration_replay.spent_usd`). At the job's cap it ends `done` with the reason in `detail`, so the model stays in base mode until enough normal main runs give it steps; asking for the replay again starts a new budget. Worst case without the job cap: up to 101 main runs × the per-run cap per paid model (≈ 100 $ for one of Luna or DeepSeek at 1 $), all on the team's FIIT key; with it, at most `NOTINSPEC_REPLAY_COST_CAP_USD` per paid model and project, plus the answers in flight (a few cents). A replay that stops (quota, provider down) waits 15 minutes; a model that is unavailable (the cost cap, the proxy refused it) and an error back off and fail the job after 5 attempts, `failed` in `calibration_replay` with the reason. A main run counts as replayed only when the model ended `done` in it. Switching calibration on queues a replay for every current model of the project.

The replay and the run queue share one evaluation (and, with `NLI_PROVIDER=local`, one DeBERTa), so they never run at the same time: a lock in the worker keeps them apart, and a replay pass starts only when no run waits and ends before its next main run when one comes in. A run therefore waits at most for the one main run a replay is asking.

A replay writes into old main runs: the replayed model's answers (in `gold` only, not `none`) and their calls are added to them, so the cost shown on an old run's page grows after a replay, and that model has only `gold` there.

`NLI_PROVIDER` picks the NLI for hosted claims: `jev` (default, FIIT proxy) or `local` (DeBERTa on the CPU; the model must be on the `hf-models` volume, see [NLI model](#nli-model-spec-64-12)). `NOTINSPEC_JEV_COST_CAP_USD` caps what one run spends on jev, in dollars; empty means 1 $. Change them like the switches above.

## Demo runs (docs/plans/demo-cli-web.md)

The site's run list (`/api/demo/runs`) reads folders on the volume `demo-runs`: read-only in `api`, writable at `/runs` in `worker`. Shortcut: files, not Postgres, until the DB models are settled (SPEC §18).

**Make a run on the VM** (in the running worker, as `app`, which owns `/runs`):

```sh
TAG=$(sudo docker inspect -f '{{.Config.Image}}' notinspec-worker-1 | cut -d: -f2)   # deployed commit
sudo docker exec -e NOTINSPEC_COMMIT=$TAG notinspec-worker-1 \
  notinspec demo --config core/examples/sphinx/trio/notinspec.yaml --runs-dir /runs --no-claims
```

With claims (urllib3, reuses the answers of the FIIT extractors stored in run 009, so these pages need no LLM call; `FIIT_API_KEY` in `/opt/notinspec/.env` is needed only for chunks not in the store, e.g. after the pages or the prompt changed; NLI takes minutes on the CPU):

```sh
sudo docker exec -e NOTINSPEC_COMMIT=$TAG notinspec-worker-1 \
  notinspec demo --config core/examples/sphinx/urllib3/notinspec.yaml --runs-dir /runs \
  --source user-guide --source reference/urllib3.util --source v2-migration-guide \
  --claims-store experiments/nli/runs/009-fiit-urllib3-demo/claims-store.jsonl
```

**Copy runs made on a laptop** (the API needs only `run.json` in each folder):

```powershell
# on the laptop, from the repo root
ssh notinspec 'mkdir -p /tmp/demo-runs'
Get-ChildItem tmp/runs -Directory | ForEach-Object { ssh notinspec "mkdir -p /tmp/demo-runs/$($_.Name)"; scp "$($_.FullName)/run.json" "notinspec:/tmp/demo-runs/$($_.Name)/" }
```

```sh
# on the VM
sudo docker cp /tmp/demo-runs/. notinspec-worker-1:/runs/ && rm -rf /tmp/demo-runs
```

**Import the runs into the database** (once after the database went live, and after copying more runs; already imported run IDs are skipped):

```sh
sudo docker exec notinspec-worker-1 notinspec db import-runs /runs
```

**List or delete runs:** `sudo docker exec notinspec-worker-1 ls /runs`, `sudo docker exec -u root notinspec-worker-1 rm -rf /runs/<run id>`. `-u root` because `docker cp` writes as root. Every deploy runs `chown -R app /runs`, so copied runs belong to `app` again after the next one.

## Sphinx XML of any project (live demo)

GitHub → Actions → *Build Sphinx XML* → *Run workflow* with a public repository (`owner/name`) and optionally a ref and the docs folder ([build-xml.yml](../.github/workflows/build-xml.yml)). The build runs the project's code, so it never runs on the VM (SPEC §1.1). On the GitHub-hosted runner it runs only in a `python` container (3.12 by default, so Sphinx 9.1 like the pilots): non-root, no capabilities, no env, no token and no Docker socket. On the runner host it could read the runner's Actions token and poison `main`'s cache, which the production images are built from. Symlinks and special files the container leaves in `out/` are deleted before the upload.

- [build_sphinx_xml.py](../.github/scripts/build_sphinx_xml.py) finds the docs and their dependencies: `.readthedocs.yaml` first, then a `docs` extra or group and the usual requirements files.
- **Sphinx is always 9.x.** A project that pins an older Sphinx is built with 9.x anyway. When one of its pinned extensions needs the old Sphinx, that extension is unpinned. The job summary says what was changed.
- The artifact `sphinx-xml` holds `xml/` with `build-env.txt`, `notinspec.yaml`, `build-warnings.txt` and `build.log`. With that folder, `notinspec demo --config <it>/notinspec.yaml` works as is.
- The `check` job reads the result with our reader and writes the number of chunks, symbols and reader warnings to the summary.
- A PR that changes the builder builds `pytest-dev/pluggy` as a smoke test.

Tried on 2026-11-30 (default branches, Sphinx 9.1.1): attrs, click, marshmallow, more-itertools, rich, structlog, requests, flask, arrow and pluggy all build and read. Five of them pin Sphinx < 9.

### A project through the hosted path (live demo, #106)

```sh
sh deploy/demo-project.sh owner/name [docs-dir]
```

From a laptop with `gh` (member of 19BROS, scopes `repo` and `workflow`) and `ssh notinspec`. It forks the project into 19BROS as `demo-<name>`, turns its own workflows off, adds [demo/notinspec.yml](../deploy/demo/notinspec.yml) as the only workflow, registers the fork with `notinspec db add-project` on the VM and starts the run. That workflow calls the builder above (`workflow_call`), then a separate job, the only one with `id-token: write`, uploads the XML with the Action, so the project's code never sees the OIDC token. Uploads must be on (`NOTINSPEC_UPLOADS_ENABLED=1`). Running it again for the same project reuses the fork and the registration. Delete a demo fork with `gh repo delete 19BROS/demo-<name>` (its project row and runs stay in the DB).

## Backups (SPEC §6)

The `backup` service (in [deploy/docker-compose.yml](../deploy/docker-compose.yml)) runs `pg_dump` on start and every 24 h after that. It writes to `/data/backups/notinspec-<UTC time>.dump` and deletes dumps older than 14 days.

In the same pass it copies the `uploads` volume to `/data/backups/uploads/`: the uploaded input archives (`<sha256>.tar.gz`, which the database points to) and the JSONL journal of raw LLM calls (`calls/`, the fallback copy when a database write fails). Only new and grown files are copied and nothing is pruned, because archives never change and journals are append-only. So this folder grows with every upload (at most 25 MiB each); watch `df -h /data`.

**Check it works:**

```sh
ls -lh /data/backups /data/backups/uploads
sudo docker logs notinspec-backup-1     # expect "backup ok: ..." and "uploads backup ok"
```

**Off-machine copy (manual for now).** The dumps are on the same VM as the database. If the VM is lost, they are lost too. Until an automatic off-site target is chosen, pull the newest dump to your PC regularly, **at least weekly once real runs start**:

```powershell
$f = ssh notinspec 'ls -t /data/backups/*.dump | head -1'
scp "notinspec:$f" .
```

**Restore** (replaces the current database contents):

```sh
sudo docker cp /data/backups/<file>.dump notinspec-postgres-1:/tmp/restore.dump
sudo docker exec notinspec-postgres-1 pg_restore -U notinspec -d notinspec --clean --if-exists /tmp/restore.dump
```

Restore the uploads too (adds the backed-up files to the volume, overwrites none that are newer):

```sh
sudo docker run --rm -v notinspec_uploads:/uploads -v /data/backups/uploads:/src:ro postgres:17 cp -a -u /src/. /uploads/
```

Test a restore once before real data exists. A backup that was never restored is a guess.

## Giving a teammate SSH access

Ask for their **public** key (`~/.ssh/id_ed25519.pub` or similar), then on the VM:

```sh
echo 'ssh-ed25519 AAAA... name@team' >> ~/.ssh/authorized_keys
```

(OpenStack's *Import Public Key* rejects ed25519 keys. That only matters for the OpenStack dashboard; `authorized_keys` accepts them fine.)

## Gotchas we already hit

- **`cd /home/deploy/...` says Permission denied** as `ubuntu`. Home folders are private on Ubuntu 24.04. Use `sudo bash -c 'cd /home/deploy/actions-runner && ...'`.
- **sudo asks for a password**: you are logged in as `deploy` (which has none). `exit` back to `ubuntu`.
- **Deploy queued forever**: the runner is offline. Check its service (above). GitHub cancels queued jobs after 24 h, so re-run *Deploy* afterwards.
- **Uploads get `429`**: nginx allows `POST /api/uploads` and `/api/pr-closed` 10 times a minute per client IP, with a burst of 10 ([deploy/nginx.conf](../deploy/nginx.conf)). `sudo docker logs notinspec-web-1 2>&1 | grep limiting` shows who hit it.
- **Never publish Postgres's port** in Compose. 5432 is open on the FIIT firewall, so publishing it exposes the database to the network.
- **Never run `mkfs` on `/dev/vdb` again.** It holds all data.

## Rebuilding the VM from scratch

Only if the instance is lost. Then restore the database from your off-machine dump.

1. OpenStack: launch `notinspec` from image `noble-server-cloudimg-amd64`, flavor `fiit.fiit-tp2026-team19`, boot volume ~40 GB (*Delete on instance delete: No*), security group `default` (already allows 22/80/443), your key pair. Create and attach an empty ~60 GB volume.
2. Data disk + Docker:
   ```sh
   sudo mkfs.ext4 -L notinspec-data /dev/vdb     # NEW empty disk only
   sudo mkdir -p /data && echo 'LABEL=notinspec-data /data ext4 defaults,nofail 0 2' | sudo tee -a /etc/fstab
   sudo systemctl daemon-reload && sudo mount /data
   sudo mkdir -p /etc/docker && echo '{"data-root": "/data/docker", "log-driver": "local"}' | sudo tee /etc/docker/daemon.json
   sudo apt-get update && sudo apt-get install -y docker.io docker-compose-v2
   ```
3. Deploy user + secrets:
   ```sh
   sudo useradd -m -s /bin/bash -G docker deploy
   sudo mkdir -p /opt/notinspec
   sudo tee /opt/notinspec/.env > /dev/null <<EOF
   POSTGRES_PASSWORD=$(openssl rand -hex 24)
   NOTINSPEC_APP_PASSWORD=$(openssl rand -hex 24)
   IMAGE_OWNER=19bros
   WEB_PORT=80
   HTTPS_PORT=443
   SITE_ADDRESS=147-175-151-17.sslip.io
   FIIT_API_KEY=
   GROQ_API_KEY=
   NOTINSPEC_SLACK_WEBHOOK_URL=
   INGEST_TOKEN=$(openssl rand -hex 24)
   EOF
   sudo chown -R deploy:deploy /opt/notinspec && sudo chmod 600 /opt/notinspec/.env
   ```
   When restoring a dump, the new password is fine: `pg_restore` doesn't care.
4. Runner: remove the old offline runner in GitHub (Settings → Actions → Runners), then *New self-hosted runner* → Linux x64. As `deploy` (`sudo -iu deploy`), run the page's download commands and
   `./config.sh --url https://github.com/19BROS/not-in-spec --token <TOKEN> --labels notinspec-deploy --name notinspec-vm --unattended`.
   Then as `ubuntu`:
   `sudo bash -c 'cd /home/deploy/actions-runner && ./svc.sh install deploy && ./svc.sh start'`
5. GitHub → Actions → *Deploy* → re-run the latest successful run.
