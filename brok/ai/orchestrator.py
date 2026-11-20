"""Central AI orchestration: provider choice, fallback, local-only, cancellation."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Iterator

from .messages import Message, StreamEvent, ToolSchema
from .personality import MODES, Personality
from .providers.base import AIProvider
from .transport import ProviderError

logger = logging.getLogger(__name__)

_CODE_HINTS = (
    "def ",
    "class ",
    "traceback",
    "error:",
    "exception",
    "import ",
    "```",
    "bug",
    "fix",
    "test",
    "کد",
    "ارور",
    "باگ",
    "تابع",
    "تست",
    "خطا",
)


def infer_mode(text: str, has_images: bool = False) -> str:
    # Arabic yeh/kaf (common keyboard layouts) → Persian forms, so Persian keywords match either way.
    low = text.lower().replace("ي", "ی").replace("ك", "ک")
    if has_images:
        return "VISION"
    if "traceback" in low or "error" in low or "ارور" in low or "باگ" in low or "خطا" in low:
        return "DEBUG"
    if any(h in low for h in _CODE_HINTS):
        return "CODING"
    if any(w in low for w in ("یادم بده", "teach me", "learn")):
        return "LEARNING"
    return "CHAT"


class AIOrchestrator:
    """Holds an ordered provider chain. The UI/agent only ever calls :meth:`stream`."""

    def __init__(
        self,
        providers: dict[str, AIProvider],
        primary: str,
        fallbacks: list[str] | None = None,
        local_only: bool = False,
        personality: Personality | None = None,
        on_send: Callable[[str, bool, int], None] | None = None,
    ) -> None:
        self.providers = providers
        self.primary = primary
        self.fallbacks = list(fallbacks or [])
        self.local_only = local_only
        self.personality = personality or Personality()
        self.on_send = on_send  # privacy hook: (provider, is_local, chars_sent)
        self._cancel = threading.Event()
        self.last_provider: AIProvider | None = None

    def chain(self) -> list[AIProvider]:
        names = [self.primary] + [n for n in self.fallbacks if n != self.primary]
        out = [self.providers[n] for n in names if n in self.providers]
        if self.local_only:
            out = [p for p in out if p.is_local]
        return out

    def cancel(self) -> None:
        self._cancel.set()

    def stream(
        self, messages: list[Message], mode: str = "CHAT", tools: list[ToolSchema] | None = None, language: str = ""
    ) -> Iterator[StreamEvent]:
        self._cancel.clear()
        mode = mode.upper() if mode.upper() in MODES else "CHAT"
        system = self.personality.system_prompt(mode, language)
        chain = self.chain()
        has_images = any(m.images for m in messages)
        if not chain:
            hint = " (local-only mode is on: only a local Ollama provider is allowed)" if self.local_only else ""
            raise ProviderError("No AI provider is available" + hint + ".", retryable=False)
        last_exc: Exception | None = None
        skipped: list[str] = []
        for prov in chain:
            if tools and not prov.supports_tools:
                skipped.append(f"{prov.name}: no tool support")
                continue
            if has_images and not getattr(prov, "supports_vision", False):
                skipped.append(f"{prov.name}: no image support")
                continue  # never silently drop an image the user attached
            started = False
            try:
                if self.on_send:
                    sent = sum(len(m.content) + sum(len(i.data) for i in m.images) for m in messages) + len(system)
                    self.on_send(prov.name, prov.is_local, sent)
                self.last_provider = prov
                for ev in prov.chat(messages, system, tools, self._cancel):
                    started = True
                    yield ev
                    if self._cancel.is_set():
                        return
                return
            except ProviderError as exc:
                logger.warning("provider %s failed: %s", prov.name, exc)
                last_exc = exc
                if started:  # partial output already shown: do not silently switch model mid-answer
                    raise
            except Exception as exc:  # noqa: BLE001 - a provider bug / dropped socket must look like a provider failure
                logger.exception("provider %s crashed", prov.name)
                last_exc = ProviderError(f"{prov.name}: {type(exc).__name__}: {exc}")
                if started:
                    raise last_exc from exc
        if last_exc is None:
            raise ProviderError("No usable AI provider (" + "; ".join(skipped) + ").", retryable=False)
        raise ProviderError(f"All AI providers failed. Last error: {last_exc}", retryable=False)
