"""Sphinx doctree → typed blocks, straight from the nodes (SPEC §6.1).

No XML → Markdown → parser round trip: it would lose node types, break on text that looks like
Markdown and could not express one block per parameter. The text built here is Markdown-like
and read-only (for display and citations); block line ranges point into it.

Structure:

- `section` + `title` → `heading`, level = depth (`#` × level, at most 6 shown).
- `desc` (any domain and object type) → `heading` one level below its parent; the title is the
  `desc_name` of the first signature, plus `()` for functions, methods and decorators. Each
  `desc_signature` → one `signature` block (the whole signature in backticks, one line).
  The C and C++ domains wrap a signature in `desc_signature_line`s (a C++ template has one
  for `template<...>`): they are transparent, and several are joined into the one line.
  The block also carries the signature as data, input for the inventory (SPEC §6.3):
  `name` = qualified path (`module` + `fullname`), `objtype` = domain + object type
  (`py:method`), `parameters` from the `desc_parameter` node types (name with `*` / `**`,
  annotation, default; `*` and `/` separators as their own entries), `type` = `-> X` or the
  `: X` of an attribute.
  `desc_content` is transparent. A Python class or exception whose `desc_content` starts with
  autodoc's `Bases: …` paragraph (`show-inheritance`) also gets its bases on every signature
  block (`Block.bases`): a cross-reference gives its target (`refid`, or the `#` anchor of
  `refuri`, also to another project), anything else its text; a type argument in brackets
  (`Generic[T]`) is no base. Only the English label is read: in translated docs autodoc writes
  another word, and the class has no bases. The paragraph itself stays a `text` block.
- **Order inside a section or `desc_content`:** first all its own body content in document
  order, then nested `desc`s, then subsections. Prose that follows a `desc` in the source
  stays in the section's own chunk instead of being attached to the last API description.
- **Description after an empty `desc`** (Django: `.. method:: filter(*args, **kwargs)`, then
  the text unindented): when a `desc` has an empty `desc_content` and body content follows it
  among its siblings, that content up to the next `desc` or `section` is the `desc`'s own, as
  if it were indented. Otherwise the symbol's section would hold only its signature.

Body nodes:

| Node | Block |
|---|---|
| `paragraph`, `compact_paragraph`, `centered` | `text` |
| `line_block` (`.. line-block::`, `|` lines) | `text`, one line per `line`, nested ones indented |
| `versionmodified` (`deprecated`, `versionadded`, ...) | `text` + `directives` (below) |
| `bullet_list`, `(enumerated|steps)_list`, `definition_list`, `glossary` | `list`, never cut |
| `literal_block`, `doctest_block` (`pycon`), `math_block` (`math`) | `code`, fenced, text as is |
| `productionlist` | `code`, one `name ::= rule` line per `production` (a grammar, not prose) |
| `container.literal-block-wrapper` | one `code` block, the `caption` above the fence |
| `container`s (`sd-tab-*`, ...), `hlist(col)`, `figure`, `legend`, `CollapseNode` | transparent |
| `rubric` | `text` in bold: never a heading, never starts a section |
| `note`, `warning`, `seealso`, ..., generic `admonition` | `admonition` (`Note: ...`) |
| `topic`, `sidebar` | `admonition`, the title as its label (like generic `admonition`) |
| `block_quote` | `quote` (`> `) |
| `table`, `autosummary_table` | `table` (pipe table, never cut) |
| `footnote`, `citation` | `text` (`[label] text`) |
| `field_list` in a `desc` | one block per entry (`fields.py`); elsewhere a `list` |
| `index`, `target`, `comment`, `meta`, `image`, `raw`, ... (`_IGNORED`) | ignored |
| `todo_node` (no claim about the library), `graphviz`, `inheritance_diagram`, `mermaid` | ignored |
| `transition` (horizontal rule) | ignored |
| toctree `compound` and `compact_paragraph`, `topic.contents` | ignored (navigation, not content) |
| anything else | its children (or its text) with a warning `unknown node <tag>` |

Version directives (`versionmodified`) are prose, and their first block also keeps the
directive's `(type, version)` in `Block.directives`, input for `Change` (SPEC §6.3). Inside a
parameter entry, the `field` block keeps it.

Code inside a list, quote, admonition or field entry is part of that block and is also
recorded as a nested `code` block, so NLI windows leave it out.

Cross-references whose title names another import path than their target (`inline.xref`) go to
`Block.xrefs` of the outermost block they are in: the paragraph, list, table or first parameter
entry of a body element, or the signature. Only the section matters (`Inventory.aliases`), so a
reference in a heading is not kept.
"""

