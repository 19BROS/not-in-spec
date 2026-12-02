# L0/L1 on five unseen Sphinx projects

Checked 2026-12-01 on main `32acbb1` plus `notinspec.tasks.survey`. The five projects
come from the development corpus documented in PR [#89](https://github.com/19BROS/not-in-spec/pull/89).
They are not the separate blind demo rehearsal corpus. This run uses the current main
reader, **without** stacking the unmerged reader fixes from #86/#89.

The [machine-readable report](results.json) contains the actual demo samples (80 items),
full generation counts, skip reasons, source/snapshot hashes, warnings, build provenance,
and checks. No real LLM, claims/NLI stage, target library import or database was used locally.

This dated evidence combines three CLI survey outputs. The top-level `checked_on` and
`tool_base` fields and each project's `build_run` URL were added manually when assembling
this report; `notinspec.tasks.survey` does not emit those fields. They record the check
date, tool base commit and Actions run used for each downloaded XML artifact. Counts,
samples, hashes and check results come from the survey outputs. A fresh CLI run therefore
does not reproduce the assembled report byte for byte (timings also vary).

| Project | Symbols | Signatures | L0 generated | L1 generated | Demo L0 / L1 | Outcome |
|---|---:|---:|---:|---:|---:|---|
| nox | 33 | 22 | 241 | 98 | 10 / 10 | pass |
| sphinx-autoapi | 86 | 20 | 117 | 36 | 10 / 10 | pass |
| packaging-guide | 0 | 0 | 0 | 0 | 0 / 0 | both levels unavailable, with reason |
| NetworkX | 1,326 | 1,271 | 8,494 | 3,982 | 10 / 10 | pass |
| MyST-Parser | 448 | 277 | 1,571 | 623 | 10 / 10 | pass |

All five completed without ingestion/generator exceptions. Packaging-guide yields the
pipeline's `no-items` state: L0 "No eligible tasks in this documentation"; L1 "The
documentation has no API signatures to ask about". This is a valid unavailable result,
not an invented question or a swallowed exception.

The cap is taken from `pipeline.DEMO.per_level` (10 at this revision), applied through
the real `plan_items` function with L0/L1 enabled. It limits output, not the inventory
fed to the generators: L0 negative validation still sees the entire snapshot. Each
project is generated twice to check deterministic full output and the selected sample;
sample exports are loaded again to validate serialization and identity. Checks also
cover unique full-output IDs, source chunk existence and the per-level cap. Generator
exceptions caught by the planner still make the survey fail.

Measured local times, including ingestion and both generations: nox 0.171 s, autoapi
0.096 s, packaging-guide 0.390 s, NetworkX 16.762 s, MyST 1.067 s. These are one Windows
laptop run, not VM latency guarantees. The demo cap does not avoid full generation cost.

## Inputs and reproduction

XML was built in the existing isolated GitHub Actions workflow `build-xml.yml`; builds
execute third-party documentation code only there. Download the `sphinx-xml` artifact:

| Project | Source ref | Actions run |
|---|---|---|
| nox (`wntrblm/nox`) | `2026.10.20` | [46716182828](https://github.com/19BROS/not-in-spec/actions/runs/46716182828) |
| autoapi (`readthedocs/sphinx-autoapi`) | `v3.9.0` | [46716190314](https://github.com/19BROS/not-in-spec/actions/runs/46716190314) |
| packaging-guide (`pypa/packaging.python.org`) | `736275c87c6e76ff424e41e40b0c7b4dc38425b8` | [46716830265](https://github.com/19BROS/not-in-spec/actions/runs/46716830265) |
| NetworkX (`networkx/networkx`) | `networkx-3.7` | [46716203673](https://github.com/19BROS/not-in-spec/actions/runs/46716203673) |
| MyST (`executablebooks/MyST-Parser`) | `v5.2.0` | [46716836975](https://github.com/19BROS/not-in-spec/actions/runs/46716836975) |

Packaging-guide uses Python 3.13 / Sphinx 9.2.0; the other four use Python 3.12 /
Sphinx 9.1.1. Exact source commits and build-environment hashes are in the report.
Artifacts expire; rebuilding the recorded source ref with `build-xml.yml` is the fallback.
Dependency resolution can then differ: compare the build environment and snapshot hashes.
The XML itself is not committed.

From the repository root, repeat the download command for each run, changing its folder:

```sh
gh run download 46716182828 --repo 19BROS/not-in-spec --name sphinx-xml --dir tmp/corpus/nox
```

After downloading all five into `tmp/corpus/{nox,autoapi,packaging-guide,networkx,myst}`:

```sh
uv run python -m notinspec.tasks.survey --case nox=tmp/corpus/nox/xml --case autoapi=tmp/corpus/autoapi/xml --case packaging-guide=tmp/corpus/packaging-guide/xml --case networkx=tmp/corpus/networkx/xml --case myst=tmp/corpus/myst/xml --out tmp/l0-l1-report.json
uv run pytest core/tests/tasks/test_survey.py
```

Without uv, use `.venv\Scripts\python.exe` instead of `uv run python` (and
`.venv\Scripts\python.exe -m pytest` for tests). The output file must be new.
The CLI returns nonzero for failed inputs or checks, but continues to report other cases.
CI tests use local fixtures and never fetch or build external projects.

## Boundaries and build observations

- This establishes generation robustness, reproducibility and demo-size output on five
  projects. It does not certify task quality, approve a golden set or measure model success.
  Reader warnings and generator skips remain visible in the report.
- Spot inspection of two L0 and two L1 sample items per nonempty project found readable
  wording. Known L0 distractor quality limitations remain (e.g. NetworkX alternatives
  sharing one root); this run does not resolve the earlier non-blocking review notes.
- The initial packaging-guide build failed during checkout because the workflow could not
  fetch the abbreviated commit. Re-running with its full SHA succeeded.
- Telegram `v22.8` failed while loading its Sphinx configuration: `apscheduler` was missing.
  That failure predates ingestion. MyST, another project in the same corpus, replaced it;
  it is not counted as a passing Telegram test. Failed run:
  [46716211638](https://github.com/19BROS/not-in-spec/actions/runs/46716211638).
- The data required no change to L0/L1 generation or the pipeline. The new code is an
  offline verification entry point in core; reader improvements remain owned by role 4.
