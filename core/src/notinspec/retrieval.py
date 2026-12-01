"""BM25 over documentation sections. Queries return the original, complete section text."""

import math
import re
from collections import Counter, defaultdict
from collections.abc import Sequence

from notinspec.chunking import Chunk

_TERMS = re.compile(r"[^\W_]+", re.UNICODE)


def _terms(text: str) -> list[str]:
    return _TERMS.findall(text.casefold())


class BM25:
    """One index per snapshot. Zero-score sections are never forwarded to the model."""

    def __init__(self, chunks: Sequence[Chunk]) -> None:
        grouped: dict[str, list[Chunk]] = defaultdict(list)
        for chunk in sorted(chunks, key=lambda c: (c.source, c.start_line, c.part, c.id)):
            grouped[chunk.section_id].append(chunk)
        self._sections = {key: tuple(parts) for key, parts in grouped.items()}
        self._positions = {key: i for i, key in enumerate(self._sections)}
        self._lengths: dict[str, int] = {}
        self._postings: dict[str, dict[str, int]] = defaultdict(dict)
        for key, parts in self._sections.items():
            terms = Counter(term for chunk in parts for term in _terms(chunk.text))
            self._lengths[key] = sum(terms.values())
            for term, count in terms.items():
                self._postings[term][key] = count
        self._average = sum(self._lengths.values()) / max(1, len(self._sections)) or 1.0

    def retrieve(self, question: str, *, k: int = 3) -> tuple[tuple[Chunk, ...], ...]:
        """Rank sections by BM25, with documentation order breaking exact score ties."""
        if k < 1:
            raise ValueError("the number of retrieved sections must be positive")
        scores: dict[str, float] = defaultdict(float)
        # Standard BM25 constants for term saturation and document-length normalization.
        saturation, length_weight = 1.2, 0.75
        for term in dict.fromkeys(_terms(question)):
            matches = self._postings.get(term, {})
            idf = math.log1p((len(self._sections) - len(matches) + 0.5) / (len(matches) + 0.5))
            for key, count in matches.items():
                length = self._lengths[key] / self._average
                norm = saturation * (1 - length_weight + length_weight * length)
                scores[key] += idf * count * (saturation + 1) / (count + norm)
        ranked = sorted(scores, key=lambda key: (-scores[key], self._positions[key]))
        return tuple(self._sections[key] for key in ranked[:k])

    def context(self, question: str) -> str:
        return "\n\n".join(chunk.text for section in self.retrieve(question) for chunk in section)
