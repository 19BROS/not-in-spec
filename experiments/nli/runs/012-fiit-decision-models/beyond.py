# ruff: noqa: E501, B023  (data strings; one() finishes inside its loop iteration)
"""Run 012, part 2: can the decision models do more than our NLI? (summary.md, "Beyond NLI")

E1  premise = the whole section (breadcrumb + chunk.md) instead of the local block
E1b premise = all six sections together (~2.7k tokens), own-section claims only
E2  one request per section: every human-labelled claim of it as a named question
E3  correct claims with one number, version or identifier changed: must not be entailment
E4  the 9 hand-labelled sample pairs in Slovak (translated by Claude, not by a person)

usage (from experiments/nli, FIIT_API_KEY set): python runs/012-fiit-decision-models/beyond.py
Writes beyond-<model>.jsonl (every response) and beyond-pairs.json (E3/E4 pairs for DeBERTa).
"""

import json
import os
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx2

sys.path.insert(0, str(Path(__file__).parent))
from run import CHOICES, INSTRUCTIONS, NLI, Budget, human_pairs  # noqa: E402

HERE = Path(__file__).parent
URL = "https://litellm.blockfinlab.xyz/v1/decisions"
SECTIONS = NLI / "sections"
IDENT = re.compile(
    r"`([^`\n]{1,60})`|\b([A-Za-z_][\w]*(?:\.[A-Za-z_]\w*)+(?:\(\))?|[a-z]+_[a-z_]+\w*|[A-Za-z_]\w*\(\))"
)
NUMBER = re.compile(r"(?<![\w.])(\d+(?:\.\d+)?)(?![\w.])")
VERSION = re.compile(r"\b(\d+)\.(\d+)\.(\d+)\b")

# E4: experiments/nli sample (core/tests/nli SAMPLE), translated to Slovak by Claude
SLOVAK = [
    (
        "urllib3 > Zoznam zmien > 2.8.0 (2026-09-15) > Opravy chýb:\n\nOpravené: HTTPSConnection.connect() prepisovala politiku certifikátov a kontroly identity proxy z ProxyConfig.ssl_context nastaveniami TLS cieľového spojenia pri preposielaní cez HTTPS proxy. HTTPSConnection už neuplatňuje SNI, kontroly ani klientske poverenia cieľa na handshake preposielacej proxy a naďalej používa svoj ssl_context ako náhradu, keď HTTPS proxy preposiela HTTP cieľ.",
        "HTTPSConnection naďalej používa svoj ssl_context ako náhradu, keď HTTPS proxy preposiela HTTP cieľ.",
        "entailment",
    ),
    (
        "urllib3 > Používateľská príručka > Opakovanie požiadaviek:\n\nAk chcete vypnúť presmerovania, ale ponechať logiku opakovania, zadajte redirect=False:",
        "Zadanie redirect=False vypne v urllib3 presmerovania a ponechá logiku opakovania.",
        "entailment",
    ),
    (
        "urllib3 > Používateľská príručka > Opakovanie požiadaviek > Exponenciálny backoff:\n\nsekúnd, pričom pred druhým pokusom (prvým opakovaním) nie je žiadne čakanie, lebo väčšina prechodných chýb sa vyrieši okamžite. Napríklad backoff_factor 0.5 dáva čakania 0.0 s, 1.0 s, 2.0 s atď., až po backoff_max:",
        "Retry v urllib3 pred druhým pokusom (prvým opakovaním) nečaká.",
        "entailment",
    ),
    (
        "urllib3 > Zoznam zmien > 2.8.0 (2026-09-15) > Bezpečnosť:\n\nOpravené tieto bezpečnostné problémy:\n\nKonfigurácia TLS pre HTTPS proxy mohla byť ignorovaná alebo prepísaná. (Vysoká závažnosť, GHSA-8988-9cw3-xx77)",
        "Odovzdanie `ssl_context` namiesto `proxy_ssl_context` pre HTTPS proxy pri `use_forwarding_for_https=True` vyvolá v urllib3 v3.0 chybu.",
        "neutral",
    ),
    (
        "urllib3 > Zoznam zmien > 2.8.0 (2026-09-15) > Bezpečnosť:\n\nOpravené tieto bezpečnostné problémy:",
        "V urllib3 2.8.0 bol urllib3.contrib.pyopenssl upravený tak, aby pri čítaní subjektu certifikátu a načítaní šifrovaných privátnych kľúčov používal API knižnice cryptography.",
        "neutral",
    ),
    (
        "urllib3 > Používateľská príručka > Opakovanie požiadaviek:\n\nurllib3 vie automaticky opakovať idempotentné požiadavky. Ten istý mechanizmus spracúva aj presmerovania.",
        "Nenulový backoff_factor v Retry knižnice urllib3 zavádza exponenciálne čakanie medzi opakovaniami, keď server nežiada iné čakanie.",
        "neutral",
    ),
    (
        "urllib3 > Používateľská príručka > Opakovanie požiadaviek:\n\nOpakovania môžete ovládať parametrom retries funkcie request(). Predvolene urllib3 opakuje požiadavky 3-krát a nasleduje najviac 3 presmerovania.",
        "Predvolene urllib3 nasleduje najviac 10 presmerovaní.",
        "contradiction",
    ),
    (
        "urllib3 > Používateľská príručka > Časové limity:\n\nČasové limity určujú, ako dlho (v sekundách) môže požiadavka bežať, kým sa preruší. V jednoduchých prípadoch môžete zadať časový limit ako float do request():",
        "Časové limity v urllib3 sa zadávajú v milisekundách.",
        "contradiction",
    ),
    (
        "urllib3 > Používateľská príručka > Opakovanie požiadaviek:\n\nurllib3 vie automaticky opakovať idempotentné požiadavky. Ten istý mechanizmus spracúva aj presmerovania.",
        "urllib3 nikdy automaticky neopakuje idempotentné požiadavky.",
        "contradiction",
    ),
]


