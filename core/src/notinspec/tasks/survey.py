"""Offline L0/L1 corpus check through the demo planner; no model calls or database.

python -m notinspec.tasks.survey --case project=path/to/xml --out report.json
Repeat --case for every project. XML must already be built with Sphinx 9.x.
"""

import argparse
import hashlib
import json
from collections import Counter
from dataclasses import asdict, replace
from pathlib import Path
from time import perf_counter
from typing import Any

from notinspec.adapters.canonical import canonical_json, content_hash
from notinspec.chunking import chunk_blocks
from notinspec.inventory import build_inventory
from notinspec.pipeline import (
    DEMO,
    GenerationInput,
    Generator,
    Profile,
    generation_input,
    plan_items,
)
from notinspec.results import Level
from notinspec.sphinx import SPHINX_READER_VERSION, read_sphinx_xml
from notinspec.tasks import GenerationResult, dumps, generate_l0, generate_l1, loads


def survey_input(given: GenerationInput, profile: Profile | None = None) -> dict[str, Any]:
    """Check real generation twice, cap via plan_items, and round-trip the exported sample.

    A caught generator exception is still a failed survey, not an acceptable empty level.
    Counts/reasons describe the full output; only the demo sample is exported.
    """
    profile = replace(DEMO if profile is None else profile, levels=("L0", "L1"))
    results: dict[Level, GenerationResult] = {}

    def wrapper(level: Level) -> Generator:
        def generate(value: GenerationInput) -> GenerationResult:
            generator = generate_l0 if level == "L0" else generate_l1
            result = generator(
                value.inventory,
                chunks=value.chunks,
                context=value.context,
                existing=value.existing,
                conflicts=value.conflicts,
            )
            results[level] = result
            return result

        return generate

    generators = {level: wrapper(level) for level in profile.levels}
    first = plan_items(given, profile, generators=generators)
    first_results = dict(results)
    results.clear()
    second = plan_items(given, profile, generators=generators)
    deterministic = canonical_json(first) == canonical_json(second) and {
        level: dumps(result) for level, result in first_results.items()
    } == {level: dumps(result) for level, result in results.items()}
    sample = GenerationResult(first.items, ())
    serialized = dumps(sample)
    roundtrip = dumps(loads(serialized)) == serialized
    chunk_ids = {c.id for c in given.chunks}
    valid_sources = all(set(i.chunk_ids) <= chunk_ids for i in first.items)
    unique_ids = all(len({i.id for i in r.items}) == len(r.items) for r in first_results.values())
    rows = []
    for state in first.levels:
        if state.level not in profile.levels:
            continue
        result = first_results.get(state.level, GenerationResult((), ()))
        sampled = sum(i.level == state.level for i in first.items)
        rows.append(
            {
                **asdict(state),
                "generated": len(result.items),
                "sampled": sampled,
                "kinds": dict(sorted(Counter(i.question_kind for i in result.items).items())),
                "skip_reasons": dict(sorted(Counter(s.reason for s in result.skipped).items())),
                "within_cap": profile.per_level is None or sampled <= profile.per_level,
            }
        )
    ok = (
        deterministic
        and roundtrip
        and valid_sources
        and unique_ids
        and all(
            r["within_cap"]
            and r["availability"] in ("available", "no-items")
            and (r["sampled"] > 0 if r["availability"] == "available" else bool(r["reason"]))
            for r in rows
        )
    )
    return {
        "ok": ok,
        "per_level_limit": profile.per_level,
        "levels": rows,
        "checks": {
            "deterministic": deterministic,
            "serialization_roundtrip": roundtrip,
            "source_chunks_present": valid_sources,
            "unique_ids": unique_ids,
        },
        "sample": json.loads(serialized),
    }


def survey_xml(project: str, folder: Path) -> dict[str, Any]:
    start = perf_counter()
    xml = read_sphinx_xml(folder)
    chunks = tuple(c for d in xml.documents for c in chunk_blocks(d, project=project))
    built = build_inventory(chunks)
    given = generation_input(
        built.inventory, built.conflicts, chunks, project, content_hash(dict(xml.files))
    )
    report = survey_input(given)
    environment = (folder / "build-env.txt").read_bytes()
    return {
        "project": project,
        "sphinx": xml.sphinx_version,
        "reader_version": SPHINX_READER_VERSION,
        "snapshot_hash": given.context.input_snapshot_hash,
        "build_environment_sha256": hashlib.sha256(environment).hexdigest(),
        "build_provenance": [
            line
            for line in environment.decode("utf-8-sig").splitlines()
            if line.startswith(("source ", "ref ", "commit "))
        ],
        "documents": len(xml.documents),
        "chunks": len(chunks),
        "symbols": len(built.inventory.symbols),
        "signatures": sum(len(s.signatures) for s in built.inventory.symbols),
        "warnings": sorted(set((*xml.warnings, *built.warnings))),
        "seconds": round(perf_counter() - start, 3),
        **report,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", action="append", required=True, metavar="PROJECT=XML_FOLDER")
    parser.add_argument(
        "--out", type=Path, required=True, help="new JSON report, never overwritten"
    )
    args = parser.parse_args(argv)
    if args.out.exists():
        parser.error("report already exists")
    cases: list[tuple[str, Path]] = []
    for case in args.case:
        project, separator, folder = case.partition("=")
        if not separator or not project.strip() or not folder.strip():
            parser.error("each --case must be PROJECT=XML_FOLDER")
        if project in {p for p, _ in cases}:
            parser.error("duplicate project name")
        cases.append((project, Path(folder)))
    reports = []
    for project, folder in cases:
        try:
            report = survey_xml(project, folder)
        except Exception as error:
            report = {"project": project, "ok": False, "error": f"{type(error).__name__}: {error}"}
        reports.append(report)
        print(f"{project}: {'PASS' if report['ok'] else 'FAIL'}", flush=True)
    with args.out.open("xb") as stream:
        stream.write(canonical_json({"schema_version": 1, "projects": reports}, pretty=True))
    return 0 if all(r["ok"] for r in reports) else 1


if __name__ == "__main__":
    raise SystemExit(main())
