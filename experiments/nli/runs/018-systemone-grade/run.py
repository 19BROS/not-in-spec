# ruff: noqa: E501  (one-off experiment script)
"""Run 018: L2 evaluation (run 014's amendment 2) through the core on `/v1/systemone`.

The core path, nothing re-implemented: `evaluate_l2` with a `JevNli` on a real `JevClient`, so
`JevGrade` grades and `JevNli` confirms each `correct`, as the product does (PR #152). The core's
`Budget(1.0)` is the hard cap; spend of earlier invocations is charged to it at start.

Rule (plan.md, committed before any request): passes iff on run 014's 1 000 answers accuracy
>= 84 % and <= 3 false `correct`, and on run 013's 192 <= 2 false `correct`.

Files (append-only): `responses-jev-systemone.jsonl` (every HTTP request and response; a 200
answer there is reused by a rerun at no cost), `calls.jsonl` (the core's call log). Written:
`results-<set>.jsonl` (per answer), `analysis.txt`.

usage (from the repo root): uv run python experiments/nli/runs/018-systemone-grade/run.py [--env PATH/.env]
The key is FIIT_API_KEY from the environment, else from deploy/.env (or --env); never printed.
"""

import json
import os
import statistics
import sys
import threading
import time
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx2

from notinspec.claims.store import JsonlCallLog
from notinspec.inventory import Source
from notinspec.jev import JEV, Budget, JevClient, JevNli
from notinspec.jev.client import prompt_hash
from notinspec.jev.grade import grade_state
from notinspec.jev.nli import v0_state
from notinspec.nli.scores import ARGMAX
from notinspec.tasks import ClaimReference, Subject, TaskText
from notinspec.tasks import TestItem as Item
from notinspec.tasks.l2 import premise
from notinspec.tasks.l2_eval import L2Answer, evaluate_l2

HERE = Path(__file__).parent
RUNS = HERE.parent
ROOT = RUNS.parent.parent.parent
LOG = HERE / "responses-jev-systemone.jsonl"
CALLS = HERE / "calls.jsonl"
CAP_USD = 1.0
SETS = {
    "e014": (
        RUNS / "014-larger-eval/labels/e-sheet.jsonl",
        RUNS / "014-larger-eval/labels/e.json",
        [(RUNS / "014-larger-eval/responses-jev-e-grade.jsonl", "e-grade")],
        [(RUNS / "014-larger-eval/responses-jev-e.jsonl", "e")],
    ),
    "e013": (
        RUNS / "013-jev-vs-deberta/labels/e-sheet.jsonl",
        RUNS / "013-jev-vs-deberta/labels/e.json",
        [(RUNS / "014-larger-eval/responses-jev-e013-grade.jsonl", "e013-grade")],
        [(RUNS / "013-jev-vs-deberta/responses-jev-e.jsonl", "e")],
    ),
}
# rule of plan.md
MIN_ACCURACY_014, MAX_FALSE_014, MAX_FALSE_013 = 0.84, 3, 2


def rows(path: Path) -> list[dict[str, Any]]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


def load_key(env_file: Path) -> str:
    key = os.environ.get("FIIT_API_KEY", "").strip()
    if key:
        return key
    for line in env_file.read_text(encoding="utf-8").splitlines():
        name, sep, value = line.partition("=")
        if sep and name.strip() == "FIIT_API_KEY":
            return value.strip().strip('"')
    raise SystemExit(f"FIIT_API_KEY not in the environment or {env_file}")


def logged_cost(r: dict[str, Any]) -> float:
    """What a logged request cost: the reported cost, else (a 200 without one) the core's estimate."""
    if r.get("cost") is not None:
        return float(r["cost"])
    return JEV.unknown_cost_usd if r.get("status") == 200 else 0.0


