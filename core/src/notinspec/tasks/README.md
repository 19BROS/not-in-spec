# L0/L1 task candidates

`notinspec.tasks` consumes the existing `Inventory`, `Chunk`s and inventory `Conflict`s.
It performs no network calls, database access, Sphinx builds or model evaluation.
Generation returns candidates, not a golden set. On store, signature-backed variation is
auto-approved under SPEC §2.5/§6.6; example-only copy still needs review. SPEC takes precedence.

## L3 prerequisites and value selection (review of #109)

`build_l3_profiles(inventory, examples, conflicts=...)` consumes current-snapshot
`(Example, ExampleCallRecords)` pairs from `pipeline.GenerationInput.examples`.
Copy verification is computed on every snapshot: parses `ok`, exact/alias resolution,
no issues/unmapped arguments, literal arguments only. No verified-ID input is needed.
These are unapproved candidates, with round-trip quality control still separate.

Profiles expose reliable signature indices, observed parameter usage, eligible copy
calls and variation parameters with a base call. Signature-only variation needs no
required parameters; otherwise a clean copy call bound to that signature is required.
Parameters used anywhere in the supplied examples are excluded. Conflicts require
review and non-callable symbols are unavailable. An empty inventory gives no profiles.
Call and signature indices are local lookups, never persisted task identity fields.

`select_parameter_value(parameter)` selects a JSON-valued `SelectedValue.literal`
for variation: documented bool defaults may be flipped, enum values or inclusive
range endpoints must differ from the default, otherwise `only-default-value` or
another explicit skip reason is returned. Range endpoints are sorted numerically.
`expression` is a display-only Python representation. Use `variation=False` to select
supported defaults for future adaptation; this is not variation generation.

Documented scalar type spellings use the existing `crosscheck.k2.type_names` parser.
Literal/numpydoc value restrictions are also enforced; numeric bounds apply only to
numeric alternatives (a documented nullable type may still accept None). Constraints
and parameter sources must be reliable; unknown types/formats skip. Full-call binding,
source availability and generated task checks belong to the generator.

```python
from notinspec.inventory import Parameter, Source
from notinspec.tasks.values import select_parameter_value

parameter = Parameter(
    "enabled",
    "keyword_only",
    False,
    (Source("signature", "api"),),
    type="bool",
    default="True",
)
selected = select_parameter_value(parameter)
assert selected.value is not None
assert selected.value.literal is False
```

```sh
uv run pytest core/tests/tasks/test_profile.py core/tests/tasks/test_values.py
```

## L3 copy, adaptation and variation

`generate_l3(given: pipeline.GenerationInput) -> GenerationResult` is registered in
`pipeline.GENERATORS["L3"]`. `generation_input` supplies the parsed examples and records.
`plan_items` applies the configured demo cap; the generator itself returns all candidates.

Copy takes one clean exact/alias target call from a currently parsed example. Arguments
must be literals: variables, call results and unpacking are skipped. The reference keeps
the canonical symbol and sorted `(parameter or name, tuple[JsonValue, ...])` argument pairs.
Value order is preserved. Missing arguments stay absent; explicit None stays JSON null;
true and 1 retain different canonical JSON. Nested arrays are tuples and JSON objects
are frozen copies, protecting identity from mutation of adapter input.
Frozen objects are hashable with order-independent dict equality. Each operator keeps one item
per canonical reference, using the lowest usable example ID, then call index; other occurrences
are recorded as `duplicate-reference`. Canonical keys preserve JSON type distinctions.

Variation adds one parameter unused in all supplied examples, taking a bool flip or a
documented non-default enum/range value. A signature-only base has no required arguments;
otherwise a clean example call supplies them. The demo generator skips ambiguous overloads
and positional-only added parameters. It does not manufacture required argument values.

`CallsReference(subject, calls=(ReferenceCall(symbol, args),))` extends the existing reference
union; L3 items have `question_kind="calls"`, `operator="copy"` or `"variation"` and an
optional `source_example_id` (mandatory for copy/adaptation). Operator/source example participate in
identity. Adapter line/index/signature/resolution diagnostics do not. Operator version 2
covers verification, active-change filtering, value selection and template rules; bump it
when these rules change.
Existing references are recomputed before frozen wording is reused.

