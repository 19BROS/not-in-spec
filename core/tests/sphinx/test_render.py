from collections import Counter
from xml.etree import ElementTree as ET

from notinspec.chunking import BlockDocument, Chunk, approx_tokens, chunk_blocks, nli_windows
from notinspec.sphinx.render import render_document


def _render(body: str, warnings: Counter[str] | None = None) -> BlockDocument:
    root = ET.fromstring(f"<document>{body}</document>")
    return render_document(root, "page", Counter() if warnings is None else warnings, approx_tokens)


def _chunks(body: str, **kwargs: int) -> tuple[Chunk, ...]:
    return chunk_blocks(_render(body), project="lib", **kwargs)


def _section(title: str, body: str) -> str:
    return f"<section><title>{title}</title>{body}</section>"


def _desc(objtype: str, name: str, content: str = "", signature: str = "") -> str:
    sig = signature or f"<desc_name>{name}</desc_name>"
    return (
        f'<desc objtype="{objtype}"><desc_signature>{sig}</desc_signature>'
        f"<desc_content>{content}</desc_content></desc>"
    )


def _field(name: str, body: str) -> str:
    return f"<field><field_name>{name}</field_name><field_body>{body}</field_body></field>"


# --- inline -----------------------------------------------------------------------------------


def test_inline_code_links_and_whitespace() -> None:
    doc = _render(
        "<paragraph>Call <reference refuri='https://x.org/a'><literal>run()</literal></reference>"
        "  with\n   <emphasis>care</emphasis>, see [<footnote_reference>1</footnote_reference>]"
        "<index entries='x'/>.</paragraph>"
    )
    assert doc.text == "Call `run()` with care, see [[1]]."


def test_neighbouring_code_spans_merge() -> None:
    doc = _render(
        "<paragraph><literal_emphasis>async function</literal_emphasis>"
        "<literal_emphasis> or </literal_emphasis><literal_emphasis>None</literal_emphasis>"
        " and <literal>a`b</literal></paragraph>"
    )
    assert doc.text == "`async function or None` and ``a`b``"


# --- structure --------------------------------------------------------------------------------


def test_rubric_is_bold_text_not_a_heading() -> None:
    chunks = _chunks(_section("Guide", "<paragraph>A.</paragraph><rubric>Examples</rubric>"))
    assert [c.heading_path for c in chunks] == [("Guide",)]
    assert chunks[0].text == "# Guide\n\nA.\n\n**Examples**"


def test_desc_is_a_chunk_one_level_below_its_parent() -> None:
    method = _desc("method", "sleep", "<paragraph>Sleep.</paragraph>")
    attribute = _desc("attribute", "total", "<paragraph>Count.</paragraph>")
    cls = _desc("class", "Retry", f"<paragraph>Retry config.</paragraph>{method}{attribute}")
    chunks = _chunks(_section("API", _section("Utilities", cls)))
    assert [c.breadcrumb for c in chunks] == [
        "lib > API > Utilities > Retry",
        "lib > API > Utilities > Retry > sleep()",
        "lib > API > Utilities > Retry > total",
    ]
    assert [c.heading_level for c in chunks] == [3, 4, 4]
    assert chunks[0].text.endswith("Retry config.")  # the class keeps only its own text


def test_prose_after_a_desc_stays_in_the_section() -> None:
    body = _section(
        "Low-level",
        "<paragraph>Intro.</paragraph>"
        + _desc("function", "ping", "<paragraph>Ping.</paragraph>")
        + "<paragraph>After the function.</paragraph>"
        + _section("Details", "<paragraph>More.</paragraph>"),
    )
    chunks = _chunks(body)
    assert [c.heading_path for c in chunks] == [
        ("Low-level",),
        ("Low-level", "ping()"),
        ("Low-level", "Details"),
    ]
    assert chunks[0].text == "# Low-level\n\nIntro.\n\nAfter the function."


def _py(objtype: str, name: str, content: str = "") -> str:
    return _desc(objtype, name, content).replace("<desc ", '<desc domain="py" ', 1)


