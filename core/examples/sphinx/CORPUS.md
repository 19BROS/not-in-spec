# Corpus of unseen Sphinx 9.x projects (SCRUM-80)

A development corpus for the Sphinx reader, chunker, inventory and examples: public projects
that none of our code was written against, each a different shape. The XML is **not**
redistributed: build it into `tmp/corpus/<case>/` (gitignored) with `build.sh`, then survey it.
The 5 projects of demo trial 1 (SCRUM-67) are chosen outside this list.

```sh
core/examples/sphinx/build.sh corpus-networkx "$PWD/tmp/corpus/corpus-networkx"   # Docker
uv run python core/examples/sphinx/corpus.py tmp/corpus/corpus-*/xml                # survey
```

## Projects

`build.sh` installs each project's own docs dependencies from the ref below (its Read the Docs
config), never adds extensions. Sphinx: pinned by the project, or unpinned and resolved on the
build image (Python 3.12 → 9.1.1); `build-env.txt` records it.

| Case | Shape | Repo | Ref | Sphinx | Built |
|---|---|---|---|---|---|
| `corpus-packaging-guide` | narrative only, no API | pypa/packaging.python.org | `736275c` (no tags) | ==9.2.0, Python 3.13 | yes |
| `corpus-cpython` | C domain, own extensions | python/cpython | `v3.16.0a2` (3.15.x pins `sphinx<9`) | ~=9.1.1 | **no**, see below |
| `corpus-capi-compat` | C domain | python/pythoncapi-compat | `9b616e3` (no tags) | unpinned → 9.1.1 | yes |
| `corpus-sphinx` | C++ / JS / rst domains, own object types | sphinx-doc/sphinx | `v9.1.1` | 9.1.1 | yes |
| `corpus-anndata` | NumPy docstrings (napoleon), MyST-NB | scverse/anndata | `0.13.4` | >=9.1 | **no**, see below |
| `corpus-pydicom` | NumPy docstrings (napoleon) | pydicom/pydicom | `v3.0.2` | unpinned → 9.1.1 | yes, `-D plot_gallery=0`, from `doc/` |
| `corpus-telegram` | Google docstrings (napoleon), own hooks | python-telegram-bot | `v22.8` | ==9.1.0 | yes |
| `corpus-networkx` | autosummary: a page per function, numpydoc | networkx/networkx | `networkx-3.7` | >=8.0 → 9.1.1 | yes, `-D plot_gallery=0` |
| `corpus-myst` | MyST everywhere | executablebooks/MyST-Parser | `v5.2.0` | >=8,<10 → 9.1.1 | yes |
| `corpus-sphinx-design` | every sphinx-design component | executablebooks/sphinx-design | `v0.8.0` | >=7.2,<10 → 9.1.1 | yes |
| `corpus-autoapi` | API from sphinx-autoapi, not autodoc | readthedocs/sphinx-autoapi | `v3.9.0` | >=7.4 → 9.1.1 | yes |
| `corpus-nox` | reST `:param:`, MyST, sphinx-tabs | wntrblm/nox | `2026.10.20` | >=3 → 9.1.1 | yes |

Left out because they pin Sphinx below 9 at their latest release: libuv (7.0.1), rich (8.2.3),
polars (8.1.3), dask (<9), nanobind (6.1.3), pennylane (8.1), mlflow (4.2), hpy (3.3.1),
arrow-nanoarrow (<7.2), CPython 3.15.x (<9).

### Builds that fail (not the reader)

- **cpython**: `sphinx-build -b xml` itself stops: `NotImplementedError: XMLTranslator visiting
  unknown node type: snippet_string_node`. CPython's own extension `grammar_snippet` adds a node
  class without registering an XML visitor. Any project whose extension does this cannot be
  built as XML at all; the builder (SCRUM-69) must report it as such.
- **anndata**: its own `conf.py` hook `skip_private_bases` raises in `autodoc-process-bases`
  (`'str' object has no attribute '__name__'`) with the dependencies that resolve today on
  Python 3.12 (their Read the Docs build uses 3.14).

## Results (2026-12-01)

