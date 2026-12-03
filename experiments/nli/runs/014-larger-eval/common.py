# ruff: noqa: E501  (one-off experiment scripts)
"""Shared parts of run 014 (copied from run 013): NLI models on the GPU, jev, McNemar.

Both are `NliModel`s (core `notinspec.nli.scores`), so core's K2, K5a, L2 self-check and L2
evaluation run on them unchanged. Run with the worktree's venv python (torch with CUDA), never
`uv run` (it would sync torch back to the CPU build).
"""

import json
import math
import os
import threading
import time
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from notinspec.nli import LABELS, NliScores
from notinspec.nli.local import MAX_LENGTH, MODEL_ID, REVISION

HERE = Path(__file__).parent
NLI_DIR = HERE.parent.parent
ROOT = NLI_DIR.parent.parent
RUN012 = NLI_DIR / "runs/012-fiit-decision-models"
RUN009 = NLI_DIR / "runs/009-fiit-urllib3-demo"
RUN011 = NLI_DIR / "runs/011-fiit-batching"
RUN013 = NLI_DIR / "runs/013-jev-vs-deberta"
PROJECTS = {  # project -> claims of run 011 (whole urllib3 and hydra-zen, trio sample of 40)
    "urllib3": RUN011 / "urllib3/claims.json",
    "hydra-zen": RUN011 / "hydra-zen/claims.json",
    "trio": RUN011 / "trio-sample-40/claims.json",
}
OUT = HERE / "out"
OUT.mkdir(exist_ok=True)

CANDIDATES = {  # amendment 1 / PLAN: stronger local NLI, pinned; tokenizer None = the repo's own
    "sileod/deberta-v3-large-tasksource-nli": ("212de447184bda8fb9415a2e5697846864ddf304", None),
    "microsoft/deberta-v2-xxlarge-mnli": (
        "8f8b43ddfc6f5e93a7abd1d1506d606b080a4c06",
        str(OUT / "tok-deberta-v2-xxlarge-mnli"),  # spm_vocab.py build (no sentencepiece here)
    ),
}

URL = "https://litellm.blockfinlab.xyz/v1/decisions"
JEV = "jev-openrouter"
JEV_LOG = HERE / "responses-jev.jsonl"
COST_CAP = 2.0
THREADS = 8
INSTRUCTIONS = (  # run 012 V0, unchanged
    "Natural language inference. Does the premise entail the hypothesis (the hypothesis "
    "follows from the premise alone), contradict it (they cannot both be true), or neither "
    "(neutral)?"
)
CHOICES = [{"value": v} for v in LABELS]


def load_env() -> None:
    """FIIT_API_KEY from deploy/.env of the main checkout, never printed."""
    if "FIIT_API_KEY" in os.environ:
        return
    for env in (ROOT / "deploy/.env", ROOT.parent / "not-in-spec/deploy/.env"):
        if env.exists():
            for line in env.read_text(encoding="utf-8").splitlines():
                key, sep, value = line.partition("=")
                if sep and key.strip() == "FIIT_API_KEY":
                    os.environ["FIIT_API_KEY"] = value.strip().strip('"')
                    return
    raise SystemExit("FIIT_API_KEY not found")


