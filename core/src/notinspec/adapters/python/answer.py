"""A model's answer to an L3 task → `CallRecord`s (SPEC §6.10 L3, through §6.2 component C).

The answer is text: code in Markdown fences or bare, prose around it, `>>>` sessions, several
blocks. `extract_code` turns it into one piece of Python; the calls in it go through the same
adapter and normalization as the docs examples (`parse_python`, `normalize_calls`), so an answer
and a reference have the same shape. What cannot be read is `invalid-format`, never an exception.

Text → code, in this order:

- line ends become LF; reasoning (reasoning models) is dropped: `<think>…</think>`, a `<think>`
  never closed through the end of the text (an answer cut off while reasoning is then empty), and
  everything up to a `</think>` without an opening tag. The tags count outside fenced blocks
  only: in code they are text (`body="<think>keep</think>"`) and stay;
- **fences** (```` ``` ```` or `~~~`, three or more, any indent; a fence left open runs to the
  end of the answer): the language is the tag up to its first character other than a letter,
  digit, `_`, `+` or `-` (`python:main.py` is `python`). A block tagged with a Python language
  (`python`, `py`, `pycon`, `python-repl`, …) must parse, else the whole answer is
  `invalid-format`, the same rule as for a docs example with an explicit language. An untagged
  block is Python if it parses and is skipped otherwise (shell commands, program output). Other
  languages (`bash`, `text`, `json`, …) are skipped, and so is a block with no code lines;
- a block is read as `parse_python` reads an example: as plain code (dedented), and as a `>>>`
  session (`doctest` keeps the statements, drops the output lines) only when its first line is
  a prompt (plain code never starts with one), or when it is tagged `pycon` / `python-repl` /
  `python-console` and has a prompt on any line. A `>>>` in a docstring or a string literal of
  plain code stays as it is;
- **no fence**: the whole answer, as plain code, else as a session with prose around it (any
  `>>>` line). If neither parses, the code is every run of lines that parses, from a line that
  looks like a statement (`import`, `with`, `def`, `x = …`, `f(…)`, …) to the last line before
  the next prose (or before a line indented less than the run's first one, for code under a
  list item); so a numbered list with code under each step keeps every step. Each run is a
  block;
- the blocks are joined in their order, so names bound in one block are known in the next;
- code that only names things (`urllib3`, `...`, a docstring) is no code.

Incomplete code is read as it is: `...` is valid Python, and a missing `import` is resolved by
the normalization (`urllib3.PoolManager()` without `import urllib3`, `Retry()` alone).
Line numbers of the records point into `AnswerCalls.code`, not into the answer text, and so do
`block_lines`: the first and the last line of every block, 1-based and inclusive, like
`CallRecord.line`. A record belongs to the block whose range holds its `line`. Blank lines at the
edges of a block are not part of it.
"""

import ast
import re
import textwrap
import warnings
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from notinspec.adapters.python.calls import AUTO_LANGS, PROMPT_LANGS, PYTHON_LANGS, parse_python
from notinspec.adapters.python.normalize import (
    ApiIndex,
    CallRecord,
    UnresolvedCall,
    normalize_calls,
)
from notinspec.adapters.python.prompts import has_prompts, strip_prompts

# Bump when the code or the records read from the same answer text change. The records also
# depend on `PYTHON_ADAPTER_VERSION` (calls.py) and on the normalization (normalize.py, which has
# no version of its own): an L3 evaluator's `evaluator_version` must change when any of them does.
ANSWER_ADAPTER_VERSION = 1

type AnswerStatus = Literal["ok", "invalid-format"]
type HallucinationKind = Literal["symbol", "parameter", "module"]
type BlockLines = tuple[tuple[int, int], ...]

# `>>>` sessions: `pycon` as for the docs examples, and the other names models give them
_SESSION_LANGS = PROMPT_LANGS | {"python-repl", "python-console"}
_LANGS = PYTHON_LANGS | _SESSION_LANGS

_THINK_END = "</think>"
_THINK_TAG = re.compile(rf"<think>|{_THINK_END}")
_OPEN = re.compile(r"^(?P<indent>[ \t]*)(?P<fence>`{3,}|~{3,})[ \t]*(?P<info>[^`\n]*)$")
_TAG = re.compile(r"[\w+-]+")


@dataclass(frozen=True)
class AnswerCode:
    """The Python code of an answer. `code` is "" unless `status` is ok."""

    status: AnswerStatus
    code: str  # prompts stripped, blocks joined in order; ends with a newline
    block_lines: BlockLines  # (first, last) line of each block in `code`, 1-based, inclusive
    skipped: int  # fenced blocks left out: another language, untagged and not Python, or empty
    # invalid-format: why ("empty answer", "no Python code", "SyntaxError (line 3) in block 2")
    error: str | None = None

    @property
    def blocks(self) -> int:
        """Code blocks joined into `code`; a bare answer has one for every run of code."""
        return len(self.block_lines)