import keyword
import unicodedata
from collections import Counter
from collections.abc import Callable, Iterator, Sequence
from xml.etree.ElementTree import Element

from notinspec.chunking import Block, BlockDocument, BlockKind, ParsedBlock, SignatureParameter
from notinspec.sphinx import fields
from notinspec.sphinx.fields import Atom, atoms
from notinspec.sphinx.inline import (
    CODE_TAGS,
    SKIP_TAGS,
    TEXT_TAGS,
    Context,
    Run,
    backticks,
    collapse,
    element_runs,
    inline,
    render,
    text,
    xref,
)
from notinspec.sphinx.pieces import (
    Composed,
    Nested,
    Piece,
    code_piece,
    compose,
    prefixed,
    text_piece,
)

_INLINE = (
    CODE_TAGS | TEXT_TAGS | SKIP_TAGS | {"footnote_reference", "citation_reference", "problematic"}
)
_IGNORED = frozenset(
    {
        "index",
        "target",
        "comment",
        "meta",
        "substitution_definition",
        "autosummary_toc",
        "tabular_col_spec",
        "image",
        "raw",
        "label",
        "colspec",
        "todo_node",  # sphinx.ext.todo: notes for the authors, not claims about the library
        "todolist",
        "graphviz",  # diagrams, like `image`
        "inheritance_diagram",
        "mermaid",  # sphinxcontrib-mermaid
        "transition",  # a horizontal rule
    }
)
_TRANSPARENT = frozenset({"hlist", "hlistcol", "figure", "legend", "CollapseNode"})
_TOPICS = frozenset({"topic", "sidebar"})
_ADMONITIONS = {
    "note": "Note",
    "warning": "Warning",
    "caution": "Caution",
    "attention": "Attention",
    "tip": "Tip",
    "important": "Important",
    "hint": "Hint",
    "danger": "Danger",
    "error": "Error",
    "seealso": "See also",
    "admonition": "",  # generic: its own title
}
_CALLABLE = frozenset({"function", "method", "classmethod", "staticmethod", "decorator"})
_CLASSES = frozenset({"py:class", "py:exception"})
_BASES_LABEL = "Bases: "  # autodoc's label in English docs; translated docs are not read


def render_document(
    root: Element, docname: str, warnings: Counter[str], count_tokens: Callable[[str], int]
) -> BlockDocument:
    """Blocks of one `<document>`. Pure apart from adding to `warnings`."""
    renderer = _Renderer(Context(docname, warnings))
    return _layout(docname, renderer.ordered(list(root), 0), count_tokens)


