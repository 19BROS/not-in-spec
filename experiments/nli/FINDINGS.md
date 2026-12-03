# NLI grounding: findings

What we learned, run by run. Raw numbers live in `runs/NNN-*/summary.md`; this file is the narrative. Append new runs at the bottom; don't rewrite old entries (add a "Later:" note instead).

**Caveat for every number below:** gold labels in `labels.csv` are a Claude draft (`annotator=claude-draft`), 139 labelled claims from 2 sections of one library. Treat percentages as directional, not as a benchmark. One claim ≈ 0.7 pp. (Later: a blind human check of 180 claims agrees with the draft on keep/drop for 98% of them; see "Human labels" at the end.)

Metric meanings (all "keep" = NLI says entailment = claim survives grounding):
- **keep recall**: of the claims that *should* be kept, how many were kept. Low = good claims thrown away.
- **keep precision**: of the claims kept, how many should have been. Low = bad claims let through.
- **false keeps**: count of claims kept that should have been dropped (mostly the hand-made negatives).
- **contra recall**: of the contradiction negatives, how many the model labelled contradiction.

## Setup (shared by all runs)

- Sections: urllib3 user guide, `retrying-requests` and `configuring-exponential-backoff` (@ `d07367d`), simulated Sphinx parse.
- Claims: 5 extractors (flash-3.6-high, flash-lite-3.6-high, haiku-high, opus-high, sonnet-medium) from `prompt.md`, plus 9 hand-made negatives per section.
- Premise = prose-only NLI window(s) containing the citation; hypothesis = the claim. Windows of 400 tokens (SPEC candidate; each section fits in one window) and 128 tokens (forces boundaries).
- Decision rule: argmax label; keep iff entailment.
- Hardware: laptop i5-1235U (2 P + 8 E cores), CPU-only torch.

## 000-first-base-run

`nli-deberta-v3-base`, window only, before labels and negatives existed (CSV only). (The INDEX date is when it was archived, not when it ran.)

- Claims phrased as "urllib3's X …" came out **neutral** even when the window states X, because the window never names the project. Flash's claims, which don't name it, got ≈0.99 entailment.
- Numbers trip the model: flash-lite c6 almost copies the premise ("0.0s, 1.0s, 2.0s …") and was still neutral.
- A fact that only lives in a code block (the backoff formula) is in no window, so a claim about it can never be grounded (sonnet c8 is dropped by the citation check, which is correct).

These motivated labels + negatives (run 001) and the premise context prefix (run 002).

## 001-baseline: 3 models, window only

| model | win | keep recall | keep precision | false keeps | contra recall | time (276 pairs) |
|---|---|---|---|---|---|---|
| xsmall | 128 | 42% | 96% | 2 | 71% | 32 s |
| xsmall | 400 | 58% | 96% | 3 | 71% | |
| base | 128 | 42% | 96% | 2 | 71% | 82 s |
| base | 400 | 50% | 98% | 1 | 71% | |
| large (MoritzLaurer mnli-fever-anli-ling-wanli) | 128 | 69% | 99% | 1 | 100% | 2084 s |
| large | 400 | 87% | 97% | 3 | 86% | |

- **The failure mode is recall, not precision.** Every model rarely lets a bad claim through (precision ≥ 96%) but throws away many good ones. For notinspec, that means grounding would silently delete true documentation facts from the reference set.
- **The SPEC candidate (base) is no better than xsmall** here and drops half of the good claims.
- **Smaller windows hurt every model.** 128-token windows cut away the sentence that names the subject.
- **large is much better but also much slower**: ~25× base for ~2.4× parameters. The large slowdown points at the laptop (2 fast cores, power limits) rather than the model.
  - Later (run 003): the cause was **fp16**, not the laptop. transformers 5 loads the large checkpoint in its stored dtype (fp16), which is very slow on CPU. Forced fp32 is ~9× faster and gives identical metrics (run 004).

## 002-context: project + breadcrumb in front of the window

Two premise prefixes, everything else the same as 001:
- `breadcrumb`: `urllib3 > User Guide > Retrying Requests:\n\n<window>`
- `sentence`: `This text is from the urllib3 documentation, section "User Guide > Retrying Requests".\n\n<window>`

| model | ctx | win | keep recall | keep precision | false keeps | contra recall | Δ recall vs 001 |
|---|---|---|---|---|---|---|---|
| xsmall | breadcrumb | 128 | 78% | 97% | 3 | 57% | +36 |
| xsmall | breadcrumb | 400 | 85% | 96% | 4 | 57% | +27 |
| xsmall | sentence | 128 | 69% | 99% | 1 | 64% | +27 |
| xsmall | sentence | 400 | 66% | 96% | 3 | 57% | +8 |
| base | breadcrumb | 128 | 78% | 98% | 2 | 71% | +36 |
| base | breadcrumb | 400 | 75% | 99% | 1 | 71% | +25 |
| base | sentence | 128 | 76% | 98% | 2 | 71% | +34 |
| base | sentence | 400 | 75% | 99% | 1 | 71% | +25 |
| large | breadcrumb | 128 | 98% | 99% | 1 | 100% | +29 |
| large | breadcrumb | 400 | 100% | 98% | 3 | 86% | +13 |
| large | sentence | 128 | 97% | 99% | 1 | 100% | +28 |
| large | sentence | 400 | 100% | 98% | 3 | 86% | +13 |

Timing: xsmall ~25 s, base ~78 s, large 2166 s / 2307 s per context.

- **Context is the biggest single win so far.** Recall jumps 13–36 pp for every model and window size, with precision unchanged (96–99%). Telling the model which project and section the text is from fixes the "urllib3's X → neutral" problem from run 000.
- **`breadcrumb` ≥ `sentence`.** Equal for base and large; for xsmall the short breadcrumb is clearly better (85% vs 66% at 400). Prefer the breadcrumb: shorter, and no worse anywhere.
- **large + context ≈ solves this set**: 97–100% recall, 1–3 false keeps. With context, 128-token windows no longer hurt large (98% vs 100%).
- **base + context lands at ~75–78% recall**: usable, but still drops ~1 in 4 good claims.
- **Context slightly weakens contradiction detection for xsmall** (71% → 57%): the prefix makes it more willing to say entailment overall.

### What large still gets wrong (run 002)

