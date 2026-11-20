"""The end-to-end coding workflow.

    1. inspect the project            (detect_project + ProjectIndex, relevance-based, not the whole repo)
    2. retrieve project memories      (only the entries relevant to this task)
    3. build the task prompt          (context + memories + the user's request)
    4. run the agent                  (every risky tool call goes through the approval gate; every effect is tracked)
    5. verify                         (relevant tests first, then the full detected check; real exit codes)
    6. recover                        (bounded, repeat-aware; each attempt recorded)
    7. report                         (applied / proposed / unverified kept apart; verification from evidence)
    8. remember                       (failed approaches are stored; decisions only when the user confirms them)

The workflow never decides that something succeeded: ``verification`` comes from :class:`ExecutionTracker`, which
only trusts recorded exit codes.
"""

from __future__ import annotations

import logging
import os
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from .execution import ExecutionReport, ExecutionTracker
from .index import ProjectIndex
from .project import detect_project
from .project_memory import ProjectMemory
from .recovery import RecoveryOutcome, run_with_recovery
from .verify import CheckCommand, CheckRun, classify_failures, detect_checks, relevant_tests, run_check

logger = logging.getLogger(__name__)

Approver = Callable[[str, str], bool]  # (command, why) -> True only when a human approved


@dataclass
class WorkflowSettings:
    max_recovery_attempts: int = 3
    run_baseline: bool = False  # run the checks BEFORE changing anything, to tell old failures from new ones
    check_timeout: int = 300
    context_chars: int = 6000
    memory_chars: int = 1500
    language: str = ""
    remember_failed_approaches: bool = True


@dataclass
class WorkflowResult:
    status: str  # "done" | "unresolved" | "no_checks" | "refused" | "agent_<status>"
    agent_text: str
    report: ExecutionReport
    checks: list[CheckRun] = field(default_factory=list)
    recovery: RecoveryOutcome | None = None
    new_failures: list[str] = field(default_factory=list)
    preexisting_failures: list[str] = field(default_factory=list)
    memories_added: list[str] = field(default_factory=list)
    text: str = ""