class _Renderer:
    def __init__(self, ctx: Context) -> None:
        self.ctx = ctx
        self.in_desc = 0
        self.depth = 0  # of `content` calls: the outermost one hands out `ctx.xrefs`

    # --- structure ---------------------------------------------------------------------

    def ordered(self, children: list[Element], level: int) -> list[Piece]:
        """Own body content first, then nested `desc`s, then subsections."""
        adopted = _adopted(children)
        taken = {id(e) for items in adopted.values() for e in items}
        body = [
            c for c in children if c.tag not in ("desc", "section", "title") and id(c) not in taken
        ]
        out = self.content(body, level)
        for child in children:
            if child.tag == "desc":
                out += self.desc(child, level + 1, adopted.get(id(child), []))
        for child in children:
            if child.tag == "section":
                out += self.section(child, level + 1)
        return out

    def section(self, el: Element, level: int) -> list[Piece]:
        title = el.find("title")
        out = [self.heading(level, title)] if title is not None else []
        return out + self.ordered(list(el), level)

    def heading(self, level: int, title: Element) -> Piece:
        line = inline(title, self.ctx)
        plain = inline(title, self.ctx, code=False)
        return Piece("heading", [f"{'#' * min(level, 6)} {line}"], heading=(level, plain))

    def desc(self, el: Element, level: int, adopted: Sequence[Element] = ()) -> list[Piece]:
        signatures = el.findall("desc_signature")
        name = _find(signatures[0], "desc_name") if signatures else None
        title = text(name) if name is not None else ""
        if not title:
            title = _signature(signatures[0]) if signatures else el.get("objtype", "")
        if el.get("objtype") in _CALLABLE:
            title += "()"
        out = [Piece("heading", [f"{'#' * min(level, 6)} {title}"], heading=(level, title))]
        objtype = ":".join(filter(None, (el.get("domain"), el.get("objtype")))) or None
        content = el.find("desc_content")
        bases = _bases(content) if objtype in _CLASSES else ()
        out += [_signature_piece(s, objtype, bases) for s in signatures]
        items = [*(content if content is not None else ()), *adopted]
        if content is not None or adopted:
            self.in_desc += 1
            out += self.ordered(items, level)  # nested descs: level + 1
            self.in_desc -= 1
        return out

    # --- body --------------------------------------------------------------------------

    def content(self, items: Sequence[Atom], level: int) -> list[Piece]:
        """Mixed content: text and inline nodes become paragraphs, block nodes blocks.

        The outermost call gives the cross-references seen while rendering one paragraph or
        body element to its first piece; nested calls leave them for it."""
        outer = self.depth == 0
        if outer:
            self.ctx.xrefs.clear()  # seen outside a body (a heading): not kept
        self.depth += 1
        out: list[Piece] = []
        buffer: list[Run] = []

        def take(pieces: list[Piece]) -> None:
            if outer:
                if pieces:
                    pieces[0].xrefs += self.ctx.xrefs
                self.ctx.xrefs.clear()

        def flush() -> None:
            line = render(buffer)
            pieces = [text_piece(line)] if line else []
            take(pieces)
            out.extend(pieces)
            buffer.clear()

        try:
            for item in items:
                if isinstance(item, str):
                    buffer.append((False, item))
                elif _is_inline(item):
                    buffer.extend(element_runs(item, self.ctx))
                else:
                    flush()
                    pieces = self.block(item, level)
                    take(pieces)
                    out += pieces
            flush()
        finally:
            self.depth -= 1
        return out

    def children(self, el: Element, level: int, skip: tuple[str, ...] = ()) -> list[Piece]:
        return self.content([a for a in atoms(el) if not _tagged(a, skip)], level)

    def block(self, el: Element, level: int) -> list[Piece]:
        tag = el.tag
        if tag in _IGNORED:
            return []
        if tag == "versionmodified":
            return self.version_modified(el, level)
        if tag in _TRANSPARENT:
            return self.children(el, level)
        if tag in ("paragraph", "compact_paragraph", "glossary", "centered"):
            if el.get("toctree") == "1":
                return []
            return self.children(el, level)
        if tag == "section":
            return self.section(el, level + 1)
        if tag == "desc":
            return self.desc(el, level + 1)
        if tag in ("bullet_list", "enumerated_list", "steps_list"):  # steps: sphinx-design
            return self.bullets(el, level)
        if tag == "definition_list":
            return self.definition_list(el, level)
        if tag == "field_list":
            if self.in_desc:
                return fields.field_list(el, self.ctx, lambda a: self.content(a, level))
            return self.field_list(el, level)
        if tag == "literal_block":
            return [code_piece("".join(el.itertext()), _lang(el.get("language")))]
        if tag == "doctest_block":
            return [code_piece("".join(el.itertext()), "pycon")]
        if tag == "math_block":
            return [code_piece("".join(el.itertext()), "math")]
        if tag == "productionlist":
            return [code_piece(_productions(el), None)]
        if tag == "line_block":
            lines = self.lines(el)
            return [Piece("text", lines)] if lines else []
        if tag in _TOPICS:
            if el.tag == "topic" and "contents" in el.get("classes", "").split():
                return []  # `.. contents::`: navigation, like a toctree
            return self.admonition(el, level)
        if tag == "container":
            return self.container(el, level)
        if tag == "rubric":
            line = inline(el, self.ctx)
            return [text_piece(f"**{line}**")] if line else []
        if tag in _ADMONITIONS:
            return self.admonition(el, level)
        if tag == "block_quote":
            return self.quote(el, level)
        if tag == "autosummary_table":
            return [p for t in el.findall("table") for p in self.table(t, level)]
        if tag == "table":
            return self.table(el, level)
        if tag in ("footnote", "citation"):
            label = el.find("label")
            pieces = self.children(el, level, skip=("label",))
            mark = f"[{text(label)}]" if label is not None else ""
            return [_merge("text", prefixed(mark, pieces) if mark else pieces)]
        if tag == "compound":
            return (
                []
                if "toctree-wrapper" in el.get("classes", "").split()
                else self.children(el, level)
            )
        if tag in ("title", "subtitle", "caption", "attribution", "CollapseSummaryNode"):
            line = inline(el, self.ctx)
            return [text_piece(line)] if line else []
        self.ctx.unknown(tag)
        if len(el):
            return self.children(el, level)
        line = inline(el, self.ctx)
        return [text_piece(line)] if line else []

    def version_modified(self, el: Element, level: int) -> list[Piece]:
        """`deprecated`, `versionadded`, ...: prose, and its first block keeps type and version."""
        pieces = self.children(el, level)
        type_, version = el.get("type"), el.get("version")
        if pieces and type_ and version:
            pieces[0].directives.append((type_, version))
        return pieces

    def container(self, el: Element, level: int) -> list[Piece]:
        if "literal-block-wrapper" not in el.get("classes", "").split():
            return self.children(el, level)
        caption = el.find("caption")
        code = el.find("literal_block")
        if code is None:
            return self.children(el, level)
        label = inline(caption, self.ctx) if caption is not None else None
        return [code_piece("".join(code.itertext()), _lang(code.get("language")), label)]

    def bullets(self, el: Element, level: int) -> list[Piece]:
        try:
            number = int(el.get("start", "1"))
        except ValueError:
            number = 1
        items: list[Composed] = []
        for i, item in enumerate(el.findall("list_item")):
            marker = "- " if el.tag == "bullet_list" else f"{number + i}. "
            items.append(compose(self.children(item, level), marker, " " * len(marker)))
        return [_join("list", items)] if items else []

    def definition_list(self, el: Element, level: int) -> list[Piece]:
        items = []
        for item in el.findall("definition_list_item"):
            term = item.find("term")
            head = inline(term, self.ctx) if term is not None else ""
            for classifier in item.findall("classifier"):
                head += f" ({inline(classifier, self.ctx)})"
            definition = item.find("definition")
            pieces = self.children(definition, level) if definition is not None else []
            items.append(compose(_labelled(head, pieces), "- ", "  "))
        return [_join("list", items)] if items else []

    def field_list(self, el: Element, level: int) -> list[Piece]:
        """A field list outside an API description (rare): a plain list."""
        items = []
        for item in el.findall("field"):
            name, body = item.find("field_name"), item.find("field_body")
            head = inline(name, self.ctx) if name is not None else ""
            pieces = self.children(body, level) if body is not None else []
            items.append(compose(_labelled(head, pieces), "- ", "  "))
        return [_join("list", items)] if items else []

    def lines(self, el: Element, indent: str = "") -> list[str]:
        """`line_block`: one line per `line`, a nested `line_block` indented; empty lines go."""
        out: list[str] = []
        for child in el:
            if child.tag == "line":
                line = inline(child, self.ctx)
                if line:
                    out.append(indent + line)
            elif child.tag == "line_block":
                out += self.lines(child, indent + "  ")
        return out

    def admonition(self, el: Element, level: int) -> list[Piece]:
        label = _ADMONITIONS.get(el.tag, "")
        title = el.find("title")
        if not label:
            label = inline(title, self.ctx) if title is not None else "Note"
        own_title = el.tag == "admonition" or el.tag in _TOPICS
        pieces = self.children(el, level, skip=("title",) if own_title else ())
        return [_merge("admonition", prefixed(f"{label}:", pieces))]

    def quote(self, el: Element, level: int) -> list[Piece]:
        lines, nested, directives = compose(self.children(el, level))
        quoted = [f"> {line}" if line else ">" for line in lines]
        return [Piece("quote", quoted, nested=nested, directives=directives)]

    def table(self, el: Element, level: int) -> list[Piece]:
        head: list[list[str]] = []
        body: list[list[str]] = []
        for tgroup in el.findall("tgroup"):
            for part, rows in (("thead", head), ("tbody", body)):
                for section in tgroup.findall(part):
                    rows += [self.row(r, level) for r in section.findall("row")]
        rows = head + body
        if not rows:
            return []
        width = max(len(r) for r in rows)
        rows = [r + [""] * (width - len(r)) for r in rows]
        lines = [_row(rows[0]), _row(["---"] * width), *(_row(r) for r in rows[1:])]
        title = el.find("title")
        caption = inline(title, self.ctx) if title is not None else ""
        return [Piece("table", [caption, *lines] if caption else lines)]

    def row(self, row: Element, level: int) -> list[str]:
        cells = []
        for entry in row.findall("entry"):
            pieces = self.children(entry, level)
            words = " ".join(line.strip() for p in pieces for line in p.lines if line.strip())
            cells.append(words.replace("|", "\\|"))
        return cells


