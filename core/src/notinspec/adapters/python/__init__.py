"""Python adapter for component C: code → raw call records → call records (SPEC §6.2).

`calls.py` parses code with `ast` (no inventory needed); `normalize.py` maps the raw records
onto the inventory. Model answers in L3 go through the same two steps (SPEC §6.10):
`answer.py` finds the code in the answer text first.
"""

from notinspec.adapters.python.answer import (
    ANSWER_ADAPTER_VERSION,
    AnswerCalls,
    AnswerCode,
    Hallucination,
    extract_code,
    hallucinations,
    read_answer,
)
from notinspec.adapters.python.calls import (
    AUTO_LANGS,
    PYTHON_ADAPTER_VERSION,
    PYTHON_LANGS,
    Keyword,
    PythonCode,
    RawCallRecord,
    Value,
    accepts,
    failing_lines,
    parse_python,
)
from notinspec.adapters.python.normalize import (
    CALLABLE_KINDS,
    CLASS_KINDS,
    ApiIndex,
    Argument,
    CallIssue,
    CallRecord,
    Lookup,
    NormalizedCalls,
    UnresolvedCall,
    example_additions,
    merge_additions,
    normalize_calls,
)

__all__ = [
    "ANSWER_ADAPTER_VERSION",
    "AUTO_LANGS",
    "CALLABLE_KINDS",
    "CLASS_KINDS",
    "PYTHON_ADAPTER_VERSION",
    "PYTHON_LANGS",
    "AnswerCalls",
    "AnswerCode",
    "ApiIndex",
    "Argument",
    "CallIssue",
    "CallRecord",
    "Hallucination",
    "Keyword",
    "Lookup",
    "NormalizedCalls",
    "PythonCode",
    "RawCallRecord",
    "UnresolvedCall",
    "Value",
    "accepts",
    "example_additions",
    "extract_code",
    "failing_lines",
    "hallucinations",
    "merge_additions",
    "normalize_calls",
    "parse_python",
    "read_answer",
]