class GpuNli:
    """A 3-class NLI cross-encoder on CUDA (default: DeBERTa wanli, pinned). Same truncation as
    TransformersNli: the premise is cut, never the hypothesis."""

    def __init__(
        self,
        dtype: str = "float16",
        batch_size: int = 32,
        device: str = "cuda",
        model_id: str = MODEL_ID,
        revision: str = REVISION,
        tokenizer: str | None = None,
    ) -> None:
        import torch
        from transformers import AutoModelForSequenceClassification, AutoTokenizer
        from transformers.utils import logging as hf_logging

        hf_logging.disable_progress_bar()
        self.model_id, self.revision = model_id, revision
        self.dtype, self.batch_size, self.device = dtype, batch_size, device
        self._torch = torch
        self._tok = (
            AutoTokenizer.from_pretrained(tokenizer)
            if tokenizer
            else AutoTokenizer.from_pretrained(model_id, revision=revision)
        )
        self._model = (
            AutoModelForSequenceClassification.from_pretrained(
                model_id, revision=revision, dtype=getattr(torch, dtype)
            )
            .to(device)
            .eval()
        )
        id2label = {int(i): str(v).lower() for i, v in self._model.config.id2label.items()}
        self._labels = [id2label[i] for i in sorted(id2label)]
        assert sorted(self._labels) == sorted(LABELS), self._labels

    def score(self, pairs: Sequence[tuple[str, str]]) -> list[NliScores]:
        order = sorted(range(len(pairs)), key=lambda i: len(pairs[i][0]) + len(pairs[i][1]))
        out: list[NliScores | None] = [None] * len(pairs)
        for start in range(0, len(order), self.batch_size):
            idx = order[start : start + self.batch_size]
            batch = [pairs[i] for i in idx]
            lengths = [
                len(x)
                for x in self._tok([p for p, _ in batch], [h for _, h in batch], verbose=False)[
                    "input_ids"
                ]
            ]
            enc = self._tok(
                [p for p, _ in batch],
                [h for _, h in batch],
                truncation="only_first",
                max_length=MAX_LENGTH,
                padding=True,
                return_tensors="pt",
            ).to(self.device)
            with self._torch.inference_mode():
                probs = self._torch.softmax(self._model(**enc).logits.float(), dim=-1).tolist()
            for i, n, row in zip(idx, lengths, probs, strict=True):
                p = dict(zip(self._labels, row, strict=True))
                out[i] = NliScores(
                    p["entailment"], p["neutral"], p["contradiction"], n > MAX_LENGTH
                )
        return [s for s in out if s is not None]


class JevNli:
    """jev through LiteLLM /v1/decisions. Every response is appended to responses-jev.jsonl,
    which is also the cache: (task, premise, hypothesis, repeat) is asked at most once."""

    model_id = JEV
    revision = "latest"

    def __init__(self, task: str, repeat: int = 0) -> None:
        import httpx2

        load_env()
        self.task, self.repeat = task, repeat
        self._lock = threading.Lock()
        self._cache: dict[tuple[str, str, str, int], dict[str, Any]] = {}
        self.spent = 0.0
        # one log per task: two processes appending to one file interleaved lines (the first
        # combined log, responses-jev.jsonl, has some broken lines; they are skipped and re-asked)
        self._log = HERE / f"responses-jev-{task}.jsonl"
        for path in sorted(HERE.glob("responses-jev*.jsonl")):
            for line in path.open(encoding="utf-8"):
                try:
                    r = json.loads(line)
                except json.JSONDecodeError:
                    continue
                self.spent += r.get("cost") or 0
                if r.get("status") == 200:
                    self._cache[(r["task"], r["premise"], r["hypothesis"], r["repeat"])] = r
        self._http = httpx2.Client(
            timeout=300, headers={"Authorization": f"Bearer {os.environ['FIIT_API_KEY']}"}
        )

    def _ask(self, premise: str, hypothesis: str) -> dict[str, Any]:
        body = {
            "model": JEV,
            "input": f"Premise:\n{premise}\n\nHypothesis:\n{hypothesis}",
            "questions": [{"type": "choice", "instructions": INSTRUCTIONS, "choices": CHOICES}],
        }
        return self._post(premise, hypothesis, body)

    def _post(self, premise: str, hypothesis: str, body: dict[str, Any]) -> dict[str, Any]:
        error = ""
        for attempt in range(6):
            if self.spent > COST_CAP:
                raise SystemExit(f"cost cap {COST_CAP} $ reached")
            start = time.perf_counter()
            status: int | None = None
            try:
                r = self._http.post(URL, json=body)
            except Exception as e:  # transport errors: retry
                error = f"{type(e).__name__}: {e}"
                cost, seconds, payload = 0.0, time.perf_counter() - start, None
            else:
                status, seconds = r.status_code, time.perf_counter() - start
                cost = float(r.headers.get("x-litellm-response-cost") or 0)
                payload = r.json() if status == 200 else None
                error = "" if status == 200 else f"HTTP {status}: {r.text[:300]}"
            row = {
                "task": self.task, "repeat": self.repeat, "premise": premise,
                "hypothesis": hypothesis, "status": status, "seconds": seconds, "cost": cost,
                "attempt": attempt, "error": error or None, "body": payload,
                "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            }  # fmt: skip
            with self._lock:
                self.spent += cost
                with self._log.open("a", encoding="utf-8") as f:
                    f.write(json.dumps(row, ensure_ascii=False) + "\n")
            if status == 200:
                return row
            if status is not None and status not in (408, 429, 500, 502, 503, 504):
                raise RuntimeError(error)
            time.sleep(min(2**attempt, 30))
        raise RuntimeError(f"jev failed 6 times: {error}")

    def score(self, pairs: Sequence[tuple[str, str]]) -> list[NliScores]:
        def one(pair: tuple[str, str]) -> dict[str, Any]:
            key = (self.task, pair[0], pair[1], self.repeat)
            if key in self._cache:
                return self._cache[key]
            row = self._ask(*pair)
            self._cache[key] = row
            return row

        unique = list(dict.fromkeys(pairs))
        with ThreadPoolExecutor(THREADS) as pool:
            rows = dict(zip(unique, pool.map(one, unique), strict=True))
        return [scores_of(rows[p]) for p in pairs]


def scores_of(row: dict[str, Any]) -> NliScores:
    answer = row["body"]["answers"][0]
    probs = {p["value"]: p["probability"] for p in answer.get("probabilities", [])}
    s = NliScores(
        probs.get("entailment", 0.0), probs.get("neutral", 0.0), probs.get("contradiction", 0.0)
    )
    if s.label != answer["choice"]:  # a tie in probabilities: trust the choice
        s = NliScores(*(1.0 if lab == answer["choice"] else 0.0 for lab in LABELS))
    return s


def mcnemar(b: int, c: int) -> float:
    """Exact two-sided McNemar p for discordant counts b and c."""
    n = b + c
    if n == 0:
        return 1.0
    k = min(b, c)
    p = sum(math.comb(n, i) for i in range(k + 1)) / 2**n
    return min(1.0, 2 * p)


def write_jsonl(path: Path, rows: Sequence[dict[str, Any]]) -> None:
    with path.open("w", encoding="utf-8", newline="\n") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.open(encoding="utf-8")]