def _signature_piece(sig: Element, objtype: str | None, bases: tuple[str, ...] = ()) -> Piece:
    """One `desc_signature`: the line to show, plus its path, parameters and type as data."""
    params = _find(sig, "desc_parameterlist")
    return Piece(
        "signature",
        [backticks(_signature(sig))],
        name=_path(sig),
        type=_signature_type(sig),
        objtype=objtype,
        parameters=None if params is None else tuple(_parameters(params, optional=False)),
        xrefs=[pair for ref in sig.iter("reference") if (pair := xref(ref)) is not None],
        bases=bases,
    )


def _bases(content: Element | None) -> tuple[str, ...]:
    """The bases of autodoc's `Bases: A, B` paragraph, the first child of a class's content."""
    first = content[0] if content is not None and len(content) else None
    if first is None or first.tag != "paragraph" or first.text != _BASES_LABEL:
        return ()
    out: list[str] = []
    depth = 0  # inside `[...]`: type arguments of a generic base
    for child in first:
        if depth == 0 and child.tag in ("reference", "literal"):
            target = child.get("refid") or child.get("refuri", "").partition("#")[2]
            name = target if _module_name(target) else collapse(text(child))
            if name:
                out.append(name)
        tail = child.tail or ""
        depth += tail.count("[") - tail.count("]")
    return tuple(out)


