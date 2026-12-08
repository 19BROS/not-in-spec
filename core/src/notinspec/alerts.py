"""Slack alerts of the docs score (docs/SCORING_PLAN.md §8): model drift and the CUSUM.

`NOTINSPEC_SLACK_WEBHOOK_URL` is a Slack incoming webhook; empty or unset turns alerts off. An
alert only warns: a failed send is logged and never fails a run. Tests pass their own `send`,
so no test ever calls Slack.
"""

import json
import logging
import os
import urllib.request
from collections.abc import Callable

log = logging.getLogger(__name__)

WEBHOOK_ENV = "NOTINSPEC_SLACK_WEBHOOK_URL"
TIMEOUT_SECONDS = 10

type Send = Callable[[str, dict[str, str]], None]


def post_json(url: str, body: dict[str, str]) -> None:
    """POST `body` as JSON to `url` (the webhook); raises on an HTTP error."""
    request = urllib.request.Request(
        url,
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:  # noqa: S310
        response.read()


class Alerts:
    """Sends a line of text to the webhook; without one, only logs it."""

    def __init__(self, webhook_url: str | None = None, *, send: Send = post_json) -> None:
        url = (webhook_url or "").strip()
        if url and not url.startswith("https://"):
            raise ValueError(f"{WEBHOOK_ENV} must be an https:// URL")
        self.webhook_url = url or None
        self._send = send

    @classmethod
    def from_env(cls) -> "Alerts":
        """From `NOTINSPEC_SLACK_WEBHOOK_URL`. An invalid URL never stops the worker: it is
        logged as an error and alerts are off."""
        try:
            return cls(os.environ.get(WEBHOOK_ENV))
        except ValueError as error:
            log.error("%s; Slack alerts are off", error)
            return cls(None)

    @property
    def enabled(self) -> bool:
        return self.webhook_url is not None

    def send(self, text: str) -> bool:
        """True when the alert went out; False when alerts are off or the send failed."""
        log.warning("docs score alert: %s", text)
        if self.webhook_url is None:
            return False
        try:
            self._send(self.webhook_url, {"text": text})
        except Exception:
            log.exception("could not send the alert to Slack")
            return False
        return True
