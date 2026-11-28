"""A model's answer to an L3 task → `CallRecord`s (SPEC §6.10 L3, through §6.2 component C).

The answer is text: code in Markdown fences or bare, prose around it, `>>>` sessions, several
blocks. `extract_code` turns it into one piece of Python; the calls in it go through the same
adapter and normalization as the docs examples (`parse_python`, `normalize_calls`), so an answer
and a reference have the same shape. What cannot be read is `invalid-format`, never an exception.

Text → code, in this order:

- line ends become LF; a `<think>…</think>` block (reasoning models) is dropped;
- **fences** (```` ``` ```` or `~~~`, three or more, any indent; a fence left open runs to the
  end of the answer): a block tagged with a Python language (`python`, `py`, `pycon`, …) must
  parse, else the whole answer is `invalid-format`, the same rule as for a docs example with an
  explicit language. An untagged block is Python if it parses and is skipped otherwise (shell
  commands, program output). Other languages (`bash`, `text`, `json`, …) are skipped. The
  Python blocks are joined in their order, so names bound in one block are known in the next;
- **no fence**: the whole answer. If it does not parse, prose is cut from the top and the
  bottom: the longest run of whole lines that parses is the code;
- a block (or bare answer) with any `>>>` line is a session: `doctest` keeps the statements and
  drops the output lines, and also the prose around a bare session;
- code that only names things (`urllib3`, `...`, a docstring) is no code.

Incomplete code is read as it is: `...` is valid Python, and a missing `import` is resolved by
the normalization (`urllib3.PoolManager()` without `import urllib3`, `Retry()` alone).
Line numbers of the records point into `AnswerCalls.code`, not into the answer text.
"""

import ast
import re
import textwrap
import warnings
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from notinspec.adapters.python.calls import AUTO_LANGS, PYTHON_LANGS, parse_python
from notinspec.adapters.python.normalize import (
    ApiIndex,
    CallRecord,
    UnresolvedCall,
    normalize_calls,
)
from notinspec.adapters.python.prompts import has_prompts, strip_prompts

# bump when the code or the records read from the same answer text change
ANSWER_ADAPTER_VERSION = 1

type AnswerStatus = Literal["ok", "invalid-format"]
type HallucinationKind = Literal["symbol", "parameter", "module"]

# lines of a bare answer searched for the code: beyond it only the whole answer is tried
_MAX_TRIM_LINES = 100  # ~1.5 s at worst (every other line code): runs are O(n²) parses

_THINK = re.compile(r"<think>.*?</think>", re.DOTALL)
_OPEN = re.compile(r"^(?P<indent>[ \t]*)(?P<fence>`{3,}|~{3,})[ \t]*(?P<info>[^`\n]*)$")


@dataclass(frozen=True)
class AnswerCode:
    """The Python code of an answer. `code` is "" unless `status` is ok."""

    status: AnswerStatus
    code: str  # prompts stripped, blocks joined in order; ends with a newline
    blocks: int  # code blocks joined into `code`; a bare answer counts as one
    skipped: int  # fenced blocks left out: another language, or untagged and not Python
    # invalid-format: why ("empty answer", "no Python code", "SyntaxError (line 3) in block 2")
    error: str | None = None


@dataclass(frozen=True)
class AnswerCalls:
    """What an answer calls, mapped onto the inventory. `calls` and `unresolved` are empty
    unless `status` is ok."""

    status: AnswerStatus
    code: str  # see AnswerCode; the records' line numbers point here
    calls: tuple[CallRecord, ...]  # the documented API, as for an example
    unresolved: tuple[UnresolvedCall, ...]  # anything else: print, other packages, unknown
    blocks: int
    skipped: int
    error: str | None = None


@dataclass(frozen=True)
class Hallucination:
    """A name of the project's API that the inventory does not have (`hallucinated-api`)."""

    kind: HallucinationKind  # symbol | parameter (unknown keyword) | module (wrong import path)
    call: int  # index of the call record
    line: int
    symbol: str  # symbol: the path looked up; parameter, module: the inventory symbol
    detail: str  # symbol: as written; parameter: the keyword; module: the path written


def read_answer(text: str | None, api: ApiIndex) -> AnswerCalls:
    """Call records of a model's answer. Pure: same text + inventory ⇒ equal result."""
    code = extract_code(text)
    if code.status != "ok":
        return AnswerCalls(code.status, "", (), (), code.blocks, code.skipped, code.error)
    parsed = parse_python(code.code, "python")
    if parsed.status != "ok":  # cannot happen: extract_code only returns code that parses
        return AnswerCalls("invalid-format", "", (), (), code.blocks, code.skipped, parsed.error)
    normalized = normalize_calls(parsed.calls, api)
    return AnswerCalls(
        "ok", code.code, normalized.calls, normalized.unresolved, code.blocks, code.skipped
    )


