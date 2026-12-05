"""Builds run016-stated.json and run016-items.json: `JevStated` on run 016's 290 items.

Run 016 (`experiments/nli/runs/016-jev-native-grounding`, on `main`) asked form B about run
012's 290 items: 223 human-labelled urllib3 claims (dev 113, test 110) and 67 E3 claims with one
identifier, number or version changed. Its request had a second question, `extra_detail`, so
its answers are not this request's: `record` asks jev again with the core's own one-question
request, through `JevStated` and its call log; `build` turns that call log into recordings.

    uv run python core/tests/jev/fixtures/make_run016.py check  <run 016 responses.jsonl>
    uv run python core/tests/jev/fixtures/make_run016.py record <run 016 responses.jsonl> <log>
    uv run python core/tests/jev/fixtures/make_run016.py build  <run 016 responses.jsonl> <log>

`check` (no jev) shows that the core's state, question and model are run 016's, byte for byte.
`record` calls the real jev (FIIT_API_KEY; about 285 requests, under 0.01 $) and appends to
`<log>`, a JSONL call log; it never runs in tests or CI.
"""

import json
import sys
from pathlib import Path
from typing import Any

from notinspec.claims.store import JsonlCallLog
from notinspec.jev import Budget, JevClient, JevStated
from notinspec.jev.recorded import from_call_log, save
from notinspec.jev.stated import QUESTION, STATED_QUESTION, stated_state

HERE = Path(__file__).parent
SOURCE = "JevStated on run 016's items (2026-12-04), one question per request"
CAP_USD = 0.02


def _canonical(value: object) -> str:
    return json.dumps(value, ensure_ascii=False)  # key order kept: the body as sent


def items(responses: Path) -> list[dict[str, Any]]:
    """Run 016's form B rows, by item, with the triple the core asks about."""
    rows = [json.loads(line) for line in responses.read_text(encoding="utf-8").splitlines()]
    out = []
    for r in sorted((r for r in rows if r["form"] == "B"), key=lambda r: r["ids"][0]):
        (item,) = r["items"]
        # run 016's own split; 4 items of run 012's sample have an empty premise
        section, _, excerpt = item["premise"].partition(":\n\n")
        out.append({**item, "section": section, "excerpt": excerpt, "request": r["request"]})
    return out


def check(responses: Path) -> None:
    """The core's request equals run 016's, except run 016's second question."""
    for it in items(responses):
        sent = it["request"]
        ours = stated_state(it["section"], it["excerpt"], it["hypothesis"])
        assert _canonical(ours) == _canonical(sent["state"]), it["i"]
        assert _canonical(STATED_QUESTION) == _canonical(sent["questions"][QUESTION]), it["i"]
        assert sent["model"] == "jev-openrouter" and list(sent["questions"]) == [
            QUESTION,
            "extra_detail",
        ]
    print(f"{len(items(responses))} requests: state, `stated` and model equal run 016's")


def record(responses: Path, log: Path) -> None:
    budget = Budget(CAP_USD)
    nli = JevStated(JevClient.from_env(), run_id="run016-core", calls=JsonlCallLog(log),
                    budget=budget)  # fmt: skip
    its = items(responses)
    nli.score_sections([(it["section"], it["excerpt"], it["hypothesis"]) for it in its])
    print(f"{len(its)} items, {budget.spent_usd:.4f} $, answered by {nli.revision}")


def build(responses: Path, log: Path) -> None:
    entries = from_call_log(log, SOURCE)
    save(HERE / "run016-stated.json", entries)
    keep = ("i", "part", "gold", "cross", "section", "excerpt", "hypothesis")
    lines = ",\n".join(
        json.dumps({k: it.get(k) for k in keep}, ensure_ascii=False) for it in items(responses)
    )
    (HERE / "run016-items.json").write_text(f"[\n{lines}\n]\n", encoding="utf-8", newline="\n")
    print(f"{len(entries)} recordings")


if __name__ == "__main__":
    command, responses, *rest = sys.argv[1:]
    if command == "check":
        check(Path(responses))
    else:
        {"record": record, "build": build}[command](Path(responses), Path(rest[0]))
