# Run 016: grounding asked the way jev is built for (2026-12-03)

A side study to runs 013 and 014 (jev against DeBERTa per NLI task on three projects), which are the main evaluation. This one only asks how to word the questions to jev, on run 012's human pairs.

Runs 012 and 015 asked jev in the shape NLI needs: one premise (the local block, because DeBERTa reads 512 tokens), one hypothesis, one pair per request. The human gold asks something else: "does the prose of this section state the claim?" The annotator saw the whole section, and code counted only as context (`labeling/chatgpt-instructions.md`). This run gives jev what the annotator had. Only `jev-openrouter` (`typesafe/jev-1.14-20261014`), through `/v1/systemone`.

## Setup (`run.py`, `analyze.py`)

- The same 290 items as runs 012 and 015 (223 human pairs split dev/test, 67 E3 pairs), with the extractor's citation from run 007.
- **The annotation guideline as criteria.** One `noul` question, `stated`: "Does `X` state `claim`?". Its `true` and `false` criteria are the guideline's definitions of entailment and neutral (a faithful paraphrase counts; true but not written there, only in code, generalised, or a dropped qualifier, number or unit does not). A second `noul`, `extra_detail`, asks whether the claim has a value, name, condition, reason or consequence that `X` does not give.
- **B**: local block as `docs_excerpt` (the same state as run 015 J).
- **P**: the whole section as `{project, section_path, prose, code_examples}` plus `claim`. Prose and code are separate fields; list items are marked with "- ".
- **PC**: P plus the extractor's `citation` and a third question, `stated_citation`: does the citation, read in the context of the prose, state the claim?
- **M**: one request per section, with every claim as its own `stated` question (6 requests for 290 claims, the largest has 82 questions).
- Thresholds fixed before the run, not tuned: kept = `stated ≥ 0.7`; table = `stated ≥ 0.7` and `extra_detail ≤ 0.3`. `≥ 0.5` is shown for comparison.
- 876 requests, 0.038 $, no errors. Every payload and response is in `responses-jev-openrouter.jsonl`.

## Results

Of the 223 human pairs, 94 are correct claims. The 129 wrong ones are 88 claims checked against their own section and 41 checked against another section (cross). McNemar p is against run 012's V0 over all 223 pairs.

| | correct kept | wrong kept, own section | wrong kept, cross | wrong kept: dev / test | E3 kept: id / number / version | p |
|---|---|---|---|---|---|---|
| 012 V0 (local block, 3-way choice) | 86/94 | 4/88 | 10/41 | 8 / 6 | 1/39, 0, 0 | |
| 015 S truth table | 86 | 3 | 10 | 7 / 6 | 1, 0, 0 | 1.0 |
| **B `stated ≥ 0.7`** (local block, guideline criteria) | **86** | **2** | **6** | **6 / 2** | 2, 0, 0 | **0.03** |
| B table (+ `extra_detail`) | 72 | 0 | 5 | 4 / 1 | 1, 0, 0 | 0.40 |
| **P `stated ≥ 0.7`** (whole section) | 87 | 3 | 10 | 7 / 6 | 3, 0, 0 | 0.73 |
| P table | 86 | 2 | 7 | 5 / 4 | 3, 0, 0 | 0.27 |
| P `stated ≥ 0.5` | 90 | 9 | 17 | 11 / 15 | 7, 0, 0 | 0.08 |
| PC `stated ≥ 0.7` (section + citation) | 88 | 3 | 11 | 8 / 6 | 2, 0, 0 | 0.73 |
| PC table | 87 | 2 | 6 | 5 / 3 | 2, 0, 0 | 0.07 |
| PC `stated_citation ≥ 0.7` | 86 | 4 | 8 | 7 / 5 | **0**, 0, 0 | 0.77 |
| **M `stated ≥ 0.7`** (one request per section) | 88 | 4 | 10 | 7 / 7 | 2, 0, 0 | 0.73 |

Cost and speed:

| form | requests for 290 claims | $ per 1 000 claims | median per request |
|---|---|---|---|
| B | 290 | 0.025 | 0.40 s |
| P | 290 | 0.045 | 0.46 s |
| PC | 290 | 0.053 | 0.44 s |
| **M** | **6** | **0.007** | 0.50 s |

1. **Giving jev the annotators' definition as criteria is the first change that beats V0.** On the local block it keeps the same 86 correct claims and 8 wrong ones instead of 14 (p = 0.03). The gain shows in both halves (dev 8 → 6, test 6 → 2). Run 015's criteria were our own wording and gave nothing. The criteria here are the guideline that defines the gold, word for word in substance, written before the run.
2. **The whole section works as well as the local block** (P 87 / 13 against V0 86 / 14). In run 012 the whole section as an NLI premise kept 27 wrong claims; with named fields and the criteria it keeps 13. So for jev, the premise machinery is optional: the local-block rule, the 512-token cut and choosing between repeated citations. The local block with the criteria (B) is still a little better, by 5 wrong claims, within noise.
3. **One request per section gives the same decisions** (M against P: 3 of 290 differ at 0.7) for **6 requests instead of 290 and about one sixth of the cost**. Run 012's E2 tried this with a `choice` and lost accuracy (78 %). With a `noul` and the criteria it does not. This fits the pipeline: the extractor returns all claims of a chunk at once.
4. **The citation adds little.** PC is about P. `stated_citation` alone let no identifier swap through (0/39), but it keeps 12 wrong claims.
5. **`extra_detail` is too strict on the local block** (B table drops 14 correct claims: the detail is often elsewhere in the section). On the whole section it costs 1 correct claim and saves 4 wrong (P table). Optional.
6. **Numbers and versions:** no form missed a changed number, and only `B ≥ 0.5` let one changed version through.

## Read one by one (P table)

- **Wrong kept (9):** 7 are cross claims about TLS for HTTPS proxies, judged against the Bugfixes section, whose line about `proxy_ssl_context` says nearly the same thing. These are the borderline labels from run 015 again. The other 2 are own-section claims that add a small detail, such as "can be passed as the `retries` parameter".
- **Correct dropped (8):** some are real misses ("no delay before the second attempt", stated 0.58). At least 2 look like label errors to me (one reader, not relabelled):
  - "A **urllib3** Timeout instance lets you specify separate connect and read timeouts" was judged against the **httpx** section (stated 0.03).
  - "urllib3 **always** emits a FutureWarning **whenever** ssl_context is passed…" drops the prose's qualifier "in this configuration", which the guideline counts as neutral.

## Caveats

- One project family, 223 labels. B's p = 0.03 is one of 13 comparisons; with that many, one p ≤ 0.05 can be chance. It is consistent across dev and test, but it needs a second labelled project before it counts as settled.
- No repeat run. In run 015, `noul` answers changed the decision on about 1 % of items.
- E3 pairs are generated, and at least one is a bad perturbation (run 015).

## For the core, if jev is chosen

- Ask `stated` with the guideline as criteria (`≥ 0.7`), not a 3-way NLI choice.
- Group the claims of a chunk into one request (M). The state is the chunk's prose and code as fields. That needs no NLI premise, no 512-token cut and no premise rule for repeated citations. The deterministic citation check and the identifier check stay as they are.
- Record the model ID that answered with every decision, because the alias can move.