- **Negation / near-copy negatives at 400 tokens only** (correct at 128):
  - backoff n5 "Retry waits before the second attempt" vs premise "with no delay before the second attempt (the first retry)": entailment 0.98–0.99.
  - retry n4 "redirect=False disables the retrying logic" vs "To disable redirects but keep the retrying logic, specify redirect=False": entailment 0.66–0.70.
  - Premises are ~203 tokens, so this is **not truncation**. A longer premise dilutes the negation: the model sees mostly matching words. Both are exactly the kind of wrong claim a grounding step must catch.
- **sonnet retry c10** "A Retry instance can be passed as the retries parameter …": gold says neutral (the "retries parameter" link is only in code), large says entailment 0.99+. Debatable: the prose says "control the retries… use a Retry instance" right after discussing the `retries` parameter. **Label to review.**
- **haiku backoff c9 / c11 / c12 at 128** (numbers "0.0s, 1.0s, 2.0s"; "backoff_jitter introduces random variance") → neutral. The 128-token window splits these sentences from the ones naming `backoff_factor` / `backoff_jitter`.

## Open questions / next runs (as of run 002; see the end of the file for updates)

1. **Review `labels.csv`** (human annotator), especially sonnet retry c10, the `borderline=yes` rows and backoff n9. Numbers above move by ~0.7 pp per claim.
2. **Does large justify its cost?** At ~36 min per (context × 276 pairs) on this laptop it's impractical for the pipeline as-is. Try: thread limit to P-cores, int8 dynamic quantization or OpenVINO (log as separate runs, since scores change slightly), or score only 400-token windows.
3. **Middle-size option**: test another model between base and large (e.g. `MoritzLaurer/DeBERTa-v3-base-mnli-fever-anli`, same size as base but trained on more NLI data than `cross-encoder/nli-deberta-v3-base`).
4. **Negation at long premises**: consider scoring the claim against the cited sentence(s) ± 1 as well as the full window, and require both (or the min) to be entailment. Would catch n4/n5 cheaply.
5. **Threshold instead of argmax**: check whether a p_entailment threshold (e.g. 0.5 / 0.7) trades recall vs false keeps better than argmax; the CSVs in `results/` already have the probabilities.
6. **More data**: two sections and 18 negatives are too few to separate models that are within ~3 pp. Add a section from another library (the formula-in-code and code-only-facts cases look systemic).

## 003-speed-bench: why large was slow

16 long pairs (400-token windows + breadcrumb), large model, batch 8, one warm-up batch.

| variant | 2 threads | 4 | 6 | 10 (torch default) |
|---|---|---|---|---|
| fp16 (what 001/002 ran, transformers 5 default) | 303.5 s | 230.6 s | 196.3 s | 159.4 s |
| **fp32 (forced)** | | 22.8 s | 20.4 s | **17.9 s** |
| int8 dynamic quantization | | 15.0 s | 12.8 s | 11.1 s |

(The fp16 row is from a first bench attempt that crashed on int8 before writing a run folder, so it is not in `runs/003-speed-bench/bench.md`.)

- **The large model was running in fp16.** transformers 5 keeps the checkpoint dtype, and that checkpoint is fp16, which a CPU computes very slowly. Forcing fp32 makes it **~9× faster**. `nli_run.py` now always loads in fp32.
- **Limiting threads makes it slower.** The idea that the 8 efficiency cores hold the 2 performance cores back was wrong: the torch default (10 threads) was fastest at every precision.
- **int8 breaks this model**: 0/16 labels agree with fp32, p_entailment off by up to 0.87. It is ~1.6× faster but useless; it stays in the script for benchmarking only.
- The score cache (`.cache/scores.jsonl`) made run 004 skip the 1 008 pairs (xsmall and base, window premise, none + breadcrumb) already scored in 001/002. The large model's old scores are cached as `fp16`, so they were re-scored in fp32.

## 004-premise-local: new base model, cited-sentence premise, thresholds

4 models × context none/breadcrumb × premise `window` / `local` (cited sentence(s) ± 1) / `both` (keep only if window AND local entail). Large now in fp32: its window metrics are **identical to 001/002**, so fp16 changed only speed, not decisions.

Breadcrumb only (`none` is worse everywhere, ~35–87% recall). `local` doesn't depend on window size, so a single column:

| model | window 128 | window 400 | local | both 400 | time, window 400 + 128 (252 pairs) | time, local (126 pairs) |
|---|---|---|---|---|---|---|
| xsmall | 78% / 3 | 85% / 4 | 90% / 4 | 75% / 3 | (cached) | 4 s |
| base (cross-encoder, SPEC candidate) | 78% / 2 | 75% / 1 | **95% / 3** | 73% / 1 | (cached) | 16 s |
| **base-mnli-fever-anli** (MoritzLaurer) | **99% / 2** | **100% / 3** | **99% / 2** | 99% / 2 | 65 s | 16 s |
| large (fp32) | 98% / 1 | 100% / 3 | 97% / **0** | 97% / 0 | 214 s | 53 s |

Cell = keep recall / false keeps (139 labelled claims; 18 negatives + 2 neutral real claims are the "should drop" set).

- **`MoritzLaurer/DeBERTa-v3-base-mnli-fever-anli` matches large at base size and ~3× its speed.** With breadcrumb it reaches 99–100% recall, 2–3 false keeps, 86–93% contradiction recall. The `cross-encoder/nli-deberta-v3-base` from the SPEC is clearly weaker (75–78% with window premises). **Recommendation: replace the SPEC candidate with this model.**
- **The local premise (cited sentence ± 1) with breadcrumb is as good as or better than the window for every model**, and ~4× cheaper (shorter input):
  - cross-encoder base: 75% → 95% recall. Its window errors were mostly "Specifying retries=False … disables …" claims, whose sentence in the window is a lead-in to a removed code block; the long window confuses it.
  - large: **0 false keeps.** It now rejects the n4/n5 negations it accepted with 400-token windows (run 002), confirming that the long premise was diluting the negation.
  - Without context, local is bad (34–48% recall): the cited sentence alone rarely names the subject. Context and local go together.
