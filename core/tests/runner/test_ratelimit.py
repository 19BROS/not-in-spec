import pytest

from notinspec.runner import QuotaExhausted, RateLimiter

DAY = 86_400.0


class Clock:
    def __init__(self, now: float = 10 * DAY) -> None:
        self.now = now
        self.slept: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


def limiter(clock: Clock, per_minute: int = 20, per_day: int = 50) -> RateLimiter:
    return RateLimiter(per_minute, per_day, clock=clock, sleep=clock.sleep)


def test_paces_to_per_minute() -> None:
    clock = Clock()
    limit = limiter(clock, per_minute=3)
    for _ in range(3):
        limit.acquire()
        clock.now += 1
    assert clock.slept == []
    limit.acquire()  # 4th within the minute waits until the 1st is 60 s old
    assert clock.slept == [57.0]


def test_stops_at_daily_budget() -> None:
    clock = Clock()
    limit = limiter(clock, per_minute=100, per_day=2)
    limit.acquire()
    limit.acquire()
    with pytest.raises(QuotaExhausted, match="daily budget of 2"):
        limit.acquire()


def test_budget_resets_at_utc_midnight() -> None:
    clock = Clock(now=10 * DAY + DAY - 1)  # 23:59:59 UTC
    limit = limiter(clock, per_minute=100, per_day=1)
    limit.acquire()
    with pytest.raises(QuotaExhausted):
        limit.acquire()
    clock.now += 1
    limit.acquire()


def test_wait_across_midnight_counts_on_the_new_day() -> None:
    clock = Clock(now=11 * DAY - 30)  # 23:59:30 UTC
    limit = limiter(clock, per_minute=1, per_day=2)
    limit.acquire()  # day 1
    sent_on_day_2 = 0
    with pytest.raises(QuotaExhausted):
        while True:
            limit.acquire()  # each waits a minute; the first wait crosses midnight
            assert clock.now >= 11 * DAY
            sent_on_day_2 += 1
    assert sent_on_day_2 == 2


def test_gold_prompts_are_paced_and_models_have_independent_budgets() -> None:
    from dataclasses import replace
    from functools import partial

    from notinspec.runner import ChatRequest, Completion, Limiters, Message, ModelClient
    from notinspec.runner.ratelimit import TokenBudget

    clock = Clock()

    class CappedProvider:
        def __init__(self) -> None:
            self.calls: list[tuple[str, float]] = []

        def complete(self, request: ChatRequest) -> Completion:
            assert not any(
                model == request.model and sent_at > clock() - 60 for model, sent_at in self.calls
            ), "a second 4,100-token request in the minute would receive HTTP 429"
            self.calls.append((request.model, clock()))
            return Completion(
                "yes",
                None,
                "stop",
                request.model,
                {"usage": {"prompt_tokens": 4100, "completion_tokens": 4}},
            )

    provider = CappedProvider()
    client = ModelClient(
        provider,
        limits=Limiters(
            partial(
                RateLimiter,
                30,
                1000,
                tokens=TokenBudget(8000, 1000, 200_000),
                clock=clock,
                sleep=clock.sleep,
            ),
            per_model=True,
        ),
    )
    gold = ChatRequest("model-a", (Message("user", "abc " * 3100),), max_tokens=512)
    client.ask("run", gold)
    client.ask("run", gold)  # cache hit
    client.ask("run", replace(gold, model="model-b"))
    client.ask("run-2", gold)
    assert clock.slept == [60.0]
    assert [model for model, _ in provider.calls] == ["model-a", "model-b", "model-a"]


def test_groq_gpt_oss_paces_the_demo_completion_budget() -> None:
    from notinspec.pipeline import model_under_test
    from notinspec.runner import ChatRequest, Message
    from notinspec.runner.openai_compat import GROQ_EVALUATION

    clock = Clock()
    model = model_under_test("openai/gpt-oss-20b", "groq")
    limit = GROQ_EVALUATION.limiters(clock=clock, sleep=clock.sleep).for_model(model.model)
    request = ChatRequest(model.model, (Message("user", "Answer briefly"),), **model.params)
    for _ in range(3):
        limit.acquire(request)
    assert clock.slept == []
    limit.acquire(request)
    assert clock.slept == [60.0]


def test_output_and_daily_tokens_are_counted_separately() -> None:
    from notinspec.runner import ChatRequest, Completion, Message
    from notinspec.runner.ratelimit import TokenBudget, TokenBudgetExceeded

    clock = Clock()
    limit = RateLimiter(tokens=TokenBudget(8000, 1000, 2000), clock=clock, sleep=clock.sleep)
    request = ChatRequest("qwen", (Message("user", "test"),), max_tokens=650)
    reply = Completion("yes", None, "stop", "qwen", {"usage": {"completion_tokens": 500}})
    first = limit.acquire(request)
    limit.settle(first, reply)
    limit.acquire(request)  # 500 + 650 > 1000 even though total tokens fit
    assert clock.slept == [60.0]
    limit.acquire(request)
    with pytest.raises(QuotaExhausted, match="2000 tokens"):
        limit.acquire(request)
    with pytest.raises(TokenBudgetExceeded, match="output 1000"):
        limit.acquire(ChatRequest("qwen", (), max_tokens=1001))


def test_output_window_starts_when_the_slow_answer_arrives() -> None:
    from notinspec.runner import ChatRequest, Completion
    from notinspec.runner.ratelimit import TokenBudget

    clock = Clock()
    limit = RateLimiter(tokens=TokenBudget(8000, 1000), clock=clock, sleep=clock.sleep)
    request = ChatRequest("qwen", (), max_tokens=600)
    reservation = limit.acquire(request)
    clock.now += 65
    limit.settle(
        reservation,
        Completion("yes", None, "stop", "qwen", {"usage": {"completion_tokens": 500}}),
    )
    limit.acquire(request)
    assert clock.slept == [60.0]
