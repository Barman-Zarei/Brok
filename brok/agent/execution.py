"""Execution tracking: what ACTUALLY happened during a coding task.

The tracker keeps four things apart, because a report that blurs them is how an assistant ends up claiming
success it never had:

* ``proposed``   - the model asked for it (a tool call was requested) but nothing is known to have happened;
* ``applied``    - the operation ran and the tool reported no error (a file really was written);
* ``executed``   - a command ran and we hold its exit code and output;
* ``verified``   - a test/build command run AFTER the last change exited 0.

Anything else is listed as an unverified assumption. ``verification`` is computed from the recorded evidence,
never from what the model says about itself.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Any

# step kinds
INSPECT, CREATE, MODIFY, COMMAND, TEST, BUILD, ERROR, RECOVERY = (
    "inspect",
    "create",
    "modify",
    "command",
    "test",
    "build",
    "error",
    "recovery",
)
# step states
PROPOSED, APPLIED, EXECUTED, VERIFIED, FAILED, DENIED, SKIPPED = (
    "proposed",
    "applied",
    "executed",
    "verified",
    "failed",
    "denied",
    "skipped",
)

_READ_TOOLS = {
    "read_file",
    "list_dir",
    "list_files",
    "search_text",
    "find_symbol",
    "project_summary",
    "git_status",
    "git_diff",
    "git_log",
}
_CREATE_TOOLS = {"create_file"}
_MODIFY_TOOLS = {"write_file", "edit_file", "run_formatter", "apply_patch"}
_COMMAND_TOOLS = {"run_command", "run_tests", "run_lint"}


@dataclass
class Step:
    seq: int
    kind: str
    target: str
    state: str
    detail: str = ""
    exit_code: int | None = None
    output_tail: str = ""
    ts: float = 0.0


@dataclass
class ExecutionReport:
    inspected: list[str]
    created: list[str]
    modified: list[str]
    commands: list[dict[str, Any]]
    tests: list[dict[str, Any]]
    errors: list[str]
    recovery_attempts: list[str]
    proposed_only: list[str]
    denied: list[str]
    unverified: list[str]
    verification: str  # "verified" | "failed" | "unverified" | "not_applicable"
    summary: str = ""


def _tail(text: str, n: int = 600) -> str:
    text = text or ""
    return text if len(text) <= n else "…" + text[-n:]


class ExecutionTracker:
    """Collects steps. Thread-safe: the agent thread writes, the UI thread reads."""

    def __init__(self, clock: Any = time.time) -> None:
        self._steps: list[Step] = []
        self._lock = threading.Lock()
        self._clock = clock

    # ------------------------------------------------------------------ recording
    def add(
        self, kind: str, target: str, state: str, detail: str = "", exit_code: int | None = None, output: str = ""
    ) -> Step:
        with self._lock:
            step = Step(len(self._steps) + 1, kind, target, state, detail, exit_code, _tail(output), self._clock())
            self._steps.append(step)
            return step

    def steps(self) -> list[Step]:
        with self._lock:
            return list(self._steps)

    def reset(self) -> None:
        with self._lock:
            self._steps = []

    def record_error(self, text: str) -> None:
        self.add(ERROR, "", FAILED, detail=text)

    def record_recovery(self, text: str, ok: bool) -> None:
        self.add(RECOVERY, "", APPLIED if ok else FAILED, detail=text)

    def record_test(self, command: str, exit_code: int, output: str, kind: str = TEST) -> Step:
        """A test/build run with its real exit code. Exit code 0 => verified, anything else => failed."""
        return self.add(kind, command, VERIFIED if exit_code == 0 else FAILED, exit_code=exit_code, output=output)

    def on_effect(self, effect: dict[str, Any]) -> None:
        """Feed the AgentLoop's ``on_effect`` records ({"name","arguments","state","outcome"}) straight in.

        ``state == "started"`` records a *proposal* (outcome unknown); ``finished`` / ``skipped`` settle it.
        """
        name = str(effect.get("name", ""))
        args = effect.get("arguments") or {}
        state = effect.get("state", "")
        outcome = str(effect.get("outcome") or "")
        target = str(args.get("path") or args.get("command") or args.get("query") or args.get("pattern") or "")
        kind = self._kind_of(name)
        if state == "started":
            self._upsert(effect, kind, target, PROPOSED, "")
            return
        if state == "skipped" or outcome.startswith(("DENIED", "SKIPPED")):
            self._upsert(effect, kind, target, DENIED if outcome.startswith("DENIED") else SKIPPED, outcome)
            return
        failed = outcome.startswith("ERROR")
        code: int | None = None
        if kind in (COMMAND, TEST, BUILD) and outcome.startswith("exit="):
            first = outcome.split("\n", 1)[0][5:]
            try:
                code = int(first.strip())
            except ValueError:
                code = None
            failed = failed or code not in (0, None)
        if kind in (CREATE, MODIFY, INSPECT):
            new_state = FAILED if failed else APPLIED
        else:
            new_state = FAILED if failed else EXECUTED
        self._upsert(effect, kind, target, new_state, outcome if failed else "", code, outcome)
        if failed and kind not in (COMMAND, TEST, BUILD):
            self.add(ERROR, target, FAILED, detail=_tail(outcome, 300))

    @staticmethod
    def _kind_of(name: str) -> str:
        if name in _CREATE_TOOLS:
            return CREATE
        if name in _MODIFY_TOOLS:
            return MODIFY
        if name in _COMMAND_TOOLS:
            return COMMAND
        if name in _READ_TOOLS or name.startswith(("read", "list", "search", "find", "git_")):
            return INSPECT
        return COMMAND

    def _upsert(
        self,
        effect: dict[str, Any],
        kind: str,
        target: str,
        state: str,
        detail: str,
        code: int | None = None,
        output: str = "",
    ) -> None:
        key = effect.get("id") or effect.get("call_id")
        with self._lock:
            if key is not None:
                for s in reversed(self._steps):
                    if getattr(s, "_key", None) == key:
                        s.state, s.detail, s.exit_code, s.output_tail = state, _tail(detail, 300), code, _tail(output)
                        return
            step = Step(
                len(self._steps) + 1, kind, target, state, _tail(detail, 300), code, _tail(output), self._clock()
            )
            if key is not None:
                step._key = key  # type: ignore[attr-defined]
            self._steps.append(step)

    # ------------------------------------------------------------------ analysis
    def verification(self) -> str:
        steps = self.steps()
        changes = [s for s in steps if s.kind in (CREATE, MODIFY) and s.state == APPLIED]
        if not changes:
            return "not_applicable"
        last_change = max(s.seq for s in changes)
        # a check that was denied/skipped never ran: it is neither a pass nor a failure of the code
        checks = [s for s in steps if s.kind in (TEST, BUILD) and s.seq > last_change and s.state in (VERIFIED, FAILED)]
        if not checks:
            return "unverified"
        return "verified" if checks[-1].state == VERIFIED else "failed"

    def report(self) -> ExecutionReport:
        steps = self.steps()

        def uniq(items: list[str]) -> list[str]:
            seen: list[str] = []
            for i in items:
                if i and i not in seen:
                    seen.append(i)
            return seen

        inspected = uniq([s.target for s in steps if s.kind == INSPECT and s.state == APPLIED])
        created = uniq([s.target for s in steps if s.kind == CREATE and s.state == APPLIED])
        modified = uniq([s.target for s in steps if s.kind == MODIFY and s.state == APPLIED])
        commands = [
            {"command": s.target, "exit_code": s.exit_code, "state": s.state}
            for s in steps
            if s.kind == COMMAND and s.state in (EXECUTED, FAILED)
        ]
        tests = [
            {"command": s.target, "exit_code": s.exit_code, "state": s.state} for s in steps if s.kind in (TEST, BUILD)
        ]
        errors = [s.detail or s.target for s in steps if s.kind == ERROR]
        recovery = [f"{s.detail} ({'ok' if s.state == APPLIED else 'failed'})" for s in steps if s.kind == RECOVERY]
        proposed_only = uniq([f"{s.kind}: {s.target}" for s in steps if s.state == PROPOSED])
        denied = uniq([f"{s.kind}: {s.target}" for s in steps if s.state in (DENIED, SKIPPED)])
        verification = self.verification()
        unverified: list[str] = []
        if verification == "unverified":
            unverified.append("Files were changed, but no test or build ran afterwards: the changes are unverified.")
        if verification == "failed":
            unverified.append("The last test/build run after the changes FAILED.")
        if proposed_only:
            unverified.append("Some operations were requested but their outcome is unknown (the run ended first).")
        rep = ExecutionReport(
            inspected,
            created,
            modified,
            commands,
            tests,
            errors,
            recovery,
            proposed_only,
            denied,
            unverified,
            verification,
        )
        rep.summary = self.format(rep)
        return rep

    @staticmethod
    def format(rep: ExecutionReport) -> str:
        def block(title: str, items: list[str]) -> list[str]:
            return [f"{title} ({len(items)}):"] + [f"  - {i}" for i in items] if items else []

        lines: list[str] = []
        lines += block("Inspected", rep.inspected)
        lines += block("Created", rep.created)
        lines += block("Modified", rep.modified)
        lines += block("Commands run", [f"{c['command']}  -> exit {c['exit_code']}" for c in rep.commands])
        lines += block("Tests/builds", [f"{t['command']}  -> exit {t['exit_code']} ({t['state']})" for t in rep.tests])
        lines += block("Errors", rep.errors)
        lines += block("Recovery attempts", rep.recovery_attempts)
        lines += block("Denied or skipped", rep.denied)
        lines += block("Requested, outcome unknown", rep.proposed_only)
        lines.append(f"Verification: {rep.verification}")
        lines += block("Unverified", rep.unverified)
        return "\n".join(lines)