def hallucinations(answer: AnswerCalls, api: ApiIndex) -> tuple[Hallucination, ...]:
    """The API names the answer invents, in call order. Only the project's own packages count:
    `print` or `requests.get` is not a hallucination of this API (maybe an `api-bypass`), and a
    name that could be several symbols (`ambiguous`) or is read from a value of unknown type is
    not known to be one. Only called names are seen, not an import that is never called."""
    found: list[Hallucination] = []
    for call in answer.unresolved:
        path = call.path
        if call.reason == "not-in-inventory" and path and path.split(".")[0] in api.packages:
            found.append(Hallucination("symbol", call.index, call.line, path, call.symbol))
    for record in answer.calls:
        for issue in record.issues:
            if issue.kind in ("unknown-parameter", "wrong-module"):
                kind: HallucinationKind = (
                    "parameter" if issue.kind == "unknown-parameter" else "module"
                )
                found.append(
                    Hallucination(kind, record.index, record.line, record.symbol, issue.detail)
                )
    return tuple(sorted(found, key=lambda h: h.call))  # stable: a call's issues in order


def extract_code(text: str | None) -> AnswerCode:
    """The Python code of an answer text (module docstring). Pure."""
    if text is None or not text.strip():
        return AnswerCode("invalid-format", "", 0, 0, "empty answer")
    text = _THINK.sub("", text.replace("\r\n", "\n").replace("\r", "\n"))
    if not text.strip():
        return AnswerCode("invalid-format", "", 0, 0, "empty answer")
    blocks = _fenced_blocks(text)
    if blocks is None:
        return _bare(text)
    sources: list[str] = []
    skipped = 0
    for number, (lang, code) in enumerate(blocks, 1):
        explicit = lang in PYTHON_LANGS
        if not explicit and lang is not None and lang not in AUTO_LANGS:
            skipped += 1
            continue
        source, error = _python(code)
        if source is None:
            if explicit:
                return AnswerCode("invalid-format", "", 0, skipped, f"{error} in block {number}")
            skipped += 1
            continue
        sources.append(source)
    return _result("".join(sources), len(sources), skipped)


def _fenced_blocks(text: str) -> list[tuple[str | None, str]] | None:
    """(language or None, code) of every fenced block, in order; None if there is no fence."""
    blocks: list[tuple[str | None, str]] = []
    lines = text.split("\n")
    at = 0
    while at < len(lines):
        opening = _OPEN.match(lines[at])
        if opening is None:
            at += 1
            continue
        fence = opening["fence"]
        closing = re.compile(rf"^[ \t]*{re.escape(fence[0])}{{{len(fence)},}}[ \t]*$")
        end = next((i for i in range(at + 1, len(lines)) if closing.match(lines[i])), len(lines))
        info = opening["info"].strip().lower().lstrip("{.").split()
        lang = info[0].rstrip("}") if info else None
        blocks.append((lang or None, "\n".join(lines[at + 1 : end])))
        at = end + 1
    return blocks or None


def _bare(text: str) -> AnswerCode:
    """An answer without fences: all of it, else the longest run of lines that parses."""
    source, _ = _python(text)
    if source is not None:
        return _result(source, 1, 0)
    lines = text.strip("\n").split("\n")
    if len(lines) <= _MAX_TRIM_LINES:
        # the code starts at a line that looks like a statement, not a sentence
        starts = [i for i, line in enumerate(lines) if _CODE_START.match(line)]
        runs = sorted(
            ((start, end) for start in starts for end in range(start + 1, len(lines) + 1)),
            key=lambda run: (run[0] - run[1], run[0]),  # longest first, then the earliest
        )
        for start, end in runs:
            source, _ = _python("\n".join(lines[start:end]))
            if source is not None and _is_code(source):
                return _result(source, 1, 0)
    return AnswerCode("invalid-format", "", 0, 0, "no Python code")


_CODE_START = re.compile(r"^\s*(import|from \S+ import |@|#|\w+(\.\w+)*\s*(=|\())")


def _python(code: str) -> tuple[str | None, str]:
    """Plain Python source of one block (prompts stripped, dedented), or (None, why not)."""
    try:
        if has_prompts(code, anywhere=True):
            source = strip_prompts(code).text
        else:
            source = textwrap.dedent(code)
    except ValueError:  # inconsistent indentation after a prompt
        return None, "bad prompt"
    if source and not source.endswith("\n"):
        source += "\n"
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            ast.parse(source)
    except SyntaxError as error:  # never `error.msg`: CPython rewords it between versions
        return None, f"SyntaxError (line {error.lineno or 1})"
    except (ValueError, RecursionError, MemoryError) as error:
        return None, type(error).__name__
    return source, ""


def _result(code: str, blocks: int, skipped: int) -> AnswerCode:
    if not _is_code(code):
        return AnswerCode("invalid-format", "", 0, skipped, "no Python code")
    return AnswerCode("ok", code, blocks, skipped)


def _is_code(source: str) -> bool:
    """True when some statement does more than name a value (`urllib3`, `...`, a string)."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        body: Sequence[ast.stmt] = ast.parse(source).body
    return any(not _trivial(statement) for statement in body)


def _trivial(statement: ast.stmt) -> bool:
    if isinstance(statement, ast.Pass):
        return True
    return isinstance(statement, ast.Expr) and isinstance(
        statement.value, ast.Constant | ast.Name | ast.Attribute
    )
