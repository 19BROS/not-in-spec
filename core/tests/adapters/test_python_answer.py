"""L3 answers → code → call records (SPEC §6.10), on hand-written answers.

The real Groq answers are in `test_python_answer_recorded.py`.
"""

import pytest

from notinspec.adapters.python import (
    AnswerCalls,
    ApiIndex,
    Hallucination,
    extract_code,
    hallucinations,
    read_answer,
)


def _symbols(answer: AnswerCalls) -> list[str]:
    return [c.symbol for c in answer.calls]


def test_one_fence_with_prose_around() -> None:
    text = "Here you go:\n\n```python\nimport urllib3\nurllib3.request('GET', 'u')\n```\n\nDone."
    code = extract_code(text)
    assert (code.status, code.blocks, code.skipped) == ("ok", 1, 0)
    assert code.code == "import urllib3\nurllib3.request('GET', 'u')\n"


@pytest.mark.parametrize(
    ("opening", "closing"),
    [
        ("```py", "```"),
        ("```Python", "```"),
        ("``` python3", "```"),
        ("```{.python .numberLines}", "```"),
        ("~~~python", "~~~"),
        ("````", "`````"),
        ("```", "```"),
    ],
)
def test_fence_spellings(opening: str, closing: str) -> None:
    text = f"{opening}\nx = f(1)\n{closing}\n"
    assert extract_code(text).code == "x = f(1)\n"


def test_crlf_and_indented_fence() -> None:
    text = "1. Install it.\r\n2. Run:\r\n\r\n   ```python\r\n   http = make()\r\n   ```\r\n"
    assert extract_code(text).code == "http = make()\n"


def test_unclosed_fence_runs_to_the_end() -> None:
    assert extract_code("Code:\n```python\nx = f(1)\ny = g(x)").code == "x = f(1)\ny = g(x)\n"


def test_blocks_are_joined_in_order() -> None:
    text = (
        "```bash\npip install urllib3\n```\n"
        "First:\n```python\nimport urllib3 as u\n```\n"
        "Output:\n```\n200 OK\n```\n"
        "Then:\n```\nu.PoolManager()\n```\n"
    )
    code = extract_code(text)
    assert (code.blocks, code.skipped) == (2, 2)  # bash, and the untagged output
    assert code.code == "import urllib3 as u\nu.PoolManager()\n"


def test_tagged_block_that_does_not_parse_is_invalid() -> None:
    text = "```python\nok = f(1)\n```\n\n```python\nhttp = PoolManager(timeout=<seconds>)\n```"
    code = extract_code(text)
    assert code.status == "invalid-format"
    assert code.error == "SyntaxError (line 1) in block 2"


def test_session_in_a_fence_and_bare() -> None:
    session = ">>> import urllib3\n>>> r = urllib3.request('GET', 'u')\n>>> r.status\n200\n"
    assert extract_code(f"```pycon\n{session}```").code == (
        "import urllib3\nr = urllib3.request('GET', 'u')\nr.status\n"
    )
    bare = extract_code(f"Like this:\n\n{session}\nThe status is 200.")
    assert bare.status == "ok"
    assert "r.status" in bare.code


def test_bare_code_with_prose_cut_off() -> None:
    text = (
        "You can do it like this:\n"
        "import urllib3\n"
        "http = urllib3.PoolManager()\n"
        "resp = http.request('GET', 'https://example.com')\n"
        "This creates a pool manager and sends one request.\n"
    )
    code = extract_code(text)
    assert code.status == "ok"
    assert code.code.splitlines() == text.splitlines()[1:4]


def test_think_block_is_dropped() -> None:
    text = "<think>\nmaybe `x = (`\n</think>\n```python\nx = f()\n```"
    assert extract_code(text).code == "x = f()\n"


@pytest.mark.parametrize(
    ("text", "error"),
    [
        (None, "empty answer"),
        ("  \n", "empty answer"),
        ("<think>hm</think>", "empty answer"),
        ("I'm sorry, I can't help with that.", "no Python code"),
        ("Use the `PoolManager` class (see the docs).", "no Python code"),
        ("```python\n...\n```", "no Python code"),
        ("```python\nurllib3\n```", "no Python code"),
        ('```json\n{"a": 1}\n```', "no Python code"),
        ("```python\n>>> f(\n...x)\n```", "bad prompt in block 1"),
        ("```python\nprint('a\x00')\n```", "SyntaxError (line 1) in block 1"),
    ],
)
def test_invalid_format_never_raises(text: str | None, error: str, urllib3_api: ApiIndex) -> None:
    answer = read_answer(text, urllib3_api)
    assert (answer.status, answer.error, answer.calls, answer.unresolved) == (
        "invalid-format",
        error,
        (),
        (),
    )


