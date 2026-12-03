"""Constraints from parameter entries (`inventory.constraints`), on texts of real docs and on
urllib3 and networkx (an unseen project with numpydoc docstrings).

`fixtures/networkx/xml` is 10 pages of networkx 3.7's API reference, built with Sphinx 9.1.1
(`core/examples/sphinx/build.sh corpus-networkx`), redistributed under its licence
(`fixtures/networkx/LICENSE.txt`). They hold every shape the module reads, and three it must not
read (`louvain_communities`, `not_implemented_for`, `LFR_benchmark_graph(average_degree)`).
"""

from collections.abc import Callable
from pathlib import Path

import pytest

from notinspec.chunking import Chunk, chunk_blocks
from notinspec.inventory import (
    INVENTORY_BUILDER_VERSION,
    Constraint,
    Inventory,
    InventoryBuild,
    Source,
    build_inventory,
)
from notinspec.inventory.constraints import entry_constraints, entry_text
from notinspec.sphinx import read_sphinx_xml

Golden = Callable[[str, object], None]
HERE = Path(__file__).parent
EXAMPLES = HERE.parents[1] / "examples" / "sphinx"
SOURCE = (Source("signature", section_id="s" * 16),)

type Row = tuple[str, ...]


def _row(c: Constraint) -> Row:
    if c.kind == "enum":
        return ("enum", *c.values)
    if c.kind == "range":
        low = f"{'(' if c.exclusive_minimum else '['}{c.minimum or ''}"
        high = f"{c.maximum or ''}{')' if c.exclusive_maximum else ']'}"
        return ("range", f"{low}, {high}")
    return (c.kind, c.unit or c.format or "")


def _rows(type_: str | None, text: str) -> list[Row]:
    return [_row(c) for c in entry_constraints(type_, text, SOURCE)]


@pytest.mark.parametrize(
    ("type_", "text", "rows"),
    [
        # enum: numpydoc type, smart quotes written back (networkx)
        (
            "{‘C’, ‘F’}, optional",
            "Whether to store data in C- or Fortran order.",
            [("enum", "'C'", "'F'")],
        ),
        ("str in {‘csr’, ‘dense’}", "The type of the matrix.", [("enum", "'csr'", "'dense'")]),
        ("{“cpm”, “modularity”}, default=”cpm”", "", [("enum", '"cpm"', '"modularity"')]),
        ("{sum, min, max}, optional", "An operator.", []),  # names, not literals
        # enum: text
        (
            None,
            'One of `"random"`, `"lazy"`, or `"pagerank"`. If None, ...',
            [("enum", '"random"', '"lazy"', '"pagerank"')],
        ),
        (
            None,
            "The implementation to use, one of “power_iteration” or “svd”.",
            [("enum", '"power_iteration"', '"svd"')],
        ),
        (
            None,
            "Supported options: 'dijkstra', 'bellman-ford'. Other inputs produce a ValueError.",
            [("enum", "'dijkstra'", "'bellman-ford'")],
        ),
        (
            None,
            "Period in seconds; must be one of `21600`, `43200`, or `86400`.",
            [("enum", "21600", "43200", "86400"), ("unit", "seconds")],
        ),
        (None, "Type of chat, can be either `PRIVATE`, `GROUP` or `CHANNEL`.", []),  # names
        (None, 'Entries must be one of "directed", "undirected".', []),  # not the parameter
        (None, "HTTP request method (such as GET, POST, PUT, etc.)", []),  # open list
        (None, "Check if nodes are a one of a bipartite set.", []),
        # range
        ("int", "A non-negative integer giving semaphore's initial value.", [("range", "[0, ]")]),
        ("int", "The number of iterations. Must be a non-negative integer.", [("range", "[0, ]")]),
        (
            "int",
            "The maximum number of bytes to return. Must be greater than zero.",
            [("range", "(0, ]"), ("unit", "bytes")],
        ),
        ("int", "The length of the ladder. Must be at least 2.", [("range", "[2, ]")]),
        (
            "int",
            "Direction, in degrees. Must be between `1` and `360` if specified.",
            [("range", "[1, 360]"), ("unit", "degrees")],
        ),
        (
            "float",
            "Fraction of edges. This value must be in the interval [0, 1].",
            [("range", "[0, 1]")],
        ),
        ("int", "Levels to compute. Must be a positive integer or None.", []),  # "or None"
        ("int", "Timeout for polling. Should be positive.", []),  # "should"
        ("float", "Degree. This value must be in the interval [0, n].", []),  # a name as bound
        ("float", "Exactly one of this and `min_degree` must be specified.", []),  # two parameters
        # unit
        (
            "int, float, or None",
            "The maximum amount of time (in seconds) to wait for a connection.",
            [("unit", "seconds")],
        ),
        (
            "Timeout | float",
            "If specified, overrides the default. It may be a float (in seconds).",
            [("unit", "seconds")],
        ),
        (
            "int",
            "Number of seconds to allow as the maximum for Retry-After headers.",
            [("unit", "seconds")],
        ),
        (
            "float or None",
            "How many seconds to wait for each connection attempt.",
            [("unit", "seconds")],
        ),
        ("int, optional", "File size in bytes.", [("unit", "bytes")]),
        ("bool", "If true, capture the bytes that the subprocess writes.", []),
        ("str", "Duration string in seconds.", []),  # a str is no quantity
        ("float", "Pass True to allow up to 1000 messages per second.", []),
        ("int", "The timeout. A wait in seconds.", [("unit", "seconds")]),  # second sentence
        ("int", "A. B. Then a value in seconds.", []),  # only the first two sentences
        ("int", "Size in bytes, or a duration in seconds.", []),  # two units: none
    ],
)
def test_entry_constraints(type_: str | None, text: str, rows: list[Row]) -> None:
    assert _rows(type_, text) == rows


