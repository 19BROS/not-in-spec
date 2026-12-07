# Switching NLI to jev

Decided on 2026-12-03 by the lead (role 2) with role 4, after `experiments/nli` runs 012–017 (PR #139). SPEC §6.4, §6.5, §6.10 and §8 say what the core does. This file says why, what changes in the code, in which order, and what the live demo falls back to. Delete it once every ticket below is done.

## Why

`jev` (`jev-openrouter` on the FIIT LiteLLM proxy, answered as `typesafe/jev-1.14-20261014`) is a decision model: it takes a state and typed questions (`choice`, `noul` = a yes/no probability with true/false criteria) and answers each with a probability. Measured against DeBERTa wanli, the local cross-encoder we run today:

| Task | jev | DeBERTa wanli | Evidence |
|---|---|---|---|
| Grounding, 223 human pairs: correct kept / wrong kept | 86/94, **8/129** (`stated` with the guideline) | 87/94, 35/129 | runs 012, 016 |
| K2, 1 814 pairs of three projects: true / false flags | **8 / 24** (+ code check) | 6 / 112 | run 014 |
| K5a, synthetic both-way contradictions found / false | **131/143 / 6** | 89/143 / 20 | run 013 |
| L2 self-check, 750 pairs: weighted errors | **55** | 69 | run 014 |
| L2 evaluation, 1 000 answers: accuracy / false `correct` | **84.7 % / 2** | 72.6 % / 15 | runs 014, 017 |
| Speed | ~18 pairs/s at 8 parallel requests | 0.88 pairs/s on the VM's CPU | runs 012, 013 |
| Cost | 0.025 $ per 1 000 claims grounded; a demo run well under 0.10 $ | 0 | runs 016, 017 |

NLI is the slowest stage on the VM (SPEC §18); jev removes that, and it is better on every task. The main reasons against it are below under Risks.

## What the core asks jev

All requests go to `POST <FIIT>/v1/systemone` with the model `jev-openrouter`.

| Use | Question | Decision | From |
|---|---|---|---|
| **Grounding** (§6.4) | state `{project, docs_section, docs_excerpt, claim}`: the breadcrumb and the NLI premise without it. One `noul` `stated`, its criteria the annotation guideline (`experiments/nli/runs/016-jev-native-grounding/run.py`, `stated()`) | kept iff `stated ≥ 0.7` | run 016, form B |
| **K2, K5a, L2 self-check, unsupported check** | run 012's V0: string input `Premise: … Hypothesis: …`, one 3-way `choice` | argmax, as today | runs 012–014 |
| **L2 evaluation** (§6.10) | `jev-grade`: one `choice` correct / wrong / unclear with E's labelling definition (`runs/014-larger-eval/common.py`, `JevGrade`); a `correct` grade is confirmed by the V0 question on Q + A against the claim | `correct` only if both agree, else `unclear` (for the judge); `wrong` and `unclear` as graded | run 014 amendment 2, run 017 |

Wording is frozen with the code: a changed question or criterion bumps the stage's version (`GROUNDING_VERSION`, `K2_VERSION`, `K5A_VERSION`, `L2_EVAL_VERSION`).

## Changes in the code

| Ticket | Who | Due | What |
|---|---|---|---|
| [SCRUM-101](https://team-19.atlassian.net/browse/SCRUM-101) | Jakub (2) | 12-05 | `notinspec.jev` client, `JevNli`, `NliModel.decision_rule`, `NLI_PROVIDER`, `llm_call` role `decision`, recorded fake |
| [SCRUM-102](https://team-19.atlassian.net/browse/SCRUM-102) | Erik (4) | 12-06 | grounding on `stated`, K2 on `JevNli` + the narrower-class code check |
| [SCRUM-103](https://team-19.atlassian.net/browse/SCRUM-103) | Jakub (2), review Radoslav (5) | 12-06 | L2 evaluation on `jev-grade` + confirmation, self-check on `JevNli` |
| [SCRUM-104](https://team-19.atlassian.net/browse/SCRUM-104) | Erik (4) | after the demo | second labelled project, `stated` for K2 / K5a / self-check, K5a back, A3 |

1. **Client** (`notinspec.jev`): our own client on `httpx2`, like `notinspec.runner`. It allows only `jev-openrouter` (its own allowlist; `FIIT.allowed_models` for chat stays the two free models, Luna and Haiku, SPEC §8). Retries 408, 429 and 5xx with backoff. A request that fails for good stops the stage with an error; it is **never** read as "neutral" or "drop". It reads the cost from `x-litellm-response-cost` and stops at a per-run cap (config, default 1 $). Parallel requests: 8.
2. **Recording:** every request and response goes append-only to `llm_call` (new role `decision`, a migration of the `role` check) and to `llm-calls.jsonl` in the CLI, with `answered_model` and the cost. Each decision stores the answered model with it.
3. **One interface for the stages.** `JevNli` implements `NliModel` (V0 question), so K2, K5a, the self-check and the unsupported check only get another model object. `NliModel` gets a `decision_rule`: `argmax` for the cross-encoder and V0, `stated>=0.7` for grounding, and the stages decide through it instead of `.label`. Grounding gets `JevStated`, which returns `NliScores(entailment=p, neutral=1 − p, contradiction=0)` with that rule. The status names stay (`nli_neutral` = not stated), so the DB and the web do not change.
4. **Choice of model:** `NLI_PROVIDER=jev|local` (default `jev`) in the worker, `notinspec claims run` and `python -m notinspec.tasks`. `local` is today's `TransformersNli` (DeBERTa wanli, CPU). The code never switches on its own: a run uses one provider, and the run records which.
5. **Tests:** a fake replays recorded jev responses (from runs 013–017, keyed by the request body), so CI never calls jev (AGENTS.md). Golden numbers: core reproduces run 016 B on the 223 human pairs and run 014 on its K2 and E labels, within ±2.

## Fallback for the live demo

DeBERTa wanli on the VM's CPU, as today (`NLI_PROVIDER=local`). It is slow (0.88 pairs/s), so the demo profile's claims sample must fit it if we switch. When to switch: the proxy or OpenRouter is down, the team key's budget is spent, or the answered model changes from `typesafe/jev-1.14-20261014` before the demo. The switch is an env change and a restart of the worker; a run already started finishes on its provider or fails. Rehearsal 2 (2026-12-07) runs once on each provider (SCRUM-67).

## Risks

- **Paid model on the team key.** AGENTS.md allows only the free FIIT models and Haiku without a team decision; this PR is that decision for `jev-openrouter` on `/v1/systemone` only. All six runs together cost about 0.4 $.
- **Docs and answers go to OpenRouter / TypeSafe.** The MVP takes public repos only (§1.1), so the docs are public anyway; model answers are ours.
- **Not pinned.** The alias can move to another model. We record the answered model with every decision; before the demo a change is a reason to switch to the fallback (above).
- **Not quite deterministic.** 1–2 % of decisions change on a repeat. Scores are reused across runs (SPEC §6.4, `nli_score`), so a rerun on the same docs asks jev only for new pairs and keeps the same claims; a new pair is decided on its own and may differ from what an earlier ask would have given. L2 results are per run anyway.
- **Labels.** Grounding is measured on one project (urllib3, 223 human labels); K2, K5a, D and E on Claude's blind labels with no human check. SCRUM-104 adds a second labelled project.
- **Alpha API.** `/v1/systemone` is LiteLLM's pass-through of an OpenRouter alpha endpoint. A changed response shape fails the recorded-fake tests, not silently.

## After the demo

SCRUM-104: grounding on a second human-labelled project (and one request per section, run 016 form M, 1/6 of the cost), the `stated` form on K2, K5a and the self-check with the existing labels, K5a back in the pipeline, the unsupported check of the perturbation operator on jev (SCRUM-84), and A3 from run 017 (jev-grade and `gives_fact` in one request). Candidate: ask again when the model answering for the alias changes (the `nli_score` key has the requested alias).