def test_imports_aliases_and_missing_imports(urllib3_api: ApiIndex) -> None:
    text = """```python
import urllib3 as u
from urllib3 import PoolManager as PM
from urllib3.util import Retry

pm = PM(retries=Retry(total=3))
pm.request("GET", "https://example.com", timeout=u.Timeout(connect=2.0))
```
Without the imports it is the same:
```python
Timeout(read=1.0)
urllib3.make_headers(keep_alive=True)
...
```"""
    answer = read_answer(text, urllib3_api)
    assert answer.status == "ok"
    assert _symbols(answer) == [
        "urllib3.util.Retry",
        "urllib3.PoolManager",
        "urllib3.util.Timeout",
        "urllib3.PoolManager.request",
        "urllib3.util.Timeout",
        "urllib3.util.make_headers",
    ]
    # PoolManager is documented as urllib3.PoolManager, Timeout as urllib3.util.Timeout
    assert [c.resolved_by for c in answer.calls] == [
        "exact",
        "exact",
        "alias",
        "variable",
        "name",
        "name",
    ]
    assert hallucinations(answer, urllib3_api) == ()


def test_hallucinations(urllib3_api: ApiIndex) -> None:
    text = """```python
import requests
import urllib3
from urllib3.fake import PoolManager
http = PoolManager(max_retries=3)  # PoolManager takes **connection_pool_kw
http.fetch("https://example.com")
urllib3.FancyPool()
requests.get("https://example.com")
print(urllib3.util.Retry(totl=1))
```"""
    answer = read_answer(text, urllib3_api)
    assert hallucinations(answer, urllib3_api) == (
        Hallucination("module", 0, 4, "urllib3.PoolManager", "urllib3.fake.PoolManager"),
        Hallucination("symbol", 1, 5, "urllib3.PoolManager.fetch", "http.fetch"),
        Hallucination("symbol", 2, 6, "urllib3.FancyPool", "urllib3.FancyPool"),
        Hallucination("parameter", 4, 8, "urllib3.util.Retry", "totl"),
    )


def test_import_paths_of_cross_reference_titles(urllib3_api: ApiIndex) -> None:
    """Issue #87 on the real urllib3 docs: a path a cross-reference title gives for the same
    symbol is a `documented-alias`. A title of another package (`ssl.SSLContext` links to
    `urllib3.util.SSLContext`), a private module, or the module of another symbol is not."""
    text = """```python
from urllib3.util.retry import Retry
from urllib3.poolmanager import PoolManager
from urllib3.util.retry import Timeout
from urllib3._base_connection import ProxyConfig
from ssl import SSLContext
Retry(total=3)
PoolManager()
Timeout(connect=1)
ProxyConfig(None, False, None, None)
SSLContext()
```"""
    answer = read_answer(text, urllib3_api)
    assert [(c.symbol, [(i.kind, i.detail) for i in c.issues]) for c in answer.calls] == [
        ("urllib3.util.Retry", [("documented-alias", "urllib3.util.retry.Retry")]),
        ("urllib3.PoolManager", [("documented-alias", "urllib3.poolmanager.PoolManager")]),
        ("urllib3.util.Timeout", [("wrong-module", "urllib3.util.retry.Timeout")]),
        (
            "urllib3.connection.ProxyConfig",
            [("wrong-module", "urllib3._base_connection.ProxyConfig")],
        ),
    ]
    assert [(u.symbol, u.reason) for u in answer.unresolved] == [("SSLContext", "not-in-inventory")]
    assert [(h.kind, h.detail) for h in hallucinations(answer, urllib3_api)] == [
        ("module", "urllib3.util.retry.Timeout"),
        ("module", "urllib3._base_connection.ProxyConfig"),
    ]


def test_urllib3_aliases(urllib3_api: ApiIndex) -> None:
    assert urllib3_api.aliases == {
        "urllib3.connectionpool.HTTPConnectionPool": "urllib3.HTTPConnectionPool",
        "urllib3.connectionpool.HTTPSConnectionPool": "urllib3.HTTPSConnectionPool",
        "urllib3.poolmanager.PoolManager": "urllib3.PoolManager",
        "urllib3.poolmanager.ProxyManager": "urllib3.ProxyManager",
        "urllib3.util.retry.Retry": "urllib3.util.Retry",
        "urllib3.util.timeout.Timeout": "urllib3.util.Timeout",
        "urllib3.util.url.Url": "urllib3.util.Url",
    }


