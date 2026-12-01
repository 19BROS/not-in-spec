"""Run reader, chunker, inventory and examples over Sphinx XML folders and count what they meet.

    uv run python core/examples/sphinx/corpus.py <xml-folder> [<xml-folder> ...] [--json out.json]

A dev tool for the corpus of unknown Sphinx 9.x projects (SCRUM-80), not part of the pipeline.
Each folder is read on its own; an exception is recorded as a crash with its type and message
and the next folder goes on. Per folder: Sphinx version, unknown nodes with counts, documents,
chunks, symbols, signatures, examples, and what is unavailable and why.
"""

import json
import re
import sys
import time
import traceback
from collections import Counter
from pathlib import Path
from typing import Any

from notinspec.chunking import chunk_blocks
from notinspec.examples.extract import chunk_examples
from notinspec.inventory import build_inventory
from notinspec.sphinx import SphinxInputError, read_sphinx_xml

_UNKNOWN = re.compile(r"unknown (node|field) (.+) \((\d+)x\)")


def survey(root: Path) -> dict[str, Any]:
    out: dict[str, Any] = {"folder": root.as_posix(), "crash": None}
    start = time.perf_counter()
    try:
        xml = read_sphinx_xml(root)
        out["sphinx"] = xml.sphinx_version
        chunks = [c for d in xml.documents for c in chunk_blocks(d, project=root.parent.name)]
        built = build_inventory(chunks)
        examples = [e for c in chunks for e in chunk_examples(c)]
    except SphinxInputError as error:
        out["unavailable"] = [f"input rejected: {error}"]
        return out
    except Exception as error:  # noqa: BLE001 - the point is to see every crash
        out["crash"] = f"{type(error).__name__}: {error}"
        out["traceback"] = traceback.format_exc(limit=6)
        return out
    unknown: dict[str, Counter[str]] = {"node": Counter(), "field": Counter()}
    other: list[str] = []
    for warning in xml.warnings:
        match = _UNKNOWN.fullmatch(warning)
        if match:
            unknown[match[1]][match[2]] += int(match[3])
        else:
            other.append(warning)
    objtypes = Counter(
        b.objtype or "" for c in chunks for b in c.blocks if b.kind == "signature" and b.objtype
    )
    symbols = built.inventory.symbols
    signatures = sum(len(s.signatures) for s in symbols)
    unavailable = []
    if not symbols:
        unavailable.append("L0, L1, L3: no Python symbol in the API reference")
    elif not signatures:
        unavailable.append("L1, L3: no Python signature in the API reference")
    if not examples:
        unavailable.append("examples: no code block")
    other_domains = sorted({o.partition(":")[0] for o in objtypes} - {"py"})
    if other_domains:
        unavailable.append(f"inventory: domains {', '.join(other_domains)} are not read (MVP: py)")
    out |= {
        "seconds": round(time.perf_counter() - start, 1),
        "documents": len(xml.documents),
        "chunks": len(chunks),
        "symbols": len(symbols),
        "signatures": signatures,
        "examples": len(examples),
        "objtypes": dict(objtypes.most_common()),
        "unknown_nodes": dict(unknown["node"].most_common()),
        "unknown_fields": dict(unknown["field"].most_common()),
        "other_warnings": other,
        "inventory_warnings": len(built.warnings),
        "conflicts": len(built.conflicts),
        "unavailable": unavailable,
    }
    return out


def main(argv: list[str]) -> None:
    target = None
    if "--json" in argv:
        i = argv.index("--json")
        target, argv = Path(argv[i + 1]), argv[:i] + argv[i + 2 :]
    results = [survey(Path(a)) for a in argv]
    for r in results:
        name = r["folder"]
        if r["crash"]:
            print(f"{name}: CRASH {r['crash']}\n{r['traceback']}")
            continue
        if "chunks" not in r:
            print(f"{name}: {'; '.join(r['unavailable'])}")
            continue
        print(
            f"{name}: Sphinx {r['sphinx']}, {r['documents']} docs, {r['chunks']} chunks, "
            f"{r['symbols']} symbols, {r['signatures']} signatures, {r['examples']} examples, "
            f"{r['seconds']} s"
        )
        for kind in ("unknown_nodes", "unknown_fields"):
            if r[kind]:
                print(f"  {kind}: " + ", ".join(f"{k} {n}" for k, n in r[kind].items()))
        for line in r["unavailable"]:
            print(f"  unavailable: {line}")
    if target:
        target.write_text(json.dumps(results, indent=2, ensure_ascii=False) + "\n", "utf-8")


if __name__ == "__main__":
    main(sys.argv[1:])
