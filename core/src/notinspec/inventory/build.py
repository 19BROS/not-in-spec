"""Inventory from API reference blocks: component B (SPEC §6.2, §6.3). Deterministic.

Input is the chunks of any reader; only `signature` blocks of an API description (Sphinx `desc`,
`Block.objtype` set) give symbols, so Markdown chunks add nothing. MVP: Python domain (`py:*`).

Per section (all parts of a chunk, `section_id`), with one `Source("signature")`:

- **Symbol** per signature path (`Block.name`), kind = object type without the domain
  ("function", "method", "class", "attribute", "property", ...). Attributes and properties have
  no parameter list, so no `Signature`. A class's `bases` are those of its first signature block
  that has any (`Block.bases`). A path that is not dotted Python identifiers gives
  nothing, with a warning: Sphinx keeps the whole text as the name of a signature it cannot
  parse (Django: `.. attribute:: kind = 'day'`, `.. method:: has_perm(perm, obj=None):`).
- **Signature** per signature block with a parameter list (overloads give several).
  `Parameter` kinds follow Python: before `/` positional-only, after `*` or `*args`
  keyword-only; `*args` / `**kwargs` are never required; a parameter without a default is
  required. Type: the annotation, else the type of its parameter entry (`field` block).
- **Constraint** of a parameter: a `Literal[...]` annotation gives an `enum`; the parameter's
  entry (type and text) gives `enum`, `range` and `unit` in a few fixed shapes
  (`constraints.entry_constraints`). The annotation's enum wins over the entry's.
- **ReturnType**: the signature's `-> X`, else the section's `Return type` field, else the type
  of its `Returns` entry.
- **Change** from version directives (`Block.directives`): `deprecated` → deprecated,
  `versionadded` → added, `versionremoved` → removed, for every symbol of the section; inside
  a parameter entry it is about that parameter. `versionchanged` gives no `Change` (its text
  goes to claims). A version that is not PEP 440 is skipped with a warning.

Everything below the section is merged by `merge.merge` (same symbol documented twice,
same change from several directives).

**Alias** (issue #87): a cross-reference title of any block (`Block.xrefs`, Sphinx) that names
another path for an inventory symbol, with one `Source("xref")` per section. Kept only when it
is in the symbol's own top-level package (`ssl.SSLContext` titles a link to
`urllib3.util.SSLContext`) and no module on the way is private (`urllib3._base_connection`):
neither is an import path the docs offer. A title that links to two symbols is dropped.
"""

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from notinspec.chunking import Block, Chunk, SignatureParameter
from notinspec.inventory.constraints import entry_constraints, entry_text
from notinspec.inventory.merge import Conflict, merge, merge_aliases, parse_version
from notinspec.inventory.objects import (
    Alias,
    Change,
    ChangeKind,
    Constraint,
    Inventory,
    Parameter,
    ParameterKind,
    ReturnType,
    Signature,
    Source,
    Symbol,
)

# bump when the inventory can change for the same chunks
# 2: constraints from parameter entries; 3: aliases from cross-reference titles;
# 4: no symbol from a path that is not dotted Python identifiers; 5: `Symbol.bases` (issue #88)
INVENTORY_BUILDER_VERSION = 5

_DOMAINS = ("py",)
_CHANGE_KINDS: dict[str, ChangeKind] = {
    "deprecated": "deprecated",
    "versionadded": "added",
    "versionremoved": "removed",
}
_LITERAL = re.compile(r"(?:typing(?:_extensions)?\.)?Literal\[(.*)\]")


@dataclass(frozen=True)
class InventoryBuild:
    inventory: Inventory
    conflicts: tuple[Conflict, ...]  # disagreements between sources (later `Finding`s)
    warnings: tuple[str, ...]  # sorted, de-duplicated


