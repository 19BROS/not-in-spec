# Run 018: jev-grade on `/v1/systemone` (plan, written before any data, 2026-12-05)

## Why

PR #152 (SCRUM-103) moves L2 evaluation to run 014's amendment 2 (A2): `JevGrade` grades
(question, answer, claim) as correct / wrong / unclear, and a `correct` stands only if `JevNli`
(V0; premise `Q: … A: …`, hypothesis the claim) says entailment, else `unclear`. Its golden test
replays runs 013–014 and reproduces A2 exactly (1 000 answers: 84.7 %, 2 false `correct`; 192:
84.4 %, 1). But runs 013–014 asked jev on `/v1/decisions`, and the core's `JevClient` sends to
`/v1/systemone`. Run 015 showed the two endpoints agree for V0 (285/290 pairs), never for the grade
question. Do A2's numbers hold on the endpoint the product uses?

## Setup

- The core path, nothing re-implemented: `notinspec.tasks.l2_eval.evaluate_l2` with a `JevNli`
  (so `JevGrade.of(nli)` grades and `JevNli` confirms), a `JevClient` on the real FIIT proxy
  (`/v1/systemone`, `jev-openrouter`), the core's `JsonlCallLog` as the call log (`calls.jsonl`).
- Budget: the core's `Budget(1.0)`, a hard cap of 1 $ for the whole run (all invocations: spend
  from earlier invocations is charged to it at start). Expected cost ~0.03–0.05 $.
- Every HTTP request and response is appended to `responses-jev-systemone.jsonl` (append-only).
  A rerun answers a request already answered (200) from that file, at no cost, so it never pays
  twice.
- Data: run 014's 1 000 labelled answers (`014-larger-eval/labels/e-sheet.jsonl`, `e.json`) and
  run 013's 192 (`013-jev-vs-deberta/labels/e-sheet.jsonl`, `e.json`). Labels by Claude, blind, as
  in those runs. One pass (no repeat).

## Rule (fixed before the data)

A2 through the core's `JevGrade` / `JevNli` on `/v1/systemone` **passes** iff

- on run 014's 1 000 answers: accuracy ≥ 84 % and ≤ 3 false `correct`, and
- on run 013's 192 answers: ≤ 2 false `correct`

(SCRUM-103's bar, the same as the golden test's). Otherwise it fails, and #152 must not rely on the
`/v1/decisions` numbers.

## Also reported (not part of the rule)

- Agreement per answer with the grades recorded on `/v1/decisions` (runs 014 `e-grade`, `e013-grade`),
  and for the NLI confirmations with the recorded V0 answers (014 `e`, 013 `e`) where both exist.
- The confusion table (gold → outcome), jev-grade alone, cost from the responses, latency.
