"""Citation check: is the claim's quoted span in the chunk, and is it prose (SPEC §6.4 step 1)?

Both sides are normalized the same way before matching:

- whitespace runs collapse to one space (a quote of a wrapped paragraph);
- Markdown markup is removed: backticks, `**`, link syntax (`[text](target)` keeps `text`),
  autolink brackets, and heading, quote and list markers at the start of a line;
- typographic quotes become plain quotes; en and em dashes, hyphen variants (U+2010–U+2012,
  U+2015) and the minus sign become "-" (Sphinx renders a parameter entry as
  ``- `name` (type) – text``, an extractor may quote it with "-");
- a control character becomes "'": an extractor sometimes writes `\x02` or `\x00` where the
  text has "’" (`you\x02re`, run 008).

The exact citation is tried first. Only if it is not found in prose, two looser forms are tried:

- a list marker right after a colon is dropped (`Raises: - Error – if …`): the extractor
  quoted a field list on one line, the chunk has the marker at the start of the next line;
- a citation with "..." or "…" is split into parts, and all parts must appear in order inside
  one prose unit, the same unit the NLI premise stays in: a paragraph, or one list item
  (`By default, urllib3 will ... follow up to 3 redirects`; a leading or trailing ellipsis
  leaves one part). Each part must lie in the unit's prose sentences, so code nested in a list
  item never matches. Every part needs at least two words, so a part like "the" can't match
  anywhere. The span is the shortest window from the first part to the last one, the skipped
  text included. Parts found in order only inside a code block are `not_checkable`;
- a list's lead-in quoted together with one item of that list (`… in configs:\n\n- bool`,
  one claim per item, #64): the part up to a colon must end the sentence that introduces
  the list (the premise's lead-in, at least two words), the rest must lie in one item's
  prose as whole words (`bool` is not in `boolean`). The span is the item; its premise puts
  the lead-in in front.

A match is mapped back to offsets in the raw `chunk.text`, which is what NLI premises and
`Source` point into. A citation found only outside prose (code, table, signature, heading) is
`not_checkable`: facts in code and signatures belong to components B and C.
"""

import re
import unicodedata
from bisect import bisect_left
from dataclasses import dataclass
from typing import Literal

from notinspec.chunking import Chunk, Sentence, prose_sentences
from notinspec.grounding.premise import ProseUnit, lead_in, prose_units

type CitationStatus = Literal["found", "not_found", "not_checkable"]

QUOTES = str.maketrans("“”‘’„‚", "\"\"''\"'")
# quotes, dashes, hyphen variants and the minus sign; citation check only
_PLAIN = str.maketrans("“”‘’„‚–—‐‑‒―−", "\"\"''\"'-------")

# markup removed before matching; each pattern's groups name the characters to drop.
# A wrapped Markdown line that starts with "3." is read as a list marker too, although only
# "1." can interrupt a paragraph in CommonMark. The Sphinx reader writes each paragraph on one
# line, so this affects only Markdown docs.
_LINE_MARKERS = re.compile(
    r"^[ \t]*(?:(?:>[ \t]?)+[ \t]*)?"
    r"(#{1,6}[ \t]+|(?:[-*+]|\d{1,9}[.)])(?:[ \t]+\[[ xX]\])?[ \t]+)?",
    re.MULTILINE,
)
_QUOTE_MARKERS = re.compile(r"^[ \t]*((?:>[ \t]?)+)", re.MULTILINE)
_LINK = re.compile(r"(!?\[)[^\]\n]*(\](?:\([^)\n]*\)|\[[^\]\n]*\]))")
_AUTOLINK = re.compile(r"(<)(?:https?|mailto):[^>\s]+(>)")
_MARKUP = re.compile(r"`|\*\*")
# on the normalized citation: a list marker after a colon, and an ellipsis between parts
_MIDLINE_MARKER = re.compile(r"(?<=:) [-*+•] ")
_ELLIPSIS = re.compile(r" ?(?:\.\.\.|…) ?")
_MIN_PART_WORDS = 2
# on the normalized citation: where a list's lead-in may end and the quoted item start
_LEAD_IN_END = re.compile(r": ")


@dataclass(frozen=True)
class CitationCheck:
    status: CitationStatus
    span: tuple[int, int] | None  # offsets into chunk.text: the first match; None when not found
    # found: every match in prose, in document order (span is the first). A docstring repeats
    # sentences across parameter entries, so which one the claim means is decided later.
    # not_checkable: the first match outside prose only.
    spans: tuple[tuple[int, int], ...] = ()