- **`both` (window AND local) is never better than `local` alone.** It only adds the window's misses. Drop the idea.
- **Thresholds don't beat argmax** for the good configs. For base-mnli-fever-anli and large, recall stays ≥ 97% up to p ≥ 0.7 and the false keeps don't go away (they are confident, p 0.75–0.99). A threshold helps only xsmall + local (p ≥ 0.9: 82% recall / 0 false keeps). Keep argmax.
- **Remaining errors** (breadcrumb, best configs):
  - backoff n6 "delays grow linearly" (premise says "exponential delays") is kept by base-mnli-fever-anli in every premise mode (p 0.81–0.94). Large rejects it.
  - sonnet retry c10 "a Retry instance can be passed as the retries parameter" is kept by every model with high confidence. This is probably **a wrong gold label** (see run 002), not a model error.
  - Large + local misses haiku backoff c6, c9 and c11 (numbers "0.0s, 1.0s, 2.0s"; "backoff_jitter introduces random variance"): ±1 sentence is sometimes too little context for haiku's long, rephrased claims.

## Status after run 004

Best candidates for SPEC §6.4 grounding, all with the `breadcrumb` prefix:

| option | recall | false keeps | cost (276 pairs, this laptop) |
|---|---|---|---|
| base-mnli-fever-anli + window | 99–100% | 2–3 | ~65 s |
| base-mnli-fever-anli + local | 99% | 2 | ~16 s |
| large + local | 97% | 0 | ~53 s |

Open:
1. **Labels**: human review of `labels.csv`, especially sonnet retry c10 (likely should be entailment → would remove one "false keep" from every model).
2. **More data before deciding** between the three options above: they differ by 1–3 claims out of 139. Add a section from another library, with more negation and number-change negatives.
3. **Local premise radius**: try ±2 or "cited sentence + the paragraph's first sentence" to recover large's misses on long rephrased claims.
4. **Ensemble**: keep only if base-mnli-fever-anli (window) and large (local) both entail. Possibly 0 false keeps at ~99% recall, at the cost of running two models.

## 005-bench-new-families: speed of MiniCheck and HHEM

24 window-400 pairs with breadcrumb, evenly spread by length, 10 threads, batch 8:

| model | pairs/s |
|---|---|
| MiniCheck-DeBERTa-v3-Large | 0.68 |
| HHEM-2.1-open (flan-t5-base) | 2.13 |
| DeBERTa-v3-large-mnli-fever-anli-ling-wanli | 0.62 |
| nli-deberta-v3-base | 1.98 |

MiniCheck-Large costs the same as the large NLI model (same backbone), and HHEM the same as a base model. The estimate for run 006 (571 unique pairs per window size, 5 models, window + local) was ≤ 70 min without the cache, under the 2 h budget.

## 006-realistic-negatives: setup

Goal: test points 1–5 from "Status after run 004", i.e. precision on wrong claims that look realistic, not only hand-made twists.

- **Extractors:** only `sonnet-medium` and `flash-3.6-high` (two vendors, as SPEC §6.4 wants two different extractors).
- **New sections:** `using-timeouts`, `changelog-2-8-0-security`, `changelog-2-8-0-bugfixes` (long, 3 windows @ 400), `httpx-timeouts-fine-tuning` (second library, Markdown).
- **Should-drop claims:**
  - `negative`: 25 new hand-made ones.
  - `outside` / `beyond`: 48 claims from `prompt-outside.md`. 3 of them (sonnet) cite code, so they are `dropped:citation_not_in_prose` before NLI, which is what should happen.
  - `cross`: 259 per window size, each claim checked against the most similar sentence of a related section.
  - `real` claims labelled neutral.
- **Labels:** 186 new drafted ones (142 entailment, 41 neutral, 3 contradiction). Notable: 3 of the "outside" / "beyond" claims are actually supported by the section and were labelled entailment:
  - security sonnet o1 (`proxy_ssl_context`);
  - bugfixes sonnet b2 (gevent);
  - using-timeouts flash b3 (pool-level timeout = default).

  Some httpx "beyond" claims are borderline. An extractor asked to make up unsupported claims does not always manage to.
- **Models:** `cross-encoder/nli-deberta-v3-base` (SPEC reference), `DeBERTa-v3-base-mnli-fever-anli`, `DeBERTa-v3-large-mnli-fever-anli-ling-wanli`, `MiniCheck-DeBERTa-v3-Large`, `HHEM-2.1-open` (code pinned to `de9a5e6`). All with the `breadcrumb` context and `window` + `local` premises.

## 006-realistic-negatives: results

The run took 61 min. All rows are breadcrumb, window 400 (for `local`, 128 and 400 are identical). Recall is over 261 claims that should be kept. "False keeps" is out of 85 should-drop claims (hand-made, outside, beyond, and real claims labelled neutral). Cross pairs (259) are counted separately.

| model + premise | keep recall | false keeps | outside / beyond kept | cross kept | scoring time in this run |
|---|---|---|---|---|---|
| cross-encoder base (SPEC) + window | **60%** | 9 | 1/23, 4/21 | 4 | ~6 min (partly cached) |
| cross-encoder base + local | 92% | 19 | 4/23, 7/21 | 9 | |
| base-mnli-fever-anli + window | 94% | 18 | 6/23, 6/21 | 48 | ~6 min (partly cached) |
| base-mnli-fever-anli + local | 95% | 16 | 5/23, 6/21 | 42 | |
| **large + local** | **98%** | 13 | 4/23, 5/21 | 27 | ~18 min (partly cached) |
| large + window | 100% | 22 | 8/23, 6/21 | 40 | |
| MiniCheck-Large + local | 90% | 14 | **1/23**, 6/21 | **5** | ~24 min (uncached) |
| HHEM + local | 98% | **39** | 6/23, 11/21 | 26 | ~7 min (uncached) |

The per-section numbers, the cross pairs and 2-model ensembles are in `runs/006-realistic-negatives/posthoc/`, computed from the result CSVs.

### What we learned

1. **The SPEC reference setup (cross-encoder base + 400-token window) breaks on changelogs.**
   - It keeps only 33/74 correct claims in Bugfixes, 14/28 in Security and 7/26 in httpx, with p_entailment ≈ 0.00. A window full of unrelated list items drowns out the one sentence that matters.
   - The same model with the `local` premise keeps 73/74 in Bugfixes.
   - The 400-token window as the NLI premise should not be used with a base model.
2. **Large + local is still the best single option:**
   - 98% recall;
   - 13 false keeps, of which 4 have borderline labels;
   - 27 cross pairs kept.
   - Its 6 misses: three haiku paraphrases on the backoff section, security flash c2, httpx sonnet c14, and the borderline httpx flash b1.
