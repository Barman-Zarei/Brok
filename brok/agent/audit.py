"""Append-only audit log of permission decisions and tool executions.

Every line of ``audit.jsonl`` is one JSON object::

    {"ts": 1767225600.0, "event": "approval", "tool": "write_file", "risk": "MEDIUM",
     "decision": "approved", "actor": "user", "summary": "...", "remembered": false}

``actor`` says WHO decided: ``"user"`` (a human clicked), ``"policy"`` (a saved rule or the auto-approve setting)
or ``"system"`` (blocked or refused without asking anyone). An AI model is never an actor: a tool call requested by
the model is the *request*, never the authorisation.

Secrets are masked with :func:`brok.logging_setup.redact` before anything touches the disk.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from pathlib import Path
from typing import Any

from .. import paths
from ..logging_setup import redact

logger = logging.getLogger(__name__)

MAX_BYTES = 2_000_000  # rotate to audit.jsonl.1 beyond this
MAX_FIELD = 2000  # one field never bloats the log


def _clip(value: Any) -> Any:
    if isinstance(value, str):
        value = redact(value)
        return value if len(value) <= MAX_FIELD else value[:MAX_FIELD] + "…[clipped]"
    if isinstance(value, dict):
        return {str(k): _clip(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clip(v) for v in value]
    return value


class AuditLog:
    def __init__(self, path: Path | None = None) -> None:
        self.path = Path(path) if path else paths.config_dir() / "audit.jsonl"
        self._lock = threading.Lock()

    def record(self, event: str, **fields: Any) -> dict[str, Any]:
        entry = {"ts": round(time.time(), 3), "event": event}
        entry.update({k: _clip(v) for k, v in fields.items()})
        line = json.dumps(entry, ensure_ascii=False, sort_keys=True)
        with self._lock:
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                self._rotate_if_needed()
                with open(self.path, "a", encoding="utf-8") as fh:
                    fh.write(line + "\n")
            except OSError as exc:  # auditing must never take the agent down, but the failure is not silent
                logger.warning("audit log write failed: %s", exc)
        return entry

    def _rotate_if_needed(self) -> None:
        try:
            if self.path.exists() and self.path.stat().st_size > MAX_BYTES:
                backup = self.path.with_name(self.path.name + ".1")
                if backup.exists():
                    backup.unlink()
                self.path.replace(backup)
        except OSError:
            pass

    def tail(self, limit: int = 200) -> list[dict[str, Any]]:
        try:
            lines = self.path.read_text(encoding="utf-8").splitlines()
        except OSError:
            return []
        out: list[dict[str, Any]] = []
        for raw in lines[-limit:]:
            try:
                out.append(json.loads(raw))
            except ValueError:
                continue  # a torn or hand-edited line is skipped, never fatal
        return out

    def clear(self) -> None:
        with self._lock:
            for p in (self.path, self.path.with_name(self.path.name + ".1")):
                try:
                    p.unlink()
                except OSError:
                    pass


_default: AuditLog | None = None


def get_audit_log() -> AuditLog:
    global _default
    if _default is None:
        _default = AuditLog()
    return _default
