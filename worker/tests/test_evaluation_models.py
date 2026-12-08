from notinspec_worker.main import evaluation_models


def test_empty_means_the_default_models() -> None:
    assert evaluation_models(None) == evaluation_models("") == evaluation_models(" , ") == ()


def test_comma_separated_in_order() -> None:
    assert evaluation_models(" qwen3.8-flash-next, gpt-6-luna-fiit ,") == (
        "qwen3.8-flash-next",
        "gpt-6-luna-fiit",
    )
