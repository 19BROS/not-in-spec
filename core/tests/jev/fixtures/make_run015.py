"""Builds run015-v0.json and run015-pairs.json from `experiments/nli` run 015 (PR #139).

Run 015's form S asked jev exactly what `JevNli` asks (run 012's V0 on the string state
`Premise: … Hypothesis: …`, on `/v1/systemone`) about run 012's 290 pairs: 223 human-labelled
claims of urllib3 (dev 113, test 110) and 67 E3 claims with one identifier, number or version
changed. Its request also had six other questions, each answered on its own; only `nli` is kept,
with 1/7 of the request's cost.

    uv run python core/tests/jev/fixtures/make_run015.py <checkout with experiments/nli>
"""

import json
import sys
from pathlib import Path

from notinspec.jev.nli import QUESTION, V0
from notinspec.jev.recorded import recording, save

HERE = Path(__file__).parent
RUN = Path("experiments/nli/runs/015-decision-questions/responses-jev-openrouter.jsonl")
SOURCE = "experiments/nli run 015, form S, question nli (run 012 V0)"


def main(root: Path) -> None:
    rows = [json.loads(line) for line in (root / RUN).read_text(encoding="utf-8").splitlines()]
    rows = sorted((r for r in rows if r["form"] == "S"), key=lambda r: r["i"])
    entries, pairs = [], []
    for r in rows:
        request, body = r["request"], r["body"]
        assert r["status"] == 200 and request["questions"][QUESTION] == V0
        cost = r["cost"] / len(request["questions"])
        answer = body["answers"][QUESTION]
        entries.append(recording(request["state"], V0, answer, body["model"], cost, SOURCE))
        pairs.append({k: r[k] for k in ("part", "premise", "hypothesis", "gold")})
    # a pair asked twice (5 are in run 012's sample twice) must have one answer to replay
    first: dict[str, dict[str, object]] = {}
    for e in entries:
        if first.setdefault(e["state"], e["answer"])["choice"] != e["answer"]["choice"]:
            raise SystemExit(f"two choices for one pair: {e['state'][:80]!r}")
    save(HERE / "run015-v0.json", entries)
    lines = ",\n".join(json.dumps(p, ensure_ascii=False) for p in pairs)
    (HERE / "run015-pairs.json").write_text(f"[\n{lines}\n]\n", encoding="utf-8", newline="\n")
    print(f"{len(first)} recordings, {len(pairs)} pairs")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
