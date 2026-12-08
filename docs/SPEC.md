# NOT-IN-SPEC — Specification

**Team project 2026/2027, project no. 8.** Team leader: Ing. William Brach.
Source of requirements: [assignment.md](assignment.md). Design source: team proposal v3 (discussion 2026-10-29 to 10-31). This document is the agreed interpretation of both. Tools, thresholds and numbers marked *candidate* still need to be verified. Undecided points are collected in [§18](#18-open-items).

## 1. What we are building

`notinspec` measures **how well language models can use a piece of software based on its documentation**, and shows **which parts of the documentation cause the failures**.

We test **usage, not just comprehension**. Studies show a large gap between the two: models score >90 % on comprehension questions about a library, yet none reaches 50 % on tasks that use it in code ([arXiv:2605.31478](https://arxiv.org/html/2605.31478)); models know about an API change ~75 % of the time but produce working code only ~43 % of the time ([arXiv:2604.09515](https://arxiv.org/html/2604.09515)); code examples matter most (67 % success with examples only vs. 3 % with descriptions only, [arXiv:2606.03657](https://arxiv.org/html/2606.03657)). So:

- the **target metric is usage** (level L3, for OpenAPI also L4, see [§5](#5-test-levels));
- comprehension levels (L0–L2) are **diagnostics** that explain *why* usage fails; they also enter a PR's docs score, weighted by how hard each level is ([§7.1](#71-docs-score));
- a validation track ([§14](#14-validation-outside-ci)) checks that the levels really relate to usage.

Given software documentation (a Sphinx project, Markdown docs, a formal spec such as OpenAPI, a changelog, llms.txt; other documentation generators come in later phases, see [§6.1](#61-reading-and-chunking)), the system:

1. splits it into **chunks** (whole documentation sections) and detects the **components** in each chunk (spec, API reference, examples, prose);
2. builds an **inventory** of what exists in the API (symbols, signatures, parameters, constraints, changes), each fact with its source and confidence;
3. runs **cross-checks** between sources and reports contradictions as **findings**;
4. derives **test items** whose correct answer (**reference**) is computed by a program, never by an LLM; an LLM only writes the natural-language task text;
5. freezes the approved test items as a **golden set**, versioned in our database;
6. runs the golden set against several models in **three modes** (no context, retrieved context, gold context);
7. evaluates answers by code: parses the model's code/request into a normalized **call record** and compares it with the reference; for OpenAPI operations also **sends the request to a Prism mock** generated from the spec;
8. reports results **per level, model and mode**, failing documentation sections, failure categories and findings, and how all of it changes over time. Every PR also gets **one docs score 0–100** ([§7.1](#71-docs-score)), always shown with the breakdown it comes from. It does not recommend fixes: the docs author fixes the docs.

It ships as:

- a **web service + web UI**: in the MVP **every run happens on our service** and all data is stored there ([§3](#3-architecture));
- a **GitHub Action** (the CI tool), a thin client of the service: it uploads the inputs, comments on PRs and fails the build when a documentation change significantly lowers usage success ([§11](#11-github-action));
- a **scheduled worker** that runs the queued runs and calibrates newly added models ([§7.1](#71-docs-score));
- a **CLI** for development and local runs.

### 1.1 What we are *not* building

- **No code execution** except L4 for OpenAPI operations via the Prism mock. SDK sandboxes, CLI execution and stateful mocks are [future development](#163-future-development).
- **We never build the user's Sphinx docs next to secrets.** `sphinx-build` runs the project's code (`conf.py`, autodoc imports the library, `pip install` runs build hooks). So we only read the **built XML** ([§6.1](#61-reading-and-chunking)):
  - **Action:** the user builds the XML in a separate job with no secrets and passes it on as an artifact. Our upload job, which can request the repo's OIDC token for our service, only sends it to us ([§11](#11-github-action)).
  - **Our VM** (worker, API, self-hosted runner): no Sphinx builds at all. The pilot XML is built once in a pinned environment and stored. Uploads accept built inputs only (Sphinx XML, Markdown, OpenAPI), never a Sphinx project. The worker only parses them and never executes anything from them. Prism, which serves an uploaded OpenAPI spec, runs in its own container without secrets or network access ([§12](#12-devops)).
  - If automatic builds of connected projects are ever needed, they run on GitHub-hosted runners, never on the VM.
  - The XML is **untrusted input**: parsed with `defusedxml` (or lxml with `resolve_entities=False`, no network) against XXE and entity bombs.
- **Docs vs. reality is out of scope.** The truth is what the documentation says. Prism validates against the spec, not against a real backend.
- **No score without its breakdown.** The docs score of a PR ([§7.1](#71-docs-score)) is always shown with its parts per model and level, and raw success rates of different models are never averaged: each model is compared only with its own history.
- **No LLM decides the correct answer.** References are computed deterministically from the inventory and examples.
- **No user accounts** in the MVP. The web UI is read-only. Golden-set review in the MVP is done by our team with the CLI ([§2.5](#25-golden-set-review)), not in the web UI.
- **Public repos only** in the MVP. The web UI is public and has no accounts, so the docs, answers and results of a private repo would be world-readable ([§11](#11-github-action)). Private repos are [future development](#163-future-development).

## 2. Users

The tool is for a team that **owns a software product's documentation** (library, SDK, REST API, CLI) and wants LLM agents and coding assistants to use it correctly.

### 2.1 Personas

| Persona | Who | Wants | Meets the tool in | Gets |
|---|---|---|---|---|
| **P1 · Maintainer** | developer / maintainer, owns the repo and CI | a change must not make the software harder for LLMs to use; fast, cheap runs | CI status check, PR comment | pass / fail, L3 (L4) drop vs. `main`, new findings in changed sections |
| **P2 · Docs author** | technical writer, DevRel, developer writing docs | to know **which section fails and why** | PR comment, HTML report / web UI, golden-set review ([future](#25-golden-set-review)) | worst sections first, findings, sample wrong model answers, diagnosis |
| **P3 · Team lead / product** | tech lead, product owner, platform team | quality over time and before releases; which models the docs are good enough for | web UI | docs scores of PRs, docs index across versions ([§7.1](#71-docs-score)), results per level and model, model comparison |

Both entry points are built: the **GitHub Action** (P1, P2 in PRs) and the **web UI** with results (P2, P3).

### 2.2 Use cases

| Use case | Persona | When | Scope |
|---|---|---|---|
| **UC1 · First audit** | P2, P3 | once, when adopting the tool | whole documentation, generates the golden set, larger review |
| **UC2 · PR check** | P1, P2 | every PR changing code or docs | only changed chunks and their test items, small models, fast and cheap |
| **UC3 · Model calibration** | P3 | a model under test is added or replaced | replay of the project's latest main runs with the new model; until it is calibrated, the model counts in the docs score in base mode ([§7.1](#71-docs-score)) |
| **UC4 · Model selection** | P3 | occasionally | same golden set on several models, comparison |

### 2.3 What the tool needs from the user

1. A **config file in the repo** (`notinspec.yaml`, shape is a candidate):
   ```yaml
   project: "urllib3"                 # root of every breadcrumb; default: the repo name
   docs:
     sphinx_xml: "build/xml/"         # output of `sphinx-build -b xml`, built by the user (§1.1)
     paths: ["README.md", "guides/**/*.md"]   # plain Markdown outside the Sphinx project, optional
     openapi: "api/openapi.yaml"      # optional
     changelog: "CHANGELOG.md"        # optional
     version: "2.0"
   formats: [python, curl]            # answer formats for L3
   models:
     pr: [small-model, other-model]   # UC2; the models of the docs score (§7.1), may change at any time
   budget:
     max_cost_per_pr_eur: 0.5
   thresholds:
     fail_below_score: 5              # docs score 0–100 of the PR (§7.1)
     fail_on_new_findings: [K1, K4, K7]
   ```
   The config is uploaded with the inputs. In the MVP our service ignores `models` and runs its default models under test, the three on the FIIT proxy ([§8](#8-models)); a malformed `models` is still an input error. It caps `budget` by the project's limits ([§11](#11-github-action)). The CLI takes the model from `--model`, then `models.pr`, then the provider's default.
2. For Sphinx docs: a **CI job that builds the XML** without secrets (`sphinx-build -b xml`) with **Sphinx 9.x** (the only version the MVP reads), and records its build environment in **`build-env.txt`** in the XML folder. The file is **required**: its first line is the output of `sphinx-build --version` (`sphinx-build 9.1.0`), followed by `python --version` and `pip freeze`. A missing file or another Sphinx major version is an error (exit 2). `action/README.md` has the example workflow.
3. The repo is **public** and **registered as a project** on our service ([§11](#11-github-action)). No model API key: in the MVP every LLM call runs on our service ([§8](#8-models)).
4. Nothing to review in the MVP: our team reviews the golden set ([§2.5](#25-golden-set-review)).

### 2.4 What the tool returns

| Output | For | Format |
|---|---|---|
| CI status check | P1 | pass / fail + reason |
| PR comment | P1, P2 | short summary: docs score with its breakdown, new findings, links to sections |
| HTML report / web UI | P2, P3 | worst sections first, symbol profile, sample answers, diagnosis, docs index over time |
| JSON results | integrations | machine-readable results and findings, from our API |
| golden set | P2 | in our database, shown in the web UI, exportable as files ([§10](#10-data)) |

Example PR comment (UC2):
```text
NOT-IN-SPEC · 3 changed sections · 2 models · $0.180 (120 answers reused)
✗ Docs score 2 / 100: worse than 98 % of this project's PRs (fails below 5)
  model-a  z = −2.8   L3 −0.45 · L2 −0.10 · L1 0.00 · L0 0.00
  model-b  z = −1.9   L3 −0.30 · L2 0.00 · L1 0.00 · L0 0.00
✗ L3 docs/client.md > Connecting > connect()   91 % → 64 %
  most common error: wrong arguments – timeout given in ms
✗ new finding K4: example in docs/retry.md uses removed parameter retries
✓ L3 docs/orders.md, L4 POST /orders unchanged
```

### 2.5 Golden-set review

Review is the biggest adoption risk. To keep it small:

- auto-approve items whose reference comes deterministically from high-confidence objects (spec, signature);
- send for review only low-confidence items (from claims, from changelog changes, variations without a signature) plus a random sample of the rest;
- in UC2 show only items for changed sections;
- in UC1 split the review into batches by section.

**Who reviews.** In the MVP **our team** reviews, to check that the pipeline produces correct items; nobody outside the team does. The review uses the CLI on our service (*candidate:* export the pending items to a file, import the decisions), so the web UI stays read-only and needs no accounts ([§1.1](#11-what-we-are-not-building)). Every decision is stored with the reviewer and the time ([§10](#10-data)).

**Future (not decided):** the docs owners review their own project's items in the web UI, signed in with their GitHub account, with the right to review taken from the repo's permissions (e.g. push access). See [§16.3](#163-future-development).

## 3. Architecture

```
               ┌───────────────────────── core (Python package `notinspec`) ─────────────────────────┐
 docs, spec, ─►│ chunking ─► components A–D ─► inventory ─► cross-checks ─► symbol profiles          │
 changelog     │                                    │            │                │                 │
               │                                    ▼            ▼                ▼                 │
               │                               findings ◄────────────── test items (golden set)     │
               │                                                                  │                 │
               │                        runner (models × modes) ─► evaluation (+ Prism) ─► report    │
               └────▲──────────────────▲─────────────────────▲─────────────────────────────────────┘
                    │                  │                     │
                  CLI          FastAPI service             worker
              (dev, tests)     ▲    │       │          (APScheduler)
                               │    ▼       ▼                │
 GitHub Action ────────────────┘ web UI PostgreSQL ◄─────────┘
 (uploads inputs with OIDC,     (read-only)  (everything)
  waits for the result)
```

- **All logic lives in `core`.** CLI, API, worker and Action are thin wrappers.
- **Hosted-only MVP:** every run (UC1–UC4) happens on our service. The API accepts the inputs and queues a run, the worker runs `core` on it, and **PostgreSQL on our VM holds everything**: inputs, chunks, inventory, golden set, raw LLM responses, results ([§10](#10-data)). The GitHub Action computes nothing; it uploads the inputs and waits for the result ([§11](#11-github-action)).
- The **CLI** runs the same pipeline locally with files in and JSON out, for development and tests. In the MVP it is not a supported way to run the CI check.
- A self-contained Action that runs `core` in the caller's CI with the caller's own key and no dependency on our service is [future development](#163-future-development).

## 4. Glossary

These exact terms are used in code, diagrams and text.

| Term | DB model | Meaning |
|---|---|---|
| **Chunk** | `Chunk` | one whole documentation section split by headings, or one API description (`desc` node) in API reference (no small token limit, code blocks and tables intact, oversized sections split at a soft limit). Identity = source + heading path; a content hash tells whether it changed. Has a breadcrumb. Unit for component detection, inventory, `Source`, gold context, IDs and CI diffs. |
| **NLI premise** | – | the text a claim is checked against: the chunk's breadcrumb plus the cited sentence(s) ±1 sentence within the cited prose block (for a list item, plus the sentence that introduces the list). Computed from the chunk and the citation, not stored. |
| **Recall window** | – | `<breadcrumb>:` + consecutive prose sentences of a chunk, up to a token limit, with overlap. Used only where a missed entailment is the worse error: the unsupported check of the perturbation operator ([§6.7](#67-tasks-and-operators)). Computed from the chunk, not stored. |
| **Component** | – | kind of content in a chunk: **A** formal spec, **B** API reference, **C** examples, **D** prose and changelog. One chunk can contain several. |
| **Symbol** | `Symbol` | anything callable: function, method, class, endpoint, CLI command |
| **Signature** | `Signature` | header of a symbol: parameters and return type, no body. A symbol can have several (overloads, versions). |
| **Parameter** | `Parameter` | one input of a signature: name, type, required / optional, default |
| **Constraint** | `Constraint` | rule for a parameter value: enum, range, unit, format |
| **Return type** | `ReturnType` | what a symbol returns; used by the composition operator |
| **Change** | `Change` | addition, deprecation or removal of a symbol or parameter in a version, optionally with its replacement (a rename is a deprecation or removal with a replacement). A deprecated symbol still exists and works. |
| **Source** | `Source` | where a fact comes from (chunk, source type) and with what confidence; attached to every inventory object |
| **Inventory** | – | composition of `Symbol`, `Signature`, `Parameter`, `Constraint`, `ReturnType`, `Change`, `Source` = what exists in the API |
| **API reference** | – | the part of the docs describing signatures (parameter tables, docstrings, JSDoc); component B |
| **Example** | `Example` | a code block from the docs. Identity = chunk ID + its position among the chunk's code blocks, so an edit inside the code keeps the ID, as for chunks; a content hash tells that it changed. |
| **Adapter** | – | parser + normalization for one language or format (Python, tree-sitter languages, curl, CLI) |
| **Call record** | `CallRecord` | normalized call: symbol + named arguments. Built from examples and from model answers, in the same shape. |
| **Claim** | `Claim` | atomic fact from prose or changelog with a citation, verified by NLI grounding. Type *fact* or *change*. |
| **Grounding** | – | check that a claim's chunk states it: jev's `stated` question on the NLI premise around the claim's citation, or NLI on the local fallback (premise = the NLI premise, hypothesis = claim) |
| **Cross-check** | – | comparison of two sources (K1–K7); a contradiction is a finding |
| **Operator** | – | rule that turns a call record or signature into a new reference: copy, adaptation, variation, composition, migration |
| **Reference** | `Reference` | the correct answer of a test item, computed by a program, not by an LLM |
| **Task text** | – | natural-language wording of a task, written by an LLM for an existing reference |
| **Test item** | `TestItem` | question or task at level L0–L4 + reference + metadata. Identity key: [§10](#10-data). |
| **Golden set** | – | approved and frozen set of test items, versioned in our database ([§10](#10-data)) |
| **Symbol profile** | – | which levels L0–L4 can be tested for a symbol, and the results |
| **Finding** | `Finding` | a problem in the documentation, reported to the author. One shape for every cross-check: the check (K1–K7), the kind (`contradiction`, …), the subject (symbol path or section), the evidence (each compared side with its section, chunk, text and the docs text it quotes), the NLI scores behind it, the versions it depends on, a confidence and a key. The key is built from the check, the kind and the quoted docs text (not claim IDs or wording), so a PR can tell a new finding from one its baseline already has. `notinspec.findings` |
| **PR effect** | – | how much a PR changed one model's success on the items it touched: paired change on stable items plus result against expectation on new items ([§7.1](#71-docs-score)) |
| **Calibration** | – | a model's history of PR effects on one project (replayed main runs, then every merged PR), which says what a typical PR looks like for that model. A switch per project; without it a model is scored in **base mode**, against the base alone ([§7.1](#71-docs-score)) |
| **Docs score** | – | one number 0–100 per PR: the percentile of its combined PR effect among typical PRs, over the project's models, calibrated or in base mode ([§7.1](#71-docs-score)) |
| **Docs index** | – | a chained index of the docs' success over time, 100 at the project's first scored main run; unaffected by changes of items or models ([§7.1](#71-docs-score)) |

## 5. Test levels

| Level | Tests | Source | Format | Evaluation |
|---|---|---|---|---|
| **L0 Recognition** | does this symbol / parameter exist (in version X)? | `Symbol`, `Parameter`, `Change` | yes/no, 4 options | exact match |
| **L1 Recall** | path, required parameters, defaults | `Signature`, `Parameter` | open answer | path correctness + Jaccard of parameters |
| **L2 Comprehension** | behaviour, constraints, "not in the documentation" | `Claim`; "not in the documentation" from claims changed by the perturbation operator ([§6.7](#67-tasks-and-operators)) | questions | normalization → jev grade, `correct` confirmed by NLI → LLM judge |
| **L3 Usage** | can it write the call / code that reaches the goal? | `CallRecord`, `Signature`, `Parameter`, `Constraint`, `ReturnType`, `Change` | task → code / request | call-record comparison + error category |
| **L4 Execution** *(OpenAPI only)* | the request is valid per the spec | L3 tasks for OpenAPI operations | task → HTTP request | Prism mock validates the request |

The level framework is inspired by [arXiv:2605.31478](https://arxiv.org/html/2605.31478). **The CI gate is the PR's docs score** ([§7.1](#71-docs-score)), computed from all levels with weights from data. L3 (and L4 for OpenAPI) stays the target metric ([§1](#1-what-we-are-building)).

## 6. Pipeline

### 6.1 Reading and chunking

**Readers.** Documentation generators are supported in phases. Every reader produces the same `Chunk`s, so everything after this step does not care where the docs came from.

| Phase | Input | How it is read |
|---|---|---|
| MVP | **Sphinx 9.x** project | from Sphinx's **structured output** built by the user (`sphinx-build -b xml`, i.e. the docutils doctree; never built by us, [§1.1](#11-what-we-are-not-building)), not from rendered HTML and not with our own reST/MyST parser. Sections, code blocks (`literal_block`), tables and API descriptions (`desc` nodes, input for component B) come already typed from the tree. Only Sphinx 9.x, read from the first line of `build-env.txt` ([§2.3](#23-what-the-tool-needs-from-the-user)); other versions are [future work](#163-future-development). `objects.inv` as the list of documented symbols is a *candidate*. |
| MVP | plain Markdown, llms.txt, changelog | Markdown parser |
| next iteration | formal spec (OpenAPI) | its own parser (component A); `description` texts become chunks for component D. Moved out of the MVP ([§16.1](#161-mvp)) |
| next iteration | other generators (*candidates:* MkDocs, Docusaurus, TypeDoc) | their structured output where they have one |
| future | docs websites without a supported generator | rendered HTML → Markdown (*candidates:* `trafilatura`, `markitdown`) |

**Chunks = sections.**

- A `Chunk` is **one whole section**: split **by headings**, a section runs from its heading to the next heading. **No small token limit.**
- Code blocks and tables are **never split**.
- **Soft-limit fallback:** a section over a soft limit (*candidate:* ~2,000 tokens) is split at paragraph boundaries, never inside a code block or table. The parts keep the section's breadcrumb.
- **Breadcrumb** = `project` from the config + the heading path, e.g. `urllib3 > User Guide > Using Timeouts`. The file path is not part of it; it goes to `Source`. The breadcrumb helps NLI ([§6.4](#64-prose-and-changelog--claim)).
- **Identity** = hash of source + heading path (+ part, + occurrence for repeated headings), so fixing a typo keeps the chunk and everything derived from it. A separate **content hash** tells that the chunk changed (CI diff, regenerating its test items).
- A parent section's **intro** (text between its heading and the first sub-heading) is the parent's own chunk. It is not copied into the subsections; they get their context from the breadcrumb. A heading with no text of its own gives no chunk.
- **Split sections:** the parts exist only for size. Gold context, retrieval results and `Source` always use the **whole section** (all its parts).
- Sections are the unit for **component detection, the inventory `Source`, gold context, IDs and CI diffs**.
- Output: `Chunk`.

**Sphinx XML → blocks.** The Sphinx reader turns the doctree **straight into typed blocks**; it never converts XML to Markdown and parses that again. A round trip would lose node types (a `desc_signature` would become plain text), break on prose that looks like Markdown (`*args`, a line starting with `#`), and could not express one block per parameter. The Markdown reader stays for Markdown inputs (README, llms.txt, changelogs, guides next to an OpenAPI spec).

- `source` of a Sphinx chunk is the **docname**: the XML path relative to the XML folder, without `.xml` (`reference-core`, `generated/hydra_zen.builds`).
- The chunk **text** is rendered, Markdown-like and **read-only**: `#` headings, inline code in backticks, `- ` list items, fenced code, pipe tables. It exists for display and citations, and block line ranges point into it; it is never parsed again.
- Block kinds: the Markdown ones (`heading`, `text`, `code`, `table`, `list`, `quote`) plus **`admonition`** (prose), **`signature`** (not prose) and **`field`** (prose; carries `name`, `field` and `type`, see below).
- Nodes in short:

  | Node | Block |
  |---|---|
  | `section` + `title` | `heading` (level = depth) |
  | `desc` | `heading` one level below its parent; title = `desc_name` (C/C++: of the main `desc_signature_line`, the one with the permalink), `()` added for functions, methods and decorators; any domain and object type |
  | `desc_signature` | `signature`, one per signature; the C and C++ `desc_signature_line`s inside it (a C++ template has one for `template<...>`) are transparent and joined into one line |
  | `paragraph`, `footnote`, `citation`, `centered` | `text` |
  | `line_block` (`.. line-block::`, `|` lines) | `text`, one line per `line` |
  | `versionmodified` (`deprecated`, `versionadded`, `versionchanged`, `versionremoved` directives) | `text`, which also keeps the directive's `type` and `version` as input for `Change` ([§6.3](#63-inventory)). Inside a parameter entry the `field` block keeps them. |
  | `bullet_list`, `enumerated_list`, `steps_list` (sphinx-design), `definition_list`, `glossary` | `list` (never cut) |
  | `literal_block`, `doctest_block`, `math_block`, `container.literal-block-wrapper` (caption above the code), `productionlist` (a grammar, one `name ::= rule` line per production, as Sphinx ≥ 8.2 writes it) | `code` (never cut) |
  | `table`, `autosummary_table` | `table` (never cut) |
  | `block_quote` | `quote` |
  | `note`, `warning`, `seealso`, generic `admonition`, `topic`, `sidebar`, … | `admonition` (a `topic` or `sidebar` has its title as the label) |
  | `rubric` (`Examples`, `Notes`, tab labels) | `text` in bold, **never a heading**: it does not start a section |
  | `field_list` in a `desc` | one `field` or `signature` block per entry (below) |
  | `index`, `target`, `comment`, `meta`, `substitution_definition`, toctree `compound`, `.. contents::` `topic`, `autosummary_toc`, `image`, `raw`, `graphviz`, `inheritance_diagram`, `mermaid`, `transition` (horizontal rule), `sd_icon` and `fontawesome` (sphinx-design icons), `todo_node` (notes for the authors, not claims about the library) | ignored |
  | other `container`s, `desc_content`, `hlist`, `hlistcol`, `figure` (its `caption` is `text`), `legend`, sphinx-toolbox `CollapseNode` (its summary is `text`); inline `PassthroughTextElement`, `sd_badge`, `sd_line_break` (sphinx-design), `manpage` | transparent |
  | anything else | its children or text are kept, with a warning `unknown node <tag> (Nx)` |

- Inline: `literal` and inline `math` → backticks; links and cross-references → their text, never their target; `footnote_reference` → `[label]`. Whitespace in prose collapses.
- **Order inside a section or `desc_content`:** first all its own body content in document order, then nested `desc`s, then subsections. Prose that follows a `desc` in the source therefore stays in the section's own chunk instead of being attached to the last API description.
- **Description after an empty Python `desc`** (Django's style: `.. method:: filter(*args, **kwargs)`, then its text unindented): when a `py` `desc` has an empty `desc_content` and the first content after it among its siblings is a paragraph, everything up to the next `desc` or section is that `desc`'s own content. Otherwise the symbol's section would hold only its signature (gold context without the description, version directives not about the symbol). Not for other domains, and not when a rubric or table comes first (autosummary's class pages: an empty `__init__` before the class's member tables).

**API reference (Sphinx `desc` nodes).** A page like `automodule :members:` is one heading for a whole module, so heading-based chunks would be huge and the soft limit would cut them at random paragraphs. Instead:

- **Each `desc` node** (function, class, method, attribute) is its own chunk, with the symbol in the breadcrumb: `urllib3 > API Reference > Retry > sleep()`. A nested `desc` (method in a class) is a chunk of its own; the class chunk keeps only the class's own text.
- Node rules inside a `desc` (the same for reST `:param:`, Google and NumPy docstrings, because Sphinx produces the same node types; we never parse docstring styles ourselves):

  | Node | Rule |
  |---|---|
  | `desc_signature` | not prose → component B |
  | `desc_content` → `paragraph`, `note` / `warning`, `versionmodified` | prose, as in a normal section |
  | `desc_content` → `literal_block`, `doctest_block` | code → component C |
  | `field_list` → one parameter / `Raises` / `Returns` entry | **its own prose block** (`field`); its NLI premise adds the parameter name to the breadcrumb (`urllib3 > API Reference > Retry > total`) |
  | `field_list` → `Return type`, types in parentheses | not prose → component B |

- The reader normalizes the three XML shapes of a field entry into one block (kind, name, type, text):

  | Shape | From | XML |
  |---|---|---|
  | A | reST or napoleon, several params | `field_body > bullet_list > list_item > paragraph`: `literal_strong` name, `literal_emphasis` type, ` – ` (en dash), text |
  | B | reST or napoleon, one param | `field_body > paragraph`, no `bullet_list` |
  | C | numpydoc | `field_body > definition_list > item`: `term` = name, `classifier` = type, `definition` = text |

  All text after the dash (A, B) or in the `definition` (C) is one block; nested paragraphs are joined with a blank line. A `Returns` entry has no name (in C, a term without a classifier is the type). The entry is rendered as ``- `name` (type) – text``. Each group of entries starts with a **label line** (`**Parameters:**`, `**Raises:**`): a `text` block that the chunker keeps in the same part as the first entry after it, so a split never leaves a label alone at the end of a part.
- Field names map to the block's `field`: Parameters, Keyword Arguments, Other Parameters, Arguments (JavaScript) → `param`; Attributes, Variables (`:ivar:`, `:var:`, `:cvar:`) → `attribute` (not parameters: the inventory and K2 skip them); Returns, Yields, Return values (C++ `:retval:`) → `returns`; Raises, Warns, Throws (C++, JavaScript) → `raises` (all `field` blocks, prose); Return type → `return-type`, Type → `type` and Default (`.. confval::`) → `default` (`signature` blocks, not prose). Any other field name is a `field` block with the lower-case name and a warning.
- **Google style without napoleon** stays a `definition_list` (`Args:` term, all parameters in one paragraph) and is read as plain prose: the text is kept, only the per-parameter split is lost. We do not inject napoleon into the user's `conf.py`: it changes the docs vs. what the project publishes.

**Determinism of Sphinx input.** Autodoc output depends on the Sphinx version, its extensions and the installed library, so the same docs commit can build to different XML.

- The reader's input is the **built XML**: its hash (every `*.xml` in the folder and `build-env.txt`, sorted by path) is the input snapshot hash ([§10](#10-data)). Other build output (`_static/` scripts and CSS) is not documentation and is neither read nor hashed. Same XML + reader version ⇒ same chunks and IDs; the Sphinx version and the reader version are stored with every run (`ingestion.json`: `sphinx`).
- The XML contains the absolute path of the build's checkout in `source="…"` attributes (on `document`, and on `literal_block` from `literalinclude`), so the same docs built in another folder would hash differently. Before hashing, the reader strips the source-folder prefix from every `source=` value (a path outside the source folder keeps only its file name, with a warning). This is done on the file text, so the hash never depends on XML re-serialization. Verified on the three example libraries: two builds from different checkout paths differ only in these paths.
- The **build environment** (`build-env.txt`, [§2.3](#23-what-the-tool-needs-from-the-user)) is stored with every run, so a change in chunks can be traced to a change in the environment.
- The reader takes the text of links, never their targets, so intersphinx (which fetches `objects.inv` from the network at build time) does not change the chunk text.

**Prose and NLI premises.** NLI never sees a whole section: the model accepts only a few hundred tokens, and a long premise dilutes negations and numbers.

- **Prose** = paragraphs, list items and admonitions (notes, warnings), including those inside API descriptions (`desc_content`, parameter entries; see the table above). Inline code inside them counts as prose text. Code blocks, tables, signatures and types are not prose.
- The **NLI premise** for a claim is `<breadcrumb>:` followed by the cited sentence(s) ±1 sentence, **within the cited prose block**. For a list item, the sentence that introduces the list (the last sentence of the paragraph before it, ending with ":") is put in front.
- The premise is computed deterministically from the chunk and the citation, so it needs no storage of its own. Use in grounding: [§6.4](#64-prose-and-changelog--claim).
- Evidence: `experiments/nli/FINDINGS.md` (runs 004–007, human-labelled sample). On a human-labelled sample, a 400-token window instead of this premise kept nearly twice as many wrong claims (22 vs 12 of 88) and claims from other sections (38 vs 23 of 259).

### 6.2 Components and techniques

A component detector finds **all** components present in each chunk (file extension, code-block language, Sphinx node types, Markdown structure). Each goes its own way in parallel; there is no either/or.

| Component | What | Technique | Output |
|---|---|---|---|
| **A · Formal spec** | OpenAPI, GraphQL schema, `.proto`, JSON Schema | spec parser (YAML/JSON, `graphql-core`, protobuf), deterministic. `description` texts go to D. For OpenAPI a Prism mock is also started. | `Symbol`, `Signature`, `Parameter`, `Constraint`, `ReturnType`, `Change` (`deprecated`) |
| **B · API reference** | signatures, parameter tables, docstrings, JSDoc, Sphinx API descriptions (`py:function`, autodoc) | Sphinx `desc` nodes, signature parser (`ast` / tree-sitter) and table parser, deterministic | `Symbol`, `Signature`, `Parameter`, `Constraint`, `ReturnType`; `Change` from Sphinx version directives ([§6.3](#63-inventory)) |
| **C · Examples** | code blocks in any language or format | `Example` → language adapter → normalization using the inventory (variable → class, positional argument → `Parameter`). Invalid code is dropped (`Finding`). | `Example`, `CallRecord`; into the inventory only missing `Symbol` and `Parameter` |
| **D · Prose and changelog** | guides, concepts, changelog, spec `description` | claim extractor (LLM) → grounding (NLI) → K5a, K5b (NLI) | `Claim`; a *change* claim yields a `Change` |

Nothing is extracted from prose directly by an LLM without NLI grounding: everything from prose goes through `Claim`.

Adapters for component C:

| Language / format | Parser | Note |
|---|---|---|
| Python | `ast` | variable type by heuristics from assignments and imports |
| JS, TS, PHP, Ruby | tree-sitter | JS: options object = named arguments |
| Java, C#, Go | tree-sitter | type from declaration, overloads by argument count and types, builder, functional options |
| curl / HTTP | `shlex` + `json` | path → template `/orders/{id}`, query vs. body vs. headers |
| CLI | `shlex` | flag alias mapping |
| YAML / JSON config | `yaml` / `json` | keys and values |

MVP adapter: **Python `ast`**. curl comes with OpenAPI in the next iteration ([§16.2](#162-next-iteration)).

### 6.3 Inventory

```
Symbol
 ├─ 1:n  Signature
 │        ├─ 1:n  Parameter
 │        │        └─ 1:n  Constraint
 │        └─ 1:1  ReturnType
 └─ 1:n  Change
Alias   – another import path of a Symbol, from cross-reference titles
Source  – attached to every object above
```

| Written by | Objects | `Source` |
|---|---|---|
| A · spec parser | `Symbol`, `Signature`, `Parameter`, `Constraint`, `ReturnType`, `Change` | spec, high confidence |
| B · signature and table parser | `Symbol`, `Signature`, `Parameter`, `Constraint`, `ReturnType`; `Change` from version directives (below) | signature, high confidence |
| C · example normalization | `Symbol`, `Parameter`, only if not yet in the inventory | example, medium confidence |
| D · *change* claim | `Change` | changelog, low confidence → review by our team ([§2.5](#25-golden-set-review)) |
| B · Sphinx cross-reference titles | `Alias` | xref, high confidence |

- **Merge:** objects of the same symbol from several sources are merged with priority **spec > signature > example > changelog**. A disagreement between sources is a `Finding`.
- **Symbol names from Sphinx** (component B): a signature name that is not dotted Python identifiers gives no symbol, with a warning. Sphinx keeps the whole text as the name of a signature it cannot parse (Django `.. attribute:: kind = 'day'`, `.. method:: has_perm(perm, obj=None):`), and such text is no import path. In the corpus (`core/examples/sphinx/CORPUS.md`): 25 names in Django, 3 in trio and python-telegram-bot. Recovering the real ones is open ([§18](#18-open-items)).
- **`Constraint` from Sphinx** (component B, deterministic, `notinspec.inventory.constraints`): a `Literal[...]` annotation gives an enum; a parameter entry gives constraints only in a few fixed shapes. Enum: numpydoc's type `{'C', 'F'}` / `str in {…}`, or text "One of …", "…, one of …", "must be one of …", "either … or …", "Supported values / options: …", and only when every value is a Python literal (`PRIVATE` or `{sum, min, max}` give none). Range: "Must be (a) positive / non-negative …", "A non-negative integer …", "Must be greater than zero / at least 2", "Must be between 1 and 360", "must be in the interval [0, 1]"; only "must", only about the parameter itself, and only when the rule ends the sentence ("Must be a positive integer or None" gives none). Unit: "(in seconds)", "in bytes" in the first two sentences, "Number of seconds …", "How many seconds …"; a fixed list of units. Precision before recall: a wrong constraint is a false K2 contradiction and a wrong L3 value. Coverage is low: of the parameter entries, urllib3 gets 8 units (`Timeout(connect)`, `Retry(backoff_max)`, …) and no enum or range, trio 6 units and 2 ranges, hydra-zen none, networkx 19 enums, 4 ranges and 3 units of 2 821 entries. `format`, rules between parameters, lengths and ranges with a name as bound are not read ([§18](#18-open-items)).

**`Change`:**

- **Kind = the status of the name** the `Change` is about: `added`, `deprecated` or `removed`. A `deprecated` symbol or parameter still exists and works. For example, `format_header_param()` in urllib3 2.x is deprecated, so the L0 question "does it exist in 2.0?" has the answer yes.
- **Attributes** (optional): `replacement` (the symbol or parameter to use instead) and `removal_planned` (a version).
- **A rename is not a kind.** It is a `Change` of the **old name** with the new name as `replacement`:
  - if the old name keeps working (an alias), the kind is `deprecated`;
  - otherwise it is `removed`.
  
  Code decides between the two, not the extractor: `deprecated` if the old name is still in the inventory of that version, otherwise `removed` (what the docs do not describe does not exist for us, [§1.1](#11-what-we-are-not-building)). "Renamed from A and B" on the new symbol therefore gives one `Change` per old name, keyed by the old name.
- **Key:** symbol + parameter (if any) + kind + version, where the symbol and parameter are always the old name. The version is taken from the directive, or from the changelog heading it is under (`2.0.0 (2023-04-26)` → `2.0.0`), and compared as a PEP 440 `Version` (`2.0 == 2.0.0`).
- **Merge:** objects with the same key from several sources merge into one `Change` with several `Source`s. In urllib3 2.0.0, `format_header_param` is mentioned three times: its `deprecated` directive ("Renamed to `format_multipart_header_param()`"), the `versionchanged` on the new name ("Renamed from `format_header_param_html5` and `format_header_param`") and the changelog ("Deprecated … in favor of …"). All three have the key (`format_header_param`, `deprecated`, 2.0.0) and become one `Change`.
- **Review of a *change* claim** (D, [§2.5](#25-golden-set-review)):
  - If its key matches a `Change` from a version directive, the **key** needs no review: the directive confirms that the change exists. It does not confirm the attributes the LLM extracted.
  - `replacement` is accepted without review only if code finds it in the inventory **and** in the claim's citation. Otherwise it goes to review, because it feeds the references of the migration operator ([§6.7](#67-tasks-and-operators)).
  - Other attributes (`removal_planned`) and claims that match no directive go to review.
- Under the same key, attributes that disagree are a `Finding`. A real case is urllib3 2.x: its API reference says `RequestField`'s `header_formatter` "will be removed in urllib3 v3.0", while the changelog says "in urllib3 v2.1.0". Both sides are claims: on the class this deprecation is a `versionchanged`, which gives no `Change` by itself (below).
- **From Sphinx version directives** (component B, deterministic). For `deprecated`, `versionadded` and `versionremoved`, code reads:
  - the kind (`deprecated` / `added` / `removed`) and the version;
  - the symbol: the enclosing `desc`;
  - the parameter: the parameter entry the directive sits in. numpydoc puts it there (e.g. hydra-zen's `builds(frozen=…)`). Otherwise there is no parameter.
- **What a version directive does not give:**
  - Anything said only in the directive's text: the replacement or rename target ("Renamed to `format_multipart_header_param()`"), a parameter named only in prose (urllib3's `header_formatter` sits on the class) and the planned removal version. These come only through a *change* claim (D).
  - **`versionchanged` gives no `Change`.** It is free text about any kind of change: of its three uses in urllib3, one is a deprecation, one a rename and one a change in behaviour. Its text goes to claims (D) like any prose.
- Verified on the three example libraries: urllib3 has 3 `deprecated` and 3 `versionchanged`, hydra-zen has 6 `deprecated` (5 on parameters), trio has none. The big urllib3 changes (`Retry(method_whitelist=…)` → `allowed_methods`, removed in 2.0) are only in the changelog, so D is needed anyway.
- **`Alias`** (#87): Sphinx autodoc titles every cross-reference with the object's own module, so the docs name `urllib3.util.retry.Retry` for `urllib3.util.Retry`, which is documented under `urllib3.util`. The reader keeps such titles with their target (`Block.xrefs`); the builder keeps one as an `Alias` only when the target is a symbol, the path is of the symbol's own top-level package (`ssl.SSLContext` titles a link to `urllib3.util.SSLContext`) and no module on it is private (`urllib3._base_connection`, all 11 of python-telegram-bot). The Python adapter resolves such an import to the symbol with a `documented-alias` issue, not `wrong-module`; L3 does not count it ([§6.10](#610-evaluation)), and K1 reports nothing for it. On urllib3, trio, hydra-zen and the built corpus (`core/examples/sphinx/CORPUS.md`): urllib3 7 aliases, networkx 2, pydicom 2, trio and python-telegram-bot none (only private modules), the other 8 none. Aliases are rebuilt from the stored chunks and not stored in their own table yet ([§18](#18-open-items)).
- **`Symbol.bases`** (#88): a class's direct bases from autodoc's English `Bases:` line (`show-inheritance`), in documented order: a cross-reference gives its target (`urllib3.HTTPConnectionPool`, `object`, `enum.IntEnum`), plain text the name as written (`RequestMethods`). The Python adapter looks a member up on the class, then through the documented bases in MRO order, so `HTTPSConnectionPool(…).urlopen(…)` is `HTTPConnectionPool.urlopen`. A member found nowhere may still come from an undocumented base; the adapter names that base only when another documented class with the same base documents a member of that name (`HTTPConnectionPool.request`: `PoolManager` shares `RequestMethods` and documents `request`), and only for a base of the docs' own package: a path of its packages or a bare name that is no builtin or common standard-library class (`RequestMethods`, not `Exception`, `Enum` or `enum.IntEnum`), so `SomeError().foo()` stays hallucinated when another exception documents `foo`. Such a call is no hallucination in L3 and no unknown symbol for K1. The price: `PoolManager(…).close()` (no such method) is not counted either, because `HTTPConnectionPool` documents `close`; and a base of another package that the docs do not link through intersphinx (pydantic's `BaseModel`) is written bare like `RequestMethods`, so it counts as the docs' own. Classes with bases: urllib3 59, python-telegram-bot 496, myst 43, trio 16, autoapi 10; inherited example calls found: urllib3 6, python-telegram-bot 3. Like aliases, bases are rebuilt from the stored chunks (`Block.bases`), not stored in the `symbol` table.
- **Outside the inventory:** `Chunk`, `Example`, `CallRecord`, `Claim`, `Finding`, `TestItem`, `Reference`. The composition graph is built from `ReturnType` and the data flow in call records.

### 6.4 Prose and changelog → `Claim`

1. **Claim extractor** (LLM; 2 extractors with different models or prompts, [§8](#8-models)): reads the **whole chunk** (section) and returns atomic, self-contained claims, each with a **citation** (exact quoted span from the chunk). Type *fact* or *change*; every claim from a changelog or release notes is *change* and names its version. Only facts about the documented software count: not about the docs, tests, CI or releasing, and never about a name only an example defines; the type in a parameter entry's parentheses is not a claim (the inventory has it), a default there is (prompt v2, `notinspec.claims.prompt`). A chunk without prose is not sent. Several chunks of one page go in **one request**, up to 2 000 chunk tokens and 4 chunks (larger requests lost claims, run 011), each still read whole as its own section with an ID; a chunk of 2 000 tokens or more goes alone. The answer lists every section, so a chunk left out fails instead of counting as "no claims"; a request that fails as a whole, or leaves a chunk out or empty, is asked again chunk by chunk (a stored answer is reused, so an empty one is stored only when the chunk was asked alone). A page's chunks are batched in docs order, so the same chunks make the same requests. The two extractors run at the same time, NLI grounds claims while they arrive, and an optional fixed **sample of chunks** (`sample_chunks`, ranked by the hash of the chunk ID) keeps a run with a time limit (live demo) within it. The claims of a chunk are stored per chunk and reused while its text, breadcrumb, extractor model, prompt version and reasoning effort stay the same (`notinspec.claims`); the other chunks of the request are not part of that key. Deterministic citation check on normalized text (whitespace collapsed, Markdown markup and backticks removed, typographic quotes → plain quotes, en and em dashes, hyphen variants and the minus sign → `-`, control characters → `'`). Only if the exact citation is not found in prose: a list marker after a colon is dropped (a field list quoted on one line), a citation with `...` matches when its parts, each of at least two words, appear in order inside one prose unit, a paragraph or one list item (`notinspec.grounding`, `GROUNDING_VERSION` 2, #42), and a list's lead-in sentence quoted together with one item of that list matches (one claim per item; `GROUNDING_VERSION` 4, #64):
   - citation not found in the chunk → drop the claim;
   - citation found only outside prose (code block, table, signature or type) → `not_checkable`, dropped. Facts in code and signatures are covered by components B and C.
2. **Grounding:** jev ([§8](#8-models)) gets the state `{project, docs_section, docs_excerpt, claim}`: the breadcrumb, the **NLI premise** around the citation ([§6.1](#61-reading-and-chunking)) without it, and the claim. It answers one `noul` question, `stated`, whose true/false criteria are our annotation guideline (a faithful paraphrase counts; a fact only in code, a generalisation, or a dropped qualifier, number or unit does not). `stated ≥ 0.7` → keep, else drop (status `nli_neutral`). On the 223 human pairs it keeps 86 of 94 correct claims and 8 of 129 wrong ones, against 87 and 35 for DeBERTa wanli (`experiments/nli` runs 012, 016; [JEV_MIGRATION.md](JEV_MIGRATION.md)). On the local fallback (`NLI_PROVIDER=local`): premise = the NLI premise, hypothesis = claim, decision by argmax; `entailment` → keep, `neutral` / `contradiction` → drop. A citation found more than once in the prose (a docstring repeats sentences across parameter entries) has one premise per match: the entries of a parameter the claim names come first, and among the rest a premise that entails the claim (jev: is stated) wins over one that does not, then the highest entailment (jev: `stated`). Then the **identifier check** ([§18](#18-open-items)): a claim NLI keeps is still dropped (`id_missing`) if its section never names one of its identifiers, numbers or versions. It runs on every claim with a premise, so both checks can be measured on their own. Dropped claims are recorded but **not reused as test material automatically**: NLI also drops some true claims. "Not in the documentation" questions come from the perturbation operator instead ([§6.7](#67-tasks-and-operators)).
3. **K5a · claim vs. claim within a chunk:** the kept claims of different extractors in one chunk, NLI in both directions (premise = one claim), decision by argmax, then the table below. A whole section can yield 60 claims per extractor (3 600 pairs), so K5a compares only claims whose NLI premises overlap. On run 009 (`experiments/nli/runs/009-fiit-urllib3-demo`, 853 kept claims) that is 1 385 of 6 835 pairs, and it misses 8 of 135 duplicates. K5b needs embeddings instead; K5a may move to them when they exist. In code: `notinspec.crosscheck.check_claims_within_chunks`. The hosted run runs it on its claims sample with the run's NLI model (jev, scores reused across runs), and L2 skips the claims it does not keep ([§6.5](#65-cross-checks-k1k7), #160). It was left out of the demo plan while NLI was local and too slow for the slot ([docs/plans/live-demo-2026-12-09.md](plans/live-demo-2026-12-09.md), point 7).
   - Duplicates group transitively, and so does a cycle of one-way entailments (equivalent claims). The group keeps the claim of the first extractor (then the earliest one); the others are `merged` into it and the kept claim records which extractors confirmed it.
   - A claim that another claim entails one way only is `covered` by the more specific one. The top of every such chain is kept, so no fact is lost.
   - A claim in a contradiction is `contradicted`. Contradiction pairs that share a claim, are duplicates of each other or quote the same text are one `Finding`.
   - Only `kept` claims become test material. On run 009, 462 of 853 kept claims stay `kept` (81 of them from gemma; 99 confirmed by both extractors), 245 are `covered`, 109 `merged` and 37 `contradicted`, in 10 findings.
4. **K5b · claim vs. claim across chunks:** embedding prefilter so not all pairs are compared, then NLI in both directions.

| A ⇒ B | B ⇒ A | Relation | Action |
|---|---|---|---|
| entailment | entailment | duplicate | merge into one claim |
| neutral | entailment | B is more specific | keep B |
| neutral | neutral | different claims | keep both |
| contradiction | contradiction | contradiction | `Finding` (confidence low), no tasks from these claims |

5. A *change* claim yields a `Change` (low confidence → review by our team, [§2.5](#25-golden-set-review)). If it matches a `Change` from a version directive, only its key skips the review; its attributes are checked as described in [§6.3](#63-inventory).

NLI = a model classifying (premise, hypothesis) → entailment / contradiction / neutral. **Since 2026-12-03 it is jev** ([§8](#8-models), [JEV_MIGRATION.md](JEV_MIGRATION.md)), the local cross-encoder is the fallback (`NLI_PROVIDER=jev|local`, default `jev`; the code never switches on its own, and a run records which it used).

- **jev:** `jev-openrouter` on the FIIT proxy's `/v1/systemone`. Grounding asks `stated` (above); K2, K5a, the L2 self-check and the unsupported check ask one 3-way `choice` on `Premise: … Hypothesis: …` (run 012's V0), decided by argmax; L2 evaluation asks its own grading question ([§6.10](#610-evaluation)). ~18 pairs/s at 8 parallel requests, about 0.025 $ per 1 000 claims. Not deterministic (1–2 % of decisions change on a repeat) and not pinned (the alias may move), so the model that answered is recorded with every decision. A rerun reuses the stored scores (below), so it asks jev only for pairs no earlier run scored; the key has the requested alias, not the model that answered, so a moved alias does not ask again. A request that fails is an error of the run, never a `neutral`.
- **Local fallback:**
  - **Model:** `MoritzLaurer/DeBERTa-v3-large-mnli-fever-anli-ling-wanli` (~0.3–0.6 s per claim on CPU, measured on two PCs; ~1.1 s on our VM: 0.88 pairs/s in the worker limited to 3 CPU, 1.1 pairs/s on all 4 vCPU, batch 8, peak ~3.1 GB RAM in the worker). It was chosen in `experiments/nli`. `notinspec.nli` runs it at a **pinned revision**, always in fp32 (the checkpoint is fp16, ~9× slower on CPU with the same decisions), in batches sorted by length. An input over 512 tokens is cut from the premise, never the claim, and the cut is recorded with the decision. The earlier candidate `cross-encoder/nli-deberta-v3-base` with 400-token windows kept only 60 % of correct claims, failing on list-heavy sections. A multilingual XNLI model for non-English docs remains a *candidate*.
- **Premise:** for grounding it is the NLI premise; for K5 it is a claim. It is never a whole chunk (run 016: for jev the whole section is about as good, see [§18](#18-open-items)).
- **Recorded with every decision:** the NLI model and its revision (for jev, the model that answered), the premise rule, the decision rule (`argmax` or `stated>=0.7`), whether the premise was cut, and the versions of the grounding rules, the sentence splitter and the chunker, so a decision can be reproduced.
- **Scores are reused across runs** (`notinspec.nli.cache`, table `nli_score`): a pair is scored once per premise, hypothesis, model, `score_version` (the local model: pinned revision and token limit; jev: the question's wording) and decision rule, for grounding, K2, the L2 self-check and L2 evaluation alike. A model without a `score_version` is not cached. Only returned scores are stored, never a failure, a slice of 64 pairs at a time, so a failure keeps the slices before it; a stored score keeps the model that answered it and the hash of its request, the link to the raw response in `llm_call` (jev; NULL for the local model). A reused score costs no jev budget. The deterministic checks around NLI (citation, premise choice, identifiers) run every time. The CLI keeps the scores in `nli-store.jsonl` next to `claims-store.jsonl`.
- **In code:** `notinspec.claims.run_claims`, and `notinspec claims run` in the CLI. Every claim gets a status: `kept`, `citation_not_found`, `not_checkable`, `nli_neutral`, `nli_contradiction` or `id_missing`. With jev grounding `nli_contradiction` does not occur (`stated` has no contradiction); only the local fallback gives it. The CLI writes `claims.json` (every claim, dropped ones too, with premise, scores and missing identifiers), `claims.html` for reading by eye, and appends every LLM call to `llm-calls.jsonl`.
- **Sample (live demo):** a hosted run asks claims for a fixed sample of 80 prose chunks (`notinspec.claims.sample_chunks`, [§18](#18-open-items)). A PR run with a baseline ([§7](#7-ci-behaviour-and-repeated-runs)) also asks every chunk of the sections it changed (`section_diff.changed_chunk_ids`), so each section its comment lists has claims; claims.json records the sample size (`sample_chunks`) and how many chunks the changes added (`sample_changed`, `null` without a baseline). The CLI's `--sample-chunks` has no baseline and takes the plain sample.
- **Watch:** NLI does not reliably check exact identifiers, numbers, versions or tense.

### 6.5 Cross-checks K1–K7

| Check | Between | Question | Technique |
|---|---|---|---|
| **K1** | `CallRecord` ↔ `Signature` | does the call in the example match the signature (existing parameters, argument count; types later, [§18](#18-open-items))? | deterministic |
| **K2** | `Claim` ↔ `Signature` / `Constraint`; annotation ↔ documented type | does a claim contradict the signature (other default, type, range)? Does the annotation disagree with the type the docs text states? | NLI either direction; deterministic |
| **K3** | SDK `CallRecord` ↔ REST `CallRecord` | does the SDK example match the same OpenAPI operation? | deterministic |
| **K4** | `CallRecord` ↔ `Change` | does the example use a removed symbol / parameter? (A replaced name that still works is deprecated: [§18](#18-open-items)) | deterministic |
| **K5** | `Claim` ↔ `Claim` | duplicates and contradictions within a chunk (K5a) and across chunks (K5b) | NLI both directions |
| **K6** | format ↔ format | does the model manage the task in one format (REST) but not another (SDK)? | comparing model results |
| **K7** | curl `Example` ↔ OpenAPI | is the request from the example valid per the spec? | Prism validation |

Every contradiction is a `Finding`. A deterministic check (K1, K4, K7) gives `high` confidence, except K4 on a `Change` known only from a *change* claim, which is `low` until reviewed ([§6.3](#63-inventory)); K2's type check gives `medium`, because it reads hand-written type text by heuristics. An NLI check (K2, K5) gives `low`: such findings go to review by our team ([§2.5](#25-golden-set-review)) and are not reported to the author or used to fail CI until then. On run 009, NLI labelled 264 of 6 835 claim pairs a contradiction in at least one direction and 34 in both. One reader went through all 34 and about 60 of the one-way ones (not labels), and none was a contradiction in the docs: they were items of one list ("targets CPython 3.10+" vs "targets PyPy v7.3.20+") or before and after ("Previously … a PoolManager" vs "added a top-level function"). The only real error among them was an extraction error, one way (gemma's "compatible with CPython 3.11", which the docs say of PyPy). So K5 needs a contradiction in both directions.

**Where they run.** The hosted run runs K1, K4, K2 (both parts) and K5a once, after the claims and before the items (`notinspec.pipeline.cross_check`, called by `notinspec.db.hosted_evaluation`), and stores the findings in `finding`, once per key (a resumed run adds none twice). K1 and K4 run on the examples' call records with their defaults: the inventory's changes (version directives) and no docs version; change claims would add only `low` K4 findings. A check that raises is logged and left out; the other checks, L2 and the run go on (without K5a's result, L2 takes every kept claim). `notinspec run` does not run them yet.

**K2** (`notinspec.crosscheck.check_claims_against_signatures`, `check_documented_types`):

- **Facts.** Each fact of a signature is one sentence, the NLI premise: "The default value of the total parameter of Retry is 10.", "The conn parameter of is_connection_dropped() has type BaseHTTPConnection.", "Retry.increment() returns Retry." (`Self` → the class), the type of an attribute or property, and enum / range / unit / format constraints. A unit is "The unit of the connect parameter of Timeout is seconds.": as "… is given in seconds." it contradicted "… accepts an int, float, or None" on run 009 (3 false contradictions of 30 pairs, none with the new sentence). Three kinds of fact are left out because on run 009 they gave only false contradictions:
  - a default of `None` or `...`, or one that is not a literal (`_TYPE_DEFAULT.token`): `None` means "computed inside", so "defaults to `ssl.CERT_REQUIRED`" in the prose is no contradiction;
  - "is required";
  - a value that differs between overloads.

  Facts come only from the signatures of the claim's own section, and a fact that section's signature block disagrees with is left out (the inventory merges every section that documents a path).
- **Prefilter.** A claim is compared only with the facts of the symbol whose API description holds the claim's section. It is compared with a parameter's facts only when it names the parameter (a plain word such as `read` only in backticks, next to "parameter" / "argument", or as `name=`), with the return type when it says "return", and with an attribute's type always. Guide claims are not compared yet: they name symbols by short, ambiguous names (`request()` is three symbols).
- **Decision.** NLI (jev, run 012's V0) runs in both directions, decided by argmax. A contradiction in **either** direction gives a `Finding` (confidence `low`), and its claims are listed as contradicted. A claim that names a narrower or different class for a parameter than its signature ("is a `HTTPConnection` object" vs `BaseHTTPConnection`) is its own finding, found by code: jev reads it as type logic, not a contradiction (`experiments/nli` runs 013–014). On three projects jev with that check flags 8 true pairs and 24 false ones, DeBERTa wanli 6 and 112. Unlike K5, one direction is enough: the one error in the docs K2 finds on run 009 (`is_connection_dropped()`: the prose says `HTTPConnection`, the parameter entry `BaseHTTPConnection`) is a contradiction only from claim to fact, for both extractors. Claims that contradict facts with the same quoted signature text (the default and the type of `blocksize: int = 16384`) and quote the same or overlapping text are one finding.
- **Run 009** (`experiments/nli/runs/009-fiit-urllib3-demo`): 659 facts in 43 API descriptions; 432 pairs with 335 of the 853 kept claims; 14 contradiction pairs (5 in both directions) in 9 findings. One reader checked the 9 (not labels):
  - true: `is_connection_dropped()`, and `connect_timeout` ("can be a positive integer" vs `float | _TYPE_DEFAULT | None`);
  - borderline: `Retry`'s `history (tuple)` vs "each list item";
  - false (6): "returns the elapsed time in seconds" vs `float`, "kept percent-encoded" vs `str | None`, and the like.
- **Annotation vs. documented type** (deterministic, confidence `medium`, kind `type-mismatch`). Within one API description, each symbol's annotation is compared with the type its `Parameters` entry or `Return type` line states, as sets of outer type names. Module prefixes, type arguments (`dict` / `dict[str, str]` / `dict of str`), `|` / commas / "or", `Optional`, `Literal` values and numpydoc's `{'r', 'w'}`, old typing aliases (`List`), the union of overloads and, with numpydoc's "optional", `None` don't count as a difference. Text that is not a type name (`file-like object`) is not compared, and one symbol of a description that agrees is enough. On all of urllib3 there are 30 such comparisons and 2 findings, both true: `Timeout.read_timeout` (`float | None` vs "int, float or None") and `Timeout.connect_timeout`. Their `Return type` text never becomes a claim, so NLI alone cannot find them.

**K1** (`notinspec.crosscheck.check_calls_against_signatures`, deterministic, confidence `high`). Input: the call records of the docs examples (`notinspec.examples.example_call_records`), the chunks and the inventory. The Python adapter binds each call to the documented signature ([§6.2](#62-components-and-techniques)); K1 turns the issues that mean "this call fails with the signature the docs show" into one finding per call and kind: `unknown-parameter` (a keyword with no parameter and no `**kwargs`), `too-many-positional`, `multiple-values` (one parameter positionally and by keyword) and `missing-required`. Evidence: the call as the example writes it, and the rendered signature.

- **Not reported**, because on urllib3, trio, hydra-zen and the corpus (`core/examples/sphinx/CORPUS.md`) none of them was an error in the docs: `wrong-module` (networkx's `nx.community.louvain_communities` is a re-export; 15 of 15, and 1 of 1 in MyST-Parser: an example that writes an import path documents it, and only running the code could tell it wrong), `not-callable` (networkx's `G.edges(data=True)` calls a property whose value is callable; 17 of 17), `unpacked` and `documented-alias`, and calls of names the inventory lacks (urllib3: 5, 4 of them members inherited from a base the docs do not document, #88, and `urllib3.HTTPHeaderDict`, which its API reference does not document).
- **Skipped, old or wrong code on purpose:** examples on a history page: under a version heading (`2.0.0 (2023-04-26)`, `v1.2`, `Release 7.3.0 (released …)`, `Version 2.0`, `1.0.0 - 2024-01-01`, `[1.0.0] - …`) or on a page whose title names a changelog, changes, history, release notes, what's new, a migration guide, upgrading, porting or deprecations (Django's "Porting your apps from Django 0.96 to 1.0", SQLAlchemy's "What's New in SQLAlchemy 1.0?", pytest's "Deprecations and Removals"; not Django's "Migrations", which are database migrations); a `>>>` statement whose output is a `Traceback` (the adapter drops output lines; `adapters.python.failing_lines` gives them).
- **Skipped, the call or the signature is not what it seems:** a signature line with fewer parameters than its `Parameters` entries (written without parentheses, `.. py:function:: foo`, or a C / Cython function autodoc cannot read, shows `()`; hydra-zen's `zen(func, /, pre_call, ZenWrapper)` leaves out 5 of its 8 entries, all 74 of its issues); a symbol with a signature the reader could not split into parameters, a name that is not an identifier (SQLAlchemy's `checkfirst: Union[bool, CheckFirst]=<CheckFirst.ALL: 62>` gives `CheckFirst]`, pytest's `warns` has such an overload, Django's `register(*tags)(function)`); a class signature that lists base classes (Django's `Atom1Feed(SyndicationFeed)`: every parameter a documented class, no defaults); a call with a `wrong-module` issue, because another symbol of that name may be meant (Django's `messages.debug` bound to `context_processors.debug`); a bare name the example never imports (`name` resolution) outside the page that describes the symbol (Django's coding style page calls a placeholder `get_user()`), and a builtin's name anywhere (`set()` is not Django's `cache.set`); a method called through its documented class, whose first argument is the instance (click's `click.Group.get_command(self, ctx, matches[0])`); a signature without parameters whose description names another documented symbol of the same name, an alias written without a parameter list (attrs' `.. function:: attr.fields_dict` with "Same as `attrs.fields_dict`" shows `attr.fields_dict()`). Skipping is better than a lower confidence here, so true findings stay `high`.
- **Skipped issues:** an issue the symbol's `Parameters` entries explain (an unknown keyword an entry names, a missing parameter whose entry says `optional` or gives a default); a keyword whose removal K4 reports.
- **Types** of arguments are not compared yet ([§18](#18-open-items)).
- **Verified** (2026-12-06, review of #163) on urllib3 (116 calls; 122 since #151 binds inherited members), trio (224), hydra-zen (379), the 6 corpus projects with Python calls (1 333) and corpus 2 (Django 2 325, SQLAlchemy 1 546, pytest 275, MyST-NB 1): 52 findings before the skips above, 8 after, all read by eye. True (3): the Sphinx docs show `prefixed_warnings()` without parameters and call it `prefixed_warnings("prefix:")`; Django's `JsonResponse(status=200)` leaves out the required `data`; Django's `RawSQL("…")  # unsafe!` leaves out `params` (an example of what not to do, but it fails for another reason than the one it shows). False (5): the signature line leaves something out that the prose explains: Django's `apps.get_model("app_label.model_name")` (twice), `settings.configure(DEBUG=True)` (`default_settings` has a default), `Context.push(foo=…)` ("all arguments passed to `push()` go to the dict constructor") and pytest's `filterwarnings("error", "ignore:api v1")` ("pass multiple filters to a single mark") ([§18](#18-open-items)). Of the 44 skipped, none was an error in the docs (old code on history pages, wrong bindings, garbled or base-class signatures); hydra-zen's borderline `zen(pre_call=…)(f1)` is skipped too. Corpus 3 (2026-12-06; click 8.5.1 481 calls, attrs 26.1.0 137, more-itertools 11.2.1 374; XML from `build-xml.yml`): 4 findings, 2 after the last two skips above (click's call through the class, attrs' alias; both false). The 2 left are false in the same way as Django's: more-itertools' signature lines, written by hand in its `api.rst`, leave out what the prose explains (`sample(iterable, k=1, weights=None)` without `counts`, which the text and the example use; `islice_extended(iterable, stop)` and `(iterable, start, stop[, step])` without the slice form `islice_extended(it)[10:20:2]`).

**K4** (`notinspec.crosscheck.check_calls_against_changes`, deterministic). Input as K1, plus the `Change`s (by default the inventory's, from version directives; the candidates of `changes_from_claims` add the changelog) and the version the docs describe. A `removed` change that holds in that version (the latest change of the name, so a re-addition retires it; `notinspec.inventory.active_changes`, shared with L3's `deprecated-api`) gives a finding for an example call that uses the name while the inventory lacks it: `removed-symbol` (the path, or a module or class it is in) or `removed-parameter` (a keyword the signature has no parameter for). The message names the `replacement` when the change has one. Confidence `high` when the `Change` has a source besides the changelog, otherwise `low`.

- **Old code on purpose:** an example gives no finding when its section tells about the removal: it is on a history page (as for K1: a version heading, or a changelog, migration guide, … title), it is a source of the `Change`, or its prose names the removed name (a migration guide's "before" code). A `>>>` statement whose output is a `Traceback` gives none either.
- **A removal of a name the inventory still has** gives nothing: a `versionremoved` directive on a symbol is often about something inside it (python-telegram-bot's "Removed the deprecated parameter `sticker_format`" on `StickerSet`).
- **Deprecations are not reported** ([§18](#18-open-items)): a deprecated name still works, and a `deprecated` directive on a symbol is often about one of its parameters (pydicom's `dcmwrite`: "`write_like_original` is deprecated"; all 8 example calls of a deprecated pydicom symbol are such cases).
- **Verified** (2026-12-05, again 2026-12-06 with corpus 2): no finding on urllib3, trio, hydra-zen, the corpus and corpus 2. urllib3 has 3 directives (all `deprecated`) and, from the changelog claims of run 011, 17 removals (`Retry(method_whitelist)`, `HTTPResponse(strict)`, `contrib.appengine`, …), but no example calls a removed name, and its v2 migration guide shows only new code. The rule for old code is tested on hand-made docs only.

### 6.6 Per-symbol decisions

Decisions are made per symbol, never for the whole documentation:

| Question | Yes | No |
|---|---|---|
| Has a `Signature` with source spec or signature? | L0 · L1 deterministic; adaptation, variation, composition automatic | L0 · L1 only from call records; variation and composition only after review |
| Has a verified `Example` with a `CallRecord`? | L3: copy, adaptation + leave-one-out | with a signature: L3 from the signature only. With nothing: L3 unavailable → `Finding` |
| Has a `Claim`? | L2 questions, plus "not in the documentation" questions via perturbation | – |
| Has a `Change`? | Change-based L0 distractors only from names **removed** in or before the version asked about (a deprecated name still exists, so it would be a second correct answer); L3 migration | L0 can use snapshot-checked near misses below |
| Is it an OpenAPI operation? | **L4 via Prism mock** | L3 by call-record comparison only |

The result is the **symbol profile**, from which test items and references are created.

**Verified example (MVP).** Code decides whether an example call is verified, inside the L3 generator, on every snapshot: the example parses, the call resolves to an inventory symbol by its path or an import alias (`resolved_by` `exact` or `alias`), it has no issues and no unmapped arguments, and all its arguments are literals. Calls the adapter resolves otherwise (a variable of a known class as in `http = PoolManager(); http.request(…)`, or a bare name without an import) are not verified yet; they join when the generator supports them, with tests for each. The rule is versioned with the operator. No stage stores a "verified" flag that outlives the snapshot: a changed call changes the reference, so it gives a new item. Items made from a verified example are still unapproved candidates ([§2.5](#25-golden-set-review)), and round-trip ([§6.8](#68-quality-control)) is a separate check.

**L0 near-miss negatives (documented API, not runtime behaviour).** A missing inventory entry alone is not a negative. Alongside effective removals, the generator may derive candidate names from a reliable documented symbol or parameter:

- Deterministic, bounded lexical edits: propose a plural of the last word, swap the last two words of a compound name, or replace an initial verb from fixed pairs (`get`/`fetch`, `set`/`update`, `create`/`make`, `remove`/`delete`). Do not singularize: shortened prefixes are vetoed by their own anchor. Do not inflect short words or ambiguous `s`/`z` endings (e.g. `has`, `alias`, `analysis`, `series`). Support lowercase snake case and regular camel/Pascal case; skip mixed forms such as `set_X` or `Pool_Manager`, private/dunder names, acronyms, numeric names and unsupported spellings. Do not ask an LLM for names or use rejected claims as negatives.
- Veto a candidate if its short name occurs **anywhere** in the supplied snapshot: the full inventory (all signatures, even weak ones, changes and replacements), any chunk's text or structured metadata, or inventory conflicts. Index decoded string values, not JSON escape syntax. Decode HTML entities, Markdown punctuation escapes and literal Unicode escapes, remove invisible format characters (including soft hyphens and zero-width splits), then apply Unicode NFKC + case folding and conservative substring matching. Mentions in prose, examples, links, another namespace or a longer identifier also veto it. This can skip usable negatives; false absence is worse than a smaller set.
- Pass **all chunks** of the input snapshot, never just a symbol's section or retrieval results. Detectably incomplete split sections disable near misses with one explicit diagnostic, not a failure per anchor. A caller omitting an entire document cannot be detected by the generator and violates this input contract. The CLI supplies the whole Sphinx snapshot.
- Require reliable, non-conflicting source chunks for the documented anchor. Synthetic parameter negatives require one reliable signature with reliable parameters and no `**kwargs`; skip ambiguous overloads. The negative retains its anchor's sources and the input snapshot hash. Recheck absence on every generation **before** reusing a frozen item: a newly documented name invalidates the old negative and any MCQ using it, even if its source section did not change. Incremental callers must therefore revalidate these items on changes anywhere in the snapshot.
- A near-miss reference has no semantic tested version. It asks about the **documented API in this snapshot**, not whether a name could work at runtime. Wording and writer payloads must not reveal whether the candidate was synthesized. Use the same snapshot framing for all L0 questions, with no class-dependent version phrase or version in writer input. Effective removals still use their semantic API version internally in reference computation; deprecated names are never negatives merely because of deprecation.
- Emit equal yes/no counts, chosen deterministically after source validation, or skip yes/no if either class is unavailable. Prefer proven removals when selecting negatives. MCQ needs one confirmed positive and three verified negatives; synthetic symbol alternatives stay within the positive's parent namespace, parameter alternatives within the same symbol. Track every generating anchor of a synthetic name and **exclude edits of the correct option itself**, even if another anchor generates the same edit. Select synthetic options by a hash of the positive and alternative to avoid repeating the same three options everywhere; the model sees shuffled A–D labels, not internal IDs. Aggregate insufficient-alternative diagnostics per namespace/symbol.

These are unapproved candidates under §2.5. Lexical plausibility and resistance to superficial name-pattern shortcuts still need human review and the validation track; balanced classes alone do not establish benchmark quality.

### 6.7 Tasks and operators

An operator takes a call record or signature and a program computes a new reference:

| Operator | Does | Needs |
|---|---|---|
| **copy** | reference = call record from the example | `CallRecord` |
| **adaptation** | other value, boundary value, other unit, back to default | `Parameter`, `Constraint` |
| **variation** | adds a parameter no example uses | `Parameter`, `Constraint` |
| **composition** | joins 2–3 symbols via the graph; the combination must not appear in any example | `ReturnType`, data flow in call records |
| **migration** | old code → new version | `Change` |
| **perturbation** *(L2 only)* | changes one identifier or number in a grounded claim so that the docs no longer support it; reference = "not in the documentation" | `Claim`, `Symbol`, `Parameter` |

Example reference:
```json
{"task": "t_31", "level": "L3", "operator": "adaptation",
 "calls": [{"call": "Client.connect", "args": {"timeout": [120]}}]}
```
Task text (written by an LLM): "Give up connecting after 2 minutes."

Argument values in a reference are JSON values, the same as the literals of a `CallRecord`, never Python source text, so references made by different operators and the call records of an answer compare directly.

- **Variation values:** the added parameter gets a value that differs from its documented default: the other value of a `bool` default (only when the type is documented as `bool`, in the signature or a `:type:` field, and the default is a literal `True` or `False`), or an enum value or range endpoint from a `Constraint`. A value equal to the default is not a variation, because it behaves like leaving the parameter out; "back to default" is adaptation. Without such a value the symbol gets no variation item, and the profile records why. A variation from the signature alone needs a symbol without required parameters; otherwise it starts from a verified example call ([§6.6](#66-per-symbol-decisions)) and adds one parameter.

- **Leave-one-out:** in gold-context mode, the example the task was derived from is removed, to test whether the rest of the docs is enough.
- **Perturbation ("not in the documentation", L2):** tests whether a model admits that the docs don't say something, instead of inventing an answer.
  1. Code takes a grounded `Claim` and replaces **exactly one** slot: an identifier with another one of the same kind from the inventory (a parameter of the same signature, a method of the same class), or a number / unit with one that does not appear in the claim's chunk. Example: "`total` set to `0` fails on the first retry" → "`backoff_factor` set to `0` fails on the first retry".
  2. **Unsupported check:** NLI with the changed claim as the hypothesis, decision by argmax. Any `entailment` or `contradiction` → the docs say something about it, discard. All `neutral` → keep. Premises:
     - the **NLI premise of the original claim's citation** ([§6.1](#61-reading-and-chunking)): the changed claim keeps the original citation, so this premise is defined;
     - **recall windows** over the whole claim's chunk and over the top *k* chunks most similar to the changed claim (embedding prefilter, as in K5b). A recall window is `<breadcrumb>:` + consecutive prose sentences of one chunk, cut at sentence boundaries, at most 400 tokens (*candidate*) with a 1/5 overlap, so every prose sentence of the chunk is in at least one window. Windows are computed deterministically from the chunk (chunk ID + offset);
     - all grounded claims of the project.

     Here the risk is the opposite of grounding: a missed entailment (false `neutral`) leaves an answerable question, while a false entailment only discards a candidate. So the premise favours **recall**: in `experiments/nli/FINDINGS.md` the 400-token window found support for 90 of 92 correct claims vs. 86 of 92 for the NLI premise. Every decision records the premise rule and window size, as for grounding ([§6.4](#64-prose-and-changelog--claim)).

     The cheap identifier check ([§18](#18-open-items)) also runs: the new identifier or number must not appear in the claim's citation.
  3. The task-text writer (LLM) turns the changed claim into a question ("What happens when `backoff_factor` is set to `0`?"). The reference, "not in the documentation", comes from step 2, not from the LLM.
  4. **Always reviewed** ([§2.5](#25-golden-set-review)): NLI can miss support for a claim (a false `neutral`), and then the question would be answerable.
  - Evaluation: the answer must say that the documentation does not cover it. A concrete answer is an error (`invented`), even if it happens to be true for the real software, because the truth is what the documentation says ([§1.1](#11-what-we-are-not-building)).
- **Difficulty:** explicit (task names the symbol) / semantic (goal only) × single-step / multi-step.
- **Formats:** a task is asked in every format the docs cover (curl, Python SDK, JS SDK…). Comparing formats is K6.
- **`TestItem` metadata:** symbol, chunk, level, operator (distance from the docs), source, 2–3 paraphrases.
- **Determinism:** references are computed by code, so the same input + generator version ⇒ the same references. The LLM-written task text and paraphrases are frozen in the golden set; when docs change, only the affected part is regenerated.

### 6.8 Quality control

Common to all tasks:

1. structure (schema);
2. leakage: a semantic task text contains no symbol or parameter name;
3. every value of the reference appears in the task text (possibly in another unit);
4. the reference satisfies `Parameter` and `Constraint` (types, ranges, enums);
5. the task is not a copy of an example (except the copy operator);
6. **round-trip:** two strong models with gold context (for leave-one-out without the source example) must solve the task, evaluated by the same evaluator;
7. triviality (closed-book success): do not remove, only flag `parametric_known`;
8. deduplication and symbol coverage;
9. review ([§2.5](#25-golden-set-review)) and manual check of a sample (pipeline precision, Cohen's kappa).

If a well-grounded task fails even with gold context, the problem is probably in the documentation text (`Finding`), not in the task.

### 6.9 Modes

| Mode | Context given to the model |
|---|---|
| `none` | nothing (what the model knows from its weights) |
| `retrieved` | the **whole sections** found by BM25 with the rendered task prompt as the query (options included, when the item has them): the top 3, ties broken by documentation order, and a section with a zero score is never sent. Later retrieval (embeddings, hybrid) may index smaller sub-parts of a section (paragraphs, code blocks), but always returns the whole section. |
| `gold` | the chunks (whole sections) the test item was derived from. For leave-one-out only the source example's code block is removed; the rest of the section stays, including the sentence that introduces the example. |

The three modes separate the effect of model weights, text quality and findability. For the demo the hosted worker runs `none` and `gold`; `retrieved` runs in the CLI.

### 6.10 Evaluation

Every test item × model × mode. **All raw responses are stored.**

- **L0:** exact match, shuffled option order.
- **L1:** path correctness + Jaccard of required parameters (+ defaults).
- **L2:** normalization → **jev grade**: one `choice` correct / wrong / unclear with our labelling definition (correct = it gives the claim's fact; wrong = a different or incompatible answer; unclear = no real answer). A `correct` grade stands only if NLI (premise = question + answer, hypothesis = claim) also says entailment; otherwise the answer is `unclear` → **LLM judge** for those. On 1 000 answers labelled blind by Claude, with no human check: 84.7 % right with 2 false `correct`, against 72.6 % and 15 for NLI alone, which sends most wrong answers to `unclear` (`experiments/nli` runs 014, 017). On the local fallback: NLI alone, decided by argmax. An L2 result records jev's grade (choice, probabilities, answered model), the NLI confirmation of a `correct` (scores, answered model) and `L2_EVAL_VERSION`. For "not in the documentation" items the answer must say the docs don't cover it ([§6.7](#67-tasks-and-operators)).
- **L3:** model answer → the same adapter as for examples → `CallRecord` → comparison with the reference. Error categories:

  | Category | Meaning |
  |---|---|
  | `success` | matches the reference |
  | `wrong-symbol` | calls a different symbol |
  | `wrong-arguments` | right symbol, wrong arguments |
  | `hallucinated-api` | symbol / parameter not in the inventory |
  | `deprecated-api` | symbol / parameter is removed or deprecated per `Change`. The result records which kind. Whether a deprecated one (which still works) can fail the CI gate is open ([§18](#18-open-items)). |
  | `api-bypass` | reaches the goal without the documented API |
  | `invalid-format` | answer cannot be parsed |

  An import path that is an `Alias` ([§6.3](#63-inventory)) is no error: the call counts as written with the documented path, and the paths are listed in the result's detail. A member that may come from an undocumented base class (`Symbol.bases`, [§6.3](#63-inventory)) is no `hallucinated-api` either: it is listed in the detail, and the rest of the comparison gives the category.

- **L4 (OpenAPI only):** the model's HTTP request is sent to a Prism mock started from the spec, which validates path, method, parameters, body, headers and auth. Prism is stateless: multi-step tasks using an `id` from a previous response are checked structurally only.

**Limits without execution:** L3 cannot check semantics (correct call with a wrongly computed value) or stateful procedures. Conceptual documentation without code or signatures yields only L0–L2.

### 6.11 Diagnosis

The report says what a result pattern means. It does not recommend a fix: findings and failures differ too much for a reliable rule, so the docs author decides how to fix them.

| Situation (gold context) | Interpretation |
|---|---|
| L3 OK | docs enable usage |
| L3 bad, L1 bad | unclear signature |
| L3 bad, L1 and L2 OK | missing example or guide ("knows what, not how") |
| L3 bad, category `deprecated-api` | weights override the context |
| copy OK, variation bad | docs work only via copy-paste of examples |
| with example OK, leave-one-out bad | symbol relies on a single example |
| wrong arguments due to a unit | missing unit |
| bad without context, OK with gold | model doesn't know it from weights, docs work |
| OK with gold, bad with retrieved | text is good but hard to find |
| K1 / K4 / K7 finding | example does not match signature or spec |
| K5 contradiction | sections contradict each other |

## 7. CI behaviour and repeated runs

- Non-determinism is handled by **repeated answers**: every item is asked k times (paraphrases first), so an item's result is a share, not 0 / 1, and each model's noise is measured ([§7.1](#71-docs-score)).
- **The build fails when the PR's docs score falls below `thresholds.fail_below_score`** ([§7.1](#71-docs-score)), or on a new finding from selected cross-checks. The score compares the PR with this project's typical PRs per model, so noise does not fail a build.
- **Main runs:** the workflow also runs on every push to the default branch ([§11](#11-github-action)) with the PR (small) models. These *main runs* are the baseline for PRs and the source of truth for the golden set ([§10](#10-data)).
- **Baseline of a PR** = the main run of the **first parent of the PR's merge commit**. The merge commit is what is tested (the OIDC `sha`), and its first parent is exactly what the PR was merged onto, so the difference between them is only the PR. `pull_request.base.sha` from the event does not guarantee this: GitHub recomputes the merge ref outside of events, so the two can drift apart. The client sends the first parent for lookup only, never as proof ([§11](#11-github-action)).
  - Pairs need the same golden-set version, model and mode. The worker fills in missing (item, model) pairs from the stored inputs of that main run.
  - No main run for that commit → the nearest main run with the same golden-set version, and the PR comment says so.
  - **Built (SCRUM-105):** the worker sets `run.baseline_run_id` to the latest main run (`push` or `workflow_dispatch`) of the base commit that read its inputs, a `done` one first (`notinspec.db.baseline`). It compares the chunks' content hashes of the two ingestions per section (added, changed, removed) and the PR comment lists the changed sections with this run's claims and item results in them, per level (`notinspec.section_diff`). Every chunk of a changed section gets claims, also outside the hosted run's claims sample ([§6.4](#64-prose-and-changelog--claim)). Without one it says "No main run of the base commit … yet: the whole documentation was checked." The nearest other main run and stable / superseded roles come after the demo (SCRUM-89).
  - **Built (SCRUM-112 part 4):** after the evaluation of a PR run the worker's `score` step computes the docs score in base mode ([§7.1](#71-docs-score)) and stores it once per run (`notinspec.db.hosted_score`); main runs have no score. Its `verdict` is `pass`, or `fail` only when the score fails and scores may fail; until the backtest every score only warns (`scoring_groups.WARN_ONLY`), so a failing score gives `pass` with a warning. Without a baseline (or when the score step fails) `verdict` stays `null`, which the Action shows as a warning. Findings of the cross-checks do not decide the verdict yet.
  - No baseline at all → "no baseline": the PR gets no docs score and the check only warns. When a project is registered, its first main run is started with `workflow_dispatch`.
- **Items in changed chunks:** the worker recomputes the reference of every existing item against the PR's inventory (by code, no LLM):
  - reference unchanged → **stable**: paired with the baseline (part A of the PR effect, [§7.1](#71-docs-score));
  - reference changed, or the symbol is gone → **superseded** in this PR: left out of the pairs, and its candidate replacement counts as a new item instead. Example: a PR renames `retries` to `retry_policy` in code and docs; the old reference would turn correct answers into a false drop.
- **Candidates** ([§10](#10-data)) have no paired baseline, so each is compared with what the model usually achieves on such items (part B of the PR effect, [§7.1](#71-docs-score)).
- Items whose request the PR did not change are left out of the PR effect: their answers are reused, so they would only dilute it. Removed items are listed, never scored. Only modes with docs in the prompt enter the score: `gold`, and `retrieved` once the hosted worker runs it; `none` stays in the breakdown ([§7.1](#71-docs-score)).
- Thresholds live in the config file in the repo. The worker reads `thresholds.fail_below_score` (a whole number 0–100, default 5) from the config the run read; the other thresholds are not read yet.
- **Cost:** the project's models on every PR, only items affected by the diff, reuse of frozen items ([§10](#10-data)), response cache. Every run reuses what did not change since any earlier run: claims per chunk ([§6.4](#64-prose-and-changelog--claim)), NLI scores per pair (§6.4) and answers of the models under test per request. An answer is reused when the requested model, the provider and the prompt hash match; the hash covers the whole request (messages with the gold context, temperature, max tokens, other parameters). The provider (`llm_call.provider`) is in the key because one model ID can be on several providers (`qwen/qwen3.8-27b` on Groq and OpenRouter); a call logged without one (before migration 0007, or an imported CLI run that did not record it) is never reused by another run. Only answers without an error count, the run's own first (a resumed run), then the latest of any run from the same provider. Nothing is copied: the new run's result links the original `llm_call` and costs the run 0. A rerun of unchanged docs asks no model. The k repeated answers of an item are k different requests (paraphrase or repeat index in the prompt hash), so reuse never turns them into one answer.
- Runs are **resumable**: if rate limits stop a run, the worker continues it later.

### 7.1 Docs score

*Proposal of 2026-12-08; details, formulas and starting values in [SCORING_PLAN.md](SCORING_PLAN.md). The values are candidates, tuned by a backtest on past PRs. Until the backtest is done, the score only warns.*

- **Per model, a PR effect** on the items whose request the PR changed, in `gold` (and later `retrieved`; never `none`, whose prompt has no docs): (A) stable items, after − before; (B) new and replacing items, result − expectation, where the expectation is the model's usual success at the same level and operator. Results are corrected for guessing (L0), and levels are weighted by how hard they are, from data, frozen per scoring version. Its uncertainty comes from the k answers of each item.
- **Per model, a z-score**, in one of two modes:
  - **base mode** (uncalibrated): needs only the PR run and its base. `z = e / SE`: a typical PR changes nothing, and the only noise is that of the answers themselves;
  - **calibrated:** the PR effect against the model's **calibration** (median and spread of its PR effects over its latest 20–30 main runs that touched items), widened by the PR's own uncertainty.
- **Calibration is a switch** per project (`calibration: on | off`, set by our team with the project's limits, `off` until the backtest; the live demo runs with `off`). With `off`, every model is scored in base mode. With `on`, a calibrated model uses its calibration and a model without enough history falls back to base mode, so a project with nothing but a base still gets a score. The PR comment says which mode each model was scored in.
- **One docs score per PR:** the models' z-scores combined (corrected for their correlation), as a percentile among typical PRs: `100 · Φ(Z)`. 50 is a typical PR. The build fails below `thresholds.fail_below_score` (default 5).
- **Single-model guard:** if any model in the score has z < −3.5, the score is capped at 4, so a PR that breaks the docs for one model fails even when the others improve. The PR comment names the model.
- **Models change over time.** A model added to `models.pr` is scored in base mode at once and calibrated in the background (UC3, a replay of the latest main runs); a model removed simply drops out. Each model is compared only with itself, so a change of models does not shift the score. A hard fail needs at least 2 models in the score; with fewer the check only warns.
- **Docs index:** a chained index of success over time per model and combined, 100 at the project's first scored main run. Each step compares only items and models present on both sides, so new items or a model swap never make it jump. It needs no calibration.
- **Slow drift:** a CUSUM on the combined z-scores warns (PR comment, Slack) when many small drops add up, which no single PR would show.
- **Model drift at the provider** (with `calibration: on`): every main run asks a fixed sample of untouched items again without reuse; a significant drop on unchanged docs means the model behind the name changed, and a Slack alert goes out.
- Each score is stored with its run, the models, their modes and versions, the threshold it was judged against, and the scoring version, and never recomputed later.
- **Built (SCRUM-112 part 4), base mode only:** the hosted worker scores every PR run that has a baseline, in its `score` step after `models` (`notinspec.db.hosted_score`): the item groups against the baseline (`notinspec.db.score_groups`), level weights from the run's base run, `score_model` per model and `score_run` for the PR (`notinspec.scoring`). It appends one `run_score` (with `threshold`, `baseline_items` and the scoring version) and one `score_point` per model (removed items counted per run), once per run: a repeated pass finds the stored score. A model scored for the first time on a project gets the state `calibrating`. A failure of the step fails only the step. `notinspec.db.reads.run_score` gives the stored score with its models, or why there is none (`no-baseline`, …), for the PR comment and the report (not built yet).
- **Built (SCRUM-120 part A), calibration:** the `score` step of a main run stores a **calibration step** (a base-mode `score_point` per model against the project's previous main run, when it touched items; no score, no verdict). With `calibration: on`, a model with ≥ 20 steps is scored calibrated against its latest 30, `ρ̄` comes from the models' shared steps, and the models' states move `calibrating` → `active` (→ `retired` when a main run no longer has the model). With `off` the PR score is unchanged. `notinspec.db.reads.score_history` gives the docs index per model and combined, the CUSUM over merged PRs and the models' states for the web. **Part B:** with `calibration: on` the worker replays a new model over the project's latest main runs (until 30 steps or 100 main runs, from the stored run folders, within a cost cap per job; the replayed model's `gold` answers are added to those old runs, so their cost grows and the model has only `gold` there), each main run asks every model 20 fixed untouched items again without reuse (sentinel items; a drop below z = −3 alerts), and model drift and the CUSUM alert go to Slack (`NOTINSPEC_SLACK_WEBHOOK_URL`, empty = off) ([SCORING_PLAN §12](SCORING_PLAN.md#12-implementation) point 6).

## 8. Models

- **LLM access:** the **claim extractors** run on the **FIIT LiteLLM proxy** (since 2026-11-21, from our supervisor; [docs](https://fiit-ba.github.io/docs/litellm-quickstart/)) at `https://litellm.blockfinlab.xyz/v1`, key `FIIT_API_KEY`. The **models under test** move there too (decision 2026-12-08, see below); until then they run on [Groq](https://console.groq.com/docs/openai) (free tier) at `https://api.groq.com/openai/v1`, key `GROQ_API_KEY`. Groq's free tier allows a model 8 000 tokens per minute and 200 000 per day, so with k = 3 answers per item ([§7.1](#71-docs-score)) it would be the slowest step of a run. After the move Groq stays only for the CLI (`--provider groq`) and the claim extractors' existing fallback (`GROQ_EXTRACTORS`); there is no fallback provider for the models under test: when the proxy is down, they stop like on any provider error. Keys only in env / secrets. The client in `core` (`notinspec.runner`) speaks any OpenAI-compatible API: a provider is a config entry (base URL, key variable, limits, timeout, allowed models), and OpenRouter is kept as a third one.
- **FIIT proxy: the free local models, Luna, Haiku and jev.** The whole team shares one key with a budget (100, of which 31.59 was spent on 2026-12-03), and the paid models (the Claude, GPT and OpenRouter aliases) draw from it; `openrouter-free` costs nothing but may log prompts. The local models `qwen3.8-flash-next` (vLLM, `nvidia/Qwen3.8-Flash-Next-NVFP4`) and `gemma4-26b-a4b-hpc` (llama.cpp, Gemma 4 26B-A4B, 4-bit) did not change the spend. The team decided on 2026-12-03 to also allow **`claude-haiku-5.5-fiit`** (Claude Haiku 5.5 direct from Anthropic, $0.10 / $0.50 per million tokens, `json_schema` supported) as the second claim extractor. From 2026-12-06 every Anthropic model on the proxy answers HTTP 400 "credit balance is too low": the proxy's own Anthropic account has no credit (our key still had 60 of its 100 left), so the team decided on 2026-12-07 to use **`gpt-6-luna-fiit`** (GPT-6 Luna through OpenRouter, measured ~$0.125 / $0.50 per million tokens, `json_schema` supported) as the second claim extractor instead. Haiku stays allowed for when the credit is back. So the provider allows only these four (`FIIT.allowed_models`), and a request for any other model fails before it is sent, with a message that says why. Allowing another paid model is a team decision ([§18](#18-open-items)). **One more exception, decided 2026-12-03, outside `FIIT.allowed_models`:** the decision model `jev-openrouter` (paid, through OpenRouter; answered as `typesafe/jev-1.14-20261014`), only on `/v1/systemone` and only in `notinspec.jev`, which has its own allowlist and a cost cap per run. It replaces the local NLI model ([§6.4](#64-prose-and-changelog--claim), [JEV_MIGRATION.md](JEV_MIGRATION.md)). All its experiments together cost about 0.4 $. It sends docs text and model answers to OpenRouter / TypeSafe; the MVP takes public repos only ([§1.1](#11-what-we-are-not-building)).
- **Why Haiku replaced gemma as the default second extractor (2026-12-03):** on run 009, 72 % of the claims gemma kept had a near-duplicate from qwen in the same chunk (Groq extractors: 44 %), so a second local model added little. gemma also runs on one shared llama.cpp server (queue 1–85 s, ~90 tokens/s, thinking loops), which is a risk on a random documentation in a live demo. On the 8 chunks of the fixture `guide` page (2 requests) Haiku gave 12 claims and qwen 13, with no failed chunk. Haiku rejects `temperature` (LiteLLM answers HTTP 400), so the client sends it without one (`FIIT.no_temperature_models`); the request and its prompt hash still say 0.0, so an answer stored for Haiku does not mean it ran at temperature 0. It has no `thinking` setting. A hosted project whose `allowed_models` lists gemma but not Haiku runs with qwen alone; the worker logs the skipped extractor. gemma stays available with `--extractor gemma4-26b-a4b-hpc`; the recordings in the tests are qwen's and gemma's. Haiku's claims are not human-labelled yet.
- **Why Luna replaced Haiku (2026-12-07):** Haiku failed every request (no credit on the proxy, see above), and `HostedClaims` then failed the whole run ([#164](https://github.com/19BROS/not-in-spec/issues/164); since then the run goes on without claims, see below). On 12 sampled chunks of nox, Luna gave 63 claims and qwen 75, with no failed chunk, both in ~28 s, at ~$0.0008 a request (~$0.03 for the 80-chunk demo sample). Luna is a reasoning model at its default effort (~0.7k reasoning tokens of 1.1k on one request); the completion limit of 8192 counts them. It accepts `temperature`. A hosted project whose `allowed_models` lists Haiku but not Luna runs with qwen alone. Luna's claims are not human-labelled.
- **FIIT proxy, measured 2026-11-21:** both local models are reasoning models, and both run with **thinking off** (`chat_template_kwargs` `{"enable_thinking": false}`, which the proxy passes to vLLM and llama.cpp) and a completion limit of 8192 (run 011: the longest answer had 6.4k tokens, and a gemma answer that loops runs to the limit). On `urllib3 > Utilities > Retry`, the chunk Groq cut off at 2048 tokens, qwen gave 54–62 claims (~190 tokens/s) and gemma 57 (~80 tokens/s, about a minute). With thinking on, qwen needed 7.4k tokens for 61 claims, and gemma never finished: it thought 5.5k tokens for one claim on a trivial chunk and ran into 16k with effort `low`. The proxy publishes no rate limits and sends no `x-ratelimit-*` headers; the client-side limiter (20/min, 5 000/day per model) is a guess. The servers are shared: a request waited 1–85 s in the queue, so the timeout is 15 minutes. A timed-out request (no answer within the client's timeout, or HTTP 408/504/524 from the proxy or a gateway) is retried only once, because the server may still be generating the answer its client gave up on. If it times out again, the chunk fails with cause `timed-out`; after 2 such chunks in a row the extractor stops like on a spent budget: its remaining chunks are not asked, so a stuck server does not get two abandoned generations per chunk (81 chunks × 2 × 15 min ≈ 40 h), and a later run continues from the claims store. Not after the first one: a chunk that always times out would stop every later run at that chunk. Other provider errors (after the client's 5 attempts) stop the extractor the same way after 3 requests in a row (`ERRORS_TO_STOP`, cause `provider-error`): the proxy is down or refuses the model, and going on would only add minutes of retries. A hosted run whose claims step fails (an extractor stopped, or grounding or jev raised) does not fail ([#164](https://github.com/19BROS/not-in-spec/issues/164)): its `claims` step is `failed` with the reason, it gets no `claims.json`, so L2 is skipped ("This run has no grounded claims") and K5a does not run, and L0/L1/L3 go on. The answered chunks stay in the claims store, so the next run asks only for the rest. A database error still fails the run. A chunk that failed alone (cut off, malformed, refused) does not fail the step: it would fail again in every run at temperature 0, so it is only listed in `claims.json` `failures` and counted in the step's detail. A spent key budget (LiteLLM `budget_exceeded`) blocks every model of the key, the free ones too, so it pauses the run; an alias the proxy doesn't serve ("Invalid model name") makes the model unavailable. Structured output (`json_schema`) worked on both.
- **Models under test (decision 2026-12-08): `qwen3.8-flash-next`, `gpt-6-luna-fiit` and `deepseek-v4.1-flash-openrouter`**, all three on the FIIT proxy in every hosted run, so the docs score can fail hard (it needs at least 2 models, [§7.1](#71-docs-score)). Thinking off, as for the extractors. Two of them are also the claim extractors, so on L2 they answer questions made from claims they extracted themselves; we accept that. Luna and DeepSeek are paid from the team's budget. **Measured through the proxy 2026-12-08** (the same 1.7k-token prompt, answers of 400–700 tokens, 2 runs each): qwen 1.6–1.8 s (~220 tokens/s, free); Luna 4.6–5.8 s (~115 tokens/s, it reasons 76–235 tokens by default; $0.0003–0.0005 per answer, `x-litellm-response-cost`); DeepSeek with thinking off (`reasoning` `{"enabled": false}`, which the proxy passes to OpenRouter) 2.2 s (~210 tokens/s, $0.0007 per answer). DeepSeek reasons ~400 tokens by default and then ran into an 800-token limit, so it runs with thinking off. Its structured output is checked with `notinspec models --probe` when it is wired in. Until the switch: `qwen/qwen3.8-27b` on Groq (a preview model), the client's default.
- **Groq limits** (the CLI and the extractors' fallback; models under test until the switch) count per Groq organization and **per model**. Measured on our free-tier organization from the `x-ratelimit-*` headers (2026-11-17): **1 000 requests/day and 8 000 tokens/min**, the same for `qwen/qwen3.8-27b` and `openai/gpt-oss-20b`. Groq's docs add 30 requests/min and 200 000 tokens/day. Groq also limits **output tokens per minute** (`qwen/qwen3.8-27b`: 1 000, from a 429 body on 2026-11-17); a long answer can block the next request for about a minute. With task prompts of a few thousand tokens, tokens per minute are the real limit, not requests. Each model gets its own client-side limiter, and a `429` whose `retry-after` is long pauses the run instead of waiting.
- **Structured output:** the answer schema is sent as `response_format` `json_schema` in best-effort mode, not `strict` (strict needs every property required, and the answer has optional ones). Groq's docs list it for `openai/gpt-oss-20b`, `openai/gpt-oss-120b`, `openai/gpt-oss-safeguard-20b`, and the previews `qwen/qwen3.8-27b` and `meta-models/muse-spark-open` (Enterprise only, not offered to our organization). **Checked live on `qwen/qwen3.8-27b`:** it accepts our answer schema as it is and kept to it even when the prompt told it not to. Without `response_format` it put the JSON in a Markdown fence and sent no `<think>` block, although qwen3 is a reasoning model. All three answers are recorded in `core/tests/runner/fixtures/groq-qwen.json`. Other chat models (e.g. `allam-2-7b`) get the schema in the prompt only. If a best-effort answer fails the schema, Groq returns HTTP 400 `json_validate_failed`. The client treats that as the model's `malformed-output` (parsed from `failed_generation`), not a provider error. `notinspec models --probe` checks the other models live.
- Groq runs temperature 0 as `1e-8`; we record the 0 we sent.
- In the MVP the key exists **only on our VM**: users do not bring a key, and every LLM call of every project runs in our worker within the project's limits ([§11](#11-github-action)). Users bringing their own key belongs to the self-contained Action ([§16.3](#163-future-development)).
- Roles of LLM calls: models under test (the project's `models.pr`, [§7.1](#71-docs-score)), 2 claim extractors (`qwen3.8-flash-next` and `gpt-6-luna-fiit` on the FIIT proxy, see above; `claude-haiku-5.5-fiit` until 2026-12-07, `gemma4-26b-a4b-hpc` until 2026-12-03; until 2026-11-21 `qwen/qwen3.8-27b` and `openai/gpt-oss-20b` on Groq, still available as `GROQ_EXTRACTORS` with `--provider groq`. Groq's free tier allows qwen 1 000 output tokens per minute and rejects a request it expects to answer with more, so qwen there runs at Groq's default limit of 2048 and long chunks are cut off. gpt-oss is a reasoning model and needs a completion limit of 8192, otherwise Groq often rejected its answer with `json_validate_failed`, recorded in `core/tests/claims/fixtures/`. It runs at reasoning effort `low`: at the default it used ~3.5k tokens per chunk instead of ~1.7k, see `experiments/nli/runs/008-core-pipeline-urllib3-demo`), task-text writer, 2 strong round-trip solvers, LLM judge for borderline L2 answers, and the decision model `jev` (grounding, K2, K5a, L2 self-check and evaluation, the unsupported check).
- **Local CPU models:** the NLI cross-encoder (the fallback for jev) and embeddings run locally (no GPU on the VM). Models under test are not run locally.
- Every call is recorded with exact model ID, temperature (0) and all parameters, plus token usage and cost.
- The client is rate-limit aware (queue, backoff on 429) and caches responses by (run ID, model, prompt hash) so a resumed run never re-asks. The cache never crosses runs, otherwise change over time could not be measured. This applies to **models under test**. Generation reuses frozen test items by their identity key ([§10](#10-data)); that is not a response cache.
- A model that disappears is a normal, displayed state, not an error.

## 9. Stack

| Area | Choice |
|---|---|
| Language | Python 3.12+ (core, API, worker), TypeScript (web) |
| Packaging / tooling | uv, ruff, mypy (core), pytest, pre-commit |
| API | FastAPI; its generated OpenAPI is validated in CI |
| Reading docs | Sphinx XML (`xml` builder / docutils doctree, built by the user) parsed with `defusedxml`, `objects.inv` (*candidate*) in the MVP; `markitdown`, `trafilatura` later (*candidates*) |
| Parsers | Python `ast`, tree-sitter, `shlex`, `json`, `yaml`, `graphql-core`, protobuf |
| Spec tooling | OpenAPI 3.x + JSON Schema, **Prism** (mock server, L4 and K7), **Schemathesis** (tests our own API) |
| NLI / embeddings | `jev-openrouter` on the FIIT proxy (`/v1/systemone`, our client on `httpx2`) for grounding, K2, K5 and L2; fallback `transformers` sequence classification with `DeBERTa-v3-large-mnli-fever-anli-ling-wanli`, fp32, pinned revision; optional extra `notinspec[nli]` (torch CPU wheels), in-process in the worker, not installed in CI; mDeBERTa XNLI, `all-MiniLM-L6-v2` (*candidates*); CPU only |
| LLM access | FIIT LiteLLM proxy (claim extractors, models under test, jev) and Groq free tier (the CLI and the extractors' fallback) through their OpenAI-compatible APIs, our own client on `httpx2` (no vendor SDK); recorded fake provider in tests and CI |
| Evaluation / statistics | scikit-learn; the docs score in `notinspec.scoring` (robust median / MAD, normal CDF, CUSUM; [§7.1](#71-docs-score)) |
| Database | PostgreSQL, SQLAlchemy 2, Alembic |
| Scheduler | APScheduler in a dedicated `worker` container, job state and the run queue in Postgres (no Redis/Celery) |
| Auth | GitHub Actions OIDC tokens checked against GitHub's JWKS (PyJWT, *candidate*); no user accounts in the MVP |
| Web UI | React + Vite + TypeScript SPA, ECharts or Recharts, served by nginx; screens in [docs/design/](design/README.md); runs and results read through `GET /api/runs`, `GET /api/runs/{run_id}/run.json`, `GET /api/runs/{run_id}/results`, `GET /api/runs/{run_id}/findings` and `GET /api/projects/{slug}/score-history` ([§11.1](#111-upload-api)) |
| Alerts | Slack incoming webhook (slow drift and model drift, [§7.1](#71-docs-score)) |
| Agent formats | `AGENTS.md` in our repo, our own `llms.txt`; MCP server (stretch) |

## 10. Data

- **Raw LLM responses are append-only** (models under test, extractors, task-text writer, judge, jev decisions): stored as JSONB, never updated or deleted. They cannot be reconstructed retroactively. The same holds for test items and review decisions; the application's DB role has no `UPDATE` / `DELETE` on these tables.
- **Everything lives in PostgreSQL on our VM** ([§3](#3-architecture)): projects and their limits, runs (with the OIDC claims of the upload, [§11](#11-github-action)), uploaded inputs (hash and metadata; the files themselves on a volume, addressed by hash), the inventory and the out-of-inventory models (`Chunk`, `Example`, `CallRecord`, `Claim`, `Finding`, `TestItem`, `Reference`), the golden set and its reviews, raw LLM calls and results. There is no model table: every LLM call and every result stores the model ID and its parameters.
- **Schema** (`core/src/notinspec/db/models.py`, migrations in `notinspec/db/migrations`, `notinspec db upgrade`):
  - projects and inputs: `project` (registration, limits and the `calibration` switch, no secrets), `input_snapshot` (the inputs' hash, the archive by hash), `source_file`, `ingestion` (what one version of readers, chunker and inventory builder made of a snapshot);
  - runs: `run`, `upload` (the verified OIDC claims, one per GitHub run and attempt), `pr_closed`, `run_step`, `run_log`, `run_artifact` (files a run wrote, as written);
  - docs and inventory: `chunk`, `example`, `example_calls`, `symbol`, `signature`, `parameter`, `change`;
  - claims and LLM calls: `claim` (with its grounding, dropped claims too), `extraction_issue`, `claim_answer` (the claim store), `nli_score` (NLI scores reused across runs, [§6.4](#64-prose-and-changelog--claim)), `llm_call` (every role of [§8](#8-models));
  - golden set and results: `test_item`, `golden_set_version`, `golden_set_commit`, `golden_set_item`, `review_decision`, `run_test_item` (stable / superseded / candidate per run, [§7](#7-ci-behaviour-and-repeated-runs)), `result`, `finding`.
  - docs score ([SCORING_PLAN.md](SCORING_PLAN.md), migration 0008): `model_state` (calibrating / active / retired per project and model, append-only), `score_point` (per run and model: PR effect, uncertainty, z; append-only), `run_score` (per run: combined Z, docs score, guard, the fail threshold, the baseline's item count, models and scoring version; append-only).
  - The pipeline's stable IDs (chunk, example, finding key, item identity key) are unique columns next to `bigint` keys. Closed value sets are `text` with a CHECK.
  - **Append-only** in the database: `upload`, `pr_closed`, `llm_call`, `claim_answer`, `nli_score`, `test_item`, the three golden-set tables, `review_decision`, `run_test_item`, `result` and the three docs score tables. A trigger refuses `UPDATE`, `DELETE` and `TRUNCATE` for every role, and the application role `notinspec_app` gets only `SELECT` and `INSERT` on them. `notinspec db upgrade` grants its privileges after every migration, computed from the models, once deploy has created the role.
  - **Derived, never stored:** an item's review state (its latest decision), whether a finding is open (its key is in the latest main run), stale candidates, a model's calibration (from its `score_point` rows). No fix recommendations ([§6.11](#611-diagnosis)). The docs score is stored, not derived, because it depends on the calibration at the time of the PR ([§7.1](#71-docs-score)).
- Every result row records: input snapshot hash, commit, docs version, generator version, test item ID, golden-set version, mode, model ID + params, raw response (a reused answer links the earlier run's call, [§7](#7-ci-behaviour-and-repeated-runs)), evaluation result, error category, cost, timestamps.
- The **golden set** lives in our database and is as frozen as files in git would be:
  - a `TestItem` is **never updated or deleted**; a change is a new item.
  - **Identity key** of an item, from deterministic parts only: project + chunk ID + level + operator + **operator version** + format + difficulty + source example ID + the reference in **canonical serialization**. The LLM-written task text is not part of it.
    - Chunk ID and example ID are stable across text edits ([§6.1](#61-reading-and-chunking), [§4](#4-glossary)). Whether an item changed is decided by its reference: a typo fix keeps the reference, so the item is reused; a change in meaning changes the reference and yields a new item ([§7](#7-ci-behaviour-and-repeated-runs)).
    - The operator version is bumped whenever the operator's behaviour changes, so an item is never silently reused under old logic when its reference happens to stay the same.
    - The generator version is not in the key; it is stored with the item as metadata. A new generator therefore regenerates only the items whose reference it really changes.
  - **Reuse:** if an item with the same identity key already exists (in the golden set or as a candidate), it is reused together with its review decisions: no task-text writer, no round-trip solvers, no new item.
  - a **golden-set version** is identified by project + input snapshot hash + generator version, and has a parent version and the set of its item IDs. Unchanged items are referenced, not copied. The commits that produced it are stored with it as metadata, because a commit that changes only code yields the same inputs and must not create a new version (and runs we start with the CLI have no OIDC `sha`). `docs.version` is only a display label. Every run and every result keeps its own commit, so it can be traced.
  - **review decisions are append-only** (item, decision, reviewer, time); an item's state is its latest decision;
  - every result references the item and the golden-set version it ran against.
- **Candidates and main runs:**
  - Items generated in a PR are **candidates**. They are evaluated and listed in the PR comment ([§7](#7-ci-behaviour-and-repeated-runs)), but they never enter the golden set directly.
  - **Main runs are the source of truth.** On every push to the default branch the worker generates items for the changed chunks itself. A candidate with the same identity key is reused there, together with its review decisions. An item enters a golden-set version once it is approved (automatically or by review); items still waiting for review join a later version.
  - A PR closed without merging sends a `closed` event ([§11](#11-github-action)), and its candidates are marked rejected (append-only, never deleted). For a merged PR the event changes nothing, because the main run picks the candidates up.
  - A candidate that no main run picked up and that got no `closed` event shows as **stale** (derived, not stored).
- **Export:** the golden set and the results can be exported as files (*candidate:* JSONL per golden-set version) for the published dataset, backups and determinism tests.
- Database backed up daily from the VM (pg_dump, off-machine copy), see [DEPLOY.md](DEPLOY.md).
- The dataset is intended to be published. **TBD:** check that the model terms allow publishing outputs.

## 11. GitHub Action

In the MVP the Action is a **thin client of our hosted service** ([§3](#3-architecture)): it computes nothing and holds no model key.

- **Triggers** of the caller's workflow (example in `action/README.md`): `pull_request` (including `closed`), `push` to the default branch (main runs, [§7](#7-ci-behaviour-and-repeated-runs)) and `workflow_dispatch` (the first main run of a new project).
- **Two jobs:**
  1. **build** (no secrets, no `id-token`): `sphinx-build -b xml` (Sphinx 9.x) with `build-env.txt` next to the XML ([§2.3](#23-what-the-tool-needs-from-the-user)). An OpenAPI spec is bundled into one file without external `$ref`s (e.g. `redocly bundle`). The output is uploaded as a workflow artifact. **Never built by us** ([§1.1](#11-what-we-are-not-building)). A separate job is a separate VM, so this is a real boundary.
  2. **upload** (`permissions: id-token: write`, checkout with `fetch-depth: 2`): downloads the artifact, packs the XML, the other inputs named in `notinspec.yaml` and the config itself, and sends them to our API with a GitHub OIDC token. On a PR it also sends `head.sha` (for display) and the merge commit's first parent (`git rev-parse HEAD^1`, for the baseline lookup, [§7](#7-ci-behaviour-and-repeated-runs)). It then polls the run, posts the **PR comment** and sets the **status check** with its own `GITHUB_TOKEN`. Our service never gets write access to the caller's repo. On `closed` the job sends only a small "closed" event, with no inputs and no build job.
- **Authentication (GitHub OIDC)**, checked on every upload. There is no shared upload token.
  - signature against GitHub's JWKS, `iss`, `exp` and `aud` (`notinspec`, [§11.1](#111-upload-api));
  - the numeric `repository_id` belongs to a registered project (an ID, not the name, which can be renamed and taken again);
  - `repository_visibility` is `public` ([§1.1](#11-what-we-are-not-building)), so a repo that turns private later is rejected too;
  - `event_name` is `pull_request`, `push` or `workflow_dispatch`. Everything else is rejected: `pull_request_target` and `workflow_run` can run for fork PRs with the base repo's identity. A fork PR with `pull_request` gets no OIDC token;
  - the **path part** of `workflow_ref` (`owner/repo/.github/workflows/<file>`) matches the workflow registered with the project. The `@<ref>` part is ignored, because on a PR it is `refs/pull/N/merge`;
  - for `push` and `workflow_dispatch`, `ref` is `refs/heads/<default branch>` (stored with the project).
- **Trust boundary:**
  - The run's commit is the token's `sha` claim (on a PR, the merge commit); the client does not send it.
  - Values sent by the client (`head.sha`, the first parent) are used only for display and lookup, never as proof.
  - The token proves that the registered workflow of that repo ran, not that the archive matches the commit. Without access to the repo we cannot prove more. That is enough for the MVP: forging inputs needs write access to the repo, and someone with write access can also edit the workflow.
  - Replay protection: one run per (`run_id`, `run_attempt`), and the archive hash is stored with the run. `event_name`, `ref`, `run_id`, `run_attempt` and `workflow_ref` are stored too.
- **Polling needs no token.** Results are public ([§1.1](#11-what-we-are-not-building)), so a run's status can be read without authentication, and a long run never outlives a short-lived OIDC token.
- **Projects** are registered by our team (CLI on the VM), public repos only, with: repository ID, default branch, workflow path, and limits (allowed models, budget; *candidate:* per run and per month).
- **Uploads are untrusted** ([§1.1](#11-what-we-are-not-building)):
  - a compressed archive up to a size limit (*candidate:* 25 MB), extracted with limits on total size and file count; absolute paths, `..` and links are rejected;
  - an OpenAPI spec with a non-local `$ref` (anything other than `#/…`) is rejected, so Prism never fetches a URL or a local file named in the spec. The `core` OpenAPI parser already rejects such refs.
- UC2: evaluates only changed chunks and their test items, compares with the baseline, fails on the conditions in [§7](#7-ci-behaviour-and-repeated-runs). In the MVP a PR run recomputes only what changed (everything else is reused, §7), and its comment lists the sections changed since the baseline with the claims and item results in them, or says that there is no baseline; no verdict yet.
- The PR comment links to the run in the web UI, where the full results and the report are. Golden-set candidates from the PR ([§10](#10-data)) are listed in the comment; our team reviews them ([§2.5](#25-golden-set-review)).
- Dogfooded on a small demo repo we own.

### 11.1 Upload API

*Contract between the Action and the upload API, both reviewed by role 1 ([§17](#17-roles)).* Paths are public URLs (nginx strips `/api` before the API). Errors use FastAPI's `{"detail": "<message>"}`. The Action shows `detail` to the repo owner in the PR comment, so it must make sense to them.

**`POST /api/uploads`**: one upload starts one run.
- `Authorization: Bearer <GitHub OIDC token>`. The token's `aud` is the fixed string `notinspec`, not our URL. A token minted for another service still fails the check. The site's address can change (today `147-175-151-17.sslip.io`, which has the VM's IP in its name) without breaking the workflows of registered projects.
- `multipart/form-data` with two parts:
  - `archive`: `inputs.tar.gz`, written by `notinspec pack` in the Action, so the client and the server select inputs with the same `core` code. The archive root is the config's folder: the config is stored as `notinspec.yaml`, and each input keeps its path relative to the config. The Sphinx folder holds only `*.xml` and `build-env.txt`. The archive holds regular files only, sorted, with mtime 0 and owner 0, so the same inputs always give the same bytes and the same archive hash.
  - `meta`: JSON `{"schema_version": 0, "head_sha": "<40 hex>" | null, "base_sha": "<40 hex>" | null}`. On a PR, `head_sha` is the PR head (display only) and `base_sha` is `git rev-parse HEAD^1` of the merge commit (baseline lookup, [§7](#7-ci-behaviour-and-repeated-runs)). Both are `null` on `push` and `workflow_dispatch`.
- Everything else comes from the token: repository, event, `ref`, the run's commit (`sha`), `run_id`, `run_attempt`, and the PR number (from `ref` = `refs/pull/<N>/merge`).
- `202` → `{"run_id": "…", "status_url": "https://…/api/runs/<run_id>", "web_url": "https://…/#/runs/<run_id>"}`.
- A second upload with the same (`run_id`, `run_attempt`) and the same archive hash returns `200` with the same body (a retried step). With another archive hash it returns `409`.
- Errors:
  - `401`: bad signature, expired token, or wrong `aud`;
  - `403`: project not registered, private repo, forbidden event, another workflow path, or `push` from another branch;
  - `409`: replay with another archive;
  - `413`: archive over the size limit;
  - `422`: bad archive or config (the `ConfigError` message);
  - `429`: our rate limit (not the caller's setup);
  - `503`: uploads switched off.

**`GET /api/runs/{run_id}`**: no token, because results are public.
```jsonc
{ "schema_version": 0, "run_id": "…",
  "status": "queued" | "running" | "done" | "error",
  "verdict": "pass" | "fail" | null,   // set when status = done
  "comment_md": "…" | null,            // the whole PR comment without our marker; set when done or error
  "error": "…" | null,                 // set when status = error
  "error_kind": "input" | "internal" | "provider" | null, // classification when status = error
  "web_url": "https://…/#/runs/<run_id>",
  "started_at": "<ISO 8601, UTC>" | null, // null while queued
  "finished_at": "<ISO 8601, UTC>" | null, // set when done or error
  "steps": [                            // [] until a worker picks the run up
    { "id": "read" | "claims" | "tests" | "models" | "score",
      "label": "…",
      "status": "pending" | "running" | "done" | "failed" | "skipped",
      "detail": "…" | null,              // counts when done, the reason when skipped or failed, the retry time while paused
      "done": 0 | null, "total": 0 | null, // `models` only: answers so far of items × models × modes
      "started_at": "…" | null, "finished_at": "…" | null,
      "retry_at": "…" | null } ],      // a running step of a paused run: when the worker goes on
  "score": {                            // the PR's docs score (§7.1); null for main runs
    "state": "scored" | "no-touched-item" | "no-baseline" | "pending" | "failed" | "skipped",
    "score": 0 | null, "z": 0.0 | null,  // null unless scored
    "threshold": 5 | null, "capped_by": "<model>" | null, "hard": true | null, "fails": false | null,
    "warning": false,                   // fails, but the score only warns for now (WARN_ONLY)
    "removed": 0 | null, "baseline_items": 0 | null, "removed_warning": false, "scoring_version": 1 | null,
    "models": [ { "model": "…", "mode": "base" | "calibrated", "provider": "…" | null,
                  "e": 0.0 | null, "se": 0.0 | null, "z": 0.0 | null,
                  "per_level": { "L0": 0.0, … }, "count_a": 0, "count_b": 0 } ],
    "headline": "Docs score 2 / 100: …", "notes": [ "…" ], "gate": "…" | null } | null }
```
`404` for an unknown run. `score` was added after the Action shipped (an additive change; the Action does not read it): it is `notinspec.db.reads.run_score` for every PR run, `null` only for main runs. Without a stored score only `state` says why (`no-baseline`: no main run of the base commit; `failed` or `skipped`: the score step; `pending`: not scored yet), with the other fields `null`, `false` or `[]`; `no-touched-item` has a stored score with `score` `null` and still counts the removed items. The same breakdown is at the top of `comment_md`'s results and in the run's `report.html`. It also has the comment's sentences, so the web writes none itself: `headline` (the first line, or why there is no score, or that it is not scored yet), `notes` (removed items, fewer than 2 models) and `gate` (what a score below the threshold means now: a warning until the backtest), from `notinspec.report.score_texts`.

The steps are what the web shows while a run is going (run progress, docs/design screen 2). The worker writes them to `run_step` as it goes, each in its own short transaction (`notinspec.db.progress`). `read` is reading, chunking and the inventory; `claims` is extraction and grounding; `tests` is generating and freezing the items of each level (its detail gives the items per level, or why a level has none); `models` is asking the models and evaluating each answer, which the executor does together; `score` is the docs score of a PR run (`score 34 / 100 · 2 models`, `no score: no baseline`; skipped on main runs, [§7.1](#71-docs-score)). The details of `claims` and `models` say how much was reused from earlier runs: `623 claims · 584 kept · 2 new chunks, 155 reused · NLI 40 new, 1180 reused`, `60 answers · 58 reused · 2 new`. `done` of a running `models` step is counted from the stored results on every read, so it grows while the step runs. A run paused for a quota keeps `models` running, with the time in `retry_at` (the detail says it too, with the date); the web formats `retry_at` and does not parse the detail. The dashboard's `run.json` gets its evaluation steps after each evaluation pass (`notinspec.demo.with_evaluation`), from the run's results, with the same pause time; `run_step` is the live record. The Action reads only `status` and the fields above `web_url`.

**`GET /api/runs/{run_id}/results`**: no token, for the web UI. The run's results as `notinspec.results` writes them (schema `notinspec-run-results` v1): its models, levels, items and results, with the summaries per level × model × mode derived on read, never stored ([§10](#10-data)). `404` for an unknown run, or for one no executor has begun yet ("no results yet"); `422` for a malformed run ID; `503` when the database is not configured or is down.

**`GET /api/runs/{run_id}/findings`**: no token, for the web UI. The run's cross-check findings ([§6.5](#65-cross-checks-k1k7)), `high` before `medium`; each evidence also has the `breadcrumb` and `source` (docs page) of its section. `low` findings are left out, because our team has not reviewed them. `[]` when the checks found nothing or did not run; `404` for an unknown run; `422` and `503` as above.

**`GET /api/runs`**: no token, the web UI's run list. The newest 200 runs in the database, newest first by `created_at`, then by the newer run ID. A row has `id`, `project` (the project's slug), `created_at` (UTC, ISO 8601), `commit`, `trigger`, `status`, `verdict`, `error`, `results` (whether the run has any result yet, so the list can link to the results screen), `document` (whether the run has a run.json, so the list links to the dashboard only when it does) and `counts` (from the run's run.json, `null` until the run has one, e.g. while it is queued or when its inputs failed). `503` as above.

**`GET /api/runs/{run_id}/run.json`**: no token, the run dashboard's data: the run's run.json as the pipeline stored it in the database. It stays until the dashboard reads the structured tables, after the demo. `404` for an unknown run or one without run.json yet; `422` and `503` as above.

**`GET /api/runs/{run_id}/cost`**: no token, for the run page. What the run cost (`notinspec.db.cost`), computed on read from `llm_call`: `cost_usd` and `calls` of the LLM calls this run logged (a request answered from the cache is logged at $0, so calls can exceed requests sent), `roles` (the same by role, [§8](#8-models)), `unpriced` (calls answered without a price from the provider: not free, so never added as $0), and `reused`, `saved_usd`, `reused_unpriced` for the answers taken from earlier runs. Money in USD. `headline`, each role's `cost_text` and `saved_text` are the texts of the PR comment and the report (`unknown (…)` when nothing has a price), so the web does not format money itself. The run list does not show it: computing it for 200 runs on read is too slow, so a list column needs the total stored when the run ends. `404` for an unknown run; `422` and `503` as above.

**`GET /api/runs/{run_id}/report.html`**: no token. The run's results as one HTML page (`notinspec.report.render_results_report`), linked from the PR comment: results per level, model and mode, the worst sections, failed answers, the findings without the `low` ones ([§6.5](#65-cross-checks-k1k7)) and what the run cost by role ([§7](#7-ci-behaviour-and-repeated-runs)). Built on every read, never stored. `404`, `422` and `503` as above.

**`GET /api/projects/{slug}/score-history`**: no token, for the History screen (docs/design screen 6). The project's docs index over time and its PR scores ([§7.1](#71-docs-score)), from `notinspec.db.reads.score_history`: `calibration` (`on` | `off`), `models` (each with `state` `calibrating` | `active` | `retired`, its calibration `steps`, `m` and `s`) and `points` in time order (`kind` `main-step`: a main run that touched items, with `index` per model and `index_combined`; `kind` `pr`: a PR run with its `z`, `score`, the `cusum` after it and `cusum_alert`). The web draws these values and computes none. `404` for an unknown project, `422` for a malformed slug, `503` as above.

**`POST /api/pr-closed`**: a PR closed without merging ([§10](#10-data)). The token checks are the same, with `event_name` = `pull_request`. The PR number comes from `ref`. No body, `202`. The token does not say whether the PR was merged, so the Action skips this call for merged PRs. Forging the call needs write access to the repo, which is the same trust boundary as uploads.

**The Action's side** (*proposal* for the open item in [§18](#18-open-items)):
- It polls `status_url` every 15 s, for at most `timeout-minutes` (default 60).
- A problem on our side does not fail the caller's job, so our outage never blocks their merges. This covers our service being unreachable, a `5xx`, and a timeout. The Action posts a warning and a "no result" comment instead.
- A `4xx` on upload except `429` means the caller's setup is wrong, so the job fails and shows `detail`. A `429` is our limit, so it is "no result".
- `verdict: fail` and `status: error` with `error_kind: input` fail the job, and that failure is the status check. `error_kind: provider` (model provider stops without progress after the retry limit) and `error_kind: internal` (e.g. the worker runs out of memory) are "no result".
- `done` with `verdict: null` (e.g. ingestion only, or a PR run before verdicts exist) passes the job with a warning and posts the run's comment; if the run has no comment, it is "no result".

## 12. DevOps

- **Monorepo:**
  ```
  core/     package + CLI
  api/      FastAPI service
  worker/   scheduler
  web/      React SPA
  action/   GitHub Action
  deploy/   docker-compose, nginx, env templates, fixtures
  docs/     SPEC, assignment, DEPLOY
  ```
- **Docker Compose** services: `postgres`, `api`, `worker`, `mock` (Prism), `web` (nginx), `proxy` (Caddy, HTTPS), `backup`.
- The **NLI model** is not in the worker image: its weights live on a named volume (`hf-models`, `HF_HOME`), fetched once by the deploy (`python -m notinspec.nli fetch`). The worker runs with `HF_HUB_OFFLINE=1`, so a run never downloads anything. CI never downloads the model.
- The worker has the LLM key, the DB password and the Slack webhook, so it **never builds Sphinx** ([§1.1](#11-what-we-are-not-building)) and never gets the Docker socket (that would make any code in the worker root on the VM).
- **Prism** serves L4 and K7, which come with OpenAPI in the next iteration ([§16.2](#162-next-iteration)); the `mock` service is already deployed.
- **Prism never runs in the worker.** An uploaded spec is untrusted: even with non-local `$ref`s rejected ([§11](#11-github-action)), Prism must not run where the worker's secrets and the internal network are within reach (SSRF, local file reads). It runs in the `mock` service: no secret env vars, a network with `internal: true` (no egress), the spec on a read-only shared volume. The worker calls it over HTTP and asks it to serve a given spec through a small control endpoint in `mock` (`deploy/mock/control.js`, *proposal*; L4 has no owner until OpenAPI returns, [§17](#17-roles)):
  - the worker writes the spec to the shared `specs` volume as `<sha256>.yaml` (or `.json`);
  - `POST $NOTINSPEC_MOCK_URL/serve` with `{"spec": "<sha256>.yaml"}` → `200 {"base_url": "http://mock:<port>"}` once Prism listens, `422 {"detail": …}` when Prism rejects the spec (the user's problem, the detail has Prism's log), or `503 {"detail": …}` when Prism could not run (ours: spawn error, killed, not listening in 30 s);
  - one Prism at a time: a new spec replaces the old one, and `/serve` calls are handled one after another. Each Prism gets a new port, so a run whose spec was replaced gets "connection refused" and never answers checked against another spec. The worker then calls `/serve` again. So the worker checks **one spec at a time** (all L4 tasks of a run in a row, runs with different specs one after another): two specs at once would keep replacing each other's Prism.
  - Prism validates every request against the spec, and the status alone does not say whether it passed. When the operation defines a `4xx` response, Prism answers with it and lists the violations in the `sl-violations` header (JSON, e.g. `[{"location": ["request", "path", "petId"], "code": "type", …}]`). Otherwise it generates `422` `application/problem+json` with the violations in `validation`. So a request is forbidden when either list is non-empty.
  - The container also runs as a non-root user with a read-only filesystem, no capabilities and 512 MB of memory, so a hostile spec cannot take the worker's memory.
- The **worker** takes queued runs from Postgres (PR runs and main runs uploaded by the Action, UC1 audits) and the calibration of a newly added model (UC3, [§7.1](#71-docs-score)).
- **CI (GitHub Actions):** lint (ruff, mypy, oxlint), unit tests, Compose integration tests, build images, push to **GHCR**.
- **CD:** SSH to the faculty VM is open only from the STU network / VPN (ports 80 and 443 are public, see [DEPLOY.md](DEPLOY.md)), so a **self-hosted GitHub runner on the VM** pulls images from GHCR and runs `docker compose up -d`. The repo is public, so the runner is used **only by the deploy job on pushes to `main`** (dedicated runner label + protected `production` environment). Fork PRs never run on the VM. PR checks of other repos never use the runner either: their inputs reach the worker only as uploads ([§11](#11-github-action)).
- Public GitHub repository under a team organization, **MIT license**.

## 13. Testing

- **Fake LLM provider** replaying recorded responses for every LLM role. **CI never calls a real LLM.**
- **Determinism tests:** same input + generator version ⇒ same references (hash); golden files per adapter and per reader (a small fixture Sphinx project → expected chunks and NLI premises).
- **Sphinx reader golden test:** a small fixture project of our own with reST `:param:`, Google and NumPy docstrings, built three ways (napoleon, numpydoc, neither) with Sphinx 9 → expected blocks (all three field shapes, [§6.1](#61-reading-and-chunking)). The built XML is committed, so CI never runs `sphinx-build`. Plus tests that XML with external entities and a missing or non-9.x `build-env.txt` are rejected, and that a copy built in another checkout folder hashes the same.
- **Real Sphinx examples:** the built XML of three libraries is committed in `core/examples/sphinx/` (urllib3: reST fields; trio: Google via napoleon; hydra-zen: numpydoc). An end-to-end test runs the CLI on each: exit 0, `ingestion.json` byte-identical across two runs, no `unknown node` warning, `report.html` written.
- **`Change` from version directives:** hydra-zen's `builds(frozen=…)` gives a parameter-level `deprecated`; a `versionchanged` gives no `Change`.
- **`Change` merging** (claims from the fake extractor):
  - urllib3's `format_header_param` from its directive, the "Renamed from …" claim on `format_multipart_header_param` and the changelog claim merge into one `Change` with `replacement`;
  - a `replacement` that is not in the inventory or not in the citation goes to review;
  - `header_formatter` (removal in v3.0 vs. v2.1.0, both claims) gives a `Finding`;
  - L0 never uses a deprecated name as a distractor.
- NLI: fake classifier in unit tests, the real local model only in marked slow tests. jev: a fake that replays recorded jev responses (from `experiments/nli` runs 013–017), like the fake LLM provider; CI never calls jev.
- **Integration:** Compose up → fixture Sphinx docs + spec uploaded through the API → worker → chunking → inventory → cross-checks → L3 / L4 via Prism → report.
- **Auth:** OIDC checks are tested with tokens signed by a test key and a fake JWKS: wrong `aud`, expired, unknown `repository_id`, a private repo, a forbidden event (`pull_request_target`, `workflow_run`), a foreign `workflow_ref` path, a `push` from another branch, and a replayed (`run_id`, `run_attempt`). CI never talks to GitHub's OIDC.
- **Uploads:** an archive with `..`, an absolute path, a link or over the limits is rejected; an OpenAPI spec with a non-local `$ref` is rejected.
- **Reuse and baselines:** a typo fix in a chunk or an example reuses its items (no call to the fake provider); a changed reference yields a superseded item and a candidate; an operator version bump yields new items; a PR is paired with the main run of its merge commit's first parent.
- **Append-only:** tests that the application's DB role cannot update or delete raw LLM responses, test items or review decisions.
- **Docs score:** `notinspec.scoring` is pure functions over numbers (PR effect, z-score, combination, guard, docs index, CUSUM), tested on fixed inputs with known results, no LLM.
- Our own API: OpenAPI validated in CI + Schemathesis.
- Web: Playwright smoke tests.
- Coverage gate on `core/` only.

## 14. Validation (outside CI)

- **H1:** L3 success predicts L4 success (OpenAPI only, via Prism; next iteration, [§16.2](#162-next-iteration)).
- **H2:** lower levels (mainly L1) relate to L3 **per symbol**, not only across models.
- **H3:** tool scores relate to success on tasks of existing benchmarks (those tasks are already evaluated, no need to run them in our tool).
- **H4 (intervention):** fixing sections the tool flagged raises success more than fixing random sections.
- Reliability: manual annotation of tasks and evaluator verdicts.

Candidate data: [NovelAPIBench](https://arxiv.org/html/2606.03657), [CodeUpdateArena](https://arxiv.org/abs/2407.06249v3), tasks from the [RAG study over documentation](https://arxiv.org/pdf/2503.15231), and our own pilot.

## 15. Example across levels

> `connect()` accepts an optional `timeout` parameter in seconds, default 30. Since 2.0, `retries` is replaced by the new `retry_policy`.
> ```python
> conn = client.connect(timeout=10, retry_policy=RetryPolicy(max_attempts=3))
> ```

- **L0:** "Which parameter of `connect()` exists in 2.0? a) `retries` b) `retry_policy` c) `max_retry` d) `backoff`" (`retries` comes from `Change`: `removed` in 2.0 with `replacement` `retry_policy`, so it is a valid distractor).
- **L1:** "List the optional parameters of `connect()` and their defaults."
- **L2:** "In what unit is `timeout`?" (from the claim "timeout is in seconds").
- **L2 (not in the documentation):** "What is the default of `retry_policy`?" (perturbation of the claim "`timeout` defaults to 30": `timeout` → `retry_policy`, another parameter of `connect()`; no chunk states its default). Expected answer: the documentation doesn't say.
- **L3 (adaptation, semantic):** "Give up connecting after 2 minutes and try at most three times." Answer `client.connect(timeout=120, retries=3)` → `timeout` correct, `retries` = `deprecated-api`, `retry_policy` missing.
- **L4:** unavailable, `connect()` is not an OpenAPI operation. For `POST /orders` the model's request would go to Prism.

## 16. Milestones

**Live demo on 2026-12-09.** Our supervisor picks a documentation built with Sphinx 9.x at random, and we run L0–L3 on it live. This is the team's goal until then. Plan, state and risks: [plans/live-demo-2026-12-09.md](plans/live-demo-2026-12-09.md). Other faculty checkpoint dates: **TBD**.

### 16.1 MVP

**Sphinx only** (decided 2026-11-26). The MVP covers Python libraries documented with Sphinx 9.x: built first on **urllib3**, then trio (Google via napoleon) and hydra-zen (numpydoc), and it must work on a library it has not seen (the live demo). OpenAPI with everything that needs it (its parser, the curl adapter, K7, L4 via Prism and H1) moved to the next iteration ([§16.2](#162-next-iteration)). The target metric of the MVP is therefore L3.

1. One Python library with **Sphinx-based documentation**, examples and a changelog (pilot: urllib3, see [§18](#18-open-items)), and any other Python library with Sphinx 9.x docs.
2. Sphinx and Markdown readers, section chunking, component detector, inventory (`Symbol`, `Signature`, `Parameter`, `Constraint`, `Change`, `Source`), `Example` and `CallRecord`.
3. Adapter Python `ast`; cross-checks K1 and K4; `Claim` with NLI grounding and K5a ([§6.4](#64-prose-and-changelog--claim)).
4. L0 (also from `Change`), L1, L2 from grounded claims, L3 tasks (copy, adaptation, variation). For the live demo, L3 tasks are explicit only ([§6.7](#67-tasks-and-operators)) and the L0, L1 and L3 task text comes from code templates; semantic L3 tasks, the LLM task-text writer for L0, L1 and L3, and leave-one-out come after it. "Not in the documentation" L2 questions (perturbation) after the live demo.
5. 2 small models + 1 large model, 3 modes.
6. Output: PR comment and status check (UC2) with findings and diagnosis through the thin Action; web UI with results; an HTML report of each run ([§11.1](#111-upload-api)).
7. CI/CD to the faculty VM.
8. Hosted-only: every run on our service, everything in Postgres, the golden set versioned there and reviewed by our team ([§2.5](#25-golden-set-review), [§10](#10-data)).

### 16.2 Next iteration

**OpenAPI** (moved out of the MVP): a pilot OpenAPI spec with guides, the spec parser (component A) and its `description` texts as chunks, the curl adapter, K7, L4 via Prism and hypothesis H1. Further: cross-checks K3, K5b, K6, composition, the docs score in CI ([§7.1](#71-docs-score), [SCORING_PLAN.md](SCORING_PLAN.md)), readers for other documentation generators (*candidates:* MkDocs, Docusaurus, TypeDoc).

### 16.3 Future development

- Execution beyond OpenAPI: sandbox for SDKs and libraries (L4 for code), running CLI commands.
- Docs vs. reality: `inspect.signature` of the installed library vs. `Signature`, OpenAPI vs. the real backend.
- Stateful checking of multi-step tasks (stateful mock or a test backend).
- Mocks for GraphQL and gRPC (today call-record comparison only).
- Agentic tasks: the model searches the docs itself via a tool (e.g. MCP).
- Docs websites without a supported generator (rendered HTML → Markdown).
- Sphinx versions other than 9.x (the doctree's node types and attributes change between major versions), and migrating chunks and their IDs when a project moves to another Sphinx version.
- **Self-contained Action:** runs `core` + Prism in the caller's CI with the caller's own model key and no dependency on our service; the golden set as files in the caller's repo, reviewed in PRs, and results as JSON + HTML artifacts.
- **Golden-set review by the docs owners** in the web UI, with GitHub sign-in and the right to review taken from the repo's permissions ([§2.5](#25-golden-set-review)). Not decided yet.
- **Private repos:** the same GitHub sign-in, with a project's results visible only to those who can read its repo.

## 17. Roles

Seven roles, one person each (agreed 2026-11-25, changed 2026-11-26 when OpenAPI left the MVP). The split follows the work left until the MVP ([§16.1](#161-mvp)), so each role has about the same share of it, counting the reviews of the area it owns. Until 2026-12-09 every role does its part of the **live demo** first ([§16](#16-milestones)); the rest of its MVP work follows.

A role says who builds a part and who reviews it, not who may touch it: anyone may open a PR anywhere, and the owner of the area reviews it. Review rules are in [AGENTS.md](../AGENTS.md#roles-and-reviews), and the paths each role is asked to review are in [`.github/CODEOWNERS`](../.github/CODEOWNERS). Already built parts (readers, inventory, claims, DB schema, uploads) stay with the role whose area they are in.

| # | Role | Who | For the live demo | Then, until the MVP | Reviews |
|---|---|---|---|---|---|
| 1 | DevOps & Action | Damián Parigal (`damianecek`) | building the Sphinx XML of any public project on a GitHub-hosted runner ([§1.1](#11-what-we-are-not-building)); the way its inputs reach our service; a stable deploy for the demo day | the Action on the real upload API with PR comment and status check, dogfooded on our demo repo ([§11](#11-github-action)); Compose integration test, Schemathesis and Playwright in CI ([§13](#13-testing)); backups and monitoring ([§12](#12-devops)); the calibration job of a new model and the Slack alerts ([§7.1](#71-docs-score)); enforcing project limits | `deploy/`, `.github/`, `action/`, Dockerfiles, `worker/`; the server side of uploads (OIDC, archive handling, the hosted parts of `api/` and `notinspec.db`) |
| 2 | Architecture lead | Jakub Mitický (`jmiticky4130`) | `notinspec.pipeline`, which chains the stages from the XML to the results, and the worker running it; the result contract; rehearsals on unseen Sphinx projects | this spec and its open items ([§18](#18-open-items)); the contracts between stages; canonical serialization of a reference and the item identity key ([§10](#10-data)) | this spec, `AGENTS.md`, `docs/plans/`, the contract files, CLI and config. Not every `core` PR |
| 3 | Frontend & data | Jana Puchein (`JanaPuchein`) | results in the web UI: per level, model and mode, failing sections, sample answers | Postgres schema and migrations, golden-set and result storage, derived states (review state, open findings, stale candidates, [§10](#10-data)); the read API for the web; the other screens ([docs/design/](design/README.md)) on real data and the HTML report; the docs score with its breakdown and the docs index chart ([§7.1](#71-docs-score)); golden-set export; the review CLI ([§2.5](#25-golden-set-review)); `pr-closed` | `web/`, `docs/design/`, `notinspec.db`, `api/` except uploads |
| 4 | Inputs: docs & claims | Erik Dusík (`Hinzun`) | the reader, inventory and examples on unseen Sphinx projects (other domains, unknown nodes, docs without an API reference); claims of a whole project within the demo's time; the Python adapter for model answers (L3) | component detector, `Constraint` extraction, K1 and K4; keeps up the Sphinx reader, inventory, claims, NLI grounding, K2 and K5a | `sphinx/`, `chunking/`, `inventory/`, `adapters/python/`, `examples/`, `claims/`, `grounding/`, `nli/`, `crosscheck/` |
| 5 | L2 & changes | Radoslav Muntág (`RadoslavMuntag`) | L2 end to end: questions from grounded claims and their evaluation ([§6.10](#610-evaluation)) | "not in the documentation" questions (perturbation, [§6.7](#67-tasks-and-operators)) and the LLM judge; changelog → `Change` ([§6.3](#63-inventory)) and the L3 migration operator; the Markdown and llms.txt reader | L2, `Change` from the changelog, the Markdown reader, `adapters/openapi/` (dormant) |
| 6 | Test generation | Samuel Maliarik (`ryzovy-nakyp`) | L3 items: copy, adaptation and variation, explicit only ([§6.7](#67-tasks-and-operators)); symbol profile ([§6.6](#66-per-symbol-decisions)); L0 and L1 on unseen projects | the task-text writer and semantic L3 tasks; leave-one-out; quality control ([§6.8](#68-quality-control)) with round-trip; auto-approval ([§2.5](#25-golden-set-review)); stable, superseded and candidate items ([§7](#7-ci-behaviour-and-repeated-runs)) | `tasks/` |
| 7 | Runs, evaluation & CI gate | Richard Sič (`figaro112`) | the run executor (items × models × modes) with the `none` and `gold` contexts; evaluation of L0, L1 and L3 and error categories ([§6.10](#610-evaluation)); a time and token budget that fits the demo; a second model under test ([§8](#8-models)) | resumable runs and budgets; BM25 retrieval for the `retrieved` mode ([§6.9](#69-modes)); diagnosis ([§6.11](#611-diagnosis)); main runs, baseline lookup, the docs score (`notinspec.scoring`, [§7.1](#71-docs-score)), fail conditions, verdict and the PR comment text ([§7](#7-ci-behaviour-and-repeated-runs)) | `runner/`, `verify/`, retrieval, the CI gate |

OpenAPI, curl, K7, L4 and H1 have no owner until they return in the next iteration ([§16.2](#162-next-iteration)). `docs/input-adapters/` describes that OpenAPI design and numbers roles by an earlier table; role 5 rewrites it when OpenAPI returns.

## 18. Open items

- [x] LLM provider: **Groq** free tier ([§8](#8-models)), key `GROQ_API_KEY`, only on our VM. Since 2026-11-21 the claim extractors run on the **FIIT LiteLLM proxy** (`FIIT_API_KEY`); the models under test move there too (decision 2026-12-08)
- [ ] FIIT proxy: a response names the alias (`qwen3.8-flash-next`), not the checkpoint behind it, and the faculty may swap that checkpoint (its docs say so for `decision-local`). Stored claims are reused by alias, so a swap would mix answers of two models unnoticed. The raw response keeps `system_fingerprint`, but that is the server build (vLLM / llama.cpp), not the checkpoint, and the proxy's backend name for qwen is just `Qwen`. So nothing in a response identifies the checkpoint. For now: after the faculty changes a model, extract again with `--no-reuse`. Matters more once models under test run on the proxy (leaderboard)
- [ ] FIIT proxy: its rate limits, concurrency and request timeout are not published (the limiter guesses 20/min, 5 000/day per model). Paid models other than Luna and Haiku 5.5 are blocked in code because they share the team's budget: when, and which, may we allow? ([§8](#8-models))
- [x] Groq limits of our organization: 1 000 requests/day and 8 000 tokens/min per model, from the response headers ([§8](#8-models))
- [ ] Is 8 000 tokens/min and 200 000 tokens/day per model enough to calibrate a model (a replay of ~30 main runs, k answers per item, [§7.1](#71-docs-score))? The client-side limiter counts requests only. A token budget per model (from `usage` or the `x-ratelimit-remaining-tokens` header), output tokens per minute included, would avoid running into 429s
- [x] Groq structured output: confirmed live on `qwen/qwen3.8-27b` and `openai/gpt-oss-20b` (the claim extractors, [§8](#8-models)). The `json_validate_failed` error with `failed_generation` is not in Groq's docs. gpt-oss-20b without a completion limit produced real ones (`core/tests/claims/fixtures/groq-fixturelib-guide.json`), and the claim parser is tested on them. Before adding another model, run `notinspec models --probe`
- [ ] Faculty checkpoint dates: the live demo is on 2026-12-09 ([§16](#16-milestones)), the others TBD
- [x] Pilot Python library: **urllib3 v2**, first; trio and hydra-zen after it if that is not time-consuming ([§16.1](#161-mvp)). Reasons: Sphinx + autodoc API reference, example-heavy user guide, parameters with units and ranges (`Timeout`, `Retry`), a v1 → v2 migration guide, and a changelog with renames and removals (e.g. `Retry(method_whitelist=…)`, deprecated in 1.26 in favour of `allowed_methods` and removed in 2.0) that exercise `Change`, migration, K4 and `deprecated-api`. Its docs are built with Sphinx 9.1 and stored in `core/examples/sphinx/urllib3/`
- [ ] Pilot OpenAPI spec (next iteration, [§16.2](#162-next-iteration))
- [x] Sphinx build environment for the pilot: built for urllib3, trio and hydra-zen with each release's pinned docs dependencies (Sphinx 9.1), in a container without secrets, stored with `build-env.txt` in `core/examples/sphinx/` (see its README). `build-env.txt` stays plain text; its first line is `sphinx-build 9.x.y` ([§2.3](#23-what-the-tool-needs-from-the-user))
- [ ] **Main risk of section chunks:** evidence for a claim may be spread across a section (e.g. a parameter named in one paragraph, its unit in another), so grounding on the text around the citation can drop good claims. Measured in `experiments/nli`: with the breadcrumb, the NLI premise keeps 86 of 92 correct claims in a human-labelled sample. A 400-token window keeps 90, but nearly twice as many wrong ones. Check again on the pilot docs
- [ ] Soft limit for oversized sections
- [x] **NLI model:** jev since 2026-12-03, DeBERTa-v3-large wanli as the local fallback ([§6.4](#64-prose-and-changelog--claim), [JEV_MIGRATION.md](JEV_MIGRATION.md)). Of the larger local models, `microsoft/deberta-v2-xxlarge-mnli` is better than wanli but needs a GPU (`experiments/nli` run 014)
- [ ] **jev, still open:** grounding is measured on one project (223 human labels of urllib3); a second labelled project, and one request per section instead of per claim (run 016: the same decisions for 1/6 of the cost). The `stated` form for K2, K5a and the self-check, measured with the labels of runs 013–014. Grounding scores are reused across runs (§6.4, `nli_score`) keyed by the requested alias; asking again when the answering model changes is a candidate after the demo (SCRUM-104)
- [ ] **NLI thresholds** (local fallback): argmax for now. A three-zone rule (keep at p ≥ 0.9, drop below 0.05, human review in between) sends ~8 % of claims to review, but it doesn't catch confident errors (9 of 12 wrong claims kept have p ≥ 0.9). Decide whether the review is worth it
- [ ] A cheap code check that a claim's identifiers, numbers and versions appear in the prose of its section, breadcrumb included; a dotted name may also match without a leading project name (`urllib3.Timeout` → `Timeout`), or without a component repeated right after itself (`hydra_zen.ZenStore.ZenStore.__call__` → `hydra_zen.ZenStore.__call__`: extractors join an autosummary page title and the class heading under it, #64). NLI misses these; see `experiments/nli/FINDINGS.md`, run 006. Prototype `experiments/nli/id_check.py`: on the human labels it drops 3/12 false keeps (2 of them hand-made negatives; 1/9 on model-written claims) and 6/23 wrong cross keeps of NLI, and no correct claim. Checking only the cited sentence drops 5/92 correct claims. The rules were tuned on the same sample, so check again on new docs. Also used by the perturbation operator ([§6.7](#67-tasks-and-operators)), but there the reference stays the claim's **citation**: a sibling identifier from the same section is exactly the distractor we want. In `core/` as `notinspec.grounding` (`missing_identifiers` on `section_reference`) with the fixes from #26: `1` = `1.0` (other numbers as written), units glued to numbers, `TLSv1.2` = TLS 1.2, a leading dot, acronym plurals, capitalized inventory names as identifiers, inventory names in the reference of API descriptions. Still open: check again on new docs (#26)
- [ ] Grounding on docstring prose is not measured yet: `experiments/nli` covered only guide and changelog sections, and parameter blocks are short and lean on the breadcrumb. Run 008 (`experiments/nli/runs/008-core-pipeline-urllib3-demo`) ran `notinspec claims run` on 3 urllib3 pages, docstrings included. It is not human-labelled yet; labels of its blind sample (`experiments/nli/labeling/build_008.py`) would also answer "check again on new docs" for the identifier check (#26). One finding already: 3 of its 6 identifier drops name the full path (`urllib3.util.parse_url`) where the section has only the short name
- [x] **Claim extraction for whole docs:** up to 4 chunks of one page per request, the extractors in parallel and NLI while they run ([§6.4](#64-prose-and-changelog--claim), #35). Run 011 (`experiments/nli/runs/011-fiit-batching`): all of hydra-zen in 16 min and all of urllib3 (430 prose chunks) in 19 min on the FIIT proxy and a laptop, against 56 min for hydra-zen in run 010. gemma sets the extraction time (15–23 chunks/min, one answer at a time); requests of 9–16 chunks lost up to 28 % of the claims, 2–4 chunks 2–9 %
- [ ] **Claims in the live demo:** with jev (~18 pairs/s) NLI is no longer the slow stage. On the local fallback: on the VM the NLI (0.88 pairs/s, 7–11 pairs per chunk) is slower than extraction, about 5–7 chunks per minute, so a whole project takes 45–60 min there. **The live demo runs qwen alone** (decided 2026-11-29, an exception to §6.4 for the demo only, like K5a): 4.5–6.3 pairs per chunk, about 8–12 chunks per minute on the VM (run 011). The demo profile (role 7) sets the sample size for `--sample-chunks` from its time budget, about 8 chunks per minute of claims (~80 for 10 min). The hosted worker takes that sample too, 80 prose chunks (`HOSTED_SAMPLE_CHUNKS`, `notinspec.db.hosted_claims`); before 2026-12-05 it asked every chunk, which for Django 6.0 is 2,279 requests per extractor. A PR run adds the chunks of the sections it changed since its baseline, so the PR comment never lists a changed section without claims
- [ ] **Gemma's gaps after prompt v2:** release and CI claims, code citations in tutorials, empty sections in batched requests, repetition loops (#91)
- [ ] **NLI scores while extracting depend on timing:** pairs are scored in groups as claims arrive, so which pairs share a padded NLI batch differs between runs and a score may differ in its last float bits (a decision only at a near tie). Fixed groups by claim order, or rounded stored scores, would make reruns byte-identical (#128)
- [x] NLI speed on our VM: 0.88 pairs/s under the worker limit of 3 CPU, 1.1 pairs/s on all 4 vCPU (`python -m notinspec.nli bench --pairs 64`, 2026-11-18), in [§6.4](#64-prose-and-changelog--claim)
- [ ] Perturbation: share of "not in the documentation" items in L2, *k* (how many prefilter chunks the unsupported check uses), the recall window size, and how to detect "the docs don't say" in an answer (phrase list, NLI or the judge). Measure the rate of answerable questions that pass the check (false `neutral`) on the reviewed items
- [ ] Models under test: three on the FIIT proxy, decided 2026-12-08 (`qwen3.8-flash-next`, `gpt-6-luna-fiit`, `deepseek-v4.1-flash-openrouter`, [§8](#8-models)); the switch from `qwen/qwen3.8-27b` on Groq is in progress. Still open: the per-run budget of the paid ones
- [x] Attributes of the DB models: see the schema in [§10](#10-data). Still open there: per-run and per-month budgets of a project (with "Project limits" below)
- [ ] Golden-set review: which items are auto-approved, how much our team can review for the pilot in UC1, and whether and how docs owners review later (GitHub accounts, [§2.5](#25-golden-set-review))
- [ ] Project limits: allowed models, budget per run / per month, upload size
- [x] Where the DB models live in code: in `core` as `notinspec.db`, installed with the extra `notinspec[db]` (API and worker), so the CLI does not need SQLAlchemy. Logic around the DB (item reuse by identity key, baselines, superseded items) is logic too, so it stays in `core`. Pipeline code never imports `notinspec.db`: it works on dataclasses, and only `db` maps them to tables. A separate workspace package was rejected: one more package, and logic would drift into it
- [ ] `deprecated-api` for a **deprecated** symbol or parameter (it still works, but the docs say to use the new one): may it fail the CI gate, or only warn ([§6.10](#610-evaluation))? The same question for K4: it reports only removals so far, no example that uses a deprecated name ([§6.5](#65-cross-checks-k1k7), #159)
- [ ] A version directive on a symbol is often about one of its parameters or a coming type change, named only in its text (pydicom's `dcmwrite`: "`write_like_original` is deprecated"; python-telegram-bot's `StickerSet`: "Removed the deprecated parameter `sticker_format`", and "this attribute will be of type `timedelta`"), but it becomes a `Change` of the whole symbol ([§6.3](#63-inventory)). L3's `deprecated-api` and a K4 for deprecations would need the parameter from the text (today only through a *change* claim)
- [ ] K1 and argument types: a literal argument vs. the parameter's annotation is not compared. On urllib3, trio, hydra-zen and 6 corpus projects, 512 literal arguments go to a parameter whose annotation names only built-in types; none disagrees, and the 2 that look like they do are `None` for numpydoc's `str, optional`. Other arguments (variables, calls) have no known type
- [ ] A signature line that leaves out what its `Parameters` entries document (hydra-zen's hand-written `zen(func, /, pre_call, ZenWrapper)`, no defaults, `unpack_kwargs` only in the entries) is an inconsistency in the docs that no check reports; K1 skips the calls of such a symbol (a line shorter than its entries) or the issues the entries explain. A check of the line against its entries would report it once, not per example
- [ ] K1 and calls of names the inventory lacks (`unknown-symbol`): not reported. On urllib3 11 such calls of its own packages, 10 of them inherited members (#88) and `urllib3.HTTPHeaderDict`, which the API reference does not document; on hydra-zen 58 (`store`, an instance), pydicom 37 (variables whose type is guessed wrong). Example normalization adds them to the inventory instead ([§6.3](#63-inventory))
- [ ] A changelog heading with a date after a dash (`0.13.0 - 2024-04-29`, hydra-zen), `Release 7.3.0 (released …)` or `Version 2.0` is not read as a version heading by `claims.heading_version`, so *change* claims under it are skipped (`no-version-heading`). K1 and K4 read these headings already (review of #163)
- [ ] K1 and a signature line the prose corrects: 5 of the 7 K1 findings on corpus 2 are Django's and pytest's hand-written lines that leave out a default or `*args` / `**kwargs`, and a sentence near the line says so (`get_model` "also accepts a single argument", `Context.push` "all arguments … go to the dict constructor"). Telling those apart needs the prose (a claim about the parameter), not the call record
- [ ] The Python adapter binds a bare name the example never imports to the one symbol of that name (`name`), also a builtin's (`set()` → Django's `cache.set`). K1 skips such calls outside the symbol's own page; L3 and example normalization still use the binding
- [x] L3 and K1: an import path the docs name only in cross-reference titles (`from urllib3.util.retry import Retry`) was `wrong-module`; 7 of 32 recorded L3 answers do this, and the code works. Decided in #90 (option 1): such a path is an `Alias` with a `documented-alias` issue that L3 does not count as `hallucinated-api`; a private module or another package is not one ([§6.3](#63-inventory), #87). A path named only in the changelog stays `wrong-module`
- [ ] `Alias` and `Symbol.bases` in the DB: both are rebuilt from the stored chunks (`Block.xrefs`, `Block.bases`); aliases have no table of their own and the `symbol` table has no `bases` column, so the stored inventory of an ingestion lacks them (#148)
- [x] Inventory has no base classes, so a member inherited from a documented base (`HTTPSConnectionPool.urlopen`) or an undocumented one (`HTTPConnectionPool.request` from `RequestMethods`) is not found, and L3 reports it as hallucinated (#88). Decided: `Symbol.bases` from the `Bases:` line, lookup in MRO order, an undocumented base named when a sibling class documents the member ([§6.3](#63-inventory))
- [x] Backup of the uploaded-inputs volume: the `backup` service copies new and grown files of `uploads` (archives, raw-call journals) next to the daily `pg_dump`, never pruned ([docs/DEPLOY.md](DEPLOY.md#backups-spec-6))
- [ ] Action when our service is down or the run times out: fail the check or skip it. Proposal in [§11.1](#111-upload-api): a warning and a "no result" comment, and the job passes
- [ ] Constraints not read yet ([§6.3](#63-inventory)): rules between parameters ("Exactly one of this and `min_degree` must be specified", "must not exceed `max_tip_amount`"), lengths ("1-4096 characters"), ranges with a dash ("0-`1500`") or a name as bound ("[0, n]"), enums of constants (`telegram.constants.StickerFormat.STATIC`), "should" rules and `format`. Needed if L3 adaptation lacks values on the demo projects
- [ ] Signature names Sphinx cannot parse give no symbol ([§6.3](#63-inventory)), but some are real: 23 of Django's 25 are class attributes inside the class's `desc` (`kind = 'day'` in `TruncDay`), so the name before ` =` and the enclosing class give the path (`django.db.models.functions.TruncDay.kind`). The name alone is not enough: 8 classes' `kind` would become one top-level `kind`. Methods outside any `desc` (`has_perm(perm, obj=None):`) stay skipped. After the demo (#171)
- [ ] Export format of the golden set and results for the published dataset
- [ ] **Docs score**, decided 2026-12-08 ([SCORING_PLAN.md](SCORING_PLAN.md#13-decisions-and-open-questions)): fail below 5; the single-model guard fails; shrinkage 20; removed items only warn; at least 2 models for a hard fail; a model is calibrated after 20 steps (main runs that touched items), its window grows to 30; the score uses `gold` only (`retrieved` later, never `none`); overlap of model versions optional; `models.pr` in the project's config within the project's allowed models. Still open: whether model drift puts a model back to calibration on its own or only alerts, and whether k = 3 answers per item with three models fit the proxy's limits and the PR budget
- [ ] Canonical serialization of a reference for the identity key (key order, numbers, units)
- [ ] Definition of "gold context" for multi-step tasks
- [ ] NLI for non-English docs
- [x] Retrieval for the `retrieved` mode: BM25 over whole sections, top 3 ([§6.9](#69-modes)). Embeddings or hybrid after the MVP
- [ ] Shape of the report and the web UI: target screens of the web UI in [docs/design/](design/README.md) (where they differ from this spec, the spec wins); the HTML report has a first version ([§11.1](#111-upload-api))
- [ ] Model terms on publishing outputs ([§10](#10-data))