3. **Realistic unsupported claims are harder than hand-made ones.**
   - Large + local keeps 4/43 hand-made negatives, but 9/44 outside + beyond claims (20%).
   - Typical kept ones are near-true generalizations of the text:
     - "the timeout passed to request() must be a float";
     - "PoolManager accepts a Timeout object" (only in code);
     - "stream() accepts an amt parameter that controls bytes per chunk";
     - "Destination client certificates no longer apply to HTTPS connections" (drops "forwarding proxy").
4. **Small surface edits of a sentence still pass with p ≈ 1.0.** Large + local keeps:
   - `proxy_ssl_context` → `ssl_context` (security n3);
   - Medium → High severity (n1). The local premise ±1 sentence also contains the neighbouring item's "(High severity)".
   - "will raise an error in v3.0" stated as already happening (bugfixes n2).

   NLI does not reliably check exact identifiers, numbers or tense. A cheap code check would catch these: every identifier, number and version in the claim must appear in the cited span or its sentence.
5. **Cross pairs:** 27 kept by large + local, but about 9 of them are true entailments. (Later: the human labels show only 1 of these 27 is supported by the other section; the rest are real errors. See "Human labels".) The Security and Bugfixes sections describe the same HTTPS-proxy fix, e.g. "destination client certificates no longer apply to forwarding proxy connections" vs "HTTPSConnection no longer applies … client credentials to forwarding proxy handshakes". The others are plausible topic claims judged against the wrong section, e.g. "specifying an integer for retries changes the number of retries" against the backoff prose, p 0.99 for all 5 extractors.
6. **MiniCheck** is the most conservative model:
   - Best on cross (5/259) and outside (1/23).
   - But it drops 10% of correct claims. It refuses claims that carry the version ("In urllib3 2.8.0, … was fixed") when the version is only in the breadcrumb, and it refuses many paraphrases on the backoff section.
   - It still keeps the identifier swaps (n2, n3, n7).
   - Thresholds don't help: ≥ 0.9 gives 5 false keeps but 63% recall.
7. **HHEM keeps 21/43 hand-made negatives.** Not usable as the grounding filter.
8. **Thresholds** still don't help the NLI models (same as run 004).
9. **Ensembles** (keep only if both models say entailment), from the CSVs:

   | ensemble | recall | false keeps | cross |
   |---|---|---|---|
   | large-local alone | 98% | 13 | 27 |
   | large-local + large-window | 97% | 11 | 25 |
   | large-local + base-mnli-local | 94% | 10 | 18 |
   | large-local + MiniCheck-local | 90% | **6** | **5** |

   Each one gives up recall roughly in proportion to the false keeps it removes. None is clearly better. That only changes if a lost correct claim costs much less than a kept wrong one.

## Status after run 006

- **Recommendation for SPEC §6.4:** `MoritzLaurer/DeBERTa-v3-large-mnli-fever-anli-ling-wanli`, with the `breadcrumb` prefix and the **cited sentence ±1** as premise (not the 400-token window), argmax.
  - About 0.6 s per claim on this laptop.
  - Fallback if that's too slow: `DeBERTa-v3-base-mnli-fever-anli` + local (95% recall, slightly more false keeps).
  - Replace `cross-encoder/nli-deberta-v3-base` + window: it fails on list-heavy sections.
- NLI alone lets through about 15% of should-drop claims. Two cheap additions are worth testing before adding a second model:
  - (a) a code check that the claim's identifiers, numbers and versions appear in the cited sentence;
  - (b) for "beyond"-style claims, nothing cheap; accept them or use the K5a claim-vs-claim check between the two extractors.

Open:
1. Human review of `labels.csv`: the 186 new drafts, especially the borderline outside/beyond ones and sonnet retry c10.
2. Re-label the ~9 cross pairs that are true entailments, so cross counts only real errors.
3. Prototype the identifier/number check (a) and measure it on these 85 should-drop claims and 261 correct ones.
4. Breadcrumb into `local` for MiniCheck: the version is in the breadcrumb, but MiniCheck seems to ignore it.

## 007-block-premise-new-models: block-aware premise and newer models

Two questions: does a premise that respects block boundaries beat `local`, and is there a newer NLI model better than large (wanli)?

- New premise `local-block`: the cited sentence(s) ±1, but only within the cited block(s). If the citation is in a list item, the paragraph that introduces the list (its last sentence ends with ":") is put in front. Breadcrumb prefix as before.
- New models: `MoritzLaurer/deberta-v3-large-zeroshot-v2.0`, `MoritzLaurer/ModernBERT-large-zeroshot-v2.0` (both two-way: entailment / not entailment) and `tasksource/ModernBERT-large-nli`. Run 006's large and base-mnli-fever-anli are re-run for a paired comparison.
- Exact model commits are now in `config.json` (`hub_sha`).
- This ran on a different PC than runs 001–006 (6 threads). Large: ~0.34 s per pair with `local`.

Labels: claude-draft, 261 should-keep, 89 should-drop, 259 cross pairs.

| model + premise | keep recall | false keeps | cross kept |
|---|---|---|---|
| **large (wanli) + local-block** | 98% | **11** | 24 |
| large + local (= run 006) | 98% | 13 | 27 |
| deberta-v3-large-zeroshot-v2.0 + local-block | 97% | **11** | **8** |
| ModernBERT-large-zeroshot-v2.0 + local-block | 98% | 13 | 15 |
| ModernBERT-large-nli + local-block | 98% | 18 | 12 |
| base-mnli-fever-anli + local-block | 95% | 14 | 28 |

- `local-block` is at least as good as `local` for all 5 models, but no single model's difference is significant. By design it targets list-heavy sections: the ±1 window no longer pulls in a neighbouring list item (the "(High severity)" case from run 006), and a list item gets its lead-in sentence.
- No newer model beats large on the same-section claims (all McNemar p ≥ 0.24).
- **deberta-v3-large-zeroshot-v2.0 keeps far fewer cross pairs** (8 vs 24) at about the same recall and false keeps. That matters if grounding is also used to check that a claim belongs to *this* section.
- base-mnli-fever-anli is about 3× faster but worse than large (McNemar p = 0.041 on the draft labels). Not worth it as a fallback.

## Human labels (2026-11-09)