def breadcrumb(premise: str) -> str:
    return premise.split(":\n\n", 1)[0]


def section_text(slug: str) -> str:
    return (SECTIONS / slug / "chunk.md").read_text(encoding="utf-8")


SHAPE = re.compile(r"[A-Za-z_][\w.]*(\(\))?")


def identifiers(text: str) -> list[str]:
    """Names in backticks, dotted names, snake_case and calls; never numbers or code."""
    found = [a or b for a, b in IDENT.findall(text)]
    return [
        i
        for i in found
        if SHAPE.fullmatch(i)
        and ("." in i or "_" in i or i.endswith("()") or any(c.isupper() for c in i[1:]))
    ]


def perturb(claim: str, section: str) -> list[tuple[str, str]]:
    """(kind, changed claim): one number, one version, one identifier, where the claim has one."""
    out = []
    if m := VERSION.search(claim):
        major, minor, patch = m.groups()
        out.append(
            ("version", claim[: m.start()] + f"{major}.{int(minor) + 1}.{patch}" + claim[m.end() :])
        )
    if m := NUMBER.search(VERSION.sub(lambda v: "#" * len(v.group()), claim)):
        n = m.group(1)
        new = str(float(n) * 2) if "." in n else str(int(n) * 2 if int(n) > 1 else int(n) + 1)
        out.append(("number", claim[: m.start()] + new + claim[m.end() :]))
    own = identifiers(claim)
    if own:
        old = own[0]
        others = sorted({i for i in identifiers(section) if i not in claim and i != old})
        # prefer one of the same shape (call, dotted, snake_case), as a sibling distractor
        shape = lambda s: (s.endswith("()"), "." in s, "_" in s)  # noqa: E731
        same = [i for i in others if shape(i) == shape(old)] or others
        if same:
            out.append(("identifier", claim.replace(old, same[0], 1)))
    return [(kind, changed) for kind, changed in out if changed != claim]


