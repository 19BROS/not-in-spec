import logging

import pytest

from notinspec_worker.main import evaluation_models

ALLOWED = frozenset({"qwen3.8-flash-next", "gpt-6-luna-fiit"})


def test_empty_means_the_default_models() -> None:
    assert evaluation_models(None, ALLOWED) == evaluation_models("", ALLOWED) == ()
    assert evaluation_models(" , ", ALLOWED) == ()


def test_comma_separated_in_order() -> None:
    assert evaluation_models(" qwen3.8-flash-next, gpt-6-luna-fiit ,", ALLOWED) == (
        "qwen3.8-flash-next",
        "gpt-6-luna-fiit",
    )


def test_a_model_the_proxy_does_not_allow_is_left_out_and_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.ERROR):
        assert evaluation_models("qwen/qwen3.8-27b,gpt-6-luna-fiit", ALLOWED) == (
            "gpt-6-luna-fiit",
        )
    assert "qwen/qwen3.8-27b" in caplog.text
    assert evaluation_models("typo", ALLOWED) == ()
