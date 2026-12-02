"""Wall-clock durations of the phases a run actually executes."""

from collections.abc import Iterator, MutableMapping
from contextlib import contextmanager
from time import perf_counter


@contextmanager
def measure(times: MutableMapping[str, float] | None, phase: str) -> Iterator[None]:
    if times is None:
        yield
        return
    start = perf_counter()
    try:
        yield
    finally:
        times[phase] = times.get(phase, 0.0) + perf_counter() - start
