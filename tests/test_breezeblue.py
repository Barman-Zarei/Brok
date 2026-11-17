"""Breezeblue adapter tests.

ALL of these use a MOCKED transport. They prove the adapter's own behaviour (configuration gating, status honesty,
retry, cancel, streaming, error handling) - they do NOT prove that a real Breezeblue service works, because no
official API documentation or credentials were available. Real-service verification is still outstanding.
"""

import json
import threading

import pytest

from brok.ai.messages import Message
from brok.ai.providers import PROVIDERS, BreezeblueProvider
from brok.ai.providers.breezeblue import CONFIGURED, CONNECTED, ERROR, NOT_CONFIGURED, missing_requirements
from brok.ai.retry import stream_with_retry
from brok.ai.transport import ProviderError


class FakeTransport:
    def __init__(self, scripts=None, models=None):
        self.scripts = list(scripts or [])  # one entry per stream call: list of lines, or an Exception to raise
        self.models, self.calls, self.headers = models or [], 0, []

    def stream_lines(self, url, headers, body, cancel=None):
        self.calls += 1
        self.headers.append(headers)
        step = self.scripts.pop(0)
        if isinstance(step, Exception):
            raise step
        yield from step

    def get_json(self, url, headers):
        if isinstance(self.models, Exception):
            raise self.models
        return {"data": [{"id": m} for m in self.models]}


def sse(*events):
    return ["data: " + json.dumps(e) for e in events] + ["data: [DONE]"]


GOOD = sse({"choices": [{"delta": {"content": "سلام"}}]}, {"choices": [{"delta": {}, "finish_reason": "stop"}]})


def make(transport=None, **kw):
    args = {
        "model": "m1",
        "base_url": "https://api.example.invalid/v1",
        "protocol": "openai-compatible",
        "key_resolver": lambda: "test-key",
        "backoff": 0.0,
    }
    args.update(kw)
    return BreezeblueProvider(transport=transport or FakeTransport(), **args)


def text_of(events):
    return "".join(e.text for e in events if e.kind == "text")


def test_registered_and_cloud_badge():
    assert PROVIDERS["breezeblue"] is BreezeblueProvider
    assert make().badge == "CLOUD AI" and not make().is_local


def test_unconfigured_provider_reports_exact_missing_requirements(monkeypatch):
    monkeypatch.delenv("BREEZEBLUE_API_KEY", raising=False)
    p = BreezeblueProvider()
    st = p.status()
    assert st.state == NOT_CONFIGURED
    for needle in ("base URL", "wire protocol", "model identifier", "API key"):
        assert needle in st.detail
    with pytest.raises(ProviderError) as exc:
        list(p.chat([Message("user", "hi")]))
    assert "not configured" in str(exc.value) and exc.value.retryable is False


def test_unknown_protocol_is_never_guessed():
    p = make(protocol="")
    assert p.status().state == NOT_CONFIGURED
    assert "wire protocol" in " ".join(p.missing())
    assert p._delegate is None  # no wire format is assumed


def test_configured_is_not_connected_until_tested():
    p = make()
    assert p.status().state == CONFIGURED  # set up, but nothing has been verified
    t = FakeTransport(models=["a", "b"])
    q = make(t)
    assert q.test_connection().startswith("breezeblue: OK")
    assert q.status().state == CONNECTED


def test_failed_test_connection_sets_error_with_real_message():
    p = make(FakeTransport(models=ProviderError("Cannot reach host")))
    with pytest.raises(ProviderError):
        p.test_connection()
    assert p.status().state == ERROR and "Cannot reach host" in p.status().detail


def test_streams_text_and_sends_key_only_as_header(monkeypatch):
    t = FakeTransport([GOOD])
    p = make(t)
    assert text_of(p.chat([Message("user", "hi")])) == "سلام"
    assert t.headers[0] == {"Authorization": "Bearer test-key"}
    assert p.status().state == CONNECTED  # a real successful request happened


def test_key_from_environment(monkeypatch):
    monkeypatch.setenv("BREEZEBLUE_API_KEY", "env-key")
    t = FakeTransport([GOOD])
    p = make(t, key_resolver=None)
    list(p.chat([Message("user", "hi")]))
    assert t.headers[0]["Authorization"] == "Bearer env-key"


def test_retryable_error_before_output_is_retried():
    t = FakeTransport([ProviderError("HTTP 503", retryable=True), GOOD])
    p = make(t)
    assert text_of(p.chat([Message("user", "hi")])) == "سلام"
    assert t.calls == 2


def test_non_retryable_error_is_not_retried():
    t = FakeTransport([ProviderError("HTTP 401", retryable=False), GOOD])
    p = make(t)
    with pytest.raises(ProviderError):
        list(p.chat([Message("user", "hi")]))
    assert t.calls == 1 and p.status().state == ERROR


def test_retries_are_bounded():
    t = FakeTransport([ProviderError("503")] * 5)
    p = make(t, retries=2)
    with pytest.raises(ProviderError):
        list(p.chat([Message("user", "hi")]))
    assert t.calls == 3  # first try + 2 retries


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


def test_missing_requirements_helper():
    assert missing_requirements("https://x", "m", "openai-compatible", True) == []
    assert len(missing_requirements("", "", "", False)) == 4


def test_config_defaults_assume_nothing():
    from brok.config import AIConfig

    a = AIConfig()
    assert a.breezeblue_base_url == "" and a.breezeblue_protocol == "" and a.breezeblue_model == ""


def test_local_only_mode_excludes_breezeblue():
    from brok.ai.orchestrator import AIOrchestrator

    orch = AIOrchestrator({"breezeblue": make()}, "breezeblue", local_only=True)
    assert orch.chain() == []


def test_offline_profile_never_reaches_breezeblue(monkeypatch):
    """OFFLINE promises 'Ollama only': even a fully configured Breezeblue must not be in the provider chain."""
    from brok.ai.orchestrator import AIOrchestrator
    from brok.config import BrokConfig
    from brok.core import build_orchestrator

    monkeypatch.setenv("BROK_PROFILE", "offline")
    cfg = BrokConfig.load()
    cfg.ai.breezeblue_base_url, cfg.ai.breezeblue_model = "https://x.invalid/v1", "m"
    cfg.ai.breezeblue_protocol = "openai-compatible"
    cfg.ai.fallbacks = ["breezeblue", "ollama"]
    orch = build_orchestrator(cfg)
    assert isinstance(orch, AIOrchestrator)
    assert [p.name for p in orch.chain()] == ["ollama"]
