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

## Corpus 2 (2026-12-05)

Five more projects, picked as a supervisor might pick them, and built the way the live demo
builds a random project: `.github/workflows/build-xml.yml` (Run workflow, `repository` + `ref`,
Python 3.12, nothing else), not a hand-written `build.sh` case. The XML is in
`tmp/corpus2/<project>/` of whoever built it, not in git.

| Project | Shape | Ref | Build | Docs | Chunks | Symbols | Signatures | Examples |
|---|---|---|---|---|---|---|---|---|
| django/django | Python domain written by hand, no autodoc; own object types (`setting`, `templatetag`, `django-admin` options) | `6.0.9` | yes, 1 min | 668 | 8,645 | 2,968 | 1,540 | 4,006 |
| pytest-dev/pytest | autodoc + hand-written, overloads, `pytest` console blocks, big changelog | `9.2.0` | yes, 1 min | 257 | 2,038 | 571 | 317 | 1,075 |
| sqlalchemy/sqlalchemy | big autodoc API, sphinx-paramlinks, `pycon+sql` blocks, `conf.py` in `doc/build` | `rel_2_1_10` | **part**: 76 XML files, see below | 76 | 4,373 | 1,422 | 776 | 2,159 |
| executablebooks/MyST-NB | executed notebooks: cells and their outputs | `v1.4.0` | yes, 1.5 min | 22 | 295 | 107 | 61 | 215 |
| tox-dev/tox | CLI docs from sphinx-argparse-cli, RTD `build.commands` | `4.67.20` | **no**, see below | | | | | |

Counts with reader 7 and inventory builder 4 (this branch). **No crash** in reader, chunker,
inventory or examples; `notinspec ci` and the offline L0/L1 survey
(`python -m notinspec.tasks.survey`) pass on all 4. Reading Django, the largest, takes 2.3 s.

### Builds that fail or stop part way

Both for the builder, #165.

- **tox**: its docs dependency group needs Python ≥ 3.15 (`release-creator`), which the
  workflow does not offer, and then `conf.py` imports `truststore`, which nothing installed. The
  job summary showed Sphinx's "please report this error" line instead of the
  `ModuleNotFoundError`: `failure()` in `build_sphinx_xml.py` only looks for an exception at the
  start of a line, and Sphinx indents it (python-telegram-bot failed the same way on
  2026-12-01).
- **SQLAlchemy**: `sphinx-build` stops while writing (`TypeError: _call_default_visit() takes 2
  positional arguments but 3 were given`, in one of zzzeeksphinx, changelog or
  sphinx-paramlinks), after 76 documents, most of the ORM API missing. The job is green and only
  its summary says "XML may be incomplete"; a run would show results from part of the docs and
  not say so.

### What reading the output by eye found

- **Description after an empty `desc`** (Django, fixed in reader 7). Django writes
  `.. method:: filter(*args, **kwargs)` with no body and its text unindented after it, so in
  the XML the description is a sibling of the `desc`, not its content. 830 of Django's 3,022
  Python objects (the Sphinx docs: 3, every other project: 0) had a section with only the
  signature: gold context without the description, and `versionadded` / `deprecated` in
  nobody's section (inventory changes 10 → 15 after the fix). The reader now gives the
  siblings up to the next `desc` or section to the `desc`, when the first of them is a
  paragraph and the domain is `py` (SPEC §6.1). Text is only moved: the words of all Django
  chunks are the same before and after; 490 parent sections with no text left give no chunk.
  Other projects unchanged, except 4 chunks of Sphinx's own docs (examples of
  `.. py:function::` in "Python Signatures").
- **Signature names that are not a Python path** (fixed in inventory builder 4). Sphinx keeps the
  whole text as the name when it cannot parse a signature: Django `.. attribute:: kind = 'day'`
  (25: `kind`, `lookup_name`, `output_field`, `has_perm(perm, obj=None):`), trio
  `Asynchronous file interface.wrapped` (2), python-telegram-bot one. They are skipped with a
  warning instead of becoming symbols and L0 / L1 subjects.