One person labelled a blind sample in a local page (`labeling/build.py`, seed `20261108`). The page showed only the section and the claim, with no extractor, source or model output. Code blocks were shown greyed out and did not count. Rule: "should grounding keep this claim?", judged against the prose of the whole section.

- **Sample (180):** all 91 hand-made / outside / beyond claims, the 7 real claims where large + local or the draft disagreed, and 82 random real claims.
- Afterwards, the 9 claims where the human and the draft disagreed on keep/drop were re-read by the same person, without seeing the draft's label. 6 changed.
- **The sample is not random.** The 7 disputed claims were picked where large + local or the draft said no, so misses of the local setups are over-represented. Same-section recall below (e.g. 86 vs 90 of 92 for window 400) is not an estimate for all claims. The significant differences are on the cross pairs, where every pair any compared setup kept is labelled.
- **Round 2 (43):** every cross pair kept by at least one of the compared setups (`labeling/build_cross.py`).
- **ChatGPT inputs:** `labeling/build.py` also writes per-section prompts (`labeling/chatgpt-instructions.md`) for a third annotator. One run is in `labels-chatgpt.csv` (`annotator=chatgpt`), with the model's output per prompt in `labels-chatgpt-raw/`. It is only compared below; no table uses it as gold.
- Files: `labels-human.csv`, `labels-human-cross.csv`. Numbers: `runs/007-block-premise-new-models/posthoc/human_labels.py` → `human_labels.txt`.

**Human vs claude-draft:** keep/drop agreement 98.3% (kappa 0.97). With all three labels the agreement is 92.8% (kappa 0.88); most differences are neutral vs contradiction. 3 keep/drop differences remain: bugfixes n3, bugfixes sonnet-outside b1 and security sonnet-outside o1. The draft-based conclusions above therefore hold.

**ChatGPT as a third annotator (2026-11-17):** Codex (reported as GPT-6; exact model ID and reasoning setting unknown) labelled the same 180 claims from the six prompts. Numbers come from the same `human_labels.py`.

| pair | keep/drop | kappa | 3 classes | kappa |
|---|---|---|---|---|
| human vs chatgpt | 93.9% (11 differ) | 0.88 | 87.8% (22) | 0.80 |
| claude-draft vs chatgpt | 95.6% (8) | 0.91 | 93.9% (11) | 0.90 |
| human vs claude-draft | 98.3% (3) | 0.97 | 92.8% (13) | 0.88 |

