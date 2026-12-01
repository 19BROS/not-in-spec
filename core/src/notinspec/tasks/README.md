# L0/L1 task candidates

`notinspec.tasks` consumes the existing `Inventory`, `Chunk`s and inventory `Conflict`s.
It performs no network calls, database access, Sphinx builds or model evaluation.
All output is **unapproved candidates**, not a golden set. SPEC takes precedence over this note.

## L3 prerequisites: first implementation step

`notinspec.tasks.profile.build_l3_profiles` implements the **L3 part** of the per-symbol
profile in SPEC §6.6. It is a library function; the CLI and pipeline do not generate L3
items yet. It does not change L0/L1 generation or decide L2/migration eligibility.

```python
from notinspec.tasks.profile import build_l3_profiles

profiles = build_l3_profiles(
    inventory,
    example_call_records,
    verified_example_ids=verified_ids,
    conflicts=inventory_conflicts,
)
for profile in profiles:
    print(profile.symbol, profile.copy, profile.variation)
```

Inputs must describe the same snapshot. Supply **all** normalized `ExampleCallRecords`,
including unverified examples, and merge example-only inventory additions beforehand.
The function does not normalize calls again. An empty inventory returns an empty tuple;
symbols without usable evidence get an explicit reason, not an exception.

Each frozen `L3SymbolProfile` contains reliable signature indices, observed example IDs,
verified example/call-index pairs for copy, observed parameter names, unused documented
parameter candidates for variation, and separate eligibility decisions for the two operators.
Output is sorted by symbol path and independent of the order of example inputs.

- **Copy:** requires an explicitly verified example with a normalized call without binding
  issues or unmapped positional arguments. Merely parsing an example is not verification.
- **Variation:** reliable `spec`/`signature` evidence may supply a candidate even without
  examples. Named parameters need reliable sources too; `*args`/`**kwargs` are not new
  named parameters. Usage is counted across all supplied calls of that symbol, including
  invalid/unverified examples and positional arguments mapped to their parameter names.
- Example-only signatures require review for variation. Conflicting inventory evidence
  requires review for either operator; non-callable symbols are unavailable. Conflict
  gating conservatively follows the existing task builder's symbol/source-section rule.

`candidate` means **prerequisites for attempting generation**, not a generated item or an
approval. `review-required` never enables automatic generation. Values, types, constraints,
overload choice, unresolved calls/dependencies and source chunks still need validation by
the future generators. No parameter values are invented here. The parameter-level value
selector described below chooses from documented values/constraints, or skips with a
reason when there is insufficient evidence.

**Implementation decision where SPEC is not a complete interface:** §6.6 requires a
"verified Example" but does not define its transport into the generator. Until a shared
verification result is available, `verified_example_ids` is an explicit input owned by the
caller and defaults to empty. It is not inferred from parser success, and callers must not
mark every parsed example verified. IDs must belong to the supplied records; contradictory
records for the same example are rejected. This interface needs review with the owner of
example verification before pipeline integration.

Test this first step (no real LLM calls):

```sh
uv run pytest core/tests/tasks/test_profile.py -q
```

Still to implement: L3 reference/serialization, copy and variation generators, task wording,
pipeline wiring and evaluator integration with role 7. This profile alone does not satisfy
the demo's L3 completion criteria or emit the `Finding` for unavailable L3.

## L3 documented value selection

`notinspec.tasks.values.select_parameter_value(parameter)` is the next independent
building block for variation. It returns `ValueSelection(value, reason)`; a successful
value has a canonical Python literal `expression` and its `origin` (default/enum/range).

```python
from notinspec.inventory import Parameter, Source
from notinspec.tasks.values import select_parameter_value

parameter = Parameter(
    "timeout",
    "keyword_only",
    False,
    (Source("signature", "api-section"),),
    type="int",
    default="10",
)
selection = select_parameter_value(parameter)
assert selection.value is not None
assert selection.value.expression == "10"
```

Implementation choices (SPEC §6.7–6.8 defines the requirement, not this selection order):

- Prefer a supported documented default, then enum literals sorted by canonical Python
  spelling, then inclusive numeric range endpoints in the same deterministic order.
- Check the annotation and **every** supplied constraint, including intersections of
  enums/ranges. `True` is not accepted as integer `1`. Exclusive endpoints are not selected;
  a documented default or enum value inside an exclusive range can still be selected.
- Support finite scalar literals (`str`, `int`, `float`, `bool`, `None`), scalar annotations
  and their `|` unions. An absent annotation permits a documented scalar. Unknown types,
  structured literals, executable expressions and format constraints are skipped.
- Require spec/signature evidence for the parameter and constraints. Preserve documented
  units without conversion. Do not invent values from type annotations or arbitrary offsets
  inside a range. A skip always carries a reason.

This selects one parameter value only: the caller must still check complete arguments,
overloads, dependencies and the profile. It does not construct an L3 reference or task.

```sh
uv run pytest core/tests/tasks/test_values.py core/tests/tasks/test_profile.py -q
```

### Integration questions for roles 2, 4 and 7

Before finalizing L3 `TestItem` and generator output, agree on these contracts:

1. **Role 2 + role 7: reference calls.** Proposed first scope: ordered calls with canonical
   symbol paths and immutable named literal arguments, plus the operator and source example
   ID in item identity (SPEC §10). Skip unresolved dependencies initially. Confirm how the
   evaluator represents/computes equality for literals, call-result references and defaults.
   Raw `CallRecord` also contains line numbers, resolution metadata, signature indices and
   call indices; blindly putting the entire record into identity would include incidental
   metadata. The current `TestItem` forbids L3 operators/source examples, so this needs an
   explicit contract extension and serializer support, not a parallel incompatible item type.
2. **Role 2 + role 4: example verification.** Who supplies verification for the current
   snapshot, and what checks does it certify? Proposed minimum is successful normalization,
   no binding issues, validated argument values and resolved dependencies. The profile's
   explicit verified-ID input is provisional. Example IDs survive edits, so a prior
   snapshot's verified IDs alone cannot prove that the current example is verified.
3. **Role 2: pipeline inputs.** `GenerationInput` currently carries inventory, conflicts,
   chunks, context and existing items; agree how it receives examples, their normalized
   records and verification evidence. Generation failures must become level/operator
   diagnostics, while valid items from the other operator remain usable.

These are coordination points, not additional implemented guarantees. The current work
contains prerequisites and value selection; copy/variation task generation and integration
remain to be completed after the contracts are settled.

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
