"""Sentinel items (SCORING_PLAN §8.2) and Slack alerts: pure, no Slack is ever called."""

import math

import pytest

from notinspec.alerts import Alerts
from notinspec.sentinel import ALERT_Z, HISTORY_FROM, SENTINEL_ITEMS, alerts, choose, sentinel_z


def test_choose_is_fixed_across_runs() -> None:
    keys = [f"item-{n}" for n in range(100)]
    picked = choose(keys)
    assert len(picked) == SENTINEL_ITEMS == 20
    assert choose(reversed(keys)) == picked  # the order of the candidates does not matter
    # an item that leaves does not change the others
    assert choose([k for k in keys if k != picked[3]])[:3] == picked[:3]
    assert len(choose(["a", "a", "b"], 5)) == 2


def test_sentinel_z_needs_history() -> None:
    assert sentinel_z([1.0] * (HISTORY_FROM - 1), 20, 20) is None
    assert sentinel_z([1.0] * HISTORY_FROM, 0, 0) is None


def test_sentinel_z_against_a_steady_model() -> None:
    history = [0.8] * 10
    smoothed = (16 + 1) / (20 + 2)
    se = math.sqrt(smoothed * (1 - smoothed) / 20)
    assert sentinel_z(history, 16, 20) == pytest.approx(0.0)
    assert sentinel_z(history, 4, 20) == pytest.approx(
        (0.2 - 0.8) / math.sqrt(((4 + 1) / 22) * (1 - 5 / 22) / 20)
    )
    assert se > 0
    assert alerts(sentinel_z(history, 4, 20)) and not alerts(sentinel_z(history, 15, 20))
    assert not alerts(None) and alerts(ALERT_Z - 0.1)


def test_the_spread_of_the_history_widens_the_z() -> None:
    noisy = [0.6, 0.9, 0.7, 1.0, 0.8, 0.6, 0.9]
    steady = [0.8] * 7
    low_noisy, low_steady = sentinel_z(noisy, 10, 20), sentinel_z(steady, 10, 20)
    assert low_noisy is not None and low_steady is not None and low_noisy > low_steady


def test_alerts_off_without_a_webhook() -> None:
    sent = []
    off = Alerts("", send=lambda url, body: sent.append((url, body)))
    assert not off.enabled and off.send("drift") is False and sent == []


def test_alerts_post_the_text_to_the_webhook() -> None:
    sent = []
    on = Alerts(
        " https://hooks.slack.example/T/B/x ", send=lambda url, body: sent.append((url, body))
    )
    assert on.enabled and on.send("drift on p") is True
    assert sent == [("https://hooks.slack.example/T/B/x", {"text": "drift on p"})]


def test_a_failed_send_only_warns() -> None:
    def broken(url: str, body: dict[str, str]) -> None:
        raise OSError("down")

    assert Alerts("https://hooks.slack.example/x", send=broken).send("drift") is False


def test_a_webhook_must_be_https(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(ValueError, match="https"):
        Alerts("http://hooks.slack.example/x")
    monkeypatch.setenv("NOTINSPEC_SLACK_WEBHOOK_URL", "")
    assert not Alerts.from_env().enabled


def test_an_invalid_webhook_turns_alerts_off_and_never_raises(monkeypatch, caplog) -> None:
    """A typo in the URL must not stop the worker (`hosted_worker()` is cached): an error in
    the log, and alerts are off."""
    monkeypatch.setenv("NOTINSPEC_SLACK_WEBHOOK_URL", "http://hooks.slack.example/x")
    with caplog.at_level("ERROR"):
        found = Alerts.from_env()
    assert not found.enabled
    assert "must be an https:// URL" in caplog.text
    monkeypatch.setenv("NOTINSPEC_SLACK_WEBHOOK_URL", "https://hooks.slack.example/x")
    assert Alerts.from_env().enabled