def test_description_after_an_empty_desc_is_its_own() -> None:
    # Django: `.. method:: filter(*args, **kwargs)`, then its text unindented
    body = _section(
        "filter()",
        _py("method", "filter")
        + "<index entries='x'/><paragraph>Returns a new QuerySet.</paragraph>"
        + "<versionmodified type='versionadded' version='5.0'><paragraph>New.</paragraph>"
        + "</versionmodified>"
        + _py("method", "exclude")
        + "<paragraph>Excludes.</paragraph>"
        + _section("Details", "<paragraph>More.</paragraph>"),
    )
    chunks = _chunks(body)
    # the section has no text of its own left, so it gives no chunk
    assert [c.heading_path for c in chunks] == [
        ("filter()", "filter()"),
        ("filter()", "exclude()"),
        ("filter()", "Details"),
    ]
    assert chunks[0].text == "## filter()\n\n`filter`\n\nReturns a new QuerySet.\n\nNew."
    assert [d for b in chunks[0].blocks for d in b.directives] == [("versionadded", "5.0")]
    assert chunks[1].text == "## exclude()\n\n`exclude`\n\nExcludes."


def test_what_follows_an_empty_desc_stays_unless_it_starts_with_a_paragraph() -> None:
    # autosummary: an empty `__init__`, then the class's own rubric and member table
    rubric = "<rubric>Methods</rubric><paragraph>Table.</paragraph>"
    c_decl = _desc("function", "f").replace("<desc ", '<desc domain="c" ', 1)
    for body in (_py("method", "__init__") + rubric, c_decl + "<paragraph>Not f.</paragraph>"):
        chunks = _chunks(_section("Page", body))
        assert chunks[0].heading_path == ("Page",)
        assert chunks[1].text.count("\n\n") == 1  # heading and signature only


def test_a_desc_with_content_keeps_what_follows_in_the_section() -> None:
    ping = _py("function", "ping", "<paragraph>Ping.</paragraph>")
    body = _section("Page", ping + "<paragraph>After.</paragraph>")
    chunks = _chunks(body)
    assert chunks[0].text == "# Page\n\nAfter."
    assert chunks[1].text == "## ping()\n\n`ping`\n\nPing."


def test_signatures() -> None:
    signature = (
        "<desc_annotation>class </desc_annotation><desc_addname>urllib3.util.</desc_addname>"
        "<desc_name>Retry</desc_name><desc_parameterlist><desc_parameter>total=10</desc_parameter>"
        "<desc_parameter>*</desc_parameter><desc_parameter>read=None</desc_parameter>"
        "</desc_parameterlist><desc_returns>None</desc_returns>"
    )
    second = "<desc_signature><desc_name>Retry</desc_name><desc_parameterlist/></desc_signature>"
    desc = _desc("class", "Retry", signature=signature).replace(
        "</desc_signature>", f"</desc_signature>{second}", 1
    )
    chunk = _chunks(desc)[0]
    assert chunk.text == (
        "# Retry\n\n`class urllib3.util.Retry(total=10, *, read=None) -> None`\n\n`Retry()`"
    )
    assert [b.kind for b in chunk.blocks] == ["heading", "signature", "signature"]


def test_property_type_keeps_spaces_and_bare_text() -> None:
    """urllib3's `Timeout.connect_timeout: float | _TYPE_DEFAULT | None`: `_TYPE_DEFAULT` is
    not in a node of its own but the tail of a space node."""
    space = '<desc_sig_space classes="w"> </desc_sig_space>'
    bar = f"{space}<desc_sig_punctuation>|</desc_sig_punctuation>{space}"
    signature = (
        f"<desc_annotation>property{space}</desc_annotation>"
        "<desc_name>connect_timeout</desc_name>"
        f"<desc_annotation><desc_sig_punctuation>:</desc_sig_punctuation>{space}"
        f"<reference>float</reference>{bar}_TYPE_DEFAULT{bar}<reference>None</reference>"
        "</desc_annotation>"
    )
    chunk = _chunks(_desc("property", "connect_timeout", signature=signature))[0]
    (block,) = [b for b in chunk.blocks if b.kind == "signature"]
    assert block.type == "float | _TYPE_DEFAULT | None"


