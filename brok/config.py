"""Centralised BrokConfig. Secrets are never stored here (env / OS keyring only)."""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field, fields, is_dataclass
from pathlib import Path
from typing import Any

from . import paths


@dataclass
class AIConfig:
    provider: str = "ollama"
    fallbacks: list[str] = field(default_factory=lambda: ["ollama"])
    local_only: bool = False
    claude_model: str = "claude-sonnet-5-5"
    ollama_host: str = "http://127.0.0.1:11434"
    ollama_model: str = "llama3.1"
    openai_model: str = "gpt-4o-mini"
    openai_base_url: str = "https://api.openai.com/v1"


@dataclass
class VoiceConfig:
    enabled: bool = False
    tts: str = "system"
    stt: str = "none"
    language: str = "fa"
    # Breeze TTS (BreezeBlue) - local code, see docs/breezeblue.md. tts = "breeze" turns it on.
    breeze_repo: str = ""  # the cloned github.com/breezeblue-ai/breeze-tts folder
    breeze_checkpoint: str = ""  # the downloaded Breeze TTS 2 checkpoint folder
    breeze_python: str = ""  # python of the environment where breeze-tts requirements are installed
    breeze_ref_audio: str = ""
    breeze_ref_text: str = ""
    breeze_instruction: str = ""
    breeze_cfg_scale: float = 1.0
    breeze_keep_loaded: bool = True
    breeze_fast_all: bool = False


@dataclass
class AvatarConfig:
    pack: str = "robot"
    theme: str = "cyan"


@dataclass
class MemoryConfig:
    enabled: bool = True
    store_conversations: bool = True


@dataclass
class GitHubConfig:
    enabled: bool = False


@dataclass
class WebConfig:
    search_provider: str = "none"  # "brave"


@dataclass
class SecurityConfig:
    auto_approve_medium: bool = False  # WRITE_FILE etc. skip the prompt when True
    diff_first: bool = True
    max_command_seconds: int = 120


@dataclass
class PrivacyConfig:
    log_files_sent: bool = True


@dataclass
class UIConfig:
    language: str = "fa"
    hotkey: str = "ctrl+space"


@dataclass
class NotificationsConfig:
    enabled: bool = True


@dataclass
class CodingConfig:
    max_iterations: int = 12
    timeout_seconds: int = 600
    token_budget: int = 200_000
    tool_budget: int = 60
    verify_changes: bool = True  # run the project's tests after the agent edits files, with recovery
    max_recovery_attempts: int = 3
    run_baseline: bool = False  # run the tests BEFORE editing to tell old failures from new ones


@dataclass
class BrokConfig:
    ai: AIConfig = field(default_factory=AIConfig)
    voice: VoiceConfig = field(default_factory=VoiceConfig)
    avatar: AvatarConfig = field(default_factory=AvatarConfig)
    memory: MemoryConfig = field(default_factory=MemoryConfig)
    github: GitHubConfig = field(default_factory=GitHubConfig)
    web: WebConfig = field(default_factory=WebConfig)
    security: SecurityConfig = field(default_factory=SecurityConfig)
    privacy: PrivacyConfig = field(default_factory=PrivacyConfig)
    ui: UIConfig = field(default_factory=UIConfig)
    notifications: NotificationsConfig = field(default_factory=NotificationsConfig)
    coding: CodingConfig = field(default_factory=CodingConfig)

    @staticmethod
    def default_path() -> Path:
        return paths.config_dir() / "brok.json"

    @classmethod
    def load(cls, path: Path | None = None, env: dict[str, Any] | None = None) -> BrokConfig:
        cfg = cls()
        p = Path(path) if path else cls.default_path()
        try:
            _merge(cfg, json.loads(p.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            pass
        apply_env(cfg, os.environ if env is None else env)
        _apply_profile(cfg)
        return cfg

    def save(self, path: Path | None = None) -> Path:
        p = Path(path) if path else self.default_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        data = json.dumps(asdict(self), indent=2, ensure_ascii=False)
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)  # private from the first byte, not chmod after
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(data)
                fh.flush()
                os.fsync(fh.fileno())
            tmp.replace(p)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
        return p


def _apply_profile(cfg: BrokConfig) -> None:
    """Profiles that promise 'local only' (OFFLINE) override the file/env: that is the point of the profile."""
    from . import profile

    if profile.active().local_only:
        cfg.ai.local_only = True
        cfg.ai.provider = "ollama"
        cfg.ai.fallbacks = ["ollama"]


def _acceptable(current: Any, value: Any) -> bool:
    """Whether a value read from brok.json may replace ``current``.

    ``isinstance(True, int)`` is true, so ``"max_iterations": true`` used to become 1; and every int field here is a
    limit (iterations, seconds, tokens, tool calls), for which 0 or a negative number means "the agent never runs" or
    "everything times out immediately". Such values are ignored and the default stays.
    """
    if current is None:
        return True
    if type(current) is int:
        return type(value) is int and value > 0
    return isinstance(value, type(current)) and not (isinstance(value, bool) and not isinstance(current, bool))


def _merge(obj: Any, data: dict[str, Any]) -> None:
    for f in fields(obj):
        if f.name not in data:
            continue
        cur = getattr(obj, f.name)
        if is_dataclass(cur) and isinstance(data[f.name], dict):
            _merge(cur, data[f.name])
        elif _acceptable(cur, data[f.name]):
            setattr(obj, f.name, data[f.name])


_ENV = {
    "BROK_AI_PROVIDER": ("ai", "provider", str),
    "BROK_LOCAL_ONLY": ("ai", "local_only", bool),
    "BROK_CLAUDE_MODEL": ("ai", "claude_model", str),
    "BROK_OLLAMA_HOST": ("ai", "ollama_host", str),
    "BROK_OLLAMA_MODEL": ("ai", "ollama_model", str),
    "BROK_LANGUAGE": ("ui", "language", str),
    "BROK_HOTKEY": ("ui", "hotkey", str),
}


def apply_env(cfg: BrokConfig, env: Mapping[str, str]) -> None:
    for var, (section, key, typ) in _ENV.items():
        if var in env:
            raw = env[var]
            setattr(getattr(cfg, section), key, raw.lower() in ("1", "true", "yes", "on") if typ is bool else raw)
