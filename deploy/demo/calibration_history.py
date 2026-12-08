#!/usr/bin/env python3
"""Night test of the docs score's calibration on the demo fork 19BROS/demo-pluggy.

    python3 deploy/demo/calibration_history.py [--dry-run] baseline
    python3 deploy/demo/calibration_history.py [--dry-run] steps [N]     # default 22
    python3 deploy/demo/calibration_history.py status
    python3 deploy/demo/calibration_history.py [--dry-run] prs
    python3 deploy/demo/calibration_history.py [--dry-run] rerun

Runbook: docs/plans/night-test-2026-12-08.md. Run from the repo root on a laptop with `gh`
signed in as a member of 19BROS (scopes `repo` and `workflow`) and git. Standard library only.

- `baseline`: one main run (`workflow_dispatch` on main), waited for on GitHub and on the server.
- `steps [N]`: edits 1..N of deploy/demo/calibration-edits/, one at a time: commit
  "docs: …" on main of the fork, push (never forced), `workflow_dispatch`, wait until the server
  run is `done`. Each commit carries `Calibration-edit: <file name>`, so a re-run skips what is on
  main already and continues; a pushed edit whose run never started is started first.
- `status`: the project's calibration switch and each model's state and steps.
- `prs`: two PRs in the fork (deploy/demo/calibration-prs/: `bad` and `neutral`), waits for both
  server runs and prints the docs score lines of their PR comments.
- `rerun`: re-runs the bad PR's latest run; the server must reuse every answer (0 new).
- `--dry-run`: nothing is pushed or started: the edits are applied to a temporary clone and
  `git diff --stat` is printed.

Commits and pushes in the fork use the clone in NIS_NIGHT_DIR (default
~/.cache/notinspec-night/demo-pluggy). The server is NOTINSPEC_URL (default the VM).
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

REPO = "19BROS/demo-pluggy"
REPO_ID = 1479563978
PROJECT = "pluggy"
WORKFLOW = "notinspec.yml"
BRANCH = "main"
SERVER = os.environ.get("NOTINSPEC_URL", "https://147-175-151-17.sslip.io").rstrip("/")
HERE = Path(__file__).resolve().parent
EDITS = HERE / "calibration-edits"
PRS = HERE / "calibration-prs"
PR_BRANCHES = {"bad": "docs/registration-and-calls", "neutral": "docs/result-wording"}
MARKER = "Calibration-edit:"
DEFAULT_STEPS = 22
POLL_S = 20
GH_TIMEOUT = timedelta(minutes=90)
SERVER_TIMEOUT = timedelta(minutes=90)


class Fail(Exception):
    """A stop with a message for the person running the script."""


@dataclass(frozen=True)
class Patch:
    path: Path
    subject: str

    @property
    def name(self) -> str:
        return self.path.stem

    @property
    def marker(self) -> str:
        return f"{MARKER} {self.name}"


def read_patch(path: Path) -> Patch:
    """A patch file: its first line is the commit subject ("docs: …"), a blank line, the diff."""
    lines = path.read_text(encoding="utf-8").splitlines()
    if len(lines) < 3 or not lines[0].startswith("docs: ") or lines[1] != "":
        raise Fail(f"{path}: the first line must be 'docs: <subject>', then a blank line")
    if not any(line.startswith("diff --git ") for line in lines):
        raise Fail(f"{path}: no diff in it")
    return Patch(path, lines[0])


def read_edits(folder: Path = EDITS) -> list[Patch]:
    """The numbered edits (NN-name.patch) in order, numbered 01, 02, … without gaps."""
    patches = [read_patch(p) for p in sorted(folder.glob("*.patch"))]
    for i, patch in enumerate(patches, 1):
        if not patch.name.startswith(f"{i:02d}-"):
            raise Fail(f"{patch.path}: expected number {i:02d}")
    return patches


def server_run_id(gh_run_id: int, attempt: int, repo_id: int = REPO_ID) -> str:
    """The server's run ID of a GitHub run (`gh-<repository id>-<run id>-<attempt>`)."""
    return f"gh-{repo_id}-{gh_run_id}-{attempt}"


