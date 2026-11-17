"""Project-specific memory: decisions, constraints, workarounds, failed approaches.

Unlike the general :class:`brok.memory.MemoryStore` (free text, one flat list) this store is

* **isolated per project** - one JSON file per project folder, keyed by the resolved path, so two projects can never
  see each other's memories;
* **structured** - every entry has a kind, a title, the *reason* behind it and timestamps;
* **historical** - editing an entry keeps the previous versions (``history``); a wrong memory is *corrected*
  (kept, flagged, replaced by the corrected text) or *removed*; nothing is silently overwritten;
* **safe** - text that looks like a secret (API key, token, password) is refused, never stored;
* **retrieved, not dumped** - :meth:`context_for` scores entries against the current task and returns only the few
  that matter, within a character budget.
"""

from __future__ import annotations

import builtins
import hashlib
import json
import logging
import os
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from .. import paths
from ..memory import SensitiveContentError, looks_sensitive

logger = logging.getLogger(__name__)

KINDS = ("decision", "library", "architecture", "constraint", "workaround", "failed_approach", "important_test", "note")
STATUSES = ("active", "corrected", "superseded")
_WORD = re.compile(r"[\w\u0600-\u06FF\u3040-\u30FF\u4E00-\u9FFF]{2,}", re.UNICODE)


def project_key(root: str) -> str:
    try:
        real = os.path.realpath(root)
    except OSError:
        real = root
    return hashlib.sha1(real.encode("utf-8")).hexdigest()[:16]


def _tokens(text: str) -> list[str]:
    return [t.lower() for t in _WORD.findall(text or "")]


