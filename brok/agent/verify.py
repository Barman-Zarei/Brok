"""Test/build verification: pick the right command, run it under the approval policy, keep the real evidence.

Nothing here executes a command on its own authority. :func:`run_check` classifies the command with the same
sandbox rules as the agent's ``run_command`` tool:

* ``BLOCKED``  -> never runs;
* ``CONFIRM``  -> runs only when the ``approver`` callback returns exactly ``True`` (a real user decision);
* ``SAFE``     -> runs.

The result carries the exit code and output that the process actually produced - nothing is inferred.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from .sandbox import BLOCKED, CONFIRM, classify_command, run_command

_PY_TEST_RE = re.compile(r"^(?:test_.+|.+_test)\.py$")


@dataclass
class CheckCommand:
    command: str
    framework: str  # pytest | unittest | npm | make | cargo | go | maven | gradle | custom
    reason: str
    kind: str = "test"  # "test" | "build" | "lint"


@dataclass
class CheckRun:
    command: str
    framework: str
    kind: str
    exit_code: int
    output: str
    duration: float
    ran: bool = True  # False when it was refused / denied / blocked
    refused_reason: str = ""
    timed_out: bool = False
    cancelled: bool = False
    failures: list[str] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return self.ran and self.exit_code == 0 and not self.timed_out and not self.cancelled


def _read(p: Path) -> str:
    try:
        return p.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _has_python_tests(root: Path) -> bool:
    for base in (root / "tests", root / "test", root):
        if base.is_dir():
            try:
                for name in os.listdir(str(base)):
                    if _PY_TEST_RE.match(name):
                        return True
            except OSError:
                pass
    return False


def detect_checks(root: str) -> list[CheckCommand]:
    """Candidate test/build/lint commands for the project, most specific first."""
    r = Path(root)
    out: list[CheckCommand] = []
    pyproject = _read(r / "pyproject.toml")
    # --- Python
    if (
        (r / "pytest.ini").is_file()
        or "[tool.pytest" in pyproject
        or (r / "conftest.py").is_file()
        or (r / "tests" / "conftest.py").is_file()
    ):
        out.append(CheckCommand("python -m pytest -q", "pytest", "pytest configuration found"))
    elif _has_python_tests(r):
        out.append(CheckCommand("python -m unittest discover -v", "unittest", "test_*.py files found"))
    # --- JavaScript / TypeScript
    pkg = r / "package.json"
    if pkg.is_file():
        try:
            scripts = json.loads(_read(pkg)).get("scripts", {})
        except ValueError:
            scripts = {}
        if isinstance(scripts, dict):
            if "test" in scripts and "no test specified" not in str(scripts["test"]):
                out.append(CheckCommand("npm test", "npm", "package.json defines a test script"))
            if "build" in scripts:
                out.append(CheckCommand("npm run build", "npm", "package.json defines a build script", "build"))
            if "lint" in scripts:
                out.append(CheckCommand("npm run lint", "npm", "package.json defines a lint script", "lint"))
    # --- other ecosystems
    if (r / "Cargo.toml").is_file():
        out.append(CheckCommand("cargo test", "cargo", "Cargo.toml found"))
    if (r / "go.mod").is_file():
        out.append(CheckCommand("go test ./...", "go", "go.mod found"))
    if (r / "pom.xml").is_file():
        out.append(CheckCommand("mvn -q test", "maven", "pom.xml found"))
    if (r / "build.gradle").is_file() or (r / "build.gradle.kts").is_file():
        out.append(CheckCommand("gradle test", "gradle", "Gradle build found"))
    makefile = _read(r / "Makefile")
    if re.search(r"^test\s*:", makefile, re.M):
        out.append(CheckCommand("make test", "make", "Makefile has a test target"))
    return out


def relevant_tests(root: str, changed_files: list[str]) -> list[str]:
    """Python test files that probably cover ``changed_files`` (by name and by import).

    A cheap relevance filter so a small edit does not have to run the whole suite first. Falls back to an empty
    list when nothing matches - the caller then runs the full detected command.
    """
    r = Path(root)
    tests: list[Path] = []
    for base in (r / "tests", r / "test"):
        if base.is_dir():
            for dirpath, _dirs, files in os.walk(str(base)):
                tests += [Path(dirpath) / f for f in files if _PY_TEST_RE.match(f)]
    if not tests:
        return []
    wanted: set[str] = set()
    for f in changed_files:
        p = Path(f)
        if p.suffix != ".py":
            continue
        stem = p.stem
        if _PY_TEST_RE.match(p.name):  # the test file itself changed
            wanted.add(str((r / f) if not p.is_absolute() else p))
            continue
        dotted = ".".join(p.with_suffix("").parts)
        for t in tests:
            if t.stem in ("test_" + stem, stem + "_test"):
                wanted.add(str(t))
                continue
            body = _read(t)
            if re.search(r"\b(?:from|import)\s+[\w.]*\b" + re.escape(stem) + r"\b", body) or (
                dotted and dotted in body
            ):
                wanted.add(str(t))
    return sorted(os.path.relpath(w, str(r)) for w in wanted)


# ---------------------------------------------------------------------------- failure parsing
# a pytest id always has "::" or ends in .py - this keeps unittest's summary line "FAILED (failures=1)" out
_PYTEST_FAIL = re.compile(r"^(?:FAILED|ERROR)\s+(\S*(?:::|\.py)\S*?)(?:\s+-\s+.*)?$", re.M)
_UNITTEST_FAIL = re.compile(r"^(?:FAIL|ERROR):\s+(.+)$", re.M)
_JEST_FAIL = re.compile(r"^\s*●\s+(.+)$", re.M)
_GO_FAIL = re.compile(r"^--- FAIL:\s+(\S+)", re.M)
_CARGO_FAIL = re.compile(r"^test\s+(\S+)\s+\.\.\.\s+FAILED", re.M)


def parse_failures(output: str) -> list[str]:
    """Names of failing tests found in the output of the common runners (deduplicated, order kept)."""
    found: list[str] = []
    for rx in (_PYTEST_FAIL, _UNITTEST_FAIL, _JEST_FAIL, _GO_FAIL, _CARGO_FAIL):
        for m in rx.finditer(output or ""):
            name = m.group(1).strip()
            if name and name not in found:
                found.append(name)
    return found


def run_check(
    command: str,
    root: str,
    approver: Callable[[str, str], bool] | None = None,
    framework: str = "custom",
    kind: str = "test",
    timeout: int = 300,
    cancel: threading.Event | None = None,
) -> CheckRun:
    """Run one check command through the approval policy. ``approver(command, why)`` must return exactly True."""
    verdict = classify_command(command)
    if verdict.level == BLOCKED:
        return CheckRun(
            command,
            framework,
            kind,
            -1,
            "",
            0.0,
            ran=False,
            refused_reason="blocked as dangerous: " + "; ".join(verdict.reasons),
        )
    if verdict.level == CONFIRM:
        why = "; ".join(verdict.reasons) or "project command"
        if approver is None or approver(command, why) is not True:
            return CheckRun(
                command, framework, kind, -1, "", 0.0, ran=False, refused_reason="the user did not approve this command"
            )
    start = time.monotonic()
    # No .pyc files from verification runs: a source file edited within the same second (same size) as an earlier run
    # would otherwise be served from a stale bytecode cache, and a "passing" result could describe old code.
    res = run_command(command, root, timeout, cancel=cancel, extra_env={"PYTHONDONTWRITEBYTECODE": "1"})
    run = CheckRun(
        command,
        framework,
        kind,
        res.returncode,
        res.output,
        round(time.monotonic() - start, 3),
        timed_out=res.timed_out,
        cancelled=res.cancelled,
    )
    run.failures = parse_failures(res.output) if not run.passed else []
    return run


def classify_failures(baseline: CheckRun | None, after: CheckRun) -> dict[str, list[str]]:
    """Split the failures of ``after`` into ``new`` (introduced since ``baseline``) and ``preexisting``.

    Without a baseline we cannot tell, and say so (``unknown``) instead of blaming the latest change.
    """
    if baseline is None:
        return {"new": [], "preexisting": [], "unknown": list(after.failures)}
    before = set(baseline.failures)
    return {
        "new": [f for f in after.failures if f not in before],
        "preexisting": [f for f in after.failures if f in before],
        "unknown": [],
    }