def score_lines(comment_md: str | None) -> list[str]:
    """The docs score block of a PR comment: from the 'Docs score' line to the end of its table."""
    if not comment_md:
        return []
    lines = comment_md.splitlines()
    start = next((i for i, line in enumerate(lines) if "Docs score" in line), None)
    if start is None:
        return []
    out: list[str] = []
    fences = 0
    for line in lines[start:]:
        if line.startswith("<!--") or (out and fences == 0 and line == "" and len(out) > 1):
            break
        if line.startswith("```"):
            fences += 1
            if fences == 2:
                break
            continue
        if line or fences:
            out.append(line)
    return out


def step_detail(run: dict[str, Any], step: str) -> str:
    for s in run.get("steps") or []:
        if s.get("id") == step:
            return f"{s.get('status')}: {s.get('detail') or ''}".rstrip(": ")
    return "-"


# --- processes and HTTP --------------------------------------------------------------------


def sh(args: Sequence[str], cwd: Path | None = None, check: bool = True) -> str:
    try:
        done = subprocess.run(
            list(args), cwd=cwd, capture_output=True, text=True, encoding="utf-8", check=False
        )
    except FileNotFoundError as e:
        raise Fail(f"{args[0]} is not installed or not on PATH") from e
    if check and done.returncode != 0:
        raise Fail(f"`{' '.join(args)}` failed ({done.returncode}):\n{done.stderr.strip()}")
    return done.stdout.strip()


def gh_json(args: Sequence[str]) -> Any:
    return json.loads(sh(["gh", *args]) or "null")