def test_same_text_same_result(urllib3_api: ApiIndex) -> None:
    text = "```python\nimport urllib3\nurllib3.PoolManager(num_pools=2).request('GET', 'u')\n```"
    assert read_answer(text, urllib3_api) == read_answer(text, urllib3_api)


def test_long_bare_answer_is_searched() -> None:
    """A run costs a few parses, not one for every possible end, so long answers have no limit."""
    code = "import urllib3\nurllib3.request('GET', 'u')\n"
    prose = "This is prose, not code: x = 1 is a sentence here.\n"
    answer = extract_code(prose * 2000 + code + prose * 2000)
    assert (answer.status, answer.code, answer.block_lines) == ("ok", code, ((1, 2),))


def test_long_bare_code_goes_on_in_the_next_run() -> None:
    """A run is at most 200 lines, so each parse costs the same however long the answer is."""
    code = "".join(f"x{i} = f(\n    {i},\n)\n" for i in range(100))  # 300 lines
    answer = extract_code("Here it is:\n" + code + "That is all.")
    assert (answer.code, answer.block_lines) == (code, ((1, 198), (199, 300)))


# review of #90: a `>>>` that is not a prompt of the block's first line is code
DOCTEST_IN_DOCSTRING = '''```python
import urllib3

def fetch(url):
    """Fetch a URL.

    >>> fetch("https://example.com")
    200
    """
    http = urllib3.PoolManager()
    return http.request("GET", url).status
```'''


def test_doctest_in_a_docstring_stays_code(urllib3_api: ApiIndex) -> None:
    answer = read_answer(DOCTEST_IN_DOCSTRING, urllib3_api)
    assert answer.status == "ok"
    assert answer.code.startswith("import urllib3\n\ndef fetch(url):\n")
    assert _symbols(answer) == ["urllib3.PoolManager", "urllib3.PoolManager.request"]


def test_prompt_in_a_string_literal_stays_code(urllib3_api: ApiIndex) -> None:
    text = '```python\nimport urllib3\nprint(">>> " + "x")\nurllib3.request("GET", "u")\n```'
    answer = read_answer(text, urllib3_api)
    assert (answer.status, _symbols(answer)) == ("ok", ["urllib3.request"])


def test_session_after_prose_inside_a_python_fence_is_not_read() -> None:
    """A fence is read as `parse_python` reads an example: a session only from the first line
    (or with a session tag), so this block is plain code that does not parse."""
    text = "```python\n# first\n>>> import urllib3\n```"
    assert extract_code(text).error == "SyntaxError (line 2) in block 1"
    assert extract_code(text.replace("```python", "```pycon")).code == "import urllib3\n"


@pytest.mark.parametrize("statement", ["with", "def", "async def", "for", "if", "try", "class"])
def test_bare_compound_statements(statement: str, urllib3_api: ApiIndex) -> None:
    bodies = {
        "with": "with urllib3.PoolManager() as http:\n    http.request('GET', 'u')\n",
        "def": "def get(url):\n    return urllib3.PoolManager().request('GET', url)\n",
        "async def": "async def get(url):\n    return urllib3.PoolManager().request('GET', url)\n",
        "for": "for url in urls:\n    urllib3.PoolManager().request('GET', url)\n",
        "if": "if urls:\n    urllib3.PoolManager().request('GET', urls[0])\n",
        "try": "try:\n    urllib3.PoolManager().request('GET', 'u')\nexcept Exception:\n    pass\n",
        "class": "class C:\n    pool = urllib3.PoolManager()\n    pool.request('GET', 'u')\n",
    }
    text = f"Do this:\n{bodies[statement]}That is all."
    answer = read_answer(text, urllib3_api)
    assert (answer.status, answer.code) == ("ok", bodies[statement])
    assert _symbols(answer) == ["urllib3.PoolManager", "urllib3.PoolManager.request"]


def test_bare_steps_keep_every_step(urllib3_api: ApiIndex) -> None:
    text = (
        "1. Create a pool manager:\n"
        "   http = urllib3.PoolManager()\n"
        "2. Send the request:\n"
        "   r = http.request('GET', 'https://example.com')\n"
        "3. Read the status: `r.status`.\n"
    )
    answer = read_answer(text, urllib3_api)
    assert answer.code == (
        "http = urllib3.PoolManager()\nr = http.request('GET', 'https://example.com')\n"
    )
    assert answer.block_lines == ((1, 1), (2, 2))
    assert _symbols(answer) == ["urllib3.PoolManager", "urllib3.PoolManager.request"]