def normalize(text: str) -> str:
    """The text as the citation check compares it."""
    return _normalized(text)[0]


def check_citation(chunk: Chunk, citation: str) -> CitationCheck:
    """Where the citation is in the chunk: all matches in prose, or `not_checkable`."""
    return ChunkCitations(chunk).check(citation)


class ChunkCitations:
    """Checks many citations against one chunk: normalizes it and splits its sentences once."""

    def __init__(self, chunk: Chunk) -> None:
        self.chunk = chunk
        self.sentences = prose_sentences(chunk)
        self._haystack, self._offsets = _normalized(chunk.text)
        self._unit_of = prose_units(chunk, self.sentences)
        self._grouped: dict[ProseUnit, list[Sentence]] = {}
        for sentence, unit in zip(self.sentences, self._unit_of, strict=True):
            self._grouped.setdefault(unit, []).append(sentence)
        self._units = list(self._grouped.values())

    def check(self, citation: str) -> CitationCheck:
        exact = normalize(citation)
        if not exact:
            return CitationCheck("not_found", None)
        loose = _MIDLINE_MARKER.sub(" ", exact)
        results = [self._match(exact)]
        if loose != exact:
            results.append(self._match(loose))
        for result in results:
            if result.status == "found":
                return result
        elided = self._match_parts(loose)
        if elided is not None and elided.status == "found":
            return elided
        listed = self._match_lead_in(loose)
        if listed is not None:
            return listed
        for result in results:
            if result.status == "not_checkable":
                return result
        return elided or CitationCheck("not_found", None)

    def _match(self, needle: str) -> CitationCheck:
        text, haystack, offsets = self.chunk.text, self._haystack, self._offsets
        prose: list[tuple[int, int]] = []
        first: tuple[int, int] | None = None
        at = haystack.find(needle)
        while at >= 0:
            span = _widen(text, offsets[at], offsets[at + len(needle) - 1] + 1)
            if any(s.start < span[1] and span[0] < s.end for s in self.sentences):
                prose.append(span)
            elif first is None:
                first = span
            at = haystack.find(needle, at + 1)
        if prose:
            return CitationCheck("found", prose[0], tuple(prose))
        if first is not None:
            return CitationCheck("not_checkable", first, (first,))
        return CitationCheck("not_found", None)

    def _match_parts(self, needle: str) -> CitationCheck | None:
        """A citation with an ellipsis: its parts in order inside one prose unit.

        `not_checkable` when the parts are in order only inside a code block, None when the
        citation has no ellipsis or its parts are nowhere in order.
        """
        if not _ELLIPSIS.search(needle):
            return None
        parts = [p.strip() for p in _ELLIPSIS.split(needle) if p.strip()]  # "... x": one part
        if not parts or any(len(p.split()) < _MIN_PART_WORDS for p in parts):
            return None
        spans: list[tuple[int, int]] = []
        for unit in self._units:
            span = self._in_order(parts, unit[0].start, unit[-1].end, unit)
            if span is not None:
                spans.append(span)
        if spans:
            return CitationCheck("found", spans[0], tuple(spans))
        for start, end in self._code_blocks():
            span = self._in_order(parts, start, end, None)
            if span is not None:
                return CitationCheck("not_checkable", span, (span,))
        return None

    def _match_lead_in(self, needle: str) -> CitationCheck | None:
        """A list's lead-in sentence quoted with one item of that list, or None.

        The span is the item's: the premise of a list item puts the lead-in in front anyway.
        """
        for colon in (m.start() for m in _LEAD_IN_END.finditer(needle)):
            lead, item = needle[: colon + 1], needle[colon + 2 :].strip()
            if len(lead.split()) < _MIN_PART_WORDS or not item:
                continue
            spans: list[tuple[int, int]] = []
            for unit, members in self._grouped.items():
                if unit.item is None or self.chunk.blocks[unit.block].kind == "field":
                    continue
                index = lead_in(self.chunk, self.sentences, self._unit_of, unit)
                if index is None or not _ends_with_words(
                    normalize(self.sentences[index].text), lead
                ):
                    continue
                span = self._in_order(
                    [item], members[0].start, members[-1].end, members, whole_words=True
                )
                if span is not None:
                    spans.append(span)
            if spans:
                return CitationCheck("found", spans[0], tuple(spans))
        return None

    def _in_order(
        self,
        parts: list[str],
        raw_start: int,
        raw_end: int,
        sentences: list[Sentence] | None,
        *,
        whole_words: bool = False,
    ) -> tuple[int, int] | None:
        """Shortest raw span with `parts` in order inside [raw_start, raw_end), or None.

        With `sentences`, every character of a part must be in one of them (or whitespace
        between them), so code nested in the same list item is skipped. With `whole_words`, a
        part must not start or end inside a word (`bool` is not in `boolean`).
        """
        text, haystack, offsets = self.chunk.text, self._haystack, self._offsets

        def fits(at: int, part: str) -> bool:
            if whole_words and (
                (at > 0 and _is_word(haystack[at - 1]) and _is_word(part[0]))
                or (
                    at + len(part) < len(haystack)
                    and _is_word(haystack[at + len(part)])
                    and _is_word(part[-1])
                )
            ):
                return False
            return sentences is None or all(
                text[offsets[k]].isspace() or any(s.start <= offsets[k] < s.end for s in sentences)
                for k in range(at, at + len(part))
            )

        low, high = bisect_left(offsets, raw_start), bisect_left(offsets, raw_end)
        found: list[int] = []
        at = low
        for part in parts:  # forward: the earliest end of the last part
            at = haystack.find(part, at, high)
            while at >= 0 and not fits(at, part):
                at = haystack.find(part, at + 1, high)
            if at < 0:
                return None
            found.append(at)
            at += len(part)
        for i in range(len(parts) - 2, -1, -1):  # backward: each part as late as it can be
            part, limit = parts[i], found[i + 1]
            at = haystack.rfind(part, found[i], limit)
            while not fits(at, part):  # found[i] itself fits, so this stops there at the latest
                at = haystack.rfind(part, found[i], at + len(part) - 1)
            found[i] = at
        last = found[-1] + len(parts[-1]) - 1
        return _widen(text, offsets[found[0]], offsets[last] + 1)

    def _code_blocks(self) -> list[tuple[int, int]]:
        """Raw offsets of the blocks that hold no prose sentence (code, tables, signatures)."""
        text, first_line = self.chunk.text, self.chunk.start_line
        starts = [0]
        for line in text.split("\n"):
            starts.append(starts[-1] + len(line) + 1)
        prose_lines = {first_line + text.count("\n", 0, s.start) for s in self.sentences}
        return [
            (starts[b.start_line - first_line], starts[b.end_line - first_line + 1] - 1)
            for b in self.chunk.blocks
            if not any(b.start_line <= n <= b.end_line for n in prose_lines)
        ]