# Sphinx 9.1 XML of `.. c:function:: int f(int i)`, and of `.. cpp:type::` and
# `.. cpp:function::` templates from Sphinx's own docs (usage/domains/c.rst, cpp.rst)
_KW = '<desc_sig_keyword classes="k">{}</desc_sig_keyword>'
_KT = '<desc_sig_keyword_type classes="kt">{}</desc_sig_keyword_type>'
_N = '<desc_sig_name classes="n">{}</desc_sig_name>'
_P = '<desc_sig_punctuation classes="p">{}</desc_sig_punctuation>'
_W = '<desc_sig_space classes="w"> </desc_sig_space>'


def _name(name: str) -> str:
    sig_name = _N.format(name)
    return f'<desc_name classes="sig-name descname" xml:space="preserve">{sig_name}</desc_name>'


def _line(content: str, permalink: bool = False) -> str:
    attribute = ' add_permalink="1"' if permalink else ""
    return f'<desc_signature_line{attribute} xml:space="preserve">{content}</desc_signature_line>'


def _params(*params: str) -> str:
    inner = "".join(
        f'<desc_parameter noemph="1" xml:space="preserve">{p}</desc_parameter>' for p in params
    )
    attributes = 'multi_line_parameter_list="0" xml:space="preserve"'
    return f"<desc_parameterlist {attributes}>{inner}</desc_parameterlist>"


def _multiline_desc(domain: str, objtype: str, toc: str, ids: str, *lines: str) -> str:
    return (
        f'<desc classes="{domain} {objtype}" desctype="{objtype}" domain="{domain}" '
        f'objtype="{objtype}"><desc_signature _toc_name="{toc}" _toc_parts="{toc.strip("()")}" '
        f'classes="sig sig-object {domain}" ids="{ids}" is_multiline="1" '
        f'multi_line_parameter_list="0">{"".join(lines)}</desc_signature>'
        "<desc_content><paragraph>Text.</paragraph></desc_content></desc>"
    )


C_FUNCTION = _multiline_desc(
    "c",
    "function",
    "f()",
    "c.f",
    _line(
        _KT.format("int") + _W + _name("f") + _params(_KT.format("int") + _W + _N.format("i")), True
    ),
)
CPP_TYPE = _multiline_desc(  # template<typename T> using MyContainer = std::vector<T>
    "cpp",
    "type",
    "MyContainer",
    "_CPPv4I0E11MyContainer",
    _line(
        _KW.format("template")
        + _P.format("&lt;")
        + _KW.format("typename")
        + _W
        + _name("T")
        + _P.format("&gt;")
    ),
    _line(
        _KW.format("using")
        + _W
        + _name("MyContainer")
        + _W
        + _P.format("=")
        + _W
        + _N.format("std")
        + _P.format("::")
        + _N.format("vector")
        + _P.format("&lt;")
        + '<reference internal="1" refid="_CPPv4I0E11MyContainer" reftitle="MyContainer::T">'
        + _N.format("T")
        + "</reference>"
        + _P.format("&gt;"),
        True,
    ),
)
CPP_FUNCTION = _multiline_desc(  # template<std::Iterator It> void advance(It &it)
    "cpp",
    "function",
    "advance()",
    "_CPPv4I0EXNSt8IteratorEI2ItEE7advancevR2It",
    _line(
        _N.format("std")
        + _P.format("::")
        + '<reference internal="1" refid="_CPPv4I0ENSt8IteratorE" reftitle="std::Iterator">'
        + _N.format("Iterator")
        + "</reference>"
        + _P.format("{")
        + _name("It")
        + _P.format("}")
    ),
    _line(
        _KT.format("void")
        + _W
        + _name("advance")
        + _params(
            '<reference internal="1" refid="_CPPv4I0EXNSt8IteratorEI2ItEE7advancevR2It" '
            'reftitle="advance::It">'
            + _N.format("It")
            + "</reference>"
            + _W
            + _P.format("&amp;")
            + '<desc_sig_name classes="n sig-param">it</desc_sig_name>'
        ),
        True,
    ),
)