def test_star_import(urllib3_api: ApiIndex) -> None:
    """`*` binds nothing that the adapter can see; the bare name is resolved by the
    normalization, as a missing import is."""
    text = "from urllib3 import *\nhttp = PoolManager()\nhttp.request('GET', 'u')\n"
    answer = read_answer(f"Like this:\n{text}", urllib3_api)
    assert (answer.status, answer.code) == ("ok", text)
    assert _symbols(answer) == ["urllib3.PoolManager", "urllib3.PoolManager.request"]
    assert [c.resolved_by for c in answer.calls] == ["name", "variable"]


@pytest.mark.parametrize(
    ("text", "error"),
    [
        # max_tokens cut the reasoning: nothing of the draft is scored
        ("<think>\nI could use\n```python\nurllib3.FancyPool()\n```\nbut", "empty answer"),
        ("<think>a</think>\n```python\nf()\n```\n<think>cut ```python\nx = (", None),
    ],
)
def test_unclosed_think_runs_to_the_end(text: str, error: str | None) -> None:
    code = extract_code(text)
    assert (code.error, code.code) == (error, "" if error else "f()\n")


def test_lone_closing_think_drops_the_draft(urllib3_api: ApiIndex) -> None:
    """The template opened `<think>` in the prompt, so the answer has only the closing tag."""
    text = (
        "Draft:\n```python\nurllib3.FancyPool()\n```\n</think>\n"
        "```python\nimport urllib3\nurllib3.request('GET', 'u')\n```"
    )
    answer = read_answer(text, urllib3_api)
    assert (answer.status, answer.blocks, _symbols(answer)) == ("ok", 1, ["urllib3.request"])
    assert hallucinations(answer, urllib3_api) == ()


@pytest.mark.parametrize(
    "literal",
    ['"<think>keep</think>"', '"</think>"', '"<think>"', '"a</think>b<think>c"'],
)
def test_think_tags_in_a_code_string_stay(literal: str, urllib3_api: ApiIndex) -> None:
    """Valid Python is not rewritten: paired tags, a lone closing or opening tag in a string."""
    call = f'urllib3.request("POST", "https://example.com", body={literal})'
    answer = read_answer(f"<think>draft</think>\n```python\n{call}\n```", urllib3_api)
    assert (answer.status, answer.code) == ("ok", call + "\n")  # the `body` literal is as written


def test_think_tag_in_a_string_after_reasoning_with_a_fence() -> None:
    text = (
        "<think>try\n```python\nx = (\n```\n</think>\n"
        '```python\nprint("</think>")\ny = f("<think>")\n```'
    )
    assert extract_code(text).code == 'print("</think>")\ny = f("<think>")\n'


def test_think_tag_in_prose_still_counts() -> None:
    assert extract_code("ok <think>hmm\n</think>\n```python\nx = f()\n```").code == "x = f()\n"


@pytest.mark.parametrize("opening", ["```python:main.py", "```py{3}", "```python title='a.py'"])
def test_tag_ends_at_the_first_other_character(opening: str) -> None:
    assert extract_code(f"{opening}\nx = f(\n```").error == "SyntaxError (line 1) in block 1"


@pytest.mark.parametrize("lang", ["python-repl", "python-console", "pycon"])
def test_session_tags(lang: str) -> None:
    text = f"```{lang}\nSome output first\n>>> import urllib3\n>>> urllib3.request('GET', 'u')\n"
    assert extract_code(text + "```").code == "import urllib3\nurllib3.request('GET', 'u')\n"


def test_block_lines_point_into_code(urllib3_api: ApiIndex) -> None:
    """1-based and inclusive, like `CallRecord.line`; blank edge lines are not part of a block;
    a block with no code lines is skipped."""
    text = (
        "Option 1:\n```python\n\nimport urllib3\nurllib3.request('GET', 'u')\n\n```\n"
        "Empty:\n```python\n\n```\n"
        "Option 2:\n```python\nhttp = urllib3.PoolManager()\n\nhttp.request('GET', 'u')\n```\n"
    )
    answer = read_answer(text, urllib3_api)
    assert answer.code == (
        "import urllib3\nurllib3.request('GET', 'u')\n"
        "http = urllib3.PoolManager()\n\nhttp.request('GET', 'u')\n"
    )
    assert (answer.block_lines, answer.blocks, answer.skipped) == (((1, 2), (3, 5)), 2, 1)
    assert [(c.symbol, c.line) for c in answer.calls] == [
        ("urllib3.request", 2),
        ("urllib3.PoolManager", 3),
        ("urllib3.PoolManager.request", 5),
    ]