class CodingWorkflow:
    def __init__(
        self,
        root: str,
        agent: Any,  # an AgentLoop (anything with .run(task, history, language) -> AgentResult and .cancel())
        tracker: ExecutionTracker,
        memory: ProjectMemory | None = None,
        approver: Approver | None = None,
        settings: WorkflowSettings | None = None,
        on_event: Callable[[str, str], None] | None = None,
    ) -> None:
        self.root = root
        self.agent = agent
        self.tracker = tracker
        self.memory = memory
        self.approver = approver
        self.settings = settings or WorkflowSettings()
        self.on_event = on_event
        self._cancel = threading.Event()

    # ------------------------------------------------------------------ control
    def cancel(self) -> None:
        self._cancel.set()
        try:
            self.agent.cancel()
        except Exception:  # noqa: BLE001
            logger.exception("agent cancel failed")

    def _emit(self, kind: str, text: str) -> None:
        if self.on_event:
            try:
                self.on_event(kind, text)
            except Exception:  # noqa: BLE001 - a broken UI callback must not stop the run
                logger.exception("workflow callback failed")

    # ------------------------------------------------------------------ stages
    def build_context(self, task: str) -> str:
        """Steps 1-3: project facts + relevant files + relevant memories, within a budget."""
        parts: list[str] = []
        try:
            info = detect_project(self.root)
            parts.append(f"Project folder: {os.path.basename(os.path.realpath(self.root))}")
            for label, vals in (
                ("languages", info.languages),
                ("frameworks", info.frameworks),
                ("package managers", info.package_managers),
                ("config files", info.config_files),
                ("entry points", info.entry_points),
            ):
                if vals:
                    parts.append(f"{label}: {', '.join(vals)}")
            if info.test_command:
                parts.append(f"test command: {info.test_command}")
        except Exception:  # noqa: BLE001
            logger.exception("project detection failed")
        try:
            idx = ProjectIndex(self.root).build()
            parts.append(idx.retrieve(task, self.settings.context_chars))
        except Exception:  # noqa: BLE001
            logger.exception("project index failed")
        if self.memory is not None:
            mem = self.memory.context_for(task, self.settings.memory_chars)
            if mem:
                parts.append(mem)
        return "\n".join(p for p in parts if p)

    def _approve(self, command: str, why: str) -> bool:
        return self.approver is not None and self.approver(command, why) is True

    def _pick_checks(self, changed: list[str]) -> list[tuple[CheckCommand, str]]:
        """(check, command-to-run): ONE test command (the most specific one) plus any build command.

        Running every detected runner would just repeat the same tests, and lint is not verification.
        Relevant pytest files are targeted first when the change maps to them.
        """
        found = detect_checks(self.root)
        tests = [c for c in found if c.kind == "test"][:1]
        builds = [c for c in found if c.kind == "build"]
        targeted = relevant_tests(self.root, changed) if changed else []
        out: list[tuple[CheckCommand, str]] = []
        for chk in tests + builds:
            cmd = chk.command
            if targeted and chk.framework == "pytest":
                cmd = f"{chk.command} {' '.join(targeted)}"
            out.append((chk, cmd))
        return out

    def _run_checks(self, changed: list[str]) -> list[CheckRun]:
        runs: list[CheckRun] = []
        for chk, cmd in self._pick_checks(changed):
            if self._cancel.is_set():
                break
            self._emit("check", cmd)
            run = run_check(
                cmd, self.root, self._approve, chk.framework, chk.kind, self.settings.check_timeout, self._cancel
            )
            if run.ran:
                self.tracker.record_test(
                    cmd, run.exit_code, run.output, kind="build" if chk.kind == "build" else "test"
                )
            else:
                self.tracker.add("test", cmd, "denied", detail=run.refused_reason)
            runs.append(run)
        return runs

    # ------------------------------------------------------------------ main entry
    def run(self, task: str, history: list[Any] | None = None) -> WorkflowResult:
        self._cancel.clear()
        context = self.build_context(task)
        baseline: list[CheckRun] = self._run_checks([]) if self.settings.run_baseline else []
        prompt = (context + "\n\nTask:\n" + task) if context else task
        self._emit("agent", "running the agent")
        res = self.agent.run(prompt, history, self.settings.language)
        for effect in getattr(res, "effects", []):
            self.tracker.on_effect(effect)  # idempotent: effects are keyed by id
        if res.status != "done":
            return self._finish(f"agent_{res.status}", res, [], None, baseline)
        changed = [s.target for s in self.tracker.steps() if s.kind in ("create", "modify") and s.state == "applied"]
        if not changed:
            return self._finish("done", res, [], None, baseline)  # nothing was modified: nothing to verify
        checks = self._run_checks(changed)
        if not checks:
            return self._finish("no_checks", res, [], None, baseline)
        if any(not c.ran for c in checks):
            return self._finish("refused", res, checks, None, baseline)
        failing = [c for c in checks if not c.passed]
        if not failing:
            return self._finish("done", res, checks, None, baseline)
        return self._finish("unresolved", res, checks, self._recover(failing[0], task), baseline)

    def _recover(self, first: CheckRun, task: str) -> RecoveryOutcome:
        command, framework, kind = first.command, first.framework, first.kind
        first_served = [False]

        def check() -> CheckRun:
            if not first_served[0]:
                first_served[0] = True
                return first  # the failure we already hold: do not re-run before attempting a fix
            run = run_check(
                command, self.root, self._approve, framework, kind, self.settings.check_timeout, self._cancel
            )
            if run.ran:
                self.tracker.record_test(
                    command, run.exit_code, run.output, kind="build" if kind == "build" else "test"
                )
            return run

        def fix(prompt: str, attempts: list[Any]) -> tuple[str, list[str]]:
            before = {s.seq for s in self.tracker.steps()}
            self._emit("recovery", f"attempt {len(attempts)}")
            result = self.agent.run(prompt, None, self.settings.language)
            for effect in getattr(result, "effects", []):
                self.tracker.on_effect(effect)
            new = [
                s.target
                for s in self.tracker.steps()
                if s.seq not in before and s.kind in ("create", "modify") and s.state == "applied"
            ]
            ok = result.status == "done" and bool(new)
            self.tracker.record_recovery(f"attempt {len(attempts)}: changed {', '.join(new) or 'nothing'}", ok)
            return (result.text[:200] or "agent fix", new)

        return run_with_recovery(check, fix, self.settings.max_recovery_attempts, self.on_event, self._cancel.is_set)

    # ------------------------------------------------------------------ report + memory
    def _finish(
        self, status: str, res: Any, checks: list[CheckRun], recovery: RecoveryOutcome | None, baseline: list[CheckRun]
    ) -> WorkflowResult:
        if recovery is not None:
            status = "done" if recovery.status == "recovered" else "unresolved"
            if recovery.status == "refused":
                status = "refused"
        new: list[str] = []
        old: list[str] = []
        final = recovery.final_run if recovery is not None else (checks[-1] if checks else None)
        if final is not None and not final.passed:
            base = baseline[0] if baseline else None
            split = classify_failures(base, final)
            new, old = split["new"], split["preexisting"]
        added: list[str] = []
        if (
            recovery is not None
            and recovery.status == "unresolved"
            and self.memory
            and self.settings.remember_failed_approaches
        ):
            for a in recovery.attempts:
                if a.result in ("still_failing", "no_change", "repeated"):
                    try:
                        e = self.memory.add(
                            "failed_approach",
                            f"Failed fix: {a.strategy[:60] or 'attempt ' + str(a.number)}",
                            f"Tried: {a.strategy or 'unspecified'}; files: {', '.join(a.files_changed) or 'none'}; "
                            f"result: {a.result}.",
                            reason="recorded automatically after an unresolved test failure",
                        )
                        added.append(e["id"])
                    except Exception:  # noqa: BLE001 - e.g. secret-looking text: skip, never block the report
                        logger.info("failed-approach memory skipped")
        report = self.tracker.report()
        lines = [f"Status: {status}", report.summary]
        if new:
            lines.append("New failures (introduced after the baseline): " + ", ".join(new))
        if old:
            lines.append("Failures that already existed before the changes: " + ", ".join(old))
        if recovery is not None:
            lines.append(recovery.message)
        if status == "no_checks":
            lines.append("No test or build command was found, so the changes could not be verified.")
        if status == "refused":
            lines.append("A check command was not approved, so the changes could not be verified.")
        return WorkflowResult(
            status, getattr(res, "text", ""), report, checks, recovery, new, old, added, "\n".join(lines)
        )

    def remember_decision(self, kind: str, title: str, text: str, reason: str = "") -> dict[str, Any]:
        """Store a decision the USER confirmed (the UI calls this after an explicit click)."""
        if self.memory is None:
            raise RuntimeError("no project memory attached")
        return self.memory.add(kind, title, text, reason, approved=True)