def build_inventory(chunks: Iterable[Chunk]) -> InventoryBuild:
    """The inventory of all API descriptions in `chunks`. Pure: same chunks ⇒ equal result."""
    sections: dict[str, list[Chunk]] = {}
    # parts in their own order, so "the first `Return type`" never depends on input order
    for chunk in sorted(chunks, key=lambda c: (c.section_id, c.part)):
        sections.setdefault(chunk.section_id, []).append(chunk)
    warnings: list[str] = []
    parts = [_section(section_id, section, warnings) for section_id, section in sections.items()]
    inventory, conflicts = merge(parts)
    aliases = merge_aliases(_aliases(sections), {s.path for s in inventory.symbols})
    inventory = Inventory(inventory.symbols, inventory.changes, aliases)
    return InventoryBuild(inventory, conflicts, tuple(sorted(set(warnings))))


def _aliases(sections: dict[str, list[Chunk]]) -> Iterable[Alias]:
    """Every cross-reference title that could be an alias (module docstring), per section."""
    for section_id, section in sections.items():
        pairs = {pair for chunk in section for block in chunk.blocks for pair in block.xrefs}
        for path, symbol in pairs:
            modules = path.split(".")[:-1]
            if path.split(".")[0] == symbol.split(".")[0] and not any(
                m.startswith("_") for m in modules
            ):
                yield Alias(path, symbol, (Source("xref", section_id=section_id),))


def _section(section_id: str, section: Sequence[Chunk], warnings: list[str]) -> Inventory:
    blocks = [b for chunk in section for b in chunk.blocks]
    descs = []
    for b in blocks:
        if not b.name or _domain(b) not in _DOMAINS:
            continue
        if all(part.isidentifier() for part in b.name.split(".")):
            descs.append(b)
        else:
            warnings.append(f"signature name is not a Python path, skipped: {b.name!r}")
    if not descs:
        return Inventory(())
    source = (Source("signature", section_id=section_id),)
    field_types: dict[str, str] = {}
    field_constraints: dict[str, tuple[Constraint, ...]] = {}
    for field, lines in _parameter_entries(section):
        name = _bare(field.name or "")
        if field.type:
            field_types.setdefault(name, field.type)
        field_constraints.setdefault(name, entry_constraints(field.type, entry_text(lines), source))
    returns = _section_returns(blocks)

    paths: dict[str, list[Signature]] = {}
    kinds: dict[str, str] = {}
    bases: dict[str, tuple[str, ...]] = {}
    for block in descs:
        path = block.name or ""
        kinds.setdefault(path, (block.objtype or "").partition(":")[2])
        if block.bases:
            bases.setdefault(path, block.bases)
        signatures = paths.setdefault(path, [])
        if block.parameters is not None:
            signatures.append(
                _signature(block, block.parameters, field_types, field_constraints, returns, source)
            )
    symbols = tuple(
        Symbol(path, kinds[path], source, tuple(signatures), bases.get(path, ()))
        for path, signatures in paths.items()
    )

    return Inventory(symbols, _changes(blocks, tuple(paths), source, warnings))


def _signature(
    block: Block,
    params: tuple[SignatureParameter, ...],
    field_types: dict[str, str],
    field_constraints: dict[str, tuple[Constraint, ...]],
    returns: str | None,
    source: tuple[Source, ...],
) -> Signature:
    names = [p.name for p in params]
    slash = names.index("/") if "/" in names else -1
    keyword_only = False
    parameters: list[Parameter] = []
    for i, param in enumerate(params):
        if param.name in ("/", "*"):
            keyword_only = keyword_only or param.name == "*"
            continue
        kind: ParameterKind
        if param.name.startswith("**"):
            kind = "var_keyword"
        elif param.name.startswith("*"):
            kind, keyword_only = "var_positional", True
        elif i < slash:
            kind = "positional_only"
        else:
            kind = "keyword_only" if keyword_only else "positional_or_keyword"
        name = _bare(param.name)
        variadic = kind in ("var_positional", "var_keyword")
        constraints = _constraints(param.annotation, source)
        if not variadic:
            enum = any(c.kind == "enum" for c in constraints)
            constraints += tuple(
                c for c in field_constraints.get(name, ()) if not (enum and c.kind == "enum")
            )
        parameters.append(
            Parameter(
                name,
                kind,
                required=not variadic and not param.optional and param.default is None,
                sources=source,
                type=param.annotation or field_types.get(name),
                default=None if variadic else param.default,
                constraints=constraints,
            )
        )
    return_type = block.type or returns
    return Signature(
        tuple(parameters),
        source,
        text=_text(block),
        returns=ReturnType(return_type, source) if return_type else None,
    )