L3 checks every final call reference before reuse: an active `deprecated` or `removed`
change on its symbol, an enclosing class/module, or a supplied parameter skips the item
(`deprecated-api` / `removed-api`). Unused parameters do not block other calls. Changes use
`GenerationContext.comparison_version` (explicit API version, else a parseable docs version).
For an unversioned label such as `latest`, all valid change versions are considered, as in
`inventory.active_changes`; future changes on a pinned version are ignored, and re-additions
retire earlier deprecations/removals. Invalid change versions are ignored by that shared helper.
This changes eligibility, so L3 operator version 2 creates new IDs for every L3 item;
legacy version 1 exports remain readable but are not reused. Refresh L3 baselines after merge.

Generator version 6 records this changed L3 output set, so the same input can form a
new golden-set version (the DB key includes the generator version). It is metadata,
outside item identity: L0/L1/L2 operator versions and IDs stay unchanged. Matching frozen
items keep their original metadata and wording. L3 IDs change because its operator version
is now 2, not because of generator metadata. Generator version 5 previously recorded the
addition of adaptation (#145, follow-up #177). Stored items remain append-only.

Exports now use schema 5 for the adaptation operator. Schema 4 items can still be loaded;
loading a legacy export preserves its IDs. Schema 3 files must be regenerated.
No L0/L1/L2 identity fields changed. Generated task text and two paraphrases come from
`TemplateWriter.write_call`, include required values and request code only. Generated items
are explicit single-step candidates; storage applies the approval rules above. The template
names the call and arguments directly, so `none` and `gold` may score similarly in the demo.
Goal-based LLM wording and round-trip QC remain separate.

```python
from dataclasses import replace
from notinspec.config import load_config
from notinspec.ingestion import ingest
from notinspec.pipeline import DEMO, generation_input, plan_items
from notinspec.tasks import GenerationResult, save
from pathlib import Path

ingestion = ingest(
    load_config(Path("core/examples/sphinx/urllib3/notinspec.yaml")), output=Path("tmp/l3-run")
)
given = generation_input(
    ingestion.inventory,
    ingestion.conflicts,
    ingestion.chunks,
    ingestion.project,
    ingestion.input_hash,
)
plan = plan_items(given, replace(DEMO, levels=("L3",)))
save(Path("tmp/l3-items.json"), GenerationResult(plan.items, ()))
```

Run `uv run pytest core/tests/tasks/test_l3.py` for contract/generation tests.
On committed pilot XML after deduplication: urllib3 yields 47 copy / 33 variation,
trio 9 copy / 0 variation, hydra-zen 16 copy / 4 variation. These are counts before the demo
cap and before human QC; trio supplies only 9 distinct L3 tasks under the current MVP rule.
Missing data yields skips; the pipeline shows `no-items` with a reason if L3 has no tasks.

Role 7 owns the evaluator/presenter. Until it is registered, generation is available through
`plan_items` but `execution_items` reports that no L3 evaluator is enabled. This PR therefore
does not claim complete model evaluation. Leave-one-out is separate work.

### Adaptation

Adaptation starts from a verified clean literal example with one reliable, unambiguous
signature. Code replaces exactly one already supplied scalar argument: a documented default
(back to default), then an enum value or inclusive numeric range endpoint. A candidate equal
to the original value is excluded. It neither adds arguments nor invents values.

The selector checks every supplied argument against documented types and constraints before
changing it, and checks required arguments. Structured/variadic values and unsupported types
skip conservatively. Any candidate identical to a normalized literal call in any supplied
example is rejected (`already-in-example`), including examples ineligible as generation bases.
Adaptation references are deduplicated separately from copy/variation; source selection is
deterministic. References keep the example and signature sources, recompute before frozen reuse,
and signature-backed adaptation follows the existing storage approval rules.

This initial scope does not convert units, invent interior points of exclusive ranges or
interpret relations between parameters. `core/tests/tasks/test_adaptation.py` covers generation,
validation, example-copy rejection, reuse, deduplication and schema compatibility.

## L0/L1 generation

From the repository root, using the committed built Sphinx fixture:

```sh
uv run python -m notinspec.tasks core/tests/fixtures/sphinx/xml-plain --project fixturelib --docs-version 2.0 --out tasks.json
uv run python -m notinspec.tasks core/tests/fixtures/sphinx/xml-plain --project fixturelib --docs-version 2.0 --reuse tasks.json --out tasks-next.json
uv run pytest core/tests/tasks
```

The destination must not exist: exports are created with exclusive `xb`, never overwritten.
`load`/`loads` validate the schema, reference tags and recomputed item identities.
The CLI reads existing XML through the Sphinx reader and inventory builder. It adds no reader.
The library entry points `generate_l0` and `generate_l1` also work directly with `ingest()` output:

```python
from notinspec.tasks import GenerationContext, generate_l1

context = GenerationContext(ingestion.project, "2.0", ingestion.input_hash)
result = generate_l1(
    ingestion.inventory,
    context=context,
    chunks=ingestion.chunks,
    conflicts=ingestion.conflicts,
)
prompt = result.items[0].model_prompt()  # text, answer_format, options; no reference
```

`docs_version` is a display label: `2.8.0`, `latest` and `main` are all valid. It never
enters references for current-snapshot facts or L1. To interpret versioned `Change` evidence,
pass the actual API version as `GenerationContext(..., api_version="2.8.0")` or CLI
`--api-version 2.8.0`. If omitted, a PEP 440-compatible docs label supplies that comparison
version for changes only; otherwise change-dependent facts are skipped. An inventory is a
snapshot, not a history of signatures. Changing a version cannot reconstruct an older API.

## Conservative generation rules

- L0 tests the **documented API**. Positive evidence needs a reliable signature. Negatives
  use an effective `removed` change or a near-miss name checked against the whole snapshot
  (SPEC §6.6). A missing inventory entry alone never implies absence. Versioned changes use
  PEP 440 (`2.0 == 2.0.0`, `2.10 > 2.9`).
- Yes/no is emitted only when **both classes have valid source evidence**, then deterministically
  balanced to equal counts before invoking the writer. Otherwise it is disabled, with eligible
  yes/no counts in `skipped`; a positive-only set would give an always-yes baseline 100%.
  Proven removals are preferred to near misses when selecting negatives.
- Near misses use at most three deterministic lexical edits per documented name: last-word
  plural proposal, swap the last two compound words, or initial `get`/`fetch`, `set`/`update`,
  `create`/`make`, `remove`/`delete`. Private names, acronyms, numbers and unsupported spellings
  are skipped. Singularization is omitted because a shortened prefix is vetoed by its own
  anchor. Short words and ambiguous `s`/`z` endings are not inflected. Mixed styles such as
  `set_X` and `Pool_Manager` are skipped, not converted to lowercase snake case.
  These are proposals requiring review, not assertions about runtime behaviour.
- `negatives.AbsenceIndex` checks the short name against the entire inventory, changes,
  replacements, conflicts and every chunk including structured metadata. It indexes decoded
  string values rather than JSON syntax, unescapes HTML entities, Markdown punctuation and
  literal Unicode escapes, and removes invisible format characters before NFKC/case folding.
  Thus `pool\_keys`, `pool&#95;keys` and zero-width/soft-hyphen splits veto `pool_keys` too. Its
  substring matching intentionally rejects even mentions within another name or namespace.
  Pass **all snapshot chunks**, not gold/retrieved context. Missing split parts disable near
  misses with one explicit diagnostic; entirely omitted documents cannot be detected.
  The CLI already supplies all chunks.
  Synthetic parameter negatives require one reliable signature and no `**kwargs`.
  Sources point to the documented anchor; the snapshot hash identifies the checked corpus.
  Absence is rechecked before frozen-item reuse. **Changes anywhere in the snapshot require
  revalidating these negatives and MCQs**, even when their anchor chunk did not change.
- The latest applicable change determines removal status, including re-additions. `deprecated`
  still exists; `removal_planned` is not removal. Inconsistent snapshots, invalid versions and
  changes backed only by changelog/example sources are skipped pending review. Conflicts are
  excluded conservatively by symbol or shared source section. Pass ingestion's conflicts;
  a merged inventory alone does not retain them.
- MCQ freezes one confirmed positive and three verified negatives, preferring confirmed
  removals in lexical order. Synthetic choices use a deterministic hash of positive + alternative,
  within the same parent namespace for symbols and the same symbol for parameters.
  The generator tracks all origins of an edit and excludes every edit derived from the
  correct option itself. A lone anchor cannot manufacture its own four-option MCQ.
  Insufficient-option diagnostics are aggregated per namespace/symbol.
  Insufficient evidence produces a `SkippedTask`. Options have content-derived IDs;
  the correct ID survives reordering. Semantic correctness comes from generation evidence;
  the dataclass additionally validates four unique options and exactly one correct ID.
- L1 requires exactly one reliable signature. Overloads are skipped rather than displaying a
  signature containing the answer. Required names form a sorted set; an empty set is valid.
  `*args`/`**kwargs` are never required/defaulted. Each known optional default gets a separate
  task; unknown defaults are skipped. Values stay **as written**: `"None"` is a documented
  Python value, while inventory `None` means missing. No evaluation of default expressions.
- Qualified-path questions use a unique short symbol name. The entire `Question` sent to
  the writer, including `subject.symbol`, omits the qualified answer path. Ambiguous short
  names and already-unqualified names are skipped.
- The initial scope is the Sphinx/Python inventory. OpenAPI operations and location-bearing
  parameters are skipped. The OpenAPI loader is not treated as a shared inventory mapper.
  Call-record fallback for symbols without signatures remains a separate integration.

## Representation and identity

Frozen `TestItem` contains a typed `Reference` union (existence, choice, required names,
one default, qualified path), sources, primary/all source chunk IDs, snapshot hash,
docs/generator/operator versions, wording and two or three paraphrases.
`question_kind` describes the question. **`operator=None`** means direct inventory recall:
SPEC §6.7 defines usage/perturbation operators, but no L0/L1 operator. We do not redefine `copy`.
`operator_version` versions these recall rules even though the operator is null.

Identity follows §10: project, primary chunk ID, level, operator, operator version, format
(`python`), difficulty (`explicit-single-step`), source example ID (`None`) and canonical
reference. Primary chunk selection is deterministic by source section and part; all chunks
of the referenced sections are retained for gold context. Text, paraphrases, sources,
snapshot hash, docs display label and generator version are not in the identity.

Reference serialization uses `asdict` followed by the existing `canonical_json`:
an explicit `kind` tag, subject (symbol/parameter), and answer; MCQ also includes its frozen
options. The subject prevents collisions between two equal answers for different symbols in
the same chunk. Only removal-based existence references and MCQs using removals carry a semantic
`tested_version`; current positive existence and near misses have `None`, and L1 has no version field.
Equivalent PEP 440 spellings normalize identically. Numeric/default expressions
are preserved as strings, matching the inventory contract; no unit conversions are invented.
Use `reference_json()` for canonical standalone references.

`existing=` reuses the entire frozen item by ID **before** invoking the text writer, including
its original generation metadata. New-run snapshot metadata belongs to the run. Changed
references/operator versions create new IDs; old items remain untouched.

JSON schema is **3** (L2 items: claim reference, `claim` source type, `TaskText.answer`); schema 2 exports are rejected. The generator version is now **4**, with L0 operator version **4**
and `template-v4`; L1 stays at operator version **2** and `template-v2`, preserving L1 IDs.
`GenerationContext.operator_version=None` selects these defaults per level; an explicit value
is an override, but versions below the implemented minimum (L0: 4, L1: 2) are rejected.
An override of 2 can reproduce L1 v2 but cannot label the new L0 logic v2 or reuse old L0 items.
Old L0 items are not silently reused under the new rules. Schema 1 exports
are rejected rather than silently changing their identity.
Keep old exports unchanged and regenerate into a new file. Within schema 2, changing only
the docs display label preserves current-fact IDs and allows `existing=` / `--reuse` to keep
their frozen wording and original metadata.

## L2 (claims)

An L2 item has `question_kind="claim"` and a `ClaimReference` built by code from a grounded fact
claim: its resolved subject and the claim text. Its source is
`Source("claim", section_id=…, pointer=claim_ref)` (low confidence; inventory objects reject it).
`claim_ref` is outside the identity, so the same claim extracted again keeps its item. The LLM
writer's question, paraphrases and short `answer` phrase are task text (`TaskText.answer`):
frozen with the item, outside its identity. `answer` is only for checking the question before it
is frozen, and for review; evaluation compares the model's answer with the whole claim.
"Not in the documentation" items (perturbation) come after the live demo, with their own
reference and schema version. Design:
[2026-11-26-l2-design.md](../../../../docs/superpowers/specs/2026-11-26-l2-design.md).

## Text and remaining integration

### LLM writer / QC groundwork

`tasks.wording.parse_wording` implements only QC 1 for the planned L0/L1/L3 writer:
a JSON object with `text` and two or three distinct, nonempty `paraphrases`. Caller-owned
writer metadata and references cannot be supplied by the response. Parser tests exercise
schema validation only; they are not synthetic provider recordings. No LLM is wired yet.

Proposed next integration, pending agreement on the per-level QC contract:

- Generate references and apply the demo cap before spending writer calls. Frozen items
  are reused with their original wording. Do not silently rewrite existing template items;
  an intentional operator-version transition can create new candidates if required for demo.
- L0/L1 writers receive the existing answer-free `Question` shape. Subject names are needed
  for recall and are allowed. The answer remains internal (MCQ options are displayed as usual).
- L3 writers receive the computed call and relevant documentation to describe its goal;
  QC rejects explicit symbol/parameter names, missing argument values and invalid references.
  Initially require values in an explicitly supported representation; unit conversions need
  code validation, never acceptance based only on what the writer claims.
- Keep L2's existing claim-question writer, checks and NLI self-check of every paraphrase;
  do not rewrite those frozen questions through a second generic writer.
- QC 4 reuses code-owned type/constraint checks. QC 5 compares non-copy usage references
  against example calls; recall and claims need an explicit applicability policy.
- Reject bad wording with a recorded QC reason. Quota/model/provider failure stops further
  requests with partial output retained. Agree whether a bounded rewrite attempt is useful;
  no silent fallback to a template that would bypass QC.
- Use only an allowed FIIT model and append every raw attempt under `task-writer`.
  After the prompt is settled, record real responses in an explicit offline-fixture workflow;
  CI replays them using the fake provider. Round-trip QC 6 is outside this initial scope.

The lead should confirm the per-level interpretation of QC 2/3 and the frozen-template
transition. The L2 owner should confirm reuse of the existing writer; the run owner should
review cap/retry/result wiring. These are integration questions, not a request to change
references through an LLM.

`TemplateWriter` is explicitly a local template implementation (`template-v4` for L0, `template-v2` for L1).
It creates two deterministic wording variants. `TaskTextWriter.write(Question) -> TaskText`
is the replacement interface for a recorded/fake or eventual LLM writer. Never send a whole
`TestItem` to the model under test: use `model_prompt()`. For MCQ, the writer receives a neutral
scope and all options; internal IDs and the correct option ID are withheld.
All L0 questions use the same snapshot framing, including positives, removals and near misses.
No version phrase or version in writer input reveals the answer class. The comparison version
stays internal in Change-based references, so snapshot-fact identities remain label-independent.

MCQ `model_prompt()` returns `answer_format="choice-label"` with `{label, text}` options
labelled **A-D**. Internal content-derived IDs stay in the reference. The runner can provide
an explicit permutation of those IDs and must retain that same order when decoding:

```python
from notinspec.tasks import ChoiceReference

assert isinstance(task.reference, ChoiceReference)
order = tuple(option.id for option in reversed(task.reference.options))
prompt = task.model_prompt(option_order=order)  # send only this to the tested model
selected_id = task.reference.option_id("B", option_order=order)
is_correct = selected_id == task.reference.correct_id
```

The example illustrates the mapping; the full runner/evaluator is separate work. A writer
must keep option bodies in the structured options, not bake labels into frozen question text,
so presentation reordering remains safe. Regression tests in `core/tests/tasks/test_review_regressions.py`
cover the real urllib3 inventory, label-only version changes, writer leakage and MCQ reordering.
`core/tests/tasks/test_negatives.py` covers global absence vetoes, ambiguous signatures,
incomplete chunks, determinism and invalidation before reuse. To inspect real candidates:

```sh
uv run python -m notinspec.tasks core/examples/sphinx/urllib3/xml --project urllib3 --docs-version latest --out urllib3-candidates.json
```

With the committed urllib3 snapshot, generator 4 produces **417 yes + 417 no**, **281 MCQs**
and **511 L1 candidates**. This is a generation check, not a model evaluation or approval.

Class balance prevents an always-yes score of 100%, but does not prove that lexical edits
make a strong benchmark. Human review must still assess plausibility and name-pattern shortcuts.

The generic §6.8 statement that reference values appear in task text cannot literally apply
to recall answers (it would disclose the answer). Templates name the question's subject and
leave its answer internal. Usage-task value checks and LLM round-trip QC are not implemented
here. Approval, review decisions, DB reuse, golden-set versions, runner/evaluator integration,
recorded LLM wording and reviewed changelog changes remain separate work. JSON here is a local
verification/export format, not a replacement for the hosted golden set required by §10.
