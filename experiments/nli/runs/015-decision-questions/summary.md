# Run 015: the TypeSafe skill's advice, tried on jev as NLI (2026-12-03)

A side study to runs 013 and 014 (jev against DeBERTa per NLI task on three projects), which are the main evaluation. This one only asks how to word the questions to jev, on run 012's human pairs.

TypeSafe's integration skill for Jev gives advice that run 012 did not use. Does any of it beat run 012's single 3-way `choice` question (V0)? The advice tried:

- split the judgment into yes/no questions (`noul`) and decide in code with a truth table;
- give a `noul` true/false criteria that describe concrete situations;
- send a JSON state with named fields instead of one string;
- the `citation_check` cookbook's question (supports / contradicts / says_nothing);
- check the jaggedness page's warning that Jev leans toward the first option.

`decision-local` is no longer a candidate, so only `jev-openrouter` was run (answered as `typesafe/jev-1.14-20261014`).

## Setup (`run.py`, `analyze.py`)

- The same 290 items as run 012 part 3 (`../012-fiit-decision-models/prompts-split.json`): 223 human pairs split into `dev` (113) and `test` (110), plus the 67 E3 pairs (a correct claim with one number, version or identifier changed).
- LiteLLM's native endpoint `POST /v1/systemone` (run 012 used `/v1/decisions`). Only this endpoint takes a JSON `state`, named questions, `noul` with `criteria: {true, false}` and `choice` with a description per option. Every question in a request is answered on its own, so all wordings go in one request over the same state, as the skill suggests.
- **S**: one string state, as in run 012 (`Premise: … Hypothesis: …`). Questions: `nli` (run 012's V0, word for word), `nli_reversed` (the same options in reverse order), `relation` (the cookbook), `supported` and `contradicted` (yes/no with criteria), `supported_plain` (the same question with no criteria), `same_subject` (does the claim name the same function or option as the excerpt?).
- **J**: a JSON state `{project, docs_section, docs_excerpt, claim}` with the same questions, worded to name the fields. **J2**: J run again, to check repeatability.
- The truth table was fixed before the run, with the skill's starting thresholds and no tuning: keep when `supported ≥ 0.7`, `contradicted ≤ 0.3` and `same_subject ≥ 0.7`; drop when `supported ≤ 0.3`, `contradicted ≥ 0.7` or `same_subject ≤ 0.3`; anything else is unsettled, and unsettled counts as drop.
- 870 requests, 0.032 $, no errors, median 0.32 s per request of 6–7 questions. A first attempt crashed on the 4 human pairs that have an empty premise (as in runs 007 and 012) after 106 requests (0.004 $), and its file was discarded. Every request payload and response is in `responses-jev-openrouter.jsonl`.
- **Endpoint check:** S's `nli` gives the same 3-way label as run 012's V0 on 285 of 290 items, so the switch of endpoint changes nothing.

## Results

Kept = the claim stays grounded. Lower "wrong kept" is better. McNemar p is against S `nli`.

| question (S unless J) | dev: correct kept / wrong kept | test: correct kept / wrong kept | E3 kept: identifier / number / version |
|---|---|---|---|
| `nli`, run 012's V0 | 42/47, 8/66 | 44/47, 6/63 | 1/39, 0/11, 0/17 |
| `nli`, options reversed | 42/47, 8/66 | 44/47, 7/63 | 3, 0, 0 |
| `relation` (the cookbook) | 45/47, **18/66** | 45/47, **19/63** (p < 0.01) | 7, 1, **6** |
| J `relation` | 45/47, 18/66 | 45/47, 22/63 (p < 0.01) | 11, 2, 5 |
| `supported_plain` ≥ 0.5 (no criteria) | 45/47, 14/66 | 44/47, 20/63 (p < 0.01) | 6, 0, 3 |
| `supported` ≥ 0.5 (with criteria) | 44/47, 9/66 | 44/47, 11/63 (p = 0.06) | 2, 0, 0 |
| `supported` ≥ 0.7 | 42/47, 7/66 | 44/47, 6/63 | 1, 0, 0 |
| truth table | 42/47, 7/66 | 44/47, 6/63 (p = 1.0) | 1, 0, 0 |
| J truth table (J2) | 43/47, 7/66 (7/66) | 44/47, 6/63 (4/63) | 3, 0, 0 |
| truth table without `same_subject` | same as the truth table in every row | | |

1. **Nothing beats V0.** The truth table and `supported ≥ 0.7` are within 1 pair of V0 in both halves. The skill's advice does not raise accuracy on this task. V0 already sits where the 012 prompt variants did.
2. **Criteria on a `noul` matter a lot.** The same question with true/false criteria keeps 20 wrong claims (9 + 11). Without criteria it keeps 34 (14 + 20) and lets 3 changed versions through. This is the one piece of the advice with a clear effect. It matters only for a `noul`, not for the V0 choice.
3. **The cookbook's `relation` question is much worse here.** It keeps 37–40 wrong claims against V0's 14, and 6 of 17 changed versions. "Directly implies that it is true" is looser than entailment, so it fits citation checking, not our grounding.
4. **The JSON state does not help.** J and S give the same numbers, except that J lets a few more identifier swaps through (3 against 1 for the table, 11 against 7 for `relation`). The string state stays.
5. **`same_subject` adds nothing.** The table gives the same result with and without it, and identifier swaps were already rare (1–3/39).
6. **No first-option bias.** Reversing the options changes 7/290 answers (S `nli`) and 5/290 (J `relation`). The mean shift of the first option's probability is −0.008 and −0.004, the same size as run-to-run noise (2–5/290 choices changed between J and J2).
7. **The unsettled band is almost all wrong claims.** In S the table leaves 25 items unsettled: 15 neutral, 7 E3, 3 correct. Dropping them costs 3 correct claims, so sending them to a second opinion would win back at most about 3 claims of 94.
8. **Repeatability:** `noul` probabilities move by at most 0.16 between J and J2, on 41–48 % of items. The table's outcome changed on 3/290 and the choices on 2–5/290, about the same as run 012's 1/290 for V0.

## What the table still keeps wrongly (read one by one)

Of the 13 wrong claims that S's table keeps, 10 are cross-section claims, labelled neutral because they come from another section. Most of them are close paraphrases of a neighbouring changelog line about TLS for HTTPS proxies. Their premise says nearly the same thing, so they are borderline labels rather than clear model errors. The 3 others add a detail the premise does not give, such as the `amt` parameter of `stream()` or "percent-encoded passwords no longer cause failures". The one E3 pair kept is a bad perturbation: the swap replaced `read_chunked()` with `HTTPResponse.stream()`, which the premise says has the same issue, so the changed claim is true.

## Caveats

- One project family (urllib3 and some httpx), 223 human labels, as in run 012. The `dev` and `test` halves were both looked at, but no threshold was tuned on them.
- The criteria texts were written once, with no rewording to fix single cases.

## For the core

If `jev` is chosen, V0 stays (one `choice`, string state, local-block premise). A `supported` `noul` with criteria is the alternative when a soft probability is needed. If an LLM step is ever added for claims that are not settled, the truth table does well as the gate. A failed request must count as an error, never as "neutral → drop".