def test_c_and_cpp_signature_lines_are_transparent() -> None:
    """Issue #77: the C and C++ domains wrap a signature in `desc_signature_line`s. The title
    is the `desc_name` of the main line: a template's first line has one too (`T`, `It`)."""
    doc = _render(C_FUNCTION + CPP_TYPE + CPP_FUNCTION)
    assert doc.text == "\n\n".join(
        [
            "# f()",
            "`int f(int i)`",
            "Text.",
            "# MyContainer",
            "`template<typename T> using MyContainer = std::vector<T>`",
            "Text.",
            "# advance()",
            "`std::Iterator{It} void advance(It &it)`",
            "Text.",
        ]
    )
    signatures = [p.block for p in doc.blocks if p.block.kind == "signature"]
    # the parameter list is found inside the line; names and types follow Python's node rules,
    # which do not fit C (`int i`), but only the Python domain goes into the inventory
    assert [len(b.parameters or ()) for b in signatures] == [1, 0, 1]
    assert [b.parameters is None for b in signatures] == [False, True, False]


def test_cpp_redeclaration_title_is_the_last_line_with_a_name() -> None:
    """A redeclaration has no permalink line; a trailing `requires` clause has no name."""
    requires = _line(_KW.format("requires") + _W + _N.format("true"))
    body = CPP_FUNCTION.replace(' add_permalink="1"', "").replace(
        "</desc_signature>", f"{requires}</desc_signature>"
    )
    assert _render(body).text.startswith("# advance()\n\n")


# --- fields -----------------------------------------------------------------------------------


def test_field_shapes_a_and_b() -> None:
    params = (
        "<bullet_list><list_item><paragraph><literal_strong>timeout</literal_strong> ("
        "<reference><literal_emphasis>float</literal_emphasis></reference><literal_emphasis>"
        " | None</literal_emphasis>) – Seconds.</paragraph></list_item>"
        "<list_item><paragraph><literal_strong>retries</literal_strong> – <paragraph>First."
        "</paragraph><literal_block language='python'>x = 1</literal_block><paragraph>Second."
        "</paragraph></paragraph></list_item></bullet_list>"
    )
    raises = (
        "<paragraph><reference><literal_strong>ValueError</literal_strong></reference>"
        " – if <literal>x</literal> – is bad.</paragraph>"
    )
    returns = "<paragraph>The time – in seconds.</paragraph>"
    rtype = "<paragraph><reference>float</reference></paragraph>"
    fields = "".join(
        [
            _field("Parameters", params),
            _field("Raises", raises),
            _field("Returns", returns),
            _field("Return type", rtype),
        ]
    )
    chunk = _chunks(_desc("function", "wait", f"<field_list>{fields}</field_list>"))[0]
    assert chunk.text == "\n\n".join(
        [
            "# wait()",
            "`wait`",
            "**Parameters:**",
            "- `timeout` (float | None) – Seconds.",
            "- `retries` – First.\n\n  ```python\n  x = 1\n  ```\n\n  Second.",
            "**Raises:**",
            "- `ValueError` – if `x` – is bad.",
            "**Returns:**",
            "- The time – in seconds.",  # no name or type before the dash: plain text
            "Return type: `float`",
        ]
    )
    fields_ = [(b.kind, b.field, b.name, b.type) for b in chunk.blocks if b.field]
    assert fields_ == [
        ("field", "param", "timeout", "float | None"),
        ("field", "param", "retries", None),
        ("field", "raises", "ValueError", None),
        ("field", "returns", None, None),
        ("signature", "return-type", None, "float"),
    ]
    code = [b for b in chunk.blocks if b.nested]
    assert [(b.kind, b.code) for b in code] == [("code", "x = 1")]


def test_field_shape_c() -> None:
    items = (
        "<definition_list><definition_list_item><term><strong>size</strong></term>"
        "<classifier>int, optional</classifier><definition><paragraph>Max.</paragraph>"
        "<paragraph>Positive.</paragraph></definition></definition_list_item></definition_list>"
    )
    returns = (
        "<definition_list><definition_list_item><term>bytes</term><definition><paragraph>Data."
        "</paragraph></definition></definition_list_item></definition_list>"
    )
    fields = _field("Parameters", items) + _field("Returns", returns) + _field("Notes", items)
    warnings: Counter[str] = Counter()
    doc = _render(_desc("function", "read", f"<field_list>{fields}</field_list>"), warnings)
    blocks = [p.block for p in doc.blocks if p.block.kind == "field"]
    assert [(b.field, b.name, b.type) for b in blocks] == [
        ("param", "size", "int, optional"),
        ("returns", None, "bytes"),
        ("notes", "size", "int, optional"),
    ]
    assert "- `size` (int, optional) – Max.\n\n  Positive." in doc.text
    assert "- (bytes) – Data." in doc.text
    assert warnings == Counter({"unknown field Notes": 1})


