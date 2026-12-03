# Run 014: a larger evaluation of jev vs DeBERTa, where NLI does not fit, and stronger local NLI (2026-12-03)

Run 013 left K2, the L2 self-check (D) and the L2 evaluation (E) on thin data. This run repeats
them on three projects and adds two stronger local NLI models. The rules were written and
committed before the data ([PLAN.md](PLAN.md)). Amendment 1 was added before D and E were labelled
or scored. It records the user's request to decide where NLI does not fit and to use only jev there.
Every label was made blind and committed before the scores it judges.

## Result

| Task | Rule | Outcome | Use |
|---|---|---|---|
| B K2 | jev + code check confirmed iff true ≥, synthetic ≥ −1, false flags ≤ DeBERTa | true 8 vs 6, synthetic 51/51 vs 48/51, false 24 vs 112 | **jev + code check, no local fallback** |
| E L2 evaluation, `jev-grade` (amendment 1) | accuracy > best NLI with p < 0.05, false `correct` ≤ its, repeat ≤ 1 % | 91.7 % vs 74.7 % (p ≈ 10⁻²⁹), repeat 2/200, but **false `correct` 24 vs 6** | **not adopted by the rule** |
| E, jev NLI | ≥ DeBERTa + 5 points with p < 0.05 | +2.1 points, p = 0.050 | not adopted |
| Stronger local model | better on A, D or E with p < 0.05, not worse on any, ≥ 30 pairs/s | xxlarge: E +2.8 points (p = 0.008), nothing worse, 34.5 pairs/s. sileod: worse on D false pass and E false `correct` (p < 0.0001) | **deberta-v2-xxlarge-mnli replaces wanli as the local model, on a GPU only** |
| E (rule outcome) | ties → the local model | | **local model (xxlarge)** |
| D L2 self-check | follows E unless E's model has ≥ 2× the other's weighted errors | 63 (xxlarge) vs 55 (jev) | **follows E: local model** |
| Local fallback bar (amendment 1) | errors ≤ 1.5× jev's, ≤ 5 % more true ones lost | A: xxlarge 21 ≤ 21 and sileod 20 pass, wanli 36 fails | **grounding fallback: xxlarge** |