- **Hosted claims on every chunk.** Django has 7,933 chunks with prose, 2,279 extraction
  requests per extractor (pytest 684, SQLAlchemy 1,190, urllib3 116); the hosted worker asked
  for all of them. Fixed in a separate PR (a fixed sample of 80 chunks).
- Left for #166: Django's flattened index documents 13 classes without a module
  (`CreateView` besides `django.views.generic.edit.CreateView`); pytest's plugin list is one
  table of 72,261 tokens in one chunk (tables are never cut; no prose, so no claims); pytest's
  hooks and fixtures are functions in `_pytest.*`, so L1 asks for `_pytest.hookspec.…` paths;
  MyST-NB notebook outputs keep ANSI colour codes as `[93m` (the builder drops only the escape
  character; #165).
- Unknown fields and nodes, left as warnings: SQLAlchemy `Raise` (a typo), `Attribute impl`,
  `Attribute op`, `decoration`, `footer_topic`; pytest `param msg`, `param kwargs` (fields after
  a section inside a docstring, so outside the parameter list); MyST-NB `Setter accepts`.
- Notebooks (MyST-NB) read well: an input cell is an `ipython3` code block, its output a
  `myst-ansi` block (an example without an adapter, so no call record).

## Corpus 3 (2026-12-06)

Three more Python projects, built like corpus 2 with `build-xml.yml` (Python 3.12, nothing
else; each build under a minute) and run through the whole deterministic path on `main`
(`33e3b3b`, reader 8, inventory builder 5), plus K1/K4 from #163. The XML is in
`tmp/corpus3/<project>/` of whoever built it, not in git.

| Project | Shape | Ref | Docs | Chunks | Symbols | Signatures | Calls in examples |
|---|---|---|---|---|---|---|---|
| pallets/click | hand-written guides + autodoc API, decorators, `sphinxcontrib-log-cabinet` | `8.5.1` | 38 | 501 | 214 | 171 | 481 |
| python-attrs/attrs | MyST + doctests, the old `attr` namespace next to `attrs` | `26.1.0` | 16 | 274 | 112 | 78 | 137 |
| more-itertools/more-itertools | one API page of ~170 functions, a doctest each, signatures written in `api.rst` | `v11.2.1` | 6 | 258 | 173 | 175 | 374 |

**No crash** in reader, chunker, inventory, examples, `notinspec demo --no-claims`, the offline
L0/L1 survey (PASS on all 3) or K1/K4. Hosted claims profile (`--sample-chunks 80`, qwen +
Haiku, jev) on FIIT: 2.5–3.5 min a project, no failed request except one Haiku answer per
project cut at the completion limit in attrs and more-itertools. `notinspec run` on Groq
(`qwen/qwen3.8-27b`, demo profile) on more-itertools and click: L0 `gold` 10/10, L1 `gold` 8/10
and 9/10, every miss the model's (`unique_justseen`'s `key` named required, `click.core` for
`click.Context`); L2 and L3 unavailable on `main` with their reason.

- **K1** (#163): 4 findings, all false. click calls a method through its class,
  `click.Group.get_command(self, ctx, matches[0])`; attrs documents its old names as
  `.. function:: attr.fields_dict` (no parameter list, so `attr.fields_dict()`) with "Same as
  `attrs.fields_dict`". Both are skipped in #163 now (K1 3). The 2 left are more-itertools'
  hand-written signature lines that leave out what the prose explains (`sample(…)` without
  `counts`, `islice_extended(it)[10:20:2]`), the open item of Django's `get_model` (SPEC §18).
  K4: none (click and attrs only deprecate; nothing removed is called).
- **Aliases without a parameter list** also give L1 a wrong reference: 16 of attrs' 24
  `required-parameters` items are on `attr.*` aliases and expect no parameters, and 7 of those
  take one (`attr.fields_dict` takes `cls`, like `attrs.fields_dict`). Issue after the demo.
- **`CollapsedLog`** (`sphinxcontrib-log-cabinet`, every Pallets project: Flask, Werkzeug, Jinja,
  Click): 110 unknown-node warnings on click; the text and its 192 version directives are read
  (made transparent the result is the same), so only the warning is left. Issue after the demo.