def test_variables_field_is_an_attribute() -> None:
    """Issue #75: `:ivar:` / `:var:` / `:cvar:` and napoleon's `napoleon_use_ivar` render as
    the field `Variables`. Its entries are attributes, not parameters (see test_k2.py)."""
    body = (
        "<bullet_list><list_item><paragraph><literal_strong>name</literal_strong> ("
        "<literal_emphasis>str</literal_emphasis>) – The name.</paragraph></list_item>"
        "<list_item><paragraph><literal_strong>size</literal_strong> – In bytes.</paragraph>"
        "</list_item></bullet_list>"
    )
    warnings: Counter[str] = Counter()
    field = _field("Variables", body)
    doc = _render(_desc("class", "Thing", f"<field_list>{field}</field_list>"), warnings)
    blocks = [p.block for p in doc.blocks if p.block.kind == "field"]
    assert [(b.field, b.name, b.type) for b in blocks] == [
        ("attribute", "name", "str"),
        ("attribute", "size", None),
    ]
    assert "**Variables:**\n\n- `name` (str) – The name." in doc.text
    assert not warnings


def test_field_label_stays_with_the_first_entry() -> None:
    entries = "".join(
        f"<list_item><paragraph><literal_strong>p{i}</literal_strong> – {'word ' * 20}"
        "</paragraph></list_item>"
        for i in range(4)
    )
    field = _field("Parameters", f"<bullet_list>{entries}</bullet_list>")
    chunks = _chunks(_desc("function", "f", f"<field_list>{field}</field_list>"), soft_limit=50)
    assert len(chunks) > 2
    for chunk in chunks:
        assert chunk.blocks[-1].kind != "text"  # never a label alone at the end of a part


def test_fields_and_admonitions_are_prose_signatures_are_not() -> None:
    field = _field(
        "Parameters", "<paragraph><literal_strong>x</literal_strong> – The value.</paragraph>"
    )
    content = f"<note><paragraph>Mind it.</paragraph></note><field_list>{field}</field_list>"
    chunk = _chunks(_desc("function", "f", content))[0]
    text = " ".join(w.text for w in nli_windows(chunk))
    assert text == "Note: Mind it. Parameters: x – The value."
    assert "f" not in text.split()


# --- other blocks -----------------------------------------------------------------------------


def test_lists_quotes_admonitions_and_nested_code() -> None:
    body = (
        "<bullet_list><list_item><paragraph>One.</paragraph><literal_block>x()</literal_block>"
        "</list_item><list_item><paragraph>Two.</paragraph><enumerated_list><list_item>"
        "<paragraph>Sub.</paragraph></list_item></enumerated_list></list_item></bullet_list>"
        "<block_quote><paragraph>Quoted.</paragraph></block_quote>"
        "<admonition><title>Heads up</title><paragraph>Careful.</paragraph></admonition>"
        "<seealso><paragraph>Other.</paragraph></seealso>"
        "<definition_list><definition_list_item><term>term:</term><definition><paragraph>Def."
        "</paragraph></definition></definition_list_item></definition_list>"
    )
    doc = _render(body)
    assert doc.text == (
        "- One.\n\n  ```\n  x()\n  ```\n- Two.\n\n  1. Sub.\n\n"
        "> Quoted.\n\nHeads up: Careful.\n\nSee also: Other.\n\n- term: Def."
    )
    kinds = [(p.block.kind, [(n.start_line, n.end_line) for n in p.nested]) for p in doc.blocks]
    assert kinds == [
        ("list", [(3, 5)]),
        ("quote", []),
        ("admonition", []),
        ("admonition", []),
        ("list", []),
    ]