def _is_word(char: str) -> bool:
    return char.isalnum() or char == "_"


def _ends_with_words(sentence: str, lead: str) -> bool:
    """`sentence` ends with `lead`, and `lead` starts at a word boundary."""
    return sentence == lead or sentence.endswith(" " + lead)


def _widen(text: str, start: int, end: int) -> tuple[int, int]:
    """Take in the backticks and `**` right around a match, so the span shows `code` whole."""
    while start > 0 and text[start - 1] in "`*":
        start -= 1
    while end < len(text) and text[end] in "`*":
        end += 1
    return start, end


def _normalized(text: str) -> tuple[str, list[int]]:
    """Normalized text and, for each of its characters, the offset in `text` it came from."""
    dropped = bytearray(len(text))

    def drop(match: re.Match[str]) -> None:
        for group in range(1, (match.re.groups or 0) + 1):
            start, end = match.span(group)
            if start >= 0:
                dropped[start:end] = b"\x01" * (end - start)

    for pattern in (_QUOTE_MARKERS, _LINE_MARKERS, _LINK, _AUTOLINK):
        for match in pattern.finditer(text):
            drop(match)
    for match in _MARKUP.finditer(text):
        dropped[match.start() : match.end()] = b"\x01" * (match.end() - match.start())

    chars: list[str] = []
    offsets: list[int] = []
    for i, char in enumerate(text):
        if dropped[i]:
            continue
        if char.isspace():
            if chars and chars[-1] != " ":
                chars.append(" ")
                offsets.append(i)
            continue
        if unicodedata.category(char) == "Cc":
            char = "'"
        chars.append(char.translate(_PLAIN))
        offsets.append(i)
    if chars and chars[-1] == " ":
        chars.pop()
        offsets.pop()
    return "".join(chars), offsets
