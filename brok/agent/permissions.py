"""Saved permission grants ("always allow this tool in this project").

A grant exists only because the user explicitly asked for it in the approval dialog. Rules that keep this safe:

* only ``MEDIUM`` risk can ever be remembered. ``HIGH`` and ``CRITICAL`` actions (deleting, privileged or
  destructive commands, history rewrites, environment changes) are asked EVERY time, whatever this file says;
* tools whose confirmation level is ``REQUIRED`` or ``ALWAYS`` ignore grants;
* a grant is scoped to one project folder (or ``"*"`` when the user chose all projects);
* the file is plain JSON the user can inspect, and :meth:`revoke` / :meth:`clear` remove grants.
"""

from __future__ import annotations

import builtins
import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any

from .. import paths

logger = logging.getLogger(__name__)

MAX_REMEMBERABLE = 2  # Risk.MEDIUM; Risk is an IntEnum (LOW=1, MEDIUM=2, HIGH=3, CRITICAL=4)


def _norm(scope: str) -> str:
    if scope in ("", "*"):
        return "*"
    try:
        return os.path.realpath(scope)
    except OSError:
        return scope


class GrantStore:
    def __init__(self, path: Path | None = None) -> None:
        self.path = Path(path) if path else paths.config_dir() / "permissions.json"
        self._lock = threading.Lock()
        self._grants: list[dict[str, Any]] = []
        self._load()

    def _load(self) -> None:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            raw = data.get("grants", []) if isinstance(data, dict) else []
            self._grants = [
                g for g in raw if isinstance(g, dict) and isinstance(g.get("tool"), str) and "scope" in g
            ]
        except (OSError, ValueError):
            self._grants = []

    def _save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_name(self.path.name + ".tmp")
            tmp.write_text(json.dumps({"grants": self._grants}, indent=2, ensure_ascii=False), encoding="utf-8")
            os.replace(str(tmp), str(self.path))
            try:
                os.chmod(str(self.path), 0o600)
            except OSError:
                pass
        except OSError as exc:
            logger.warning("could not save permission grants: %s", exc)

    def allows(self, tool: str, risk: int, scope: str) -> bool:
        if int(risk) > MAX_REMEMBERABLE:
            return False
        s = _norm(scope)
        with self._lock:
            return any(g["tool"] == tool and g["scope"] in ("*", s) for g in self._grants)

    def grant(self, tool: str, risk: int, scope: str, note: str = "") -> bool:
        """Remember an approval. Returns False (and stores nothing) for anything above MEDIUM risk."""
        if int(risk) > MAX_REMEMBERABLE:
            return False
        s = _norm(scope)
        with self._lock:
            if not any(g["tool"] == tool and g["scope"] == s for g in self._grants):
                self._grants.append({"tool": tool, "scope": s, "created": round(time.time(), 3), "note": note})
                self._save()
        return True

    def revoke(self, tool: str, scope: str = "*") -> int:
        s = _norm(scope)
        with self._lock:
            before = len(self._grants)
            self._grants = [g for g in self._grants if not (g["tool"] == tool and g["scope"] == s)]
            if len(self._grants) != before:
                self._save()
            return before - len(self._grants)

    def list(self) -> builtins.list[dict[str, Any]]:
        with self._lock:
            return [dict(g) for g in self._grants]

    def clear(self) -> int:
        with self._lock:
            n = len(self._grants)
            self._grants = []
            self._save()
            return n