def test_code_tables_footnotes_and_ignored_nodes() -> None:
    body = (
        "<container classes='literal-block-wrapper'><caption>Example <literal>a.py</literal>"
        "</caption><literal_block language='Python'>print(1)\n</literal_block></container>"
        "<doctest_block>&gt;&gt;&gt; 1\n1</doctest_block>"
        "<table><title>Limits</title><tgroup><thead><row><entry><paragraph>A</paragraph></entry>"
        "<entry><paragraph>B</paragraph></entry></row></thead><tbody><row><entry><paragraph>"
        "a|b</paragraph></entry></row></tbody></tgroup></table>"
        "<footnote><label>1</label><paragraph>Note text.</paragraph></footnote>"
        "<comment>hidden</comment><target refid='x'/><compound classes='toctree-wrapper'>"
        "<paragraph>toc</paragraph></compound><meta content='x'/>"
    )
    doc = _render(body)
    assert doc.text == (
        "Example `a.py`\n```python\nprint(1)\n```\n\n```pycon\n>>> 1\n1\n```\n\n"
        "Limits\n| A | B |\n| --- | --- |\n| a\\|b |  |\n\n[1] Note text."
    )
    assert [p.block.lang for p in doc.blocks[:2]] == ["python", "pycon"]
    assert doc.blocks[0].block.code == "print(1)\n"


def _token(name: str) -> str:
    return (
        f'<reference internal="1" refid="grammar-token-{name}" reftitle="{name}">'
        f'<literal classes="xref">{name}</literal></reference>'
    )


def _production(name: str, rule: str) -> str:
    head = f'<literal_strong ids="grammar-token-{name}">{name}</literal_strong>' if name else ""
    return f'<production tokenname="{name}" xml:space="preserve">{head}{rule}\n</production>'


# Sphinx ≥ 8.2 (`ProductionList.make_production`): the name as `literal_strong`, then " ::= "
# right-aligned to the longest name; a continuation line is that many spaces. From
#   try_stmt: `try1_stmt` | `try2_stmt`
#   try1_stmt: "try" ":" `suite`
#            : "finally" ":" `suite`
PRODUCTIONS = (
    '<productionlist xml:space="preserve">'
    + _production("try_stmt", f"  ::= {_token('try1_stmt')} | {_token('try2_stmt')}")
    + _production("try1_stmt", f' ::= "try" ":" {_token("suite")}')
    + _production("", f'{" " * 14}"finally" ":" {_token("suite")}')
    + "</productionlist>"
)


def test_standard_nodes_from_issue_76() -> None:
    """Standard docutils / Sphinx nodes that used to give `unknown node` warnings."""
    body = (
        # .. line-block:: with a nested block and an empty line
        "<line_block><line>one</line><line/><line_block><line>two <emphasis>deep</emphasis>"
        "</line></line_block></line_block>"
        # .. hlist:: → its bullet lists
        "<hlist><hlistcol><bullet_list><list_item><paragraph>a</paragraph></list_item>"
        "</bullet_list></hlistcol><hlistcol><bullet_list><list_item><paragraph>b</paragraph>"
        "</list_item></bullet_list></hlistcol></hlist>"
        # .. topic:: / .. sidebar:: → admonition with the title as label
        "<topic><title>Why</title><paragraph>Because.</paragraph></topic>"
        "<sidebar><title>Aside</title><subtitle>More</subtitle><paragraph>Text.</paragraph>"
        "</sidebar>"
        # .. contents:: is navigation
        "<topic classes='contents local'><title>Contents</title><bullet_list><list_item>"
        "<paragraph><reference>Intro</reference></paragraph></list_item></bullet_list></topic>"
        "<centered>Middle</centered>" + PRODUCTIONS +
        # .. productionlist:: → code, one line per production (Sphinx ≥ 8.2 shape)
        # todo, graphviz, inheritance diagram: ignored
        "<todo_node><title>Todo</title><paragraph>write more</paragraph></todo_node>"
        "<graphviz code='digraph {a -> b}'/><inheritance_diagram content='x'/>"
        # sphinx-design card title
        "<container><PassthroughTextElement>Card</PassthroughTextElement>"
        "<paragraph>Body.</paragraph></container>"
    )
    warnings: Counter[str] = Counter()
    doc = _render(body, warnings)
    assert doc.text == "\n\n".join(
        [
            "one\n  two deep",
            "- a",
            "- b",
            "Why: Because.",
            "Aside: More\n\nText.",
            "Middle",
            "```\n"
            "try_stmt  ::= try1_stmt | try2_stmt\n"
            'try1_stmt ::= "try" ":" suite\n'
            '              "finally" ":" suite\n'
            "```",
            "Card",
            "Body.",
        ]
    )
    assert [p.block.kind for p in doc.blocks] == [
        "text",
        "list",
        "list",
        "admonition",
        "admonition",
        "text",
        "code",
        "text",
        "text",
    ]
    assert not warnings