**Amendment 2 (the user's decision after the results):** E uses `jev-grade` with `correct`
confirmed by jev NLI (below). D follows E's model, so D uses jev. The local model is then only the
fallback for grounding.

So by the rules written in advance: **jev for grounding, K2 (+ code check) and K5a, with no local
fallback for K2 and K5a. The local model (now xxlarge) is used for the L2 self-check and the L2
evaluation, and as the fallback for grounding.**

**What the rules do not capture (the main finding of this run).** E is not an NLI task. Every
NLI model, jev included, sends 92–131 of the 229 wrong answers to `unclear`. A wrong answer
gives another value, and that does not contradict the claim's words. Asked the grading question
itself, jev gets 216 of 229 wrong answers right. It also passes 24 not-correct answers as
`correct`, which breaks the rule's condition. An exploratory combination answers both problems:
`jev-grade`, with `correct` kept only when jev NLI also says entailment (otherwise `unclear`, for
the judge). It gets **847/1000 with 2 false `correct`** against xxlarge's 754/11 and DeBERTa's
726/15. On run 013's 192 answers, which were not used to design it, it gets **162/192 with 1
false `correct`** against DeBERTa's 150/2 and jev NLI's 153/1. It was designed after seeing this
run's data, so adopting it is a new rule and needs the user's decision.

## Setup

- Data: run 011's claims of all of urllib3 (3 382 kept), all of hydra-zen (2 419) and the trio
  sample (323). K2: 1 814 claim–fact pairs. L2: 250 items, one per section, at most 150 per
  project, by core's `generate_l2` with the production writer (FIIT qwen, thinking off). 750
  self-check pairs. 1 000 answers by FIIT gemma and qwen in modes `none` and `gold`, with core's
  executor messages (0 errors, 1 cut by length).
- Models: DeBERTa wanli (pinned); `sileod/deberta-v3-large-tasksource-nli` (rev `212de447`,
  safetensors); `microsoft/deberta-v2-xxlarge-mnli` (rev `8f8b43dd`, a pickle `.bin` loaded by
  transformers with `weights_only`; tokenizer built from its `spm.model` by `spm_vocab.py`, since
  `sentencepiece` is not installed; the same method gives 0/787 differences on sileod). All local
  models ran in fp16 on an RTX 3050 Laptop (4 GB), xxlarge at batch 8. jev ran as run 012's V0
  `choice`. `jev-grade` is one `choice` question with E's labelling definition word for word
  (`common.JevGrade`).
- Downloads: approved by the user. SHA-256 equal to the Hub's LFS hashes, ESET 0 detections.
- jev: 6 926 requests, 0.115 $, no errors.
- Labels (Claude, blind): K2 152 + 83 pairs flagged only by the candidates, 100 synthetic; D 750;
  E 1 000. Conventions are in each label file's `_meta`.

## A grounding (`cand.py`, the 223 human pairs)

| | correct kept (of 94) | wrong kept (of 129) | other section (of 43) |
|---|---|---|---|
| jev (run 012) | 86 | **14** | 10 |
| DeBERTa wanli | 87 | 36 | 23 |
| sileod | 86 | 20 | 7 |
| xxlarge | 83 | 21 | 9 |

sileod vs wanli: 22 fewer wrong and 6 more (p = 0.004), correct −1. xxlarge: 19 fewer and 4 more
(p = 0.003), but correct −4 (rule: at most −2; p = 0.22), so A does not count as "better" for it.
Run 012 already measured the whole section as the premise (E1): the ±1-sentence premise stays
best even for jev (13 vs 27 wrong kept). The exploratory item of amendment 1 is answered there.

Later (run 016): that holds for the whole section as an NLI premise. Asked as `stated` with the
annotation guideline as criteria and prose and code as fields, jev keeps 13 wrong claims on the whole
section, as V0 on the local block (14).

## B K2 (`k2.py`, `analyze.py b`, `out/b-candidates.txt`)

| | flagged (of 1 814) | true / borderline / false | synthetic (of 51) |
|---|---|---|---|
| DeBERTa wanli | 119 | 6 / 1 / 112 | 48 |
| **jev + code check** | 49 | **8** / 17 / **24** | **51** |
| sileod (+ code) | 98 | 6 / 3 / 89 | 42 |
| xxlarge (+ code) | 111 | 6 / 3 / 102 | 47 |

A stronger cross-encoder does not help K2. The errors come from type logic between prose and code,
not from model size. jev repeat: 2/200 labels changed. The 8 true pairs are 4 distinct errors in
the docs (see HANDOFF.md).

## D L2 self-check (`de.py d`, `out/d.txt`)

750 pairs, gold 667 yes / 83 no.

| | false pass (×2) | false fail | weighted |
|---|---|---|---|
| **jev** | 5 | 45 | **55** |
| xxlarge | 5 | 53 | 63 |
| DeBERTa wanli | 14 | 41 | 69 |
| sileod | 43 | 14 | 100 |

Against wanli, false pass: jev 3 vs 12 (p = 0.035), xxlarge 1 vs 10 (p = 0.012), sileod 30 vs 1
(p < 0.0001). Accuracy differences are not significant (p ≥ 0.60).

## E L2 evaluation (`de.py e`, `out/e.txt`, `out/e-exploratory.txt`)

1 000 answers to 250 questions; gold 712 correct, 229 wrong, 59 unclear.

| | accuracy | false `correct` | wrong → wrong | wrong → unclear | `none` / `gold` mode |
|---|---|---|---|---|---|
| DeBERTa wanli | 72.6 % | 15 | 98 | 122 | 275 / 451 |
| jev (NLI) | 74.7 % | 6 | 93 | 131 | 284 / 463 |
| sileod | 75.9 % | 45 | 84 | 115 | 286 / 473 |
| xxlarge | 75.4 % | 11 | 130 | 92 | 306 / 448 |
| **jev-grade** | **91.7 %** | 24 | **216** | 2 | 423 / 494 |
| jev-grade + jev NLI for `correct` (exploratory) | 84.7 % | **2** | 216 | 11 | |

- Item-bootstrap 95 % intervals against DeBERTa: jev +2.1 % (−0.2 .. +4.7), xxlarge +2.8 % (+0.3 ..
  +5.2), sileod +3.3 % (+0.7 .. +6.1), jev-grade +19.1 % (+15.2 .. +23.1).
- Repeat of 200 answers: jev NLI 4 changed (2 %), jev-grade 2 (1 %).
- jev-grade's 24 false `correct`: 13 gold `unclear`, 11 gold `wrong`. It almost never says
  `unclear` (10 of 1 000).

## Speed (`cand.py speed`, `out/speed.txt`)

fp16, RTX 3050 Laptop, 512 D pairs: wanli 153 pairs/s and sileod 153 (batch 32, 1.2 GB); xxlarge
34.5 (batch 8, 3.1 GB). xxlarge passes the ≥ 30 rule, but our VM has no GPU. On a CPU it would be
several times slower than wanli (0.88 pairs/s on the VM), so it only makes sense with the
faculty's T4.

## Caveats

- Labels by Claude (an LLM), checked by no human (the user's decision). E's labels use the same
  definition `jev-grade` gets, so jev-grade may agree with them more than a human would. The
  held-out check on run 013's set has the same limit.
- D's rule changed during labelling (an owner left out of the question counts as given when the
  member name is unique). Two D labels were changed under it, before any D score existed.
- Questions cluster answers (4 per question). The bootstrap intervals above account for that.
- The xxlarge tokenizer is our own build. It matched sileod's published tokenizer exactly, but it
  was never compared with `sentencepiece` on xxlarge itself.

## Files

`PLAN.md` (rules + amendment 1), `HANDOFF.md`, `common.py`, `gen_l2.py`, `k2.py`, `de.py`,
`cand.py`, `e013.py`, `spm_vocab.py`, `sheets.py`, `analyze.py`; `labels/`; `out/` (scores per
task and model, tables `b.txt`, `b-candidates.txt`, `d.txt`, `e.txt`, `e-exploratory.txt`,
`candidates-rule.txt`, `speed.txt`); `responses-jev-*.jsonl` (every jev response, append-only);
`llm-calls.jsonl` (L2 writer), `llm-calls-answers.jsonl` (answers).