def _changes(
    blocks: Sequence[Block], paths: tuple[str, ...], source: tuple[Source, ...], warnings: list[str]
) -> tuple[Change, ...]:
    changes: list[Change] = []
    for block in blocks:
        if not block.directives or (block.kind == "field" and block.field != "param"):
            continue
        parameter = _bare(block.name) if block.kind == "field" and block.name else None
        if block.kind == "field" and parameter is None:
            # a parameter's directive must not become one about the whole symbol
            warnings.append(f"{', '.join(paths)}: version directive in an unnamed parameter entry")
            continue
        for directive, version in block.directives:
            kind = _CHANGE_KINDS.get(directive)
            if kind is None:
                continue
            if parse_version(version) is None:
                warnings.append(
                    f"{', '.join(paths)}: {directive} {version!r} is not a PEP 440 version"
                )
                continue
            changes += [Change(p, kind, version, source, parameter=parameter) for p in paths]
    return tuple(changes)


def _parameter_entries(section: Sequence[Chunk]) -> list[tuple[Block, str]]:
    """Each named parameter entry of the section with its rendered lines, in docs order."""
    out: list[tuple[Block, str]] = []
    for chunk in section:
        lines = chunk.text.split("\n")
        for b in chunk.blocks:
            if b.kind == "field" and b.field == "param" and b.name:
                start, end = b.start_line - chunk.start_line, b.end_line - chunk.start_line
                out.append((b, "\n".join(lines[start : end + 1])))
    return out


def _section_returns(blocks: Sequence[Block]) -> str | None:
    """`Return type` field, else the type of the `Returns` entry."""
    for field in ("return-type", "returns"):
        found = next((b.type for b in blocks if b.field == field and b.type), None)
        if found:
            return found
    return None


def _constraints(annotation: str | None, source: tuple[Source, ...]) -> tuple[Constraint, ...]:
    """`Literal['a', 'b']` → enum. Only when the whole annotation is one `Literal[...]`:
    `Literal['a'] | Sequence[str]` also starts with `Literal[` and ends with `]`."""
    match = _LITERAL.fullmatch(annotation or "")
    values = _split_top_level(match[1]) if match else None
    if not values or not all(values):
        return ()
    return (Constraint("enum", source, values=tuple(values)),)


def _split_top_level(value: str) -> list[str] | None:
    """Split at commas outside brackets and quotes: `'a, b', 1` → [`'a, b'`, `1`].

    None when the brackets or quotes are not balanced inside `value`.
    """
    parts: list[str] = []
    depth, quote, start, escaped = 0, "", 0, False
    for i, char in enumerate(value):
        if quote:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True  # the next character is part of the string, also a quote
            elif char == quote:
                quote = ""
        elif char in "'\"":
            quote = char
        elif char in "([{":
            depth += 1
        elif char in ")]}":
            depth -= 1
            if depth < 0:
                return None
        elif char == "," and depth == 0:
            parts.append(value[start:i].strip())
            start = i + 1
    if depth or quote:
        return None
    parts.append(value[start:].strip())
    return parts


def _domain(block: Block) -> str:
    return (block.objtype or "").partition(":")[0] if block.objtype else ""


def _bare(name: str) -> str:
    return name.lstrip("*")


def _text(block: Block) -> str | None:
    """The signature as documented, without the code span: built from the block's data."""
    if block.parameters is None:
        return None
    params = ", ".join(_parameter_text(p) for p in block.parameters)
    tail = f" -> {block.type}" if block.type else ""
    return f"{block.name}({params}){tail}"


def _parameter_text(param: SignatureParameter) -> str:
    if param.optional:
        return f"[{param.name}]"
    out = param.name
    if param.annotation:
        out += f": {param.annotation}"
    if param.default is not None:
        out += f" = {param.default}" if param.annotation else f"={param.default}"
    return out