def test_entry_text_is_the_text_after_the_name_and_type() -> None:
    lines = "- `connect` (int, float, or None) – The maximum amount\n  of time (in seconds)."
    assert entry_text(lines) == "The maximum amount of time (in seconds)."
    assert entry_text("- `connect` (int)") == ""
    assert entry_text("- `order` – “C” or ‘F’") == "\"C\" or 'F'"


def _build(folder: Path, project: str) -> InventoryBuild:
    xml = read_sphinx_xml(folder)
    chunks: list[Chunk] = [c for d in xml.documents for c in chunk_blocks(d, project=project)]
    built = build_inventory(chunks)
    assert build_inventory(reversed(chunks)) == built
    return built


def _constraints(inventory: Inventory) -> dict[str, list[Row]]:
    """`path(parameter)` → its constraints, every signature (overloads have the same here)."""
    out: dict[str, list[Row]] = {}
    for symbol in inventory.symbols:
        for signature in symbol.signatures:
            for p in signature.parameters:
                if p.constraints:
                    out.setdefault(f"{symbol.path}({p.name})", [_row(c) for c in p.constraints])
    return out


def test_urllib3_constraints() -> None:
    """urllib3 documents units only. `Retry(allowed_methods)` has no enum: its text names no
    closed set ("Set of uppercased HTTP method verbs"), its default is a value, not a rule."""
    built = _build(EXAMPLES / "urllib3" / "xml", "urllib3")
    seconds = [("unit", "seconds")]
    assert _constraints(built.inventory) == {
        "urllib3.HTTPConnectionPool(timeout)": seconds,
        "urllib3.HTTPConnectionPool.urlopen(timeout)": seconds,
        "urllib3.request(timeout)": seconds,
        "urllib3.util.Retry(backoff_max)": seconds,
        "urllib3.util.Retry(backoff_jitter)": seconds,
        "urllib3.util.Retry(retry_after_max)": seconds,
        "urllib3.util.Timeout(connect)": seconds,
        "urllib3.util.Timeout(read)": seconds,
        "urllib3.util.ssl_wrap_socket(tls_in_tls)": [("enum", "False")],  # `Literal[False]`
    }
    (timeout,) = [s for s in built.inventory.symbols if s.path == "urllib3.util.Timeout"]
    (connect,) = [p for p in timeout.signatures[0].parameters if p.name == "connect"]
    assert connect.constraints[0].sources == connect.sources  # the section's signature source


def test_networkx_golden(golden: Golden) -> None:
    built = _build(HERE / "fixtures" / "networkx" / "xml", "networkx")
    generic = "networkx.algorithms.shortest_paths.generic"
    assert _constraints(built.inventory) == {
        f"{generic}.shortest_path(method)": [("enum", "'dijkstra'", "'bellman-ford'")],
        "networkx.algorithms.similarity.graph_edit_distance(timeout)": [("unit", "seconds")],
        "networkx.algorithms.walks.number_of_walks(walk_length)": [("range", "[0, ]")],
        "networkx.convert_matrix.to_numpy_array(order)": [("enum", "'C'", "'F'")],
        "networkx.generators.classic.circular_ladder_graph(n)": [("range", "[2, ]")],
        "networkx.generators.community.LFR_benchmark_graph(mu)": [("range", "[0, 1]")],
        "networkx.generators.mycielski.mycielskian(iterations)": [("range", "[0, ]")],
        "networkx.linalg.laplacianmatrix.directed_laplacian_matrix(walk_type)": [
            ("enum", '"random"', '"lazy"', '"pagerank"')
        ],
    }
    golden("networkx", {"builder_version": INVENTORY_BUILDER_VERSION, "build": built})