class LoggingTransport(httpx2.BaseTransport):
    """The real transport, every exchange appended to LOG; a body already answered 200 there is
    answered from it (cost 0, so the budget is not charged twice)."""

    KEEP = ("content-type", "x-litellm-response-cost", "retry-after")

    def __init__(self) -> None:
        self.inner = httpx2.HTTPTransport()
        self.lock = threading.Lock()
        self.cache: dict[str, dict[str, Any]] = {}
        self.spent_before = 0.0
        if LOG.exists():
            for r in rows(LOG):
                self.spent_before += logged_cost(r)
                if r["status"] == 200 and isinstance(r.get("response"), dict):
                    self.cache.setdefault(r["prompt_hash"], r["response"])
        self.reused = 0

    def handle_request(self, request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content)
        digest = prompt_hash(body)
        with self.lock:
            cached = self.cache.get(digest)
            if cached is not None:
                self.reused += 1
        if cached is not None:
            return httpx2.Response(200, json=cached, headers={"x-litellm-response-cost": "0"})
        start = time.perf_counter()
        row: dict[str, Any] = {"prompt_hash": digest, "request": body}
        try:
            real = self.inner.handle_request(request)
            content = real.read()
        except httpx2.TransportError as e:
            row.update(status=None, error=f"{type(e).__name__}: {e}", cost=None)
            self._append(row, start)
            raise
        headers = {k: v for k, v in real.headers.items() if k.lower() in self.KEEP}
        try:
            response: Any = json.loads(content)
        except ValueError:
            response = None
        cost = headers.get("x-litellm-response-cost")
        if cost is None and isinstance(response, dict):
            cost = (response.get("usage") or {}).get("cost")
        row.update(
            status=real.status_code,
            cost=float(cost) if cost is not None else None,
            response=response,
            error=None if response is not None else content.decode(errors="replace")[:300],
        )
        self._append(row, start)
        if real.status_code == 200 and isinstance(response, dict) and "error" not in response:
            with self.lock:
                self.cache.setdefault(digest, response)
        return httpx2.Response(real.status_code, headers=headers, content=content)

    def _append(self, row: dict[str, Any], start: float) -> None:
        row["seconds"] = round(time.perf_counter() - start, 4)
        row["time"] = datetime.now(UTC).isoformat()
        line = json.dumps(row, ensure_ascii=False)
        with self.lock, LOG.open("a", encoding="utf-8", newline="\n") as f:
            f.write(line + "\n")


def item(r: dict[str, Any]) -> Item:
    return Item(
        project="nli-018",
        chunk_id=r["id"],
        chunk_ids=(r["id"],),
        level="L2",
        question_kind="claim",
        reference=ClaimReference(Subject("nli-018"), r["claim"]),
        sources=(Source("claim", "nli-018", r["id"]),),
        wording=TaskText(
            r["question"], ("Paraphrase one?", "Paraphrase two?"), "nli-018", answer="x"
        ),
        input_snapshot_hash="nli-018",
        docs_version="nli-018",
    )


def recorded(sources: list[tuple[Path, str]], kind: str) -> dict[str, str]:
    """`/v1/decisions` choices of runs 013–014 (first answer, repeat 0), by the core's state."""
    out: dict[str, str] = {}
    for path, task in sources:
        for r in rows(path):
            if r["task"] != task or r["repeat"] != 0 or r["status"] != 200:
                continue
            if kind == "grade":
                state = f"{r['premise']}\n\nReference claim:\n{r['hypothesis']}"
            else:
                state = v0_state(r["premise"], r["hypothesis"])
            out.setdefault(state, r["body"]["answers"][0]["choice"])
    return out


def evaluate(name: str, nli: JevNli) -> list[dict[str, Any]]:
    sheet, labels, _, _ = SETS[name]
    data = rows(sheet)
    gold: dict[str, str] = json.loads(labels.read_text(encoding="utf-8"))["labels"]
    answers = [L2Answer(item(r), r["question"], r["answer"]) for r in data]
    results = evaluate_l2(answers, nli)
    out = []
    for r, res in zip(data, results, strict=True):
        out.append({
            "id": r["id"],
            "gold": gold[r["id"]],
            "outcome": res.outcome,
            "grade": res.grade.choice if res.grade else None,
            "grade_p": res.grade.probabilities if res.grade else None,
            "confirmation": ARGMAX.decide(res.scores) if res.scores else None,
            "answered_model": res.grade.answered_model if res.grade else None,
            "grade_state": grade_state(r["question"], r["answer"], r["claim"]),
            "nli_state": v0_state(premise(r["question"], r["answer"]), r["claim"]),
        })  # fmt: skip
    (HERE / f"results-{name}.jsonl").write_text(
        "".join(json.dumps(x, ensure_ascii=False) + "\n" for x in out), encoding="utf-8"
    )
    return out