def api(path: str) -> Any | None:
    """GET on the server; None on 404 (a run the server has not accepted yet)."""
    request = urllib.request.Request(SERVER + path, headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise Fail(f"GET {path}: HTTP {e.code}") from e
    except (urllib.error.URLError, TimeoutError) as e:
        raise Fail(f"GET {SERVER}{path}: {e}") from e


def log(message: str) -> None:
    print(f"[{datetime.now():%H:%M:%S}] {message}", flush=True)


def preflight() -> None:
    if subprocess.run(["gh", "auth", "status"], capture_output=True, check=False).returncode:
        raise Fail("gh is not signed in: run `gh auth login` (a member of 19BROS)")
    repo_id = gh_json(["api", f"repos/{REPO}", "--jq", ".id"])
    if repo_id != REPO_ID:
        raise Fail(f"{REPO} has ID {repo_id}, expected {REPO_ID}")
    health = api("/api/health")
    if health is None:
        raise Fail(f"{SERVER}/api/health answers 404")


# --- GitHub runs and server runs -----------------------------------------------------------


def head_sha(branch: str = BRANCH) -> str:
    return str(gh_json(["api", f"repos/{REPO}/commits/{branch}", "--jq", ".sha"]))


def find_gh_run(sha: str, event: str, since: datetime | None = None) -> dict[str, Any] | None:
    runs = gh_json(
        [
            "run", "list", "-R", REPO, "-w", WORKFLOW, "-e", event, "-L", "20",
            "--json", "databaseId,headSha,createdAt,attempt,status,conclusion,url",
        ]
    )  # fmt: skip
    for run in runs or []:
        created = datetime.fromisoformat(run["createdAt"].replace("Z", "+00:00"))
        if run["headSha"] == sha and (since is None or created >= since):
            return dict(run)
    return None


def wait_gh_run(sha: str, event: str, since: datetime | None) -> dict[str, Any]:
    """Wait for the GitHub run of `sha` to appear and finish; stop when it did not succeed."""
    deadline = datetime.now(UTC) + GH_TIMEOUT
    run = None
    while run is None:
        run = find_gh_run(sha, event, since)
        if run is None:
            if datetime.now(UTC) > deadline:
                raise Fail(f"no {event} run of {WORKFLOW} for {sha[:7]} appeared on GitHub")
            time.sleep(5)
    log(f"GitHub run {run['url']}")
    while run["status"] != "completed":
        if datetime.now(UTC) > deadline:
            raise Fail(f"GitHub run {run['url']} did not finish in {GH_TIMEOUT}")
        time.sleep(POLL_S)
        run = gh_json(
            [
                "run", "view", str(run["databaseId"]), "-R", REPO,
                "--json", "databaseId,headSha,createdAt,attempt,status,conclusion,url",
            ]
        )  # fmt: skip
    if run["conclusion"] != "success":
        raise Fail(f"GitHub run {run['url']} ended {run['conclusion']}: read its log")
    return dict(run)


def wait_server(run_id: str) -> dict[str, Any]:
    """Poll GET /api/runs/{run_id} until `done`; stop on `error` or the timeout."""
    deadline = datetime.now(UTC) + SERVER_TIMEOUT
    last = ""
    while True:
        run = api(f"/api/runs/{run_id}")
        status = run["status"] if run else "not uploaded yet"
        current = next(
            (s for s in (run or {}).get("steps") or [] if s.get("status") == "running"), None
        )
        line = status + (f" · {current['id']}: {current.get('detail') or ''}" if current else "")
        if line != last:
            log(f"{run_id}: {line}")
            last = line
        if run and status == "done":
            return dict(run)
        if run and status == "error":
            raise Fail(f"{run_id} ended in error: {run.get('error')} ({run.get('error_kind')})")
        if datetime.now(UTC) > deadline:
            raise Fail(f"{run_id} is not done after {SERVER_TIMEOUT} ({status})")
        time.sleep(POLL_S)


def run_main(sha: str) -> dict[str, Any]:
    """Start a main run of `sha` (the head of main), wait for it and print what it stored."""
    since = datetime.now(UTC) - timedelta(seconds=5)
    started = time.monotonic()
    sh(["gh", "workflow", "run", WORKFLOW, "-R", REPO, "--ref", BRANCH])
    log(f"workflow_dispatch on {REPO}@{sha[:7]}")
    gh_run = wait_gh_run(sha, "workflow_dispatch", since)
    run_id = server_run_id(gh_run["databaseId"], gh_run["attempt"])
    run = wait_server(run_id)
    minutes = (time.monotonic() - started) / 60
    log(f"{run_id} done in {minutes:.1f} min")
    print(f"    models: {step_detail(run, 'models')}")
    print(f"    score:  {step_detail(run, 'score')}")
    return run


def print_status() -> None:
    history = api(f"/api/projects/{PROJECT}/score-history")
    if history is None:
        raise Fail(f"GET /api/projects/{PROJECT}/score-history: 404 (is the docs score deployed?)")
    print(f"{PROJECT}: calibration {history['calibration']}")
    for m in history["models"]:
        print(f"    {m['model']:<34} {m['state']:<12} {m['steps']:>3} steps")


# --- the fork's clone ----------------------------------------------------------------------


def work_clone() -> Path:
    folder = Path(
        os.environ.get("NIS_NIGHT_DIR", Path.home() / ".cache" / "notinspec-night" / "demo-pluggy")
    )
    if not (folder / ".git").is_dir():
        folder.parent.mkdir(parents=True, exist_ok=True)
        sh(["gh", "repo", "clone", REPO, str(folder), "--", "-q"])
    if sh(["git", "status", "--porcelain"], cwd=folder):
        raise Fail(f"{folder} has local changes: commit or remove them first")
    sh(["git", "fetch", "-q", "origin"], cwd=folder)
    sh(["git", "checkout", "-q", "-B", BRANCH, f"origin/{BRANCH}"], cwd=folder)
    return folder


def temp_clone() -> Path:
    folder = Path(tempfile.mkdtemp(prefix="nis-night-")) / "demo-pluggy"
    sh(["git", "clone", "-q", "--branch", BRANCH, f"https://github.com/{REPO}.git", str(folder)])
    sh(["git", "config", "user.name", "dry run"], cwd=folder)
    sh(["git", "config", "user.email", "dry-run@localhost"], cwd=folder)
    return folder


def on_main(clone: Path) -> str:
    """The commit messages on main, to find the edits already pushed."""
    return sh(["git", "log", "--format=%B", f"origin/{BRANCH}"], cwd=clone)


def apply(clone: Path, patch: Patch, *, trailer: bool) -> None:
    result = subprocess.run(
        ["git", "apply", "--check", str(patch.path)],
        cwd=clone,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode:
        raise Fail(f"{patch.path.name} does not apply on {REPO}:\n{result.stderr.strip()}")
    sh(["git", "apply", str(patch.path)], cwd=clone)
    message = ["-m", patch.subject] + (["-m", patch.marker] if trailer else [])
    sh(["git", "commit", "-q", "-a", *message], cwd=clone)


def cleanup(clone: Path) -> None:
    shutil.rmtree(clone.parent, ignore_errors=True)


# --- subcommands ---------------------------------------------------------------------------


def baseline(dry_run: bool) -> None:
    if dry_run:
        print(f"would run: gh workflow run {WORKFLOW} -R {REPO} --ref {BRANCH}")
        print(f"then wait for the GitHub run and GET {SERVER}/api/runs/<run id> until done")
        return
    run_main(head_sha())


def steps(count: int, dry_run: bool) -> None:
    edits = read_edits()
    if not 1 <= count <= len(edits):
        raise Fail(f"steps takes 1..{len(edits)} (there are {len(edits)} edits), not {count}")
    clone = temp_clone() if dry_run else work_clone()
    try:
        history = on_main(clone)
        done = [e for e in edits[:count] if e.marker in history]
        todo = [e for e in edits[:count] if e.marker not in history]
        if done:
            log(f"{len(done)} edits already on {BRANCH} (last {done[-1].name}), skipped")
        if not dry_run and done:
            sha = sh(["git", "rev-parse", "HEAD"], cwd=clone)
            last = sh(["git", "log", "-1", "--format=%B"], cwd=clone)
            if MARKER in last and find_gh_run(sha, "workflow_dispatch") is None:
                log(f"{done[-1].name} was pushed but never run: starting its run")
                run_main(sha)
        for i, patch in enumerate(todo, len(done) + 1):
            log(f"step {i}/{count}: {patch.name}: {patch.subject}")
            apply(clone, patch, trailer=True)
            if dry_run:
                print(sh(["git", "diff", "--stat", "HEAD~1"], cwd=clone))
                continue
            sh(["git", "push", "-q", "origin", f"HEAD:{BRANCH}"], cwd=clone)
            run_main(sh(["git", "rev-parse", "HEAD"], cwd=clone))
        log(f"{len(todo)} edits {'checked' if dry_run else 'pushed and run'}")
        if not dry_run:
            print_status()
    finally:
        if dry_run:
            cleanup(clone)


def find_pr(branch: str) -> dict[str, Any] | None:
    found = gh_json(
        [
            "pr", "list", "-R", REPO, "--head", branch, "--state", "all",
            "--json", "number,url,headRefOid,state",
        ]
    )  # fmt: skip
    return dict(found[0]) if found else None


def prs(dry_run: bool) -> None:
    patches = {kind: read_patch(PRS / f"{kind}.patch") for kind in PR_BRANCHES}
    clone = temp_clone() if dry_run else work_clone()
    try:
        if dry_run:
            # the PRs are opened after the steps, so check them on top of every edit
            history = on_main(clone)
            for edit in read_edits():
                if edit.marker not in history:
                    apply(clone, edit, trailer=True)
        base = sh(["git", "rev-parse", "HEAD"], cwd=clone)
        opened: dict[str, tuple[dict[str, Any], datetime]] = {}
        for kind, patch in patches.items():
            branch = PR_BRANCHES[kind]
            sh(["git", "checkout", "-q", "-B", branch, base], cwd=clone)
            if dry_run:
                apply(clone, patch, trailer=False)
                print(f"{kind}: would push {branch} and open a PR '{patch.subject[6:]}'")
                print(sh(["git", "diff", "--stat", "HEAD~1"], cwd=clone))
                continue
            pr = find_pr(branch)
            if pr is not None:
                log(f"{kind}: PR exists: {pr['url']} ({pr['state']}), not opened again")
                opened[kind] = (pr, datetime.min.replace(tzinfo=UTC))
                continue
            if sh(["git", "ls-remote", "--heads", "origin", branch], cwd=clone):
                raise Fail(f"branch {branch} exists in {REPO} without a PR: delete it first")
            apply(clone, patch, trailer=False)
            since = datetime.now(UTC) - timedelta(seconds=5)
            sh(["git", "push", "-q", "origin", branch], cwd=clone)
            body = "Docs update." if kind == "neutral" else "Updates the API docs."
            url = sh(
                [
                    "gh", "pr", "create", "-R", REPO, "--base", BRANCH, "--head", branch,
                    "--title", patch.subject[6:].capitalize(), "--body", body,
                ]
            )  # fmt: skip
            log(f"{kind}: {url}")
            found = find_pr(branch)
            assert found is not None
            opened[kind] = (found, since)
        if dry_run:
            return
        sh(["git", "checkout", "-q", BRANCH], cwd=clone)
        for kind, (pr, since) in opened.items():
            gh_run = wait_gh_run(pr["headRefOid"], "pull_request", since)
            run_id = server_run_id(gh_run["databaseId"], gh_run["attempt"])
            run = wait_server(run_id)
            print(f"{kind} PR {pr['url']} · {run_id}")
            print(f"    models: {step_detail(run, 'models')}")
            print(f"    score:  {step_detail(run, 'score')}")
            for line in score_lines(run.get("comment_md")) or ["(no docs score in the comment)"]:
                print(f"    {line}")
    finally:
        if dry_run:
            cleanup(clone)


def rerun(dry_run: bool) -> None:
    pr = None if dry_run else find_pr(PR_BRANCHES["bad"])
    if dry_run:
        print("would re-run the bad PR's latest GitHub run and wait for its new server run")
        return
    if pr is None:
        raise Fail("no bad PR: run `prs` first")
    gh_run = find_gh_run(pr["headRefOid"], "pull_request")
    if gh_run is None:
        raise Fail(f"no run of {pr['url']} found")
    sh(["gh", "run", "rerun", str(gh_run["databaseId"]), "-R", REPO])
    log(f"re-run of {gh_run['url']} (attempt {gh_run['attempt'] + 1})")
    started = time.monotonic()
    deadline = datetime.now(UTC) + GH_TIMEOUT
    while True:
        time.sleep(POLL_S)
        view = gh_json(
            [
                "run", "view", str(gh_run["databaseId"]), "-R", REPO,
                "--json", "attempt,status,conclusion,url",
            ]
        )  # fmt: skip
        if view["attempt"] > gh_run["attempt"] and view["status"] == "completed":
            break
        if datetime.now(UTC) > deadline:
            raise Fail(f"the re-run of {gh_run['url']} did not finish")
    if view["conclusion"] != "success":
        raise Fail(f"the re-run of {gh_run['url']} ended {view['conclusion']}")
    run_id = server_run_id(gh_run["databaseId"], view["attempt"])
    run = wait_server(run_id)
    log(f"{run_id} done in {(time.monotonic() - started) / 60:.1f} min")
    print(f"    models: {step_detail(run, 'models')}   (expect '… reused · 0 new')")
    for line in score_lines(run.get("comment_md")):
        print(f"    {line}")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--dry-run", action="store_true", help="push and start nothing")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("baseline", help="one main run")
    step_parser = commands.add_parser("steps", help="edits 1..N, one main run each")
    step_parser.add_argument("count", nargs="?", type=int, default=DEFAULT_STEPS, metavar="N")
    commands.add_parser("status", help="the models' calibration states and steps")
    commands.add_parser("prs", help="the bad and the neutral PR")
    commands.add_parser("rerun", help="re-run the bad PR (0 new answers expected)")
    args = parser.parse_args(argv)
    try:
        if not args.dry_run:
            preflight()
        if args.command == "baseline":
            baseline(args.dry_run)
        elif args.command == "steps":
            steps(args.count, args.dry_run)
        elif args.command == "status":
            print_status()
        elif args.command == "prs":
            prs(args.dry_run)
        elif args.command == "rerun":
            rerun(args.dry_run)
    except Fail as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nstopped; run the same command again to continue", file=sys.stderr)
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