- **ChatGPT is stricter than the human.** In 8 of the 11 keep/drop differences the human keeps and ChatGPT drops. Three of them are the same claim from three extractors ("Retry respects delays requested by the server when a response includes a `Retry-After` header"). One more drops "up to `backoff_max`", a qualifier the prompt lists.
- **The two LLMs agree with each other more than with the human.** On the 13 claims where the human and the draft differ, ChatGPT sides with the draft 12 times, including all 3 keep/drop differences above. The prompt calls "a different value" a contradiction, which explains most neutral vs contradiction differences on hand-made negatives. Their mistakes are correlated, so ChatGPT is not an independent check of the draft. The human label stays gold. The 3 claims can go to the human for another look, but no label is changed automatically.
- **Neither LLM was fully blind.** ChatGPT saw only the prompts (section prose, claim, citation; no extractor, source or model output). But earlier in the same chat it had seen summary results and example claims of this experiment (PR #19), and blindness is its own report. 15 of the 180 claims are quoted in this file with an implied label. ChatGPT goes against that label on 3 of them (retry sonnet c10, backoff haiku c9, the `stream()` `amt` claim). Without those 15, human vs chatgpt agreement on keep/drop is 95.2% (kappa 0.90), so the quoted claims did not inflate it. It also differs from both label files on 10 claims, so it did not copy them. The Claude draft was less blind: it was written with extractor and source visible in `labels.csv` (e.g. `negatives-handmade`). Only `labels-human.csv` is blind.

**Setups on the human labels** (92 should-keep, 88 should-drop; the cross column counts only pairs the human judged *not* supported by the other section):

| model + premise | keep recall | false keeps | wrong cross keeps (of 259) |
|---|---|---|---|
| **large + local-block** | 86/92 | **12** | 23 |
| large + local | 84/92 | 14 | 26 |
| large + window 400 | **90/92** | 22 | **38** |
| large + window 128 | 86/92 | 16 | 26 |
| deberta-v3-large-zeroshot-v2.0 + local-block | 83/92 | **12** | **7** |
| ModernBERT-large-zeroshot-v2.0 + local-block | 87/92 | 14 | 14 |
| ModernBERT-large-nli + local-block | 88/92 | 19 | 11 |
| base-mnli-fever-anli + local-block | 82/92 | 15 | n/a (11 not labelled) |

1. **Same ranking as with the draft labels.** On 180 claims no same-section difference is significant (large + local-block vs window 400: p = 0.24; vs local: p = 0.39).
2. **Cross pairs are real errors.** 41 of 43 are not supported by the other section, so "cross kept" counts mistakes, not label noise. On cross pairs both differences are significant:
   - window 400 makes more mistakes than local-block (16 vs 2 pairs only one of them gets right, p = 0.0013);
   - deberta-v3-large-zeroshot-v2.0 + local-block makes fewer (16 vs 0, p < 0.001).
3. **The 400-token window is the worst premise for precision.** Compared with local-block it keeps 10 more should-drop claims and 15 more wrong cross pairs, for 4 more good claims.
4. **Thresholds** (large + local-block): a "human review" zone doesn't catch the worst errors. 9 of the 12 false keeps have p ≥ 0.9.
   - Keep if p ≥ 0.9, drop below 0.05, review in between: 14/180 claims go to review (6 good, 8 bad). 5 good claims are auto-dropped and 9 bad ones auto-kept.
   - With the lower bound at 0.01: 25 claims go to review, 3 good claims are auto-dropped.

## Status after run 007 and the human labels

- **Recommendation for SPEC §6.4 (updates "Status after run 006"):** `MoritzLaurer/DeBERTa-v3-large-mnli-fever-anli-ling-wanli` with the breadcrumb prefix and the **`local-block` premise**, argmax. Not the 400-token window.
- Drop base-mnli-fever-anli as the fallback.
- **Worth a decision:** deberta-v3-large-zeroshot-v2.0 + local-block. It is about equal on same-section claims and clearly better at rejecting claims from another section. Options: replace large with it, or use it as a second "belongs to this section" check.
- Rejected claims are not reliably wrong either: 5 good claims fall below p = 0.05. They should not become L2/L0 material automatically.

Open:
1. ~~Prototype the identifier / number / version check from run 006 (a) and measure it on the human labels.~~ Done, see the next section.
2. A larger human sample if the large vs zeroshot choice must be settled on same-section claims. Currently 3 vs 6 claims differ, p = 0.51.

## Identifier / number / version check (2026-11-17)

Prototype of run 006 (a) in `id_check.py`. A claim is dropped if it names an identifier, number or version that the reference text lacks. Identifiers: backticked spans and words with `_`, a dot between names, `()`, an inner capital (`ProxyManager`) or letters + digits (`urllib3`). Plain words and acronyms (HTTPS) are not checked. Matching is case-sensitive on name boundaries (`ssl_context` is not found inside `proxy_ssl_context`), and a number must match as a whole (`3.13` is not found inside `3.13.14`). Normalized like the citation check. Measured after large + local-block, from the run 007 CSV: `runs/007-block-premise-new-models/posthoc/id_check_eval.py` → `id_check_eval.txt`.

Human labels as gold (12 false keeps and 23 wrong cross keeps of large + local-block, 92 good claims):

| reference text | false keeps caught | wrong cross keeps caught | good claims dropped |
|---|---|---|---|
| NLI premise (breadcrumb + cited sentence ±1 in block) | 3/12 | 7/23 | 5/92 (4 of them kept by NLI) |
| **section prose + breadcrumb, `urllib3.` prefix optional** | **3/12** | **6/23** | **0/92** |

With the section as reference, large + local-block + the check keeps 86/92 good claims (unchanged), 9 false keeps (was 12) and 17 wrong cross pairs (was 23). The other label sets give the same picture: Claude draft 3/11, 6/24, 0/261 good dropped; ChatGPT 3/17, 6/23, 0/87.

2 of the 3 caught false keeps are hand-made negatives (bugfixes n4, security n3). On the 9 model-written false keeps it catches 1 (security flash-outside o1), so 3/12 is not a precision estimate. The 6/23 cross pairs are real extractor claims.

1. **What it catches.** False keeps: "Python 3.13" vs "3.13.14+" (bugfixes n4), `ssl_context` instead of `proxy_ssl_context` (security n3), and `ProxyManager` named on the Security section, which never mentions it (security flash-outside o1). Cross pairs: `HTTPSConnection`, `HTTPSConnection.connect()` / `ProxyConfig.ssl_context` judged against Security, and three "retries parameter of `request()`" claims judged against the backoff section. Only one catch is a number; the rest are names.
2. **What it misses.** The other 9 false keeps name only tokens that are there: tense ("raises an error" vs "will raise an error in v3.0", bugfixes n2), a dropped qualifier ("HTTPS connections" vs "HTTPS forwarding proxy connections"), and capability claims built from names in the sentence (`HTTPResponse.stream()` reads chunked bodies). Most cross keeps are paraphrases with no names at all. The check is a cheap addition to NLI, not a replacement.
3. **The premise is too small as reference.** Correct claims name things from a neighbouring sentence of the same section: `PoolManager` and `request()` in "a pool-level retry policy set on `PoolManager` can be overridden by specifying retries to `request()`" (5 human-labelled claims, 14 in the draft). The whole section's prose fixes all of them and loses one cross catch (`proxy_ssl_context` also appears in Bugfixes).
4. **Project prefix.** `urllib3.Timeout` is the only good claim (draft) the section reference still drops; letting a dotted name pass without a leading project name (from the breadcrumb) fixes it.
5. **Number words don't matter here.** 16 claims write numbers as words ("four types", "one second"); reading "zero" .. "twelve" as digits changes nothing. The option stays in `id_check.py` but is off.
6. **Limits.** Small, urllib3-heavy sample (5 urllib3 sections, 1 httpx). The hand-made negatives were written to swap names, so this sample may favour the check. Code blocks are not part of the reference (SPEC §6.1), so a claim that names something only shown in code is dropped; that never happened here.
7. **Tuned on the same data.** The section reference, the project prefix and the number-word option were chosen on these 180 (and the draft's 350) claims, so 0/92 is optimistic. Check again on new docs (e.g. the Sphinx reader output for urllib3).

**Before / when moving it to `core/`** (tracked in #26; found in review of #24, none of them shows up in this sample):

- Numbers are compared as strings: "1 second" fails against `Timeout(connect=1.0)`. Compare non-version numbers by value.
- A number glued to a unit in the reference is skipped: "2.5 seconds" fails against "2.5s". Allow a unit right after the number.
- A backticked name with a leading dot (`` `.request()` ``) fails against `PoolManager.request()`.
- `TLSv1.2` fails against "TLS 1.2" (it is read as the name `TLSv1` + a number).
- Keep the project prefix rule.
- Docstrings: code and signatures are not in the reference, so a parameter named only in the signature would fail. Add the symbol's inventory names (`Parameter`, `Symbol`) to the reference for docstring sections only; guides keep "code doesn't count".
- The perturbation operator (§6.7) uses the claim's citation as reference, not the section.

Then: put it into grounding in `core/` (after the citation check, section prose as reference, built on `prose_sentences`).

## 008-core-pipeline-urllib3-demo: the pipeline in `core/` on real docs (2026-11-18)

First `notinspec claims run`: real Groq extractors (`qwen/qwen3.8-27b`, `openai/gpt-oss-20b` at reasoning effort `low`) on 3 urllib3 pages (81 prose chunks), grounded with large wanli + local-block + the identifier check. 808 claims: 677 kept, 27 citation not found, 88 not checkable, 9 neutral, 1 contradiction, 6 identifier drops. Details and observations are in the run's `summary.md`. It is not human-labelled, so there is no precision or recall on these claims; `labeling/build_008.py` builds a blind page (180 claims, guide vs. API reference) for when there is time.

## 009 and 010: the free FIIT extractors on urllib3 and hydra-zen (2026-11-21, 2026-11-24)

`notinspec claims run` with the default FIIT extractors (`qwen3.8-flash-next`, `gemma4-26b-a4b-hpc`, thinking off), grounded with large wanli + local-block + the identifier check. Not human-labelled, so no precision or recall numbers. One reader went through the drops and a sample of kept claims. Details in each run's `summary.md`.

| run | docs | claims | kept | grounding |
|---|---|---|---|---|
| 009 | urllib3, the 3 pages of run 008 (81 prose chunks) | 891 | 96 % for both | v1 |
| 010 | all of hydra-zen (229 prose chunks; NumPy docstrings, changelog) | 3216 | qwen 90 %, gemma 89 % | v2 (`90aac3d`) |

1. **The free extractors are good enough on these docs.** No chunk failed or was cut off on either run, including the longest API pages. The kept claims we sampled match the docs. About 71 % of gemma's kept claims have a near-duplicate from qwen in the same chunk (72 % on urllib3), so the second extractor adds fewer new facts than gpt-oss did in run 008 (44 %).
2. **Most hydra-zen drops are grounding false drops, not wrong claims** (#64). v2 only adds ways for a citation to match, so the lower kept rate comes from the docs:
   - autosummary breadcrumb (`hydra-zen > hydra_zen.ZenStore > ZenStore`) → the extractor writes a path that doesn't exist (35 of 41 `id_missing`);
   - a lead-in quoted together with a list item (~42 `citation_not_found`) or with the code block after it (3);
   - citations that fix a typo in the docs (5) or differ only in form: a lowercased first letter, a space before the full stop, a literal `\n\n` (5);
   - premises that end with a colon before code or a list, or that refer to an example (most `nli_neutral`; all 7 `nli_contradiction` read as false).
3. **Changelog claims often lack their version.** They are *change* claims, which the pipeline does not turn into `Change` yet (SPEC §6.3, #35).

Open:
1. Grounding fixes for (2), with a `GROUNDING_VERSION` bump, checked on labelled data first (#64, #26).
2. Recall of the extractors is not measured (#52). It is the open question before deciding on paid extractors.

## 012-fiit-decision-models: the FIIT proxy's decision models as NLI (2026-12-02)

`decision-local` (free, local on FIIT) and `jev-openrouter` (paid, OpenRouter) through LiteLLM's `/v1/decisions`, on the 223 human pairs (local-block premise) and the 719 reference pairs of 19BROS/NLI-inference. Details, caveats and every raw response are in the run's `summary.md`; 0.13 $ of jev in all.

1. **Both are better than large wanli on the human pairs:** wrong claims kept 35/129 (wanli), 24 (`decision-local`), 14 (`jev`), with correct claims kept about the same (87, 88, 86 of 94).
2. **Speed against the extractors (run 011, 1.8–7.5 pairs/s):** `jev` 12.4 pairs/s with 4 parallel requests; `decision-local` 4.5 pairs/s with HTTP 429 from its parallel-request limit; wanli on the VM CPU 0.88.
3. **Beyond NLI:** a whole section as the premise hurts them far less than wanli (no 512-token cut), but the local block is still best for all three. Many claims in one request work; only `jev` gets faster from it. Sibling-identifier swaps fool wanli 8/39, `decision-local` 5/39, `jev` 2/39.
4. **Prompt wording does not matter for `jev`** (6 variants, dev/test split). A `predicate` question gives soft probabilities, so a threshold works: ≥ 0.95 kept no wrong claim and dropped about a quarter of the correct ones.

Against them: neither is pinned; `jev` is paid, not quite deterministic (1 of 290 decisions changed on a repeat), sends the docs to OpenRouter and is an alpha API; `decision-local` shares one FIIT server. One project and 223 labels only.

Open:
1. A team decision on `jev` (FIIT rule on paid models, docs sent to a third party).
2. Check on a second labelled project, with the `predicate` threshold and its repeatability.

## 013-jev-vs-deberta: jev or DeBERTa per NLI task (2026-12-03)

Rules fixed before the data (`PLAN.md`); core's own K2, K5a, L2 self-check and L2 evaluation run with each model on urllib3 run 009, 48 new L2 items and 192 answers of two FIIT models, plus synthetic contradictions. Labels by Claude, blind (not yet checked by a human). 0.076 $ of jev.

1. **Grounding: jev alone.** jev AND DeBERTa drops 2 more wrong and 2 correct claims (p = 0.50).
2. **K2: DeBERTa by the rule; jev after the decision below.** jev has fewer false flags (6 vs 10) and 33/33 synthetic, but misses the one real error in the docs (`is_connection_dropped`, #42: the prose names `HTTPConnection`, the signature `BaseHTTPConnection`). Decided 2026-12-03: a prose type narrower than the signature is its own finding, found by code (a prototype flags both claims and one borderline pair), so the NLI part of K2 can use jev.
3. **K5a: jev.** Synthetic both-way contradictions 131/143 vs 89/143, false both-way 6 vs 20, relation right on 120 vs 88 of 176 labelled pairs. A DeBERTa prefilter would catch 94 % of jev's contradictions (rule 95 %): not adopted.
4. **L2 evaluation and self-check: DeBERTa (pinned).** jev 80 % vs 78 % (p = 0.55); both turn most of their errors into `unclear`, which the LLM judge must handle.
5. **Fallback:** DeBERTa fp16 on a GPU gives fp32's labels (1 near tie of 942), 134 pairs/s on an RTX 3050 Laptop.

Open: a second project (more L2 answers and K2 truths); the code check for a narrower prose type in `core`. The user chose not to check a sample of Claude's labels.

## 014-larger-eval: jev vs DeBERTa on three projects, where NLI does not fit, stronger local NLI (2026-12-03)

The rules were fixed before the data (`PLAN.md`; amendment 1 before D and E). The data: all of
urllib3 and hydra-zen plus the trio sample, 1 814 K2 pairs, 250 L2 items, 750 self-check pairs
and 1 000 answers. Labels by Claude, blind. 0.115 $ of jev.

1. **K2: jev + code check, no local fallback.** True 8 vs 6, synthetic 51/51 vs 48/51, false
   flags 24 vs 112. Larger cross-encoders do not help (89 and 102 false flags).
2. **E is not an NLI task.** Every NLI model (jev too) sends 92–131 of 229 wrong answers to
   `unclear`. jev asked the grading question directly (`jev-grade`) gets 91.7 % against 72.6–75.9 %.
   But it has 24 false `correct` against jev NLI's 6, so the pre-written rule does not adopt it.
   Exploratory: jev-grade with `correct` confirmed by jev NLI gets 84.7 % with 2 false `correct`.
   On run 013's held-out 192 answers it gets 162/192 with 1 false `correct`. Adopting it needs a
   decision.
3. **Stronger local model: `microsoft/deberta-v2-xxlarge-mnli` replaces wanli by the rule.** E +2.8
   points (p = 0.008), D false pass 1 vs 10, nothing significantly worse, 34.5 pairs/s fp16 on an
   RTX 3050. It is GPU-only: our VM has no GPU. `sileod/deberta-v3-large-tasksource-nli` is better on
   grounding (20 vs 36 wrong kept) but far too lenient on D (43 false passes) and E (45 false
   `correct`).
4. **Grounding stays on jev.** The local fallback bar (≤ 1.5× jev's wrong kept) is passed by
   xxlarge (21) and sileod (20), not by wanli (36).
5. **D (self-check):** jev 55, xxlarge 63, wanli 69 weighted errors. By the rule D follows E (the
   local model).

Decided by the user on 2026-12-03 (amendment 2): E uses the jev-grade + jev NLI combination, and D follows it with jev. Open: whether the T4 is available for xxlarge
(otherwise the local model stays wanli on CPU, and there is no grounding fallback that passes the bar).

Later (run 016): run 014's A section says the local-block premise stays best even for jev (13 vs 27 wrong kept for the whole section, run 012's E1). That holds for the whole section as an NLI premise. Asked as `stated` with the annotation guideline as criteria and prose and code as fields, the whole section keeps 13 wrong claims, as V0 on the local block (14). Decided 2026-12-03 (the user): for the live demo the fallback is DeBERTa wanli on the VM's CPU (slow), not xxlarge.

## 015-decision-questions: the TypeSafe skill's advice on jev as NLI (2026-12-03)

A side study to runs 013–014. `jev-openrouter` only (`decision-local` is no longer a candidate), on run 012's dev/test split and E3 pairs, through LiteLLM's native `/v1/systemone` endpoint (JSON state, `noul` with true/false criteria). 0.036 $. Details in the run's `summary.md`.

1. **Nothing beats run 012's V0** (one 3-way `choice`, string state). A truth table over yes/no questions (`supported`, `contradicted`, `same_subject`, thresholds 0.7 / 0.3 fixed in advance) is within 1 pair of it in both halves.
2. **Criteria on a `noul` matter:** with true/false criteria, `supported ≥ 0.5` keeps 20 wrong claims; without them it keeps 34. The cookbook's citation-check question (`supports` / `contradicts` / `says_nothing`) is much looser than entailment: 37 wrong claims against V0's 14.
3. **No effect:** the JSON state (a few more identifier swaps through, if anything), a `same_subject` question, and the order of the options (no first-option bias; changes at noise level).
4. Most wrong claims still kept are close paraphrases from a neighbouring section (borderline labels). The table's unsettled band is almost all wrong claims (3 correct of 25), so a second opinion would win back little.

## 016-jev-native-grounding: grounding asked the way jev is built for (2026-12-03)

A side study to runs 013–014. `jev-openrouter` on run 012's 290 items. The question follows the gold, not NLI: "does the prose of this section state the claim?", with the annotation guideline as the `noul`'s true/false criteria. 0.038 $. Details in the run's `summary.md`.

1. **The guideline as criteria beats V0:** on the local block it keeps the same correct claims (86/94) and 8 wrong ones instead of 14 (p = 0.03, both halves). Our own criteria in run 015 gave nothing.
2. **The whole section (prose and code as separate fields) is as good as the local block** (87 correct, 13 wrong), against 27 wrong for the whole section as an NLI premise in run 012. With jev, no premise rule and no 512-token cut are needed.
3. **All claims of a section in one request give the same decisions** (3/290 differ) with 6 requests instead of 290, at 0.007 $ per 1 000 claims.
4. The extractor's citation adds little. `extra_detail` helps a little on the whole section and drops too many correct claims on the local block.
5. The wrong claims still kept are mostly borderline cross labels (TLS for HTTPS proxies). At least 2 dropped "correct" claims look like label errors.

Open: a second labelled project before switching; repeatability of `stated`; K5, K2, the perturbation check and the L2 judge are still NLI-shaped and have no labels to test jev on.

Later (run 017): "no labels" was wrong. Runs 013 and 014 have blind labels for K2 (`014-larger-eval/labels/k2*.json`), K5a (`013-jev-vs-deberta/labels/k5a*.json`), the L2 self-check (`014/labels/d.json`, 750) and L2 evaluation (`014/labels/e.json`, 1 000; `013/labels/e.json`, 192), so jev's own-question form can be tried on all of them without new labels. Only the perturbation check has none.

## 017-jev-grade-noul: L2 evaluation as `noul` questions (2026-12-03)

Does run 016's form (a `noul` with the labelling definition as criteria) help E, with one request per answer instead of amendment 2's two? On run 014's 1 000 and run 013's 192 labelled answers, rule committed before the data. 0.036 $. Details in the run's `summary.md`.

1. **No: amendment 2 (jev-grade, `correct` confirmed by jev NLI) stays.** G (`gives_fact` ≥ 0.7 → correct, else `contradicts` ≥ 0.7 → wrong) gets 81.1 % with 5 false `correct` against A2's 84.7 % and 2 (p = 0.010); it fails every condition of the rule, the repeat too (2.5 %).
2. **A yes/no "is it incompatible?" misses wrong answers** (108 of 229 against the grading `choice`'s 216): the same failure as NLI. For E the 3-way grading `choice` is the right question.
3. **Exploratory:** `gives_fact` as the check of jev-grade's `correct` (instead of jev NLI) gets 89.1 % / 3 false `correct` and 88.0 % / 4 on the held-out 192 (A2: 84.7 % / 2, 84.4 % / 1). Both questions fit one request. A candidate to test in the core, not adopted.

## Status after runs 012–017 (2026-12-03)

Decided by the user: jev replaces the local NLI model in the core (`docs/JEV_MIGRATION.md`). Grounding asks `stated` with the annotation guideline as criteria (run 016); L2 evaluation uses amendment 2 of run 014 (run 017); K2 (+ the code check for a narrower prose class) and K5a use jev (runs 013–014). The local DeBERTa wanli stays as the fallback on CPU for the demo. Open: grounding on a second labelled project; `stated` on K2, K5a and the self-check with the existing labels; A3.
