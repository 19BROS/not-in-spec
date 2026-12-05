"""Local entry point: built Sphinx XML → inventory → unapproved task candidates.

L2 also needs the grounded claims of the same docs (`claims.json` of `notinspec claims run`),
the FIIT proxy for the question writer (FIIT_API_KEY) and the NLI: jev on the same proxy, or
the local model (notinspec[nli]) with NLI_PROVIDER=local.
"""

import argparse
import sys
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

from notinspec.adapters.canonical import content_hash
from notinspec.chunking import chunk_blocks
from notinspec.claims import CallLog, JsonlCallLog, load_grounded_claims
from notinspec.inventory import build_inventory
from notinspec.jev import NliSource, nli_source
from notinspec.nli import JsonlNliStore, cached_nli
from notinspec.runner import ModelClient
from notinspec.runner.openai_compat import FIIT, OpenAICompatProvider
from notinspec.sphinx import read_sphinx_xml
from notinspec.tasks import (
    GenerationContext,
    GenerationResult,
    generate_l0,
    generate_l1,
    load,
    save,
)
from notinspec.tasks.l2 import ClaimQuestionWriter, generate_l2
from notinspec.tasks.l2_writer import LlmClaimQuestionWriter

DEFAULT_L2_CAP = 50  # demo profile (design §2)


def _l2_writer(run_id: str, calls: CallLog) -> ClaimQuestionWriter:
    """Always FIIT, the only provider of the writer's model. Seam for tests: the CLI never
    calls a real provider in CI."""
    client = ModelClient(OpenAICompatProvider.from_env(FIIT), limits=FIIT.limiters())
    return LlmClaimQuestionWriter(client, run_id=run_id, calls=calls)


def _nli_source() -> NliSource:
    """`NLI_PROVIDER` (jev by default). Seam for tests: CI never calls jev or loads the model."""
    return nli_source()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sphinx_xml", type=Path)
    parser.add_argument("--project", required=True)
    parser.add_argument("--docs-version", required=True)
    parser.add_argument(
        "--api-version", help="PEP 440 version for Change evidence when label is main/latest"
    )
    parser.add_argument("--out", type=Path, required=True, help="new candidate JSON file")
    parser.add_argument("--reuse", type=Path, help="reuse frozen candidates from an earlier export")
    parser.add_argument(
        "--level",
        action="append",
        choices=("L0", "L1", "L2"),
        help="levels to generate, repeatable (default: L0 and L1)",
    )
    parser.add_argument("--claims", type=Path, help="claims.json of these docs (needed for L2)")
    parser.add_argument("--cap", type=int, default=DEFAULT_L2_CAP, help="most L2 items")
    parser.add_argument("--calls", type=Path, help="L2 writer calls (default: next to --out)")
    args = parser.parse_args(argv)
    levels = tuple(dict.fromkeys(args.level or ("L0", "L1")))
    if "L2" in levels and args.claims is None:
        parser.error("--level L2 needs --claims")
    xml = read_sphinx_xml(args.sphinx_xml)
    chunks = tuple(c for d in xml.documents for c in chunk_blocks(d, project=args.project))
    built = build_inventory(chunks)
    context = GenerationContext(
        args.project, args.docs_version, content_hash(dict(xml.files)), api_version=args.api_version
    )
    existing = load(args.reuse).items if args.reuse else ()
    generators = {"L0": generate_l0, "L1": generate_l1}
    results = [
        generators[level](
            built.inventory,
            context=context,
            chunks=chunks,
            conflicts=built.conflicts,
            existing=existing,
        )
        for level in levels
        if level in generators
    ]
    if "L2" in levels:
        run_id = "l2-" + datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        calls = JsonlCallLog(args.calls or args.out.with_name("llm-calls.jsonl"))
        l2 = generate_l2(
            load_grounded_claims(args.claims),
            built.inventory,
            chunks,
            context=context,
            writer=_l2_writer(run_id, calls),
            nli=cached_nli(  # scores of earlier runs next to --out (SCRUM-105)
                _nli_source().for_run(run_id, calls),
                JsonlNliStore(args.out.with_name("nli-store.jsonl")),
                run_id,
            ),
            cap=args.cap,
            existing=existing,
        )
        results.append(l2)
        reasons = Counter(s.reason for s in l2.skipped)
        detail = ", ".join(f"{r} {n}" for r, n in sorted(reasons.items()))
        print(f"{len(l2.items)} L2 items, {len(l2.skipped)} skipped ({detail or 'none'})")
    result = GenerationResult(
        tuple(i for r in results for i in r.items), tuple(s for r in results for s in r.skipped)
    )
    save(args.out, result)
    print(f"{len(result.items)} candidates, {len(result.skipped)} skipped; {args.out}")
    for warning in (*xml.warnings, *built.warnings):
        print(f"warning: {warning}")
    stopped = [r.stopped for r in results if r.stopped]
    for cause in stopped:
        print(
            f"stopped: L2 writer: {cause}; run again with --reuse {args.out} and a new --out "
            "to continue",
            file=sys.stderr,
        )
    return 2 if stopped else 0


if __name__ == "__main__":
    raise SystemExit(main())