class ProjectMemory:
    def __init__(self, root: str, base_dir: Path | None = None) -> None:
        self.root = os.path.realpath(root)
        self.key = project_key(self.root)
        base = Path(base_dir) if base_dir else paths.config_dir() / "project_memory"
        self.path = base / (self.key + ".json")
        self._lock = threading.Lock()
        self._entries: dict[str, dict[str, Any]] = {}
        self._load()

    # ------------------------------------------------------------------ persistence
    def _load(self) -> None:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(data, dict) or data.get("root") != self.root:
            # Same key but a different folder, or a damaged file: never adopt another project's memories.
            return
        for e in data.get("entries", []):
            if isinstance(e, dict) and isinstance(e.get("id"), str):
                self._entries[e["id"]] = e

    def _save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_name(self.path.name + ".tmp")
            payload = {"root": self.root, "entries": list(self._entries.values())}
            tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
            os.replace(str(tmp), str(self.path))
            try:
                os.chmod(str(self.path), 0o600)
            except OSError:
                pass
        except OSError as exc:
            logger.warning("could not save project memory: %s", exc)

    # ------------------------------------------------------------------ mutation
    @staticmethod
    def _check(kind: str, *texts: str) -> None:
        if kind not in KINDS:
            raise ValueError("unknown memory kind: {} (use one of {})".format(kind, ", ".join(KINDS)))
        for t in texts:
            if looks_sensitive(t):
                raise SensitiveContentError("this looks like a secret or credential; project memory never stores those")

    def add(
        self,
        kind: str,
        title: str,
        text: str,
        reason: str = "",
        tags: builtins.list[str] | None = None,
        approved: bool = False,
    ) -> dict[str, Any]:
        title, text, reason = title.strip(), text.strip(), reason.strip()
        if not title or not text:
            raise ValueError("a memory needs a title and a text")
        self._check(kind, title, text, reason)
        now = round(time.time(), 3)
        entry: dict[str, Any] = {
            "id": uuid.uuid4().hex[:10],
            "kind": kind,
            "title": title,
            "text": text,
            "reason": reason,
            "tags": [t.strip().lower() for t in (tags or []) if t.strip()],
            "status": "active",
            "approved": bool(approved),  # True when the user explicitly confirmed the decision
            "created": now,
            "updated": now,
            "history": [],
        }
        with self._lock:
            self._entries[entry["id"]] = entry
            self._save()
        return dict(entry)

    def update(
        self,
        entry_id: str,
        text: str | None = None,
        reason: str | None = None,
        title: str | None = None,
        tags: builtins.list[str] | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            e = self._entries.get(entry_id)
            if e is None:
                raise KeyError(entry_id)
            self._check(e["kind"], *(x for x in (text, reason, title) if x))
            e["history"].append({"ts": e["updated"], "title": e["title"], "text": e["text"], "reason": e["reason"]})
            if text is not None:
                e["text"] = text.strip()
            if reason is not None:
                e["reason"] = reason.strip()
            if title is not None:
                e["title"] = title.strip()
            if tags is not None:
                e["tags"] = [t.strip().lower() for t in tags if t.strip()]
            e["updated"] = round(time.time(), 3)
            self._save()
            return dict(e)

    def correct(self, entry_id: str, corrected_text: str, why: str = "") -> dict[str, Any]:
        """The stored memory was wrong. The old text stays in ``history`` (marked), the new text becomes current."""
        with self._lock:
            e = self._entries.get(entry_id)
            if e is None:
                raise KeyError(entry_id)
            self._check(e["kind"], corrected_text, why)
            e["history"].append(
                {
                    "ts": e["updated"],
                    "title": e["title"],
                    "text": e["text"],
                    "reason": e["reason"],
                    "marked_inaccurate": True,
                    "why": why,
                }
            )
            e["text"], e["status"], e["updated"] = corrected_text.strip(), "corrected", round(time.time(), 3)
            self._save()
            return dict(e)

    def supersede(self, entry_id: str, new_entry_id: str) -> None:
        """Keep an old decision as history when a newer one replaces it."""
        with self._lock:
            if entry_id not in self._entries or new_entry_id not in self._entries:
                raise KeyError(entry_id)
            self._entries[entry_id]["status"] = "superseded"
            self._entries[entry_id]["superseded_by"] = new_entry_id
            self._save()

    def remove(self, entry_id: str) -> bool:
        with self._lock:
            if self._entries.pop(entry_id, None) is None:
                return False
            self._save()
            return True

    def clear(self) -> int:
        with self._lock:
            n = len(self._entries)
            self._entries = {}
            self._save()
            return n

    # ------------------------------------------------------------------ queries
    def get(self, entry_id: str) -> dict[str, Any] | None:
        with self._lock:
            e = self._entries.get(entry_id)
            return dict(e) if e else None

    def list(self, kind: str | None = None, include_superseded: bool = True) -> builtins.list[dict[str, Any]]:
        with self._lock:
            items = [dict(e) for e in self._entries.values()]
        if kind:
            items = [e for e in items if e["kind"] == kind]
        if not include_superseded:
            items = [e for e in items if e["status"] != "superseded"]
        return sorted(items, key=lambda e: e["updated"], reverse=True)

    def search(self, query: str, limit: int = 5) -> builtins.list[dict[str, Any]]:
        """Relevance-ranked entries for ``query`` (superseded ones only when nothing else matches)."""
        q = set(_tokens(query))
        if not q:
            return []
        now = time.time()
        scored = []
        for e in self.list(include_superseded=True):
            title_t, body_t = set(_tokens(e["title"])), set(_tokens(e["text"] + " " + e["reason"]))
            tag_t = set(e["tags"])
            score = 3.0 * len(q & title_t) + 1.0 * len(q & body_t) + 2.0 * len(q & tag_t)
            if score <= 0:
                continue
            if e["kind"] in ("constraint", "failed_approach"):
                score += 0.5  # these prevent expensive mistakes
            if e.get("approved"):
                score += 0.5
            score *= 0.5 if e["status"] == "superseded" else 1.0
            score += max(0.0, 1.0 - (now - e["updated"]) / (365 * 86400))  # mild recency bonus
            scored.append((score, e))
        scored.sort(key=lambda p: p[0], reverse=True)
        return [e for _s, e in scored[:limit]]

    def context_for(self, task: str, limit_chars: int = 1500, limit: int = 6) -> str:
        """Compact text block of the memories relevant to ``task`` - not the whole store."""
        lines: list[str] = []
        used = 0
        for e in self.search(task, limit=limit):
            tag = "" if e["status"] == "active" else " [{}]".format(e["status"])
            line = "- ({}{}) {}: {}".format(e["kind"], tag, e["title"], e["text"])
            if e["reason"]:
                line += " Why: " + e["reason"]
            if used + len(line) > limit_chars:
                break
            lines.append(line)
            used += len(line)
        return "Project memory:\n" + "\n".join(lines) if lines else ""


def list_projects(base_dir: Path | None = None) -> list[dict[str, Any]]:
    """Every project that has stored memories: ``[{"root", "count"}]`` (for the management UI)."""
    base = Path(base_dir) if base_dir else paths.config_dir() / "project_memory"
    out: list[dict[str, Any]] = []
    if base.is_dir():
        for f in sorted(base.glob("*.json")):
            try:
                data = json.loads(f.read_text(encoding="utf-8"))
                out.append({"root": data.get("root", ""), "count": len(data.get("entries", []))})
            except (OSError, ValueError):
                continue
    return out
