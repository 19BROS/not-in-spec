import pytest

from notinspec_worker.main import hosted_worker


@pytest.mark.parametrize(("setting", "expected"), [("", 3), ("1", 1)])
def test_hosted_worker_reads_gold_answer_count(
    monkeypatch: pytest.MonkeyPatch, setting: str, expected: int
) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://test:test@localhost/notinspec_test")
    monkeypatch.setenv("GROQ_API_KEY", "unused-offline-test")
    monkeypatch.setenv("NOTINSPEC_HOSTED_CLAIMS", "0")
    monkeypatch.setenv("NOTINSPEC_HOSTED_EVALUATION", "1")
    monkeypatch.setenv("NOTINSPEC_EVALUATION_ITEMS_PER_LEVEL", "")
    monkeypatch.setenv("NOTINSPEC_ANSWERS_PER_ITEM", setting)
    hosted_worker.cache_clear()
    try:
        _, _, evaluation = hosted_worker()
        assert evaluation is not None
        assert evaluation.answers == {"gold": expected}
    finally:
        hosted_worker.cache_clear()