@dataclass(frozen=True)
class AnswerCalls:
    """What an answer calls, mapped onto the inventory. `calls` and `unresolved` are empty
    unless `status` is ok."""

    status: AnswerStatus
    code: str  # see AnswerCode; the records' line numbers point here
    calls: tuple[CallRecord, ...]  # the documented API, as for an example
    unresolved: tuple[UnresolvedCall, ...]  # anything else: print, other packages, unknown
    block_lines: BlockLines  # see AnswerCode
    skipped: int
    error: str | None = None

    @property
    def blocks(self) -> int:
        return len(self.block_lines)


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
        return AnswerCalls(code.status, "", (), (), (), code.skipped, code.error)
    parsed = parse_python(code.code, "python")
    if parsed.status != "ok":  # cannot happen: extract_code only returns code that parses
        return AnswerCalls("invalid-format", "", (), (), (), code.skipped, parsed.error)
    normalized = normalize_calls(parsed.calls, api)
    return AnswerCalls(
        "ok", code.code, normalized.calls, normalized.unresolved, code.block_lines, code.skipped
    )


def hallucinations(answer: AnswerCalls, api: ApiIndex) -> tuple[Hallucination, ...]:
    """The API names the answer invents, in call order. Only the project's own packages count:
    `print` or `requests.get` is not a hallucination of this API (maybe an `api-bypass`), and a
    name that could be several symbols (`ambiguous`) or is read from a value of unknown type is
    not known to be one. Only called names are seen, not an import that is never called. An
    import path the docs name in cross-reference titles (`documented-alias`) is none either, nor
    a member that may come from an undocumented base (`UnresolvedCall.bases`, issue #88)."""
    found: list[Hallucination] = []
    for call in answer.unresolved:
        path = call.path
        if call.bases:
            continue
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
        return _invalid("empty answer")
    text = _drop_reasoning(text.replace("\r\n", "\n").replace("\r", "\n"))
    if not text.strip():
        return _invalid("empty answer")
    blocks = _fenced_blocks(text)
    if blocks is None:
        return _bare(text)
    sources: list[str] = []
    skipped = 0
    for number, (lang, code) in enumerate(blocks, 1):
        explicit = lang in _LANGS
        if not explicit and lang is not None and lang not in AUTO_LANGS:
            skipped += 1
            continue
        source, error = _block(code, lang)
        if source is None and explicit:
            return _invalid(f"{error} in block {number}", skipped)
        if not source:  # untagged and not Python, or no code lines
            skipped += 1
            continue
        sources.append(source)
    return _result(sources, skipped)


def _drop_reasoning(text: str) -> str:
    """The text without `<think>` reasoning, closed or cut off, nor a draft before `</think>`.
    The tags are read in the response only: inside a fenced block they are Python (`"<think>"` in
    a string literal) and stay. A fence inside the reasoning is dropped with it."""
    out: list[str] = []
    closing: re.Pattern[str] | None = None  # set inside a fenced block
    pos = 0
    line_start = True
    while pos < len(text):
        newline = text.find("\n", pos)
        end = len(text) if newline < 0 else newline + 1
        line = text[pos:end]
        body = line.rstrip("\n")
        if closing is not None:
            out.append(line)
            if closing.match(body):
                closing = None
            pos, line_start = end, True
            continue
        opening = _OPEN.match(body) if line_start else None
        if opening is not None:
            closing = _closing(opening["fence"])
            out.append(line)
            pos = end
            continue
        tag = _THINK_TAG.search(text, pos, end)
        if tag is None:
            out.append(line)
            pos, line_start = end, True
            continue
        out.append(text[pos : tag.start()])
        if tag[0] == _THINK_END:  # no opening tag: everything before it is reasoning
            out.clear()
            pos = tag.end()
        else:
            close = text.find(_THINK_END, tag.end())
            if close < 0:  # cut off while reasoning
                break
            pos = close + len(_THINK_END)
        line_start = False  # the rest of that line is not the start of a fence
    return "".join(out)


def _closing(fence: str) -> re.Pattern[str]:
    """The line that closes a fence opened with `fence`: the same character, as many or more."""
    return re.compile(rf"^[ \t]*{re.escape(fence[0])}{{{len(fence)},}}[ \t]*$")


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
        closing = _closing(fence)
        end = next((i for i in range(at + 1, len(lines)) if closing.match(lines[i])), len(lines))
        # `python`, `{.python .numberLines}`, `python title="x"`, `python:main.py` → python
        tag = _TAG.match(opening["info"].strip().lower().lstrip("{."))
        blocks.append((tag[0] if tag else None, "\n".join(lines[at + 1 : end])))
        at = end + 1
    return blocks or None


