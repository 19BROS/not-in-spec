# ruff: noqa: E501  (one-off experiment scripts)
"""Run 014: stronger local NLI candidates on A (the 223 human grounding pairs of runs 006/007) and
their fp16 speed on the RTX 3050 Laptop.

usage: <venv>/python cand.py a MODEL...        MODEL: deberta or a CANDIDATES id; writes out/a-<model>.jsonl
       <venv>/python cand.py speed MODEL...    pairs/s, fp16, batch 32, on D's pairs (writes out/speed.txt)
       <venv>/python cand.py report            A per model against jev (run 012 V0 answers), McNemar
"""

import sys
import time

from common import OUT, RUN012, mcnemar, read_jsonl, write_jsonl
from k2 import model, sc, slug
from sheets import d_rows


def human() -> list[dict]:
    rows = [r for r in read_jsonl(RUN012 / "responses-jev-openrouter.jsonl") if r["set"] == "human"]
    assert len(rows) == 223
    return [{"i": r["i"], "premise": r["premise"], "hypothesis": r["hypothesis"], "gold": r["gold"],
             "cross": r["i"] >= 180, "jev": r["body"]["answers"][0]["choice"]} for r in rows]  # fmt: skip


def a(names: list[str]) -> None:
    rows = human()
    for name in names:
        path = OUT / f"a-{slug(name)}.jsonl"
        if path.exists():
            continue
        s = model(name, "a").score([(r["premise"], r["hypothesis"]) for r in rows])
        write_jsonl(path, [{"i": r["i"], **sc(x)} for r, x in zip(rows, s, strict=True)])
        print(f"a {name}: {len(rows)} scored", flush=True)


def speed(names: list[str]) -> None:
    import torch

    pairs = [(r["premise"], r["claim"]) for r in d_rows()][:512]
    for name in names:
        m = model(name, "speed")
        m.score(pairs[:64])  # warm-up
        torch.cuda.synchronize()
        torch.cuda.reset_peak_memory_stats()
        t = time.perf_counter()
        m.score(pairs)
        torch.cuda.synchronize()
        dt = time.perf_counter() - t
        line = f"{name}: {len(pairs) / dt:.1f} pairs/s fp16 batch {m.batch_size}, peak {torch.cuda.max_memory_allocated() / 2**30:.2f} GiB"
        print(line, flush=True)
        with (OUT / "speed.txt").open("a", encoding="utf-8") as f:
            f.write(line + "\n")
        del m
        torch.cuda.empty_cache()


def report(names: list[str]) -> None:
    rows = human()
    good = [r for r in rows if r["gold"] == "entailment"]
    bad = [r for r in rows if r["gold"] != "entailment"]
    keep = {"jev": {r["i"]: r["jev"] == "entailment" for r in rows}}
    for name in names:
        keep[name] = {
            x["i"]: x["label"] == "entailment" for x in read_jsonl(OUT / f"a-{slug(name)}.jsonl")
        }
    print(
        f"== A grounding: 223 human pairs ({len(good)} correct, {len(bad)} wrong; local-block premise)"
    )
    for name, k in keep.items():
        print(f"  {name:42} correct kept {sum(k[r['i']] for r in good)}/{len(good)}, wrong kept {sum(k[r['i']] for r in bad)}/{len(bad)}"
              f" (other section {sum(k[r['i']] for r in bad if r['cross'])})")  # fmt: skip
    base = "deberta"
    for name in names:
        if name == base:
            continue
        right = {
            m: {r["i"]: keep[m][r["i"]] == (r["gold"] == "entailment") for r in rows}
            for m in (name, base)
        }
        b = sum(right[name][i] and not right[base][i] for i in right[name])
        c = sum(right[base][i] and not right[name][i] for i in right[name])
        wb = sum(keep[base][r["i"]] and not keep[name][r["i"]] for r in bad)
        wc = sum(keep[name][r["i"]] and not keep[base][r["i"]] for r in bad)
        lost = sum(keep[base][r["i"]] - keep[name][r["i"]] for r in good)
        print(f"  {name} vs DeBERTa: wrong kept less {wb} / more {wc} (p = {mcnemar(wb, wc):.4f}), correct lost {lost:+d};"
              f" right only it {b}, only DeBERTa {c} (p = {mcnemar(b, c):.4f})")  # fmt: skip


if __name__ == "__main__":
    stage, *names = sys.argv[1:]
    {"a": a, "speed": speed, "report": report}[stage](names)