def _path(sig: Element) -> str | None:
    """Qualified name: `module` + `fullname` (Python domain), else the first id, else the name.

    `ids` is no fallback for Python: overloads have none and some are slugified. Without a
    current module Sphinx 9 writes `module="True"`, so only a dotted Python name counts.
    """
    fullname, module = sig.get("fullname"), sig.get("module")
    if fullname:
        return f"{module}.{fullname}" if module and _module_name(module) else fullname
    ids = sig.get("ids", "").split()
    if ids:
        return ids[0]
    name = _find(sig, "desc_name")
    return text(name) or None if name is not None else None


def _parts(sig: Element) -> list[Element]:
    """Children of a `desc_signature`; for C/C++ those of its main `desc_signature_line`.

    A C++ template's first line has a `desc_name` too (`template<typename T>`: `T`). The main
    line has the permalink; a redeclaration has none, then it is the last line with a
    `desc_name` (a trailing `requires` clause comes after it).
    """
    lines = sig.findall("desc_signature_line")
    if not lines:
        return list(sig)
    named = [line for line in lines if line.find("desc_name") is not None] or lines
    return list(next((line for line in lines if line.get("add_permalink") == "1"), named[-1]))


def _find(sig: Element, tag: str) -> Element | None:
    return next((child for child in _parts(sig) if child.tag == tag), None)


def _module_name(value: str) -> bool:
    return all(part.isidentifier() and not keyword.iskeyword(part) for part in value.split("."))


