"""Retry policy for streaming provider calls (shared helper)."""

import threading

import pytest

from brok.ai.retry import stream_with_retry
from brok.ai.transport import ProviderError


def test_midstream_failure_is_not_retried_to_avoid_duplicate_output():
    def gen():
        yield "a"
        raise ProviderError("connection lost")

    seen = []
    with pytest.raises(ProviderError):
        for x in stream_with_retry(gen, retries=3, backoff=0):  # noqa: PERF402
            seen.append(x)  # noqa: PERF402
    assert seen == ["a"]


def test_cancel_during_backoff_stops_immediately():
    cancel = threading.Event()
    cancel.set()

    def always_fail():
        raise ProviderError("503")
        yield  # pragma: no cover

    assert list(stream_with_retry(always_fail, retries=5, backoff=30, cancel=cancel)) == []


def test_backoff_doubles():
    sleeps = []

    def always_fail():
        raise ProviderError("503")
        yield  # pragma: no cover

    with pytest.raises(ProviderError):
        list(stream_with_retry(always_fail, retries=3, backoff=1.0, sleep=sleeps.append))
    assert sleeps == [1.0, 2.0, 4.0]