def test_unknown_nodes_keep_their_text_with_a_warning() -> None:
    warnings: Counter[str] = Counter()
    doc = _render(
        "<sd_card><paragraph>Inside.</paragraph></sd_card><paragraph>A <kbd>Ctrl</kbd>"
        "<problematic>`x`_</problematic>.</paragraph><sd_card><paragraph>Two.</paragraph></sd_card>",
        warnings,
    )
    assert doc.text == "Inside.\n\nA Ctrl`x`_.\n\nTwo."
    assert warnings == Counter(
        {"unknown node sd_card": 2, "unknown node kbd": 1, "unresolved markup in page": 1}
    )


def test_nodes_from_the_corpus_of_unseen_projects() -> None:
    """Nodes met in the corpus (core/examples/sphinx/CORPUS.md) that used to be unknown."""
    body = (
        # figure + legend (docutils), its caption is text, the image goes
        "<figure><image uri='a.png'/><caption>A diagram.</caption><legend><paragraph>Legend."
        "</paragraph></legend></figure>"
        "<transition/>"
        "<mermaid code='flowchart TB'/>"
        # sphinx-design: icons, badges, a line break, steps
        "<paragraph><sd_icon svg='&lt;svg/&gt;'/>Icon <fontawesome icon='rocket'/>and "
        "<sd_badge>badge</sd_badge><sd_line_break> </sd_line_break>after, see "
        "<manpage>ls(1)</manpage>.</paragraph>"
        "<steps_list><list_item><rubric>Install</rubric><container><paragraph>Run it."
        "</paragraph></container></list_item></steps_list>"
        # sphinx-toolbox .. collapse::
        "<CollapseNode label='Show'><CollapseSummaryNode>Show</CollapseSummaryNode>"
        "<literal_block language='yaml'>a: 1</literal_block></CollapseNode>"
    )
    warnings: Counter[str] = Counter()
    doc = _render(body, warnings)
    assert doc.text == "\n\n".join(
        [
            "A diagram.",
            "Legend.",
            "Icon and badge after, see ls(1).",
            "1. **Install**\n\n   Run it.",
            "Show",
            "```yaml\na: 1\n```",
        ]
    )
    assert not warnings


def test_fields_from_the_corpus_of_unseen_projects() -> None:
    """JavaScript `Arguments`, C++ / JavaScript `Throws`, C++ `Return values` and the
    `.. confval::` field `Default` (next to `Type`)."""
    entry = "<paragraph><literal_strong>{}</literal_strong> – Text.</paragraph>"
    fields = "".join(
        [
            _field("Arguments", entry.format("x")),
            _field("Throws", entry.format("Error")),
            _field("Return values", entry.format("0")),
            _field("Type", "<paragraph><literal>int</literal></paragraph>"),
            _field("Default", "<paragraph><literal>3</literal></paragraph>"),
        ]
    )
    warnings: Counter[str] = Counter()
    doc = _render(_desc("function", "f", f"<field_list>{fields}</field_list>"), warnings)
    blocks = [(p.block.kind, p.block.field, p.block.name, p.block.type) for p in doc.blocks]
    assert [b for b in blocks if b[1]] == [
        ("field", "param", "x", None),
        ("field", "raises", "Error", None),
        ("field", "returns", "0", None),
        ("signature", "type", None, "int"),
        ("signature", "default", None, "3"),
    ]
    assert "Default: `3`" in doc.text
    assert not warnings