def _signature_type(sig: Element) -> str | None:
    """`-> X` of a callable, or `: X` of an attribute or property."""
    returns = _find(sig, "desc_returns")
    if returns is not None:
        return text(returns) or None
    for annotation in (c for c in _parts(sig) if c.tag == "desc_annotation"):
        children = [c for c in annotation if c.tag != "desc_sig_space"]
        if children and children[0].tag == "desc_sig_punctuation" and text(children[0]) == ":":
            # everything after the ":", with the spaces and the bare text between nodes:
            # in `float | _TYPE_DEFAULT | None`, `_TYPE_DEFAULT` is the tail of a space node
            after = list(annotation)
            after = after[after.index(children[0]) :]
            value = (after[0].tail or "") + "".join(
                "".join(c.itertext()) + (c.tail or "") for c in after[1:]
            )
            return collapse(value) or None
    return None


def _parameters(params: Element, *, optional: bool) -> Iterator[SignatureParameter]:
    """Children of a parameter list. `desc_optional` (`compile(source[, filename])`, used for
    signatures that are not valid Python) is walked into; what is inside it is optional."""
    for child in params:
        if child.tag == "desc_optional":
            yield from _parameters(child, optional=True)
        elif child.tag == "desc_parameter":
            yield _parameter(child, optional=optional)


def _parameter(param: Element, *, optional: bool = False) -> SignatureParameter:
    """`desc_parameter` → name (with `*` / `**`), annotation and default, from the node types."""
    prefix, name = "", None
    annotation: list[str] = []
    default: str | None = None
    part = "name"  # name → annotation (after ":") → default (after "=")
    for child in param:
        value = "".join(child.itertext())
        if child.tag == "desc_sig_operator" and value in ("*", "**", "/") and name is None:
            prefix += value
        elif child.tag == "desc_sig_name" and name is None:
            name = value
        elif child.tag == "desc_sig_punctuation" and value == ":" and part == "name":
            part = "annotation"
        elif child.tag == "desc_sig_operator" and value == "=" and part != "default":
            part = "default"
        elif "default_value" in child.get("classes", "").split():
            default = collapse(value)
        elif part == "annotation":
            annotation.append(value)
    if name is None:
        return SignatureParameter(prefix or collapse("".join(param.itertext())), optional=optional)
    annotated = collapse("".join(annotation)) or None
    return SignatureParameter(prefix + name, annotated, default, optional=optional)


def _signature(sig: Element) -> str:
    """`desc_signature` → one line: `trio.run(async_fn, *args, clock=None) -> RetT`."""
    parts: list[str] = []
    for child in sig:
        if child.tag == "desc_signature_line":  # C/C++: lines joined with a space
            parts.append(f" {_signature(child)} ")
        elif child.tag == "desc_parameterlist":
            params = ", ".join(collapse("".join(p.itertext())) for p in child)
            parts.append(f"({params})")
        elif child.tag == "desc_returns":
            parts.append(f" -> {text(child)}")
        elif child.tag not in _IGNORED:
            parts.append("".join(child.itertext()))
    return collapse("".join(parts))


def _productions(el: Element) -> str:
    """`productionlist` → one line per production, as Sphinx ≥ 8.2 writes it: the name
    (`literal_strong`), `::=` padded so the rules line up, the rule; a continuation line is
    indented to the rules."""
    return "\n".join("".join(p.itertext()).rstrip() for p in el.findall("production"))


def _is_inline(el: Element) -> bool:
    if el.tag in _INLINE or el.tag.startswith("desc_sig"):
        return True
    known = el.tag in _IGNORED or el.tag in _BLOCK_TAGS
    return not known and len(el) == 0  # unknown leaf: its text inline (warned)


_BLOCK_TAGS = frozenset(
    {
        "paragraph",
        "compact_paragraph",
        "versionmodified",
        "glossary",
        "section",
        "desc",
        "bullet_list",
        "enumerated_list",
        "steps_list",
        "definition_list",
        "field_list",
        "literal_block",
        "doctest_block",
        "math_block",
        "productionlist",
        "line_block",
        "centered",
        "container",
        "rubric",
        "block_quote",
        "autosummary_table",
        "table",
        "footnote",
        "citation",
        "compound",
        "title",
        "caption",
        "subtitle",
        "attribution",
        "CollapseSummaryNode",
        *_ADMONITIONS,
        *_TRANSPARENT,
        *_TOPICS,
    }
)


