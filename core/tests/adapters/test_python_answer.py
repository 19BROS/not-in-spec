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


def test_same_text_same_result(urllib3_api: ApiIndex) -> None:
    text = "```python\nimport urllib3\nurllib3.PoolManager(num_pools=2).request('GET', 'u')\n```"
    assert read_answer(text, urllib3_api) == read_answer(text, urllib3_api)


def test_long_bare_answer_is_not_searched() -> None:
    """Prose is cut off only in answers up to 100 lines; the search is quadratic."""
    code = "import urllib3\nurllib3.request('GET', 'u')\n"
    prose = "This is prose, not code.\n"
    assert extract_code(prose * 98 + code).status == "ok"
    assert extract_code(prose * 99 + code).error == "no Python code"
