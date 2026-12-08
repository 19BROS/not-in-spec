import threading

import pytest

from notinspec.runner import ChatRequest, Completion, ModelUnavailable
from notinspec.runner.budget import CappedProvider


class Priced:
    """Luna and DeepSeek charge (the proxy's price header), qwen does not."""

    def __init__(self) -> None:
        self.sent: list[str] = []

    def complete(self, request: ChatRequest) -> Completion:
        self.sent.append(request.model)
        cost = None if request.model == "qwen" else 0.4
        return Completion("yes", None, "stop", request.model, {}, cost_usd=cost)


def ask(provider: CappedProvider, model: str) -> Completion:
    return provider.complete(ChatRequest(model, ()))


def test_past_the_cap_the_paid_models_stop_and_the_free_one_goes_on() -> None:
    inner = Priced()
    capped = CappedProvider(inner, 1.0)
    for _ in range(2):
        ask(capped, "luna")
    ask(capped, "deepseek")  # 0.8 $ spent before it: sent, the run ends a little over the cap
    assert capped.spent_usd == pytest.approx(1.2)
    for model in ("luna", "deepseek"):
        with pytest.raises(ModelUnavailable, match=r"cost cap of 1 \$.*COST_CAP_USD raises it"):
            ask(capped, model)
    for _ in range(3):
        ask(capped, "qwen")
    assert inner.sent == ["luna", "luna", "deepseek", "qwen", "qwen", "qwen"]


def test_a_resumed_pass_starts_from_what_the_run_spent() -> None:
    capped = CappedProvider(Priced(), 1.0, spent_usd=1.0, charged=("luna",))
    with pytest.raises(ModelUnavailable):
        ask(capped, "luna")
    ask(capped, "deepseek")  # it has not charged this run yet: one answer, then it stops too
    with pytest.raises(ModelUnavailable):
        ask(capped, "deepseek")


def test_parallel_charges_all_count() -> None:
    capped = CappedProvider(Priced(), 1000.0)
    threads = [
        threading.Thread(target=lambda: [ask(capped, "luna") for _ in range(50)]) for _ in range(4)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert capped.spent_usd == pytest.approx(4 * 50 * 0.4)


def test_the_cap_must_be_positive() -> None:
    with pytest.raises(ValueError, match="positive"):
        CappedProvider(Priced(), 0)