def load_project(project: str):
    """(chunks, inventory, claims) of a project: core's ingest of the example docs and run 011's
    grounded claims (their chunk IDs match the current chunker, checked 2026-12-03)."""
    from notinspec.claims import load_grounded_claims
    from notinspec.config import load_config
    from notinspec.ingestion import ingest
    from notinspec.inventory import build_inventory

    config = load_config(ROOT / f"core/examples/sphinx/{project}/notinspec.yaml")
    chunks = list(ingest(config, output=OUT / "ingest" / project).chunks)
    return chunks, build_inventory(chunks).inventory, load_grounded_claims(PROJECTS[project])


GRADES = ("correct", "wrong", "unclear")
GRADE_INSTRUCTIONS = (  # amendment 1: E's labelling definition, word for word
    "Grade the answer (with its question) against the claim as the reference."
)
GRADE_CHOICES = [
    {"value": "correct", "description": "it gives the claim's fact"},
    {"value": "wrong", "description": "it gives a different or incompatible answer"},
    {
        "value": "unclear",
        "description": "no real answer (refusal, docs do not say, evasive, incomplete or not "
        "judgeable from the claim)",
    },
]


class JevGrade(JevNli):
    """Amendment 1: jev asked E's grading question directly (not NLI). `grade` takes (question,
    answer, claim) triples and returns the chosen grade; the log is responses-jev-<task>.jsonl
    with the input in `premise` and the claim in `hypothesis` (so the cache key stays)."""

    model_id = "jev-grade"

    def _ask(self, premise: str, hypothesis: str) -> dict[str, Any]:
        body = {
            "model": JEV,
            "input": f"{premise}\n\nReference claim:\n{hypothesis}",
            "questions": [
                {"type": "choice", "instructions": GRADE_INSTRUCTIONS, "choices": GRADE_CHOICES}
            ],
        }
        return self._post(premise, hypothesis, body)

    def grade(self, triples: Sequence[tuple[str, str, str]]) -> list[str]:
        pairs = [(f"Question:\n{q}\n\nAnswer:\n{a}", c) for q, a, c in triples]

        def one(pair: tuple[str, str]) -> dict[str, Any]:
            key = (self.task, pair[0], pair[1], self.repeat)
            if key not in self._cache:
                self._cache[key] = self._ask(*pair)
            return self._cache[key]

        unique = list(dict.fromkeys(pairs))
        with ThreadPoolExecutor(THREADS) as pool:
            rows = dict(zip(unique, pool.map(one, unique), strict=True))
        return [rows[p]["body"]["answers"][0]["choice"] for p in pairs]