def _adopted(children: list[Element]) -> dict[int, list[Element]]:
    """`id(desc)` → the siblings after a Python `desc` with an empty `desc_content`, up to the
    next `desc` or `section`, when the first of them that is content is a paragraph.

    Only a paragraph: autosummary's class pages follow an empty `__init__` with the class's
    own `rubric` and member tables, and C or rst examples follow a bare declaration with text
    about the whole section; neither describes the `desc` before it."""
    out: dict[int, list[Element]] = {}
    for i, child in enumerate(children):
        if child.tag != "desc" or child.get("domain") != "py":
            continue
        content = child.find("desc_content")
        if content is not None and (len(content) or (content.text or "").strip()):
            continue
        following: list[Element] = []
        for sibling in children[i + 1 :]:
            if sibling.tag in ("desc", "section"):
                break
            following.append(sibling)
        first = next((s for s in following if s.tag not in _IGNORED), None)
        if first is not None and first.tag == "paragraph":
            out[id(child)] = following
    return out


def _tagged(atom: Atom, tags: tuple[str, ...]) -> bool:
    return not isinstance(atom, str) and atom.tag in tags


def _labelled(head: str, pieces: list[Piece]) -> list[Piece]:
    """`term: definition` on one line when the definition starts with a paragraph."""
    if not head:
        return pieces
    if not pieces:
        return [text_piece(head)]
    return prefixed(head if head.endswith(":") else f"{head}:", pieces)


def _merge(kind: BlockKind, pieces: list[Piece]) -> Piece:
    lines, nested, directives = compose(pieces)
    return Piece(kind, lines, nested=nested, directives=directives)


def _join(kind: BlockKind, items: list[Composed]) -> Piece:
    lines: list[str] = []
    nested: list[Nested] = []
    directives: list[tuple[str, str]] = []
    for item in items:
        offset = len(lines)
        lines += item.lines
        nested += [Nested(n.start + offset, n.end + offset, n.lang, n.code) for n in item.nested]
        directives += item.directives
    return Piece(kind, lines, nested=nested, directives=directives)


def _row(cells: list[str]) -> str:
    return "| " + " | ".join(cells) + " |"


def _lang(value: str | None) -> str | None:
    return value.lower() if value else None


def _layout(docname: str, pieces: list[Piece], count_tokens: Callable[[str], int]) -> BlockDocument:
    """Number the lines: one blank line between blocks, NFC, no trailing whitespace."""
    lines: list[str] = []
    blocks: list[ParsedBlock] = []
    for piece in pieces:
        if not piece.lines or not any(line.strip() for line in piece.lines):
            continue
        if lines:
            lines.append("")
        start = len(lines) + 1
        own = [_nfc(line).rstrip() for line in piece.lines]
        lines += own
        block = Block(
            kind=piece.kind,
            start_line=start,
            end_line=len(lines),
            tokens=count_tokens("\n".join(own)),
            lang=piece.lang,
            code=piece.code,
            name=_nfc_or_none(piece.name),
            field=piece.field,
            type=_nfc_or_none(piece.type),
            objtype=piece.objtype,
            parameters=_nfc_parameters(piece.parameters),
            directives=tuple(piece.directives),
            xrefs=tuple(sorted(set(piece.xrefs))),
            bases=_nfc_tuple(piece.bases),
        )
        nested = tuple(
            Block(
                kind="code",
                start_line=start + n.start,
                end_line=start + n.end,
                tokens=count_tokens("\n".join(own[n.start : n.end + 1])),
                lang=n.lang,
                code=n.code,
                nested=True,
            )
            for n in piece.nested
        )
        heading = (piece.heading[0], _nfc(piece.heading[1])) if piece.heading else None
        blocks.append(ParsedBlock(block, heading, nested))
    return BlockDocument(docname, "\n".join(lines), tuple(blocks))


def _nfc(value: str) -> str:
    return unicodedata.normalize("NFC", value)


def _nfc_tuple(values: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(_nfc(value) for value in values)


def _nfc_or_none(value: str | None) -> str | None:
    return _nfc(value) if value is not None else None


def _nfc_parameters(
    parameters: tuple[SignatureParameter, ...] | None,
) -> tuple[SignatureParameter, ...] | None:
    if parameters is None:
        return None
    return tuple(
        SignatureParameter(
            _nfc(p.name), _nfc_or_none(p.annotation), _nfc_or_none(p.default), p.optional
        )
        for p in parameters
    )
