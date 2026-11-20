"""Controlled failure recovery.

When a check fails the controller decides what happens next and writes down every attempt:

* the real error text is kept and shown to the model (:meth:`RecoveryController.build_prompt`);
* a *fingerprint* of the failure (failing test names + normalised error lines) detects "same failure again";
* an attempt that changed nothing, or that reproduced the previous fingerprint, is refused a blind repeat -
  the controller demands a different strategy first;
* the number of attempts is capped (``max_attempts``, configurable). When the cap is hit the run ends as
  ``unresolved`` and the report says so; it never loops forever and never reports a failure as fixed.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field

from .verify import CheckRun

_NOISE = re.compile(r"0x[0-9a-fA-F]+|/[\w./-]+/|[A-Za-z]:\\[\w.\\-]+|\d+(?:\.\d+)?")


def fingerprint(run: CheckRun) -> str:
    """Stable identity of a failure: which tests failed and the shape of the error lines (numbers/paths removed)."""
    lines = [ln.strip() for ln in run.output.splitlines() if re.search(r"(Error|Exception|assert|FAIL|error:)", ln)]
    shaped = sorted({_NOISE.sub("#", ln)[:160] for ln in lines})[:12]
    return "|".join(sorted(run.failures)) + "||" + "|".join(shaped)


@dataclass
class Attempt:
    number: int
    fingerprint: str
    strategy: str = ""
    files_changed: list[str] = field(default_factory=list)
    result: str = "pending"  # pending | fixed | still_failing | no_change | repeated | aborted


@dataclass
class RecoveryDecision:
    action: str  # "retry" | "change_strategy" | "give_up"
    reason: str


class RecoveryController:
    def __init__(self, max_attempts: int = 3) -> None:
        self.max_attempts = max(0, int(max_attempts))
        self.attempts: list[Attempt] = []
        self._same_streak = 0  # consecutive failures with an unchanged fingerprint

    # ------------------------------------------------------------------
    def decide(self, run: CheckRun) -> RecoveryDecision:
        """What to do after ``run`` failed. Call once per failed check."""
        fp = fingerprint(run)
        if len(self.attempts) >= self.max_attempts:
            return RecoveryDecision("give_up", f"retry limit reached ({self.max_attempts} attempts)")
        if run.timed_out or run.cancelled or not run.ran:
            return RecoveryDecision("give_up", run.refused_reason or "the check did not finish (timeout/cancel)")
        if self.attempts and self.attempts[-1].fingerprint == fp:
            last = self.attempts[-1]
            self._same_streak += 1
            last.result = "no_change" if not last.files_changed else "repeated"
            if not last.files_changed:
                return RecoveryDecision("give_up", "the same failure came back and the last attempt changed nothing")
            if self._same_streak >= 2:
                return RecoveryDecision("give_up", "the same failure persists even after changing the approach")
            return RecoveryDecision("change_strategy", "the same failure came back: a different approach is required")
        self._same_streak = 0
        return RecoveryDecision("retry", "new failure: analyse the error and apply a targeted fix")

    def start_attempt(self, run: CheckRun, strategy: str = "") -> Attempt:
        a = Attempt(len(self.attempts) + 1, fingerprint(run), strategy)
        self.attempts.append(a)
        return a

    def finish_attempt(self, attempt: Attempt, files_changed: list[str], after: CheckRun) -> None:
        attempt.files_changed = list(files_changed)
        if after.passed:
            attempt.result = "fixed"
        elif not files_changed:
            attempt.result = "no_change"
        else:
            attempt.result = "still_failing"

    # ------------------------------------------------------------------
    def build_prompt(self, run: CheckRun, language: str = "") -> str:
        """The message handed to the model: real evidence + what was already tried + a no-repeat rule."""
        parts = [
            f"The command `{run.command}` FAILED (exit code {run.exit_code}).",
            "Failing tests: " + (", ".join(run.failures) if run.failures else "(not parsed)"),
            "Actual output (tail):\n" + run.output[-2500:],
        ]
        done = [a for a in self.attempts if a.result != "pending"]
        if done:
            parts.append("Earlier recovery attempts (do NOT repeat them):")
            for a in done:
                changed = ", ".join(a.files_changed) or "no files changed"
                parts.append(f"  {a.number}. {a.strategy or 'unspecified fix'} -> {a.result} ({changed})")
        parts.append(
            "First state the most likely cause from the output above. Then propose ONE different, minimal fix. "
            "Do not claim success: the tests will be re-run and only their exit code counts."
        )
        if language:
            parts.append(f"Answer in language: {language}.")
        return "\n".join(parts)

    def summary(self) -> str:
        if not self.attempts:
            return "No recovery was needed."
        lines = [f"Recovery attempts: {len(self.attempts)} (limit {self.max_attempts})"]
        lines += [f"  {a.number}. {a.strategy or 'fix'} -> {a.result}" for a in self.attempts]
        return "\n".join(lines)


@dataclass
class RecoveryOutcome:
    status: str  # "passed" | "recovered" | "unresolved" | "refused"
    final_run: CheckRun
    attempts: list[Attempt]
    message: str = ""


def run_with_recovery(
    check: Callable[[], CheckRun],
    fix: Callable[[str, list[Attempt]], tuple[str, list[str]]],
    max_attempts: int = 3,
    on_event: Callable[[str, str], None] | None = None,
    cancelled: Callable[[], bool] = lambda: False,
) -> RecoveryOutcome:
    """Drive check -> analyse -> fix -> re-check.

    ``check()`` runs the tests and returns a real :class:`CheckRun`. ``fix(prompt, attempts)`` asks the agent to
    change the project and returns ``(strategy_description, files_changed)``; it is where approvals happen.
    """
    ctl = RecoveryController(max_attempts)

    def emit(kind: str, text: str) -> None:
        if on_event:
            on_event(kind, text)

    run = check()
    if run.passed:
        return RecoveryOutcome("passed", run, [], "checks passed on the first run")
    if not run.ran:
        return RecoveryOutcome("refused", run, [], run.refused_reason)
    while True:
        if cancelled():
            return RecoveryOutcome("unresolved", run, ctl.attempts, "cancelled by the user")
        decision = ctl.decide(run)
        emit("recovery", f"{decision.action}: {decision.reason}")
        if decision.action == "give_up":
            return RecoveryOutcome("unresolved", run, ctl.attempts, decision.reason)
        prompt = ctl.build_prompt(run)  # built BEFORE this attempt exists: it lists only earlier attempts
        attempt = ctl.start_attempt(run)
        strategy, changed = fix(prompt, list(ctl.attempts))
        attempt.strategy = strategy
        after = check()
        ctl.finish_attempt(attempt, changed, after)
        if after.passed:
            return RecoveryOutcome("recovered", after, ctl.attempts, f"fixed after {len(ctl.attempts)} attempt(s)")
        run = after
