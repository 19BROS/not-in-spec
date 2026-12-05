# Run 014 handoff (state at 2026-12-03 evening)

For the next session (human or agent). Read `PLAN.md` first: its rules are fixed; do not change
them after seeing data.

## Environment (do not break)

- Worktree `c:\Vsetko\Skola\ing\TP\notinspec-nli013`, branch `experiments/nli-jev-vs-deberta`
  (based on Jakub's `experiments/nli-fiit-decision-models`, upstream unset). **Nothing pushed.**
  Push / PR only after the user says yes in the chat.
- Its `.venv` has **torch 2.15.0+cu134** (RTX 3050 Laptop, 4 GB). Run scripts with
  `c:\Vsetko\Skola\ing\TP\notinspec-nli013\.venv\Scripts\python.exe <script>` from this folder,
  with `$env:PYTHONIOENCODING='utf-8'`. **Never `uv run` / `uv sync` in this worktree** without
  `--no-sync` (it would put the CPU torch back). `uv run --no-sync ruff check|format` is fine.
- `FIIT_API_KEY` is read from `../not-in-spec/deploy/.env` by `common.load_env()`; never print it.
- jev logs: one file per task (`responses-jev-<task>.jsonl`), append-only. Never let two
  processes write the same file (run 013 got broken lines that way).

## Done

- `PLAN.md` (rules) committed before data.
- **B K2 finished** (`k2.py real deberta jev`, `synthetic`, `score-syn`, `repeat`; labels
  `labels/k2.json` 152 pairs, `labels/k2syn.json` 100 pairs, committed before scoring).
  `analyze.py b` → `out/b.txt`:
  - DeBERTa: true 6/8, synthetic 48/51, **112 false flags**.
  - jev + code check: **true 8/8, synthetic 51/51, 24 false flags** → rule CONFIRMED: K2's NLI
    on jev plus the code check for a narrower prose class (`k2.narrower_class`).
  - jev repeat: 2/200 labels changed.
  - Truth: 4 distinct errors in the docs (urllib3 `is_connection_dropped`; hydra-zen
    `save_as_yaml(resolve)` default None vs False, `ZenStore.copy_with_mapped_groups(store_name)`
    annotated `Optional[None]`, `hydrated_dataclass(unsafe_hash)` default False vs True), 2 claims
    each.

## Running / next

1. **L2 items** (`gen_l2.py items`) was running as a detached process (started 16:50; ~160
   writer calls by 18:00; urllib3 first, then hydra-zen, trio). It writes
   `out/l2-items-<project>.json` per finished project and appends `out/l2-selfcheck-pairs.jsonl`.
   If the process is gone: delete nothing, just rerun `gen_l2.py items` (finished projects are
   skipped; an unfinished project starts again; then **dedupe is automatic** in `sheets.d_rows`).
   Check: `Get-Process python`, `out/gen-items.log`, line count of `llm-calls.jsonl`.
2. **Answers**: `gen_l2.py answers [PROJECT ...]` (per project possible, resumable; 2 threads,
   one per model, writes under a lock).
3. **Blind labels, in this order** (scores must not be looked at first):
   - `sheets.py d` and `sheets.py e` (prints rows; `sheets.py e 0 150` for a range). Labels into
     `labels/d.json` / `labels/e.json` as `{"_meta": {...}, "labels": {id: label}}`.
   - D question: "Does the claim follow from Q + A (strict RTE: every part of the claim, wording
     may differ; the question counts as given)? yes/no".
   - E question: "Grade the answer (with its question) against the claim as the reference:
     correct = it gives the claim's fact; wrong = it gives a different or incompatible answer;
     unclear = no real answer (refusal, docs do not say, evasive, incomplete or not judgeable
     from the claim)". Run 013's `labels/e.json` shows how borderline cases were decided.
   - Commit the labels, **then** `de.py d deberta jev`, `de.py e deberta jev`, `de.py repeat`.
4. `analyze.py d e` → apply PLAN.md rules for D and E.
5. **Stronger local NLI**: waiting for the user's download approval (asked 2026-12-03, no answer
   yet): `sileod/deberta-v3-large-tasksource-nli` (rev `212de447184b`, model.safetensors 1.66
   GB) and `microsoft/deberta-v2-xxlarge-mnli` (rev `8f8b43ddfc6f`, pytorch_model.bin 2.99 GB,
   pickle; may not fit 4 GB VRAM). After an approved download: check sizes/hashes, scan with ESET
   (`C:\Program Files\ESET\ESET Security\ecls.exe <dir> /arch /clean-mode=none`), then score them
   with `k2.py real|score-syn <hf-id>`, `de.py d|e <hf-id>`, and the 223 grounding pairs (see run
   013 `a_grounding.py`); label any K2 pairs they flag that `labels/k2.json` lacks (blind) before
   `analyze.py --models deberta,jev,<hf-id>`. Measure fp16 pairs/s (rule ≥ 30).
6. Write `summary.md`, a `FINDINGS.md` entry and an `INDEX.md` line (as run 013), commit.

## Update 2026-12-03, later the same evening

- Both candidates downloaded (user's yes), SHA-256 equal to the Hub's LFS hashes, ESET: 0 detections.
  The xxlarge tokenizer is built without `sentencepiece` by `spm_vocab.py build` (checked on
  sileod: 0/787 pairs differ from its tokenizer.json).
- **Amendment 1 in PLAN.md** (user: decide where NLI does not fit, use only jev there): `jev-grade`
  for E, local fallback bar, B and C jev only. Committed before D and E were labelled.
- Done: L2 items (250, 750 self-check pairs), answers (1 000), blind labels D (`labels/d.json`)
  and E (`labels/e.json`), K2 extra labels; A, B, D scored for all four models; speed
  (`out/speed.txt`); E scored with jev and jev-grade (+ repeats, run 013's set).
- **Waiting:** E with deberta, sileod, xxlarge needs the GPU, which disappeared ("No CUDA GPUs are
  available"). The user wants to be asked before any GPU run. Then: `de.py e deberta
  sileod/... ` and `NLI_BATCH=8 de.py e microsoft/...`, `analyze.py e --models ...`, summary.
