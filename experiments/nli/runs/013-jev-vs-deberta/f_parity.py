# ruff: noqa: E501  (one-off experiment scripts)
"""Run 013 F: DeBERTa wanli fp16 vs fp32 on the GPU (the NLI-inference parity rule), speed.

Pairs: the 223 human pairs and the 719 reference pairs, as run 012 sent them to jev
(responses-jev-openrouter.jsonl: premise, hypothesis, gold, wanli = CPU fp32 label).
Writes out/deberta-pairs.jsonl (both precisions' probabilities) and prints the table.
"""

import json
import time

from common import OUT, RUN012, GpuNli, read_jsonl

from notinspec.nli import LABELS

rows = [
    r
    for r in read_jsonl(RUN012 / "responses-jev-openrouter.jsonl")
    if r["set"] in ("human", "reference")
]
pairs = [(r["premise"], r["hypothesis"]) for r in rows]
print(f"{len(pairs)} pairs ({sum(r['set'] == 'human' for r in rows)} human)")

result = {}
for dtype in ("float32", "float16"):
    nli = GpuNli(dtype, batch_size=32)
    nli.score(pairs[:64])  # warm-up
    for bs in (8, 32):
        nli.batch_size = bs
        import torch

        torch.cuda.synchronize()
        t = time.perf_counter()
        scores = nli.score(pairs)
        torch.cuda.synchronize()
        sec = time.perf_counter() - t
        print(
            f"{dtype} batch {bs}: {len(pairs) / sec:.1f} pairs/s ({sec:.1f}s), peak {torch.cuda.max_memory_allocated() / 2**30:.2f} GB"
        )
    result[dtype] = scores
    del nli
    torch.cuda.empty_cache()

f32, f16 = result["float32"], result["float16"]
flips, near, maxdiff, diffs, cpu_flips = 0, 0, 0.0, [], 0
with (OUT / "deberta-pairs.jsonl").open("w", encoding="utf-8", newline="\n") as f:
    for r, a, b in zip(rows, f32, f16, strict=True):
        top = sorted((getattr(a, k) for k in LABELS), reverse=True)
        tie = top[0] - top[1] < 0.05
        if a.label != b.label:
            flips += 1
            near += tie
        cpu_flips += a.label != r["wanli"]
        d = max(abs(getattr(a, k) - getattr(b, k)) for k in LABELS)
        maxdiff, diffs = max(maxdiff, d), [*diffs, d]
        f.write(json.dumps({
            "set": r["set"], "premise": r["premise"], "hypothesis": r["hypothesis"], "gold": r.get("gold"),
            "cross": r.get("cross"), "wanli_cpu": r["wanli"],
            "fp32": {k: getattr(a, k) for k in LABELS}, "fp16": {k: getattr(b, k) for k in LABELS},
            "truncated": a.truncated,
        }, ensure_ascii=False) + "\n")  # fmt: skip
print(
    f"fp16 vs fp32: {flips} labels differ ({near} of them near ties < 0.05), max prob diff {maxdiff:.4f}, mean {sum(diffs) / len(diffs):.5f}"
)
print(f"GPU fp32 vs CPU fp32 (run 012 'wanli'): {cpu_flips} labels differ")