def _block(code: str, lang: str | None) -> tuple[str | None, str]:
    """Plain Python source of one fenced block, or (None, why not); "" if it has no code lines.
    Read as `parse_python` reads an example: a session if it starts with a prompt or is tagged
    as one, else plain code, so a `>>>` in a docstring or a string literal stays."""
    if has_prompts(code, anywhere=lang in _SESSION_LANGS):
        return _session(code)
    return _parsed(textwrap.dedent(code))


def _session(code: str) -> tuple[str | None, str]:
    """The statements of a `>>>` session, or (None, why not)."""
    try:
        source = strip_prompts(code).text
    except ValueError:  # inconsistent indentation after a prompt
        return None, "bad prompt"
    return _parsed(source)


def _parsed(source: str) -> tuple[str | None, str]:
    """`source` without blank lines at the edges, if it parses, else (None, why not)."""
    source = _trimmed(source)
    error = _syntax_error(source)
    return (source, "") if error is None else (None, error[0])


def _trimmed(source: str) -> str:
    """Without blank lines at the start and the end; ends with a newline unless empty."""
    lines = source.split("\n")
    first = next((i for i, line in enumerate(lines) if line.strip()), len(lines))
    last = max((i for i, line in enumerate(lines) if line.strip()), default=-1)
    return "".join(line + "\n" for line in lines[first : last + 1])


def _syntax_error(source: str) -> tuple[str, int] | None:
    """None if `source` parses, else (why not, the line of the error, 0 if unknown)."""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            ast.parse(source)
    except SyntaxError as error:  # never `error.msg`: CPython rewords it between versions
        return f"SyntaxError (line {error.lineno or 1})", error.lineno or 0
    except (ValueError, RecursionError, MemoryError) as error:
        return type(error).__name__, 0
    return None


def _bare(text: str) -> AnswerCode:
    """An answer without fences: all of it as code, else as a session with prose around it,
    else every run of lines that parses."""
    source, _ = _parsed(textwrap.dedent(text))
    if source is None and has_prompts(text, anywhere=True):
        source, _ = _session(text)
    if source is not None:
        return _result([source], 0)
    lines = text.split("\n")
    sources: list[str] = []
    at = 0
    while at < len(lines):
        run = _CODE_START.match(lines[at]) and _run(lines, at)
        if run:
            source, at = run
            sources.append(source)
        else:
            at += 1
    return _result(sources, 0)


_MAX_RUN_LINES = 200  # see `_run`; bare code without prose is one block of any length

# a line that looks like a statement, not a sentence
_CODE_START = re.compile(
    r"^\s*(import\b|from \S+ import |@|#|(async\s+)?(def|class|with|for|while|if|try)\b"
    r"|\w+(\.\w+)*\s*(=|\())"
)


def _run(lines: list[str], start: int) -> tuple[str, int] | None:
    """(source, end) of the longest `lines[start:end]` that parses and is code, or None.

    A run that fails at its line k is tried next without line k and the lines after it: a
    shorter run that still has line k fails there too, since the parser reports an error where
    the code cannot go on. So a run usually costs one or two parses, not one for every possible
    end. A parse reads its whole source even when it fails on the first line, so a run is at
    most `_MAX_RUN_LINES` long (longer code goes on in the next run): the search is linear in
    the length of the answer. An error on the first line means no run starts here. Code
    indented under a list item ends at the next line indented less than its first line.
    """
    indent = _indent(lines[start])
    limit = min(len(lines), start + _MAX_RUN_LINES)
    end = next(
        (i for i in range(start + 1, limit) if lines[i].strip() and _indent(lines[i]) < indent),
        limit,
    )
    while end > start:
        source = _trimmed(textwrap.dedent("\n".join(lines[start:end])))
        error = _syntax_error(source)
        if error is None:
            return (source, end) if _is_code(source) else None
        line = error[1]
        end = start + line - 1 if 0 < line and start + line - 1 < end else end - 1
    return None


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip())


def _invalid(error: str, skipped: int = 0) -> AnswerCode:
    return AnswerCode("invalid-format", "", (), skipped, error)


def _result(sources: list[str], skipped: int) -> AnswerCode:
    """The blocks joined, with the line range of each in the joined code."""
    if not sources or not _is_code("".join(sources)):
        return _invalid("no Python code", skipped)
    ranges: list[tuple[int, int]] = []
    first = 1
    for source in sources:
        count = source.count("\n")
        ranges.append((first, first + count - 1))
        first += count
    return AnswerCode("ok", "".join(sources), tuple(ranges), skipped)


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
