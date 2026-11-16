"""Breezeblue AI provider adapter.

IMPORTANT - what is and is not known
------------------------------------
No official Breezeblue AI API documentation or credentials were available when this adapter was written, so the
adapter does NOT hard-code an endpoint, an authentication scheme or a wire format, and it never reports a working
connection that has not actually been tested.

What the adapter provides:

* configurable ``base_url`` / ``model`` / API key (key from the OS keyring or ``BREEZEBLUE_API_KEY`` - never stored
  in code or in config.ini);
* an explicit ``protocol`` setting. The only protocol implemented is ``"openai-compatible"`` (Chat Completions
  style: ``/models`` and ``/chat/completions`` with a Bearer key). Choose it ONLY if Breezeblue's documentation says
  it speaks that protocol - it is a user decision, not an assumption of this code;
* streaming, timeouts, bounded retries and cancellation (shared with the other providers);
* an honest :class:`ConnectionStatus`: ``not_configured`` -> ``configured`` (set, untested) -> ``connected`` only after
  a successful :meth:`test_connection`, or ``error`` with the real message.

Missing integration requirements are listed by :func:`missing_requirements`.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Iterator

from ..messages import Message, StreamEvent, ToolSchema
from ..retry import stream_with_retry
from ..transport import ProviderError, Transport
from .base import AIProvider
from .openai_compat import OpenAIProvider

PROTOCOL_OPENAI = "openai-compatible"
SUPPORTED_PROTOCOLS = (PROTOCOL_OPENAI,)

NOT_CONFIGURED, CONFIGURED, CONNECTED, ERROR = "not_configured", "configured", "connected", "error"


@dataclass
class ConnectionStatus:
    state: str
    detail: str = ""
    checked_at: float = 0.0


def missing_requirements(base_url: str, model: str, protocol: str, has_key: bool) -> list[str]:
    """Exactly what still has to be provided before Breezeblue can be used (empty list = ready to test)."""
    out: list[str] = []
    if not base_url.strip():
        out.append("API base URL (from the official Breezeblue API documentation)")
    if protocol not in SUPPORTED_PROTOCOLS:
        out.append(
            "wire protocol: the official API specification (authentication scheme, request/response and streaming "
            "format). Only 'openai-compatible' is implemented - select it only if Breezeblue documents that"
        )
    if not model.strip():
        out.append("model identifier")
    if not has_key:
        out.append("API key (keyring entry 'breezeblue_api_key' or environment variable BREEZEBLUE_API_KEY)")
    return out


class BreezeblueProvider(AIProvider):
    name = "breezeblue"
    is_local = False  # data leaves the machine: shown as CLOUD AI and blocked in local-only mode
    supports_tools = True
    supports_vision = False  # unknown until the official specification says otherwise - never assumed

    def __init__(
        self,
        model: str = "",
        base_url: str = "",
        protocol: str = "",
        key_resolver: Callable[[], str] | None = None,
        key_env: str = "BREEZEBLUE_API_KEY",
        transport: Transport | None = None,
        retries: int = 2,
        backoff: float = 1.0,
    ) -> None:
        super().__init__(model, transport)
        self.base_url = base_url.strip().rstrip("/")
        self.protocol = protocol.strip().lower()
        self.retries, self.backoff = max(0, int(retries)), backoff
        self._resolver, self._key_env = key_resolver, key_env
        self._status = ConnectionStatus(NOT_CONFIGURED, "")
        self._refresh_config_state()
        self._delegate: OpenAIProvider | None = None
        if self.protocol == PROTOCOL_OPENAI and self.base_url:
            self._delegate = OpenAIProvider(model, self.base_url, key_resolver, key_env, self.transport)
            self._delegate.name = self.name
            self._delegate.supports_vision = self.supports_vision

    # ------------------------------------------------------------------ status
    def _has_key(self) -> bool:
        import os

        return bool(os.environ.get(self._key_env, "") or (self._resolver() if self._resolver else ""))

    def missing(self) -> list[str]:
        return missing_requirements(self.base_url, self.model, self.protocol, self._has_key())

    def _refresh_config_state(self) -> None:
        """Re-derive the state from the configuration. A tested result (connected / error) is kept while the
        configuration is still complete; incomplete configuration always wins."""
        miss = missing_requirements(self.base_url, self.model, self.protocol, self._has_key())
        if miss:
            self._status = ConnectionStatus(NOT_CONFIGURED, "missing: " + "; ".join(miss), time.time())
        elif self._status.state in (NOT_CONFIGURED, CONFIGURED):
            self._status = ConnectionStatus(CONFIGURED, "configured, connection not tested yet", time.time())

    def status(self) -> ConnectionStatus:
        self._refresh_config_state()
        return self._status

    def _require_ready(self) -> OpenAIProvider:
        miss = self.missing()
        if miss or self._delegate is None:
            raise ProviderError(
                "Breezeblue AI is not configured. Missing: " + "; ".join(miss or ["protocol"]), retryable=False
            )
        return self._delegate

    # ------------------------------------------------------------------ AIProvider API
    def list_models(self) -> list[str]:
        delegate = self._require_ready()
        try:
            return delegate.list_models()
        except ProviderError as exc:
            self._status = ConnectionStatus(ERROR, str(exc), time.time())
            raise

    def test_connection(self) -> str:
        """The ONLY place that may set ``connected``: a real request must have succeeded."""
        models = self.list_models()
        self._status = ConnectionStatus(CONNECTED, f"{len(models)} model(s) listed", time.time())
        return f"breezeblue: OK ({len(models)} models)"

    def chat(
        self,
        messages: list[Message],
        system: str = "",
        tools: list[ToolSchema] | None = None,
        cancel: threading.Event | None = None,
    ) -> Iterator[StreamEvent]:
        delegate = self._require_ready()

        def attempt() -> Iterator[StreamEvent]:
            return delegate.chat(messages, system, tools, cancel)

        try:
            yield from stream_with_retry(attempt, self.retries, self.backoff, cancel)
        except ProviderError as exc:
            self._status = ConnectionStatus(ERROR, str(exc), time.time())
            raise
        if self._status.state != CONNECTED:
            self._status = ConnectionStatus(CONNECTED, "last request succeeded", time.time())