def report(name: str, out: list[dict[str, Any]], lines: list[str]) -> dict[str, Any]:
    _, _, grade_src, nli_src = SETS[name]
    rec_grade, rec_nli = recorded(grade_src, "grade"), recorded(nli_src, "nli")
    n = len(out)
    right = sum(x["outcome"] == x["gold"] for x in out)
    false_correct = sum(x["outcome"] == "correct" and x["gold"] != "correct" for x in out)
    grade_right = sum(x["grade"] == x["gold"] for x in out)
    grade_false = sum(x["grade"] == "correct" and x["gold"] != "correct" for x in out)
    # A2 from the recorded /v1/decisions answers, for the same answers
    a2: list[str | None] = []
    for x in out:
        g = rec_grade.get(x["grade_state"])
        if g is None:
            a2.append(None)
        elif g != "correct":
            a2.append(g)
        else:
            c = rec_nli.get(x["nli_state"])
            a2.append(None if c is None else ("correct" if c == "entailment" else "unclear"))
    have_grade = [(x, rec_grade[x["grade_state"]]) for x in out if x["grade_state"] in rec_grade]
    grade_agree = sum(x["grade"] == g for x, g in have_grade)
    have_nli = [
        (x, rec_nli[x["nli_state"]]) for x in out if x["confirmation"] and x["nli_state"] in rec_nli
    ]
    nli_agree = sum(x["confirmation"] == c for x, c in have_nli)
    have_a2 = [(x, o) for x, o in zip(out, a2, strict=True) if o is not None]
    outcome_agree = sum(x["outcome"] == o for x, o in have_a2)
    a2_right = sum(o == x["gold"] for x, o in have_a2)
    a2_false = sum(o == "correct" and x["gold"] != "correct" for x, o in have_a2)
    grade_flips = Counter(f"{g}->{x['grade']}" for x, g in have_grade if x["grade"] != g)
    confusion = Counter(f"{x['gold']}->{x['outcome']}" for x in out)
    lines += [
        f"## {name}: {n} answers",
        f"A2 on /v1/systemone (core): {right}/{n} = {right / n:.1%} right, {false_correct} false correct",
        f"jev-grade alone on /v1/systemone: {grade_right}/{n} = {grade_right / n:.1%}, {grade_false} false correct",
        f"A2 recorded on /v1/decisions (same answers, {len(have_a2)} with recordings): {a2_right}/{len(have_a2)} = {a2_right / max(len(have_a2), 1):.1%}, {a2_false} false correct",
        f"grade agreement with /v1/decisions: {grade_agree}/{len(have_grade)} = {grade_agree / max(len(have_grade), 1):.1%}; changes: {dict(grade_flips.most_common())}",
        f"confirmation (V0) agreement with /v1/decisions: {nli_agree}/{len(have_nli)} = {nli_agree / max(len(have_nli), 1):.1%} (of {sum(1 for x in out if x['confirmation'])} confirmations asked)",
        f"final outcome agreement with recorded A2: {outcome_agree}/{len(have_a2)} = {outcome_agree / max(len(have_a2), 1):.1%}",
        f"outcomes: {dict(Counter(x['outcome'] for x in out).most_common())}",
        f"gold->outcome: {dict(sorted(confusion.items()))}",
        f"answered by: {dict(Counter(x['answered_model'] for x in out))}",
        "",
    ]
    return {"n": n, "right": right, "false_correct": false_correct}


def main() -> None:
    args = sys.argv[1:]
    env_file = Path(args[args.index("--env") + 1]) if "--env" in args else ROOT / "deploy/.env"
    transport = LoggingTransport()
    budget = Budget(CAP_USD)
    budget.charge(transport.spent_before)  # the cap covers every invocation of the run
    client = JevClient(load_key(env_file), transport=transport)
    nli = JevNli(client, run_id="nli-018", calls=JsonlCallLog(CALLS), budget=budget)
    start = time.perf_counter()
    outs = {}
    for name in SETS:
        outs[name] = evaluate(name, nli)
        print(
            f"{name}: done, {budget.spent_usd:.4f} $, {time.perf_counter() - start:.0f}s",
            flush=True,
        )
    lines = [f"# run 018 analysis ({datetime.now(UTC).isoformat(timespec='seconds')})", ""]
    stats = {name: report(name, out, lines) for name, out in outs.items()}
    log = rows(LOG)
    ok = [r for r in log if r["status"] == 200]
    seconds = sorted(r["seconds"] for r in ok)
    lines += [
        "## cost and requests",
        f"requests sent: {len(log)} ({len(ok)} ok, {len(log) - len(ok)} failed); reused from the log this invocation: {transport.reused}",
        f"cost from the responses: {sum(logged_cost(r) for r in log):.4f} $ (cap {CAP_USD} $); without a reported cost: {sum(1 for r in ok if r.get('cost') is None)}",
        f"latency: median {statistics.median(seconds):.2f}s, p95 {seconds[int(len(seconds) * 0.95)]:.2f}s"
        if seconds
        else "latency: n/a",
        "",
    ]
    s14, s13 = stats["e014"], stats["e013"]
    passed = (
        s14["right"] / s14["n"] >= MIN_ACCURACY_014
        and s14["false_correct"] <= MAX_FALSE_014
        and s13["false_correct"] <= MAX_FALSE_013
    )
    lines.append(f"RULE: {'PASS' if passed else 'FAIL'}")
    text = "\n".join(lines) + "\n"
    (HERE / "analysis.txt").write_text(text, encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
