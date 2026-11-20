"""Retry policy for streaming provider calls: bounded, cancel-aware, never after output has started."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator
from typing import TypeVar

from .transport import ProviderError

T = TypeVar("T")


def stream_with_retry(
    factory: Callable[[], Iterator[T]],
    retries: int = 2,
    backoff: float = 1.0,
    cancel: threading.Event | None = None,
    sleep: Callable[[float], None] | None = None,
) -> Iterator[T]:
    """Yield from ``factory()``; on a *retryable* ProviderError that happens BEFORE the first item, wait and retry.

    * once an item was yielded the error is raised (re-running would duplicate output the user already saw);
    * non-retryable errors (bad key, bad request) are raised at once;
    * waiting honours ``cancel`` so Stop is immediate; delay doubles each time (``backoff``, 2*backoff, ...).
    """
    attempt = 0
    while True:
        started = False
        try:
            for item in factory():
                started = True
                yield item
            return
        except ProviderError as exc:
            if started or not exc.retryable or attempt >= retries:
                raise
            if cancel is not None and cancel.is_set():
                return
            delay = backoff * (2**attempt)
            attempt += 1
            if cancel is not None:
                if cancel.wait(delay):
                    return
            else:
                (sleep or time.sleep)(delay)