Reader 5 (this branch, with the fixes from the review of #86), 10 projects built. **No crash**
in reader, chunker, inventory or examples; `notinspec ci` finishes on all 10 (`notinspec demo
--no-claims` tried on packaging-guide and sphinx on 2026-11-28: fine). The counts below are the
same as on 2026-11-28: the #86 fixes change text and field values, not counts.

| Case | Sphinx | Docs | Chunks | Symbols | Signatures | Examples | Unavailable |
|---|---|---|---|---|---|---|---|
| packaging-guide | 9.2.0 | 83 | 733 | 0 | 0 | 460 | L0, L1, L3: no Python symbol |
| capi-compat | 9.1.1 | 6 | 186 | 0 | 0 | 3 | L0, L1, L3: no Python symbol; domain c not in the inventory |
| sphinx | 9.1.1 | 155 | 2,169 | 470 | 265 | 630 | domains c, cpp, js, rst, std, describe not in the inventory (MVP: py) |
| telegram | 9.1.0 | 408 | 4,993 | 4,570 | 1,642 | 463 | — |
| networkx | 9.1.1 | 1,567 | 2,469 | 1,326 | 1,271 | 2,172 | — |
| pydicom | 9.1.1 | 625 | 1,719 | 1,265 | 765 | 435 | — |
| myst | 9.1.1 | 58 | 781 | 448 | 277 | 273 | — |
| sphinx-design | 9.1.1 | 16 | 145 | 0 | 0 | 87 | L0, L1, L3: no Python symbol |
| autoapi | 9.1.1 | 10 | 141 | 86 | 20 | 30 | domains rst, std not in the inventory |
| nox | 9.1.1 | 7 | 144 | 33 | 22 | 167 | — |

Reading all 10 takes under 40 s on a laptop (telegram, the largest, 14 s).

### Unknown nodes and fields

Counts from `corpus.py` (the reader's `unknown node <tag> (Nx)` warnings), per reader version.

| Case | Reader 3 (`main`) | Reader 4 (#86) | Reader 5 (this branch) |
|---|---|---|---|
| packaging-guide | `line` 15, `transition` 10, `line_block` 6, `hlistcol` 4, `figure` 2, `todo_node` 2, `CollapseNode` 1, `CollapseSummaryNode` 1, `hlist` 1 | `transition` 10, `figure` 2, `CollapseNode` 1, `CollapseSummaryNode` 1 | — |
| capi-compat | — (but every C heading and signature was garbled: `### PyObject *PyDict_AsFrozenDictAndClearPyObject *dict()`, #77) | — | — |
| sphinx | `line` 19, `figure` 12, `manpage` 10, `todo_node` 10, `line_block` 4, `graphviz` 3, `inheritance_diagram` 3, `transition` 3, `topic` 2; fields `Default` 334, `Arguments` 2, `Return values` 1, `Throws` 1, 9 one-offs | `figure` 12, `manpage` 10, `transition` 3; same fields | fields: 9 one-offs (below) |
| telegram | `figure` 3, `mermaid` 3 | same | — |
| networkx | `line` 27, `figure` 19, `transition` 14, `line_block` 9 | `figure` 19, `transition` 14 | — |
| pydicom | `line` 18, `line_block` 6, `topic` 1 | — | — |
| myst | `PassthroughTextElement` 8, `figure` 5, `line` 3, `sd_icon` 3, `transition` 3, `line_block` 2, `legend` 1, `topic` 1; field `Target` 1 | `figure` 5, `sd_icon` 3, `transition` 3, `legend` 1; field `Target` 1 | field `Target` 1 |
| sphinx-design | `sd_icon` 431, `PassthroughTextElement` 55, `sd_badge` 27, `list_item` 11, `fontawesome` 10, `steps_list` 5, `sd_line_break` 1, `transition` 1 | the same without `PassthroughTextElement` | — |
| autoapi | `PassthroughTextElement` 4, `inheritance_diagram` 1 | — | — |
| nox | — | — | — |

Left as warnings on purpose (one-off field names in the Sphinx docs' own examples and
`.. rst:directive:option::` texts, not something a library's API docs use): `Chinese`,
`Japanese`, `No-contents-entry`, `No-index-entry`, `dic_enc`, `dict`, `lib`, `user_dic`,
`user_dic_enc`; MyST-Parser's `Target`.

What reader 5 adds (SPEC §6.1): `figure` / `legend` and sphinx-toolbox `CollapseNode`
transparent; `transition` and `mermaid` ignored; sphinx-design `sd_icon` / `fontawesome` icons
dropped, `sd_badge` / `sd_line_break` inline, `steps_list` a list; `manpage` inline; fields
`Arguments` → param, `Throws` → raises, `Return values` → returns, `Default` → a `signature`
block like `Type`.

### The rendered text, read by eye

Counts of warnings and crashes do not show text that is wrong. Read on 2026-12-01 (reader 5
with the #86 fixes):

- **C++** (`corpus-sphinx`, `usage/domains/cpp`, 65 headings): every API heading is the
  object's own name (`MyContainer`, `Iterator`, `advance()`, `Wrapper` > `Outer` > `Inner`);
  before the fix, 10 template headings were the template parameter (`T`, `It()`, `TOuter`,
  `TInner`). Signatures keep the template line: `template<typename T> using MyContainer =
  std::vector<T>`, `std::Iterator{It} void advance(It &it)`, `template<> class Outer<int>`.
  Still odd, not wrong: a `.. cpp:alias::` has no name of its own, so its heading is its first
  signature (`#### void f(double d) const`); the literal `template\<typename TOuter>` keeps its
  backslash, as the page's source and HTML do.
- **C** (`corpus-sphinx` `usage/domains/c`, `corpus-capi-compat` `api`): headings `f()`,
  `PyDict_AsFrozenDictAndClear()`; signatures `int f(int i)`,
  `PyObject *PyDict_AsFrozenDictAndClear(PyObject *dict)`.
- **Grammar** (`productionlist`): no built project has one. CPython's reference is the only
  candidate and does not build as XML (above). The test uses the node shape Sphinx 9.1 writes
  (`ProductionList.make_production`: the name as `literal_strong`, ` ::= ` right-aligned to the
  longest name, a continuation line indented to the rules); not yet checked on a real build.
- **`:ivar:` / Attributes fields**: no `Variables` or `Attributes` field in any of the 10
  projects (field names counted over all XML), so the new `attribute` value changes nothing
  here.
