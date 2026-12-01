from notinspec.chunking import Document, chunk_document
from notinspec.retrieval import BM25


def test_retrieval_returns_whole_section_and_ignores_zero_scores() -> None:
    chunks = chunk_document(
        Document(
            "example.md",
            "# Retry\n\nRetry uses retry_count.\n\nAdditional policy prose."
            "\n\n# Logging\n\nLogging records messages.",
        ),
        project="example",
        soft_limit=4,
    )
    index = BM25(chunks)
    matches = index.retrieve("How does the retry_count work?", k=1)
    assert len(matches) == 1
    assert len(matches[0]) > 1
    assert len({chunk.section_id for chunk in matches[0]}) == 1
    assert "Additional policy prose." in index.context("retry_count")
    assert "Logging" not in index.context("retry_count")
    assert index.retrieve("completelyunrelated") == ()