def build() -> list[dict]:
    human = human_pairs()
    own = [p for p in human if not p.get("cross")]
    tasks: list[dict] = []
    all_sections = "\n\n".join(
        f"{s.name}:\n\n{section_text(s.name)}" for s in sorted(SECTIONS.iterdir())
    )
    for p in human:
        whole = f"{breadcrumb(p['premise'])}:\n\n{section_text(p['section'])}"
        tasks.append({**p, "exp": "E1", "premise": whole})
    for p in own:
        tasks.append({**p, "exp": "E1b", "premise": "urllib3 documentation:\n\n" + all_sections})
    by_section: dict[str, list[dict]] = {}
    for p in own:
        by_section.setdefault(p["section"], []).append(p)
    for slug, claims in sorted(by_section.items()):
        tasks.append({"exp": "E2", "section": slug, "claims": claims,
                      "premise": f"{breadcrumb(claims[0]['premise'])}:\n\n{section_text(slug)}"})  # fmt: skip
    for p in human:
        if p["gold"] == "entailment":
            for kind, changed in perturb(p["hypothesis"], section_text(p["section"])):
                tasks.append({**p, "exp": "E3", "kind": kind, "original": p["hypothesis"],
                              "hypothesis": changed, "gold": "not entailment"})  # fmt: skip
    for premise, hypothesis, gold in SLOVAK:
        tasks.append({"exp": "E4", "premise": premise, "hypothesis": hypothesis, "gold": gold})
    return tasks


def request(task: dict, model: str) -> dict:
    if task["exp"] == "E2":
        questions = [
            {"type": "choice", "name": f"q{i}", "choices": CHOICES,
             "instructions": "Does the text entail this claim, contradict it, or neither (neutral)? "
                             f"Claim: {c['hypothesis']}"}
            for i, c in enumerate(task["claims"])
        ]  # fmt: skip
        return {"model": model, "input": task["premise"], "questions": questions}
    return {
        "model": model,
        "input": f"Premise:\n{task['premise']}\n\nHypothesis:\n{task['hypothesis']}",
        "questions": [{"type": "choice", "instructions": INSTRUCTIONS, "choices": CHOICES}],
    }


def main() -> None:
    tasks = build()
    pairs = [{k: t[k] for k in ("exp", "premise", "hypothesis", "gold", "kind") if k in t}
             for t in tasks if t["exp"] in ("E3", "E4")]  # fmt: skip
    (HERE / "beyond-pairs.json").write_text(
        json.dumps(pairs, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    http = httpx2.Client(
        timeout=600, headers={"Authorization": f"Bearer {os.environ['FIIT_API_KEY']}"}
    )
    for model in sys.argv[1:] or ["decision-local", "jev-openrouter"]:
        budget, lock = Budget(1.0), threading.Lock()
        out = HERE / f"beyond-{model}.jsonl"
        out.unlink(missing_ok=True)

        def one(i: int) -> None:
            task, result = tasks[i], {"status": None}
            for attempt in range(5):
                if budget.exceeded:
                    result = {"status": None, "error": "cost cap"}
                    break
                start = time.perf_counter()
                try:
                    r = http.post(URL, json=request(task, model))
                except httpx2.TransportError as e:
                    result = {"status": None, "error": str(e)}
                else:
                    cost = float(r.headers.get("x-litellm-response-cost") or 0)
                    budget.add(cost)
                    result = {
                        "status": r.status_code,
                        "seconds": time.perf_counter() - start,
                        "cost": cost,
                    }
                    if r.status_code == 200:
                        result["body"] = r.json()
                        break
                    result["error"] = r.text[:300]
                    if r.status_code not in (408, 429, 500, 502, 503, 504):
                        break
                time.sleep(2**attempt)
            row = {"i": i, "model": model, **task, **result}
            with lock, out.open("a", encoding="utf-8") as f:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")

        start = time.perf_counter()
        with ThreadPoolExecutor(4) as pool:
            list(pool.map(one, range(len(tasks))))
        print(
            f"{model}: {len(tasks)} requests in {time.perf_counter() - start:.0f}s, {budget.spent:.4f} $",
            flush=True,
        )


if __name__ == "__main__":
    main()
