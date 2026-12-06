"""A fixed sample of chunks for claims, when a whole project does not fit the time (live demo).

Deterministic: the same chunks and limit give the same sample, on every machine. Chunks are
ranked by the sha256 of their ID, which is the chunk's location and survives edits of its text
(`Chunk.id`), so a nightly run on slightly changed docs keeps nearly the same sample. Ranking
by hash spreads the sample over the pages, so L2 gets questions from many sections; it costs
batching (`claims.extract`), which packs only chunks of one page. Run 011 measured both.

The limit has no default here: it belongs to the caller's run profile (the demo profile).
A PR run adds the chunks of the sections it changed (`always`, `section_diff.changed_chunk_ids`),
so every section its comment lists has claims, also outside the fixed sample.
"""

import hashlib
from collections.abc import Collection, Sequence

from notinspec.chunking import Chunk, prose_sentences


def sample_chunks(chunks: Sequence[Chunk], limit: int, always: Collection[str] = ()) -> list[Chunk]:
    """At most `limit` chunks with prose, plus the chunks with prose whose ID is in `always`,
    in their original order. Chunks without prose are left out: the extractor would not ask
    for them anyway."""
    if limit < 1:
        raise ValueError("the sample needs a limit of at least 1 chunk")
    prose = [c for c in chunks if prose_sentences(c)]
    chosen = sorted(prose, key=lambda c: (hashlib.sha256(c.id.encode()).hexdigest(), c.id))
    keep = {c.id for c in chosen[:limit]} | set(always)
    return [c for c in prose if c.id in keep]
