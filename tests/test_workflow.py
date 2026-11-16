"""End-to-end CodingWorkflow tests with a scripted agent that really edits a temp project.

The "agent" is the only fake: it applies file edits and reports effects exactly like AgentLoop does. Everything
downstream (tracking, approval of check commands, real test execution, recovery, memory) is the real code.
"""

import sys
import textwrap

from brok.agent.execution import ExecutionTracker
from brok.agent.loop import AgentResult
from brok.agent.project_memory import ProjectMemory
from brok.agent.workflow import CodingWorkflow, WorkflowSettings

PY = sys.executable


def make_project(root, bug=True):
    (root / "pkg").mkdir()
    (root / "pkg" / "__init__.py").write_text("")
    (root / "pkg" / "calc.py").write_text(
        "def add(a, b):\n    return a - b\n" if bug else "def add(a, b):\n    return a + b\n"
    )
    (root / "tests").mkdir()
    (root / "tests" / "__init__.py").write_text("")
    (root / "tests" / "test_calc.py").write_text(
        textwrap.dedent(
            """
            import unittest
            from pkg.calc import add

            class T(unittest.TestCase):
                def test_add(self):
                    self.assertEqual(add(1, 2), 3)
            """
        )
    )


class ScriptedAgent:
    """Each run() pops one step: (relative file, new content or None, status)."""

    def __init__(self, root, steps):
        self.root, self.steps, self.prompts, self.cancelled = root, list(steps), [], False

    def cancel(self):
        self.cancelled = True

    def run(self, task, history=None, language="", images=None):
        self.prompts.append(task)
        rel, content, status = self.steps.pop(0)
        effects = []
        if rel and content is not None:
            (self.root / rel).write_text(content)
            effects = [
                {
                    "id": "r:" + str(len(self.prompts)),
                    "call_id": "c",
                    "name": "write_file",
                    "arguments": {"path": rel},
                    "state": "finished",
                    "outcome": "wrote " + rel,
                }
            ]
        return AgentResult(status, "agent says done", effects=effects)


FIXED = "def add(a, b):\n    return a + b\n"
STILL_WRONG = "def add(a, b):\n    return a * b\n"


def build(tmp_path, steps, approve=True, settings=None, memory=True):
    make_project(tmp_path)
    agent = ScriptedAgent(tmp_path, steps)
    tracker = ExecutionTracker()
    mem = ProjectMemory(str(tmp_path), tmp_path.parent / (tmp_path.name + "_mem")) if memory else None
    wf = CodingWorkflow(
        str(tmp_path), agent, tracker, mem, (lambda c, w: True) if approve else None, settings or WorkflowSettings()
    )
    return wf, agent, tracker, mem


def test_fix_that_passes_is_verified(tmp_path):
    wf, agent, tracker, _ = build(tmp_path, [("pkg/calc.py", FIXED, "done")])
    res = wf.run("fix add")
    assert res.status == "done"
    assert res.report.modified == ["pkg/calc.py"] and res.report.verification == "verified"
    assert res.checks and res.checks[0].passed and "unittest" in res.checks[0].command and len(res.checks) == 1


def test_unapproved_checks_leave_changes_unverified(tmp_path):
    wf, *_ = build(tmp_path, [("pkg/calc.py", FIXED, "done")], approve=False)
    res = wf.run("fix add")
    assert res.status == "refused" and res.report.verification == "unverified"
    assert "could not be verified" in res.text


def test_recovery_fixes_on_second_attempt(tmp_path):
    wf, agent, tracker, _ = build(tmp_path, [("pkg/calc.py", STILL_WRONG, "done"), ("pkg/calc.py", FIXED, "done")])
    res = wf.run("fix add")
    assert res.status == "done" and res.recovery.status == "recovered"
    assert res.report.verification == "verified" and len(res.recovery.attempts) == 1
    assert "FAILED" in agent.prompts[1] and "do NOT" not in agent.prompts[1]  # first recovery: nothing to repeat yet


def test_unresolved_failure_is_reported_honestly_and_remembered(tmp_path):
    steps = [("pkg/calc.py", STILL_WRONG, "done")] + [
        ("pkg/calc.py", "def add(a, b):\n    return a ** b\n", "done"),
        ("pkg/calc.py", "def add(a, b):\n    return a // b\n", "done"),
    ]
    wf, agent, tracker, mem = build(tmp_path, steps, settings=WorkflowSettings(max_recovery_attempts=2))
    res = wf.run("fix add")
    assert res.status == "unresolved" and res.report.verification == "failed"
    assert len(res.recovery.attempts) == 2 and "limit" in res.recovery.message
    assert res.memories_added and all(e["kind"] == "failed_approach" for e in mem.list())
    assert "unresolved" in res.text.lower()


def test_agent_that_changes_nothing_ends_without_checks(tmp_path):
    wf, agent, tracker, _ = build(tmp_path, [(None, None, "done")])
    res = wf.run("explain the project")
    assert res.status == "done" and res.checks == [] and res.report.verification == "not_applicable"


def test_non_done_agent_status_is_not_reported_as_success(tmp_path):
    wf, *_ = build(tmp_path, [("pkg/calc.py", FIXED, "cancelled")])
    res = wf.run("fix add")
    assert res.status == "agent_cancelled" and res.checks == []


def test_project_without_checks_cannot_be_verified(tmp_path):
    (tmp_path / "a.txt").write_text("x")
    agent = ScriptedAgent(tmp_path, [("a.txt", "y", "done")])
    wf = CodingWorkflow(str(tmp_path), agent, ExecutionTracker(), None, lambda c, w: True)
    res = wf.run("edit")
    assert res.status == "no_checks" and res.report.verification == "unverified"


def test_baseline_separates_preexisting_failures(tmp_path):
    wf, agent, tracker, _ = build(
        tmp_path,
        [("pkg/calc.py", STILL_WRONG, "done")] * 3,
        settings=WorkflowSettings(run_baseline=True, max_recovery_attempts=1),
    )
    res = wf.run("fix add")
    # the same test failed before the agent touched anything, so it is NOT blamed on the latest change
    assert res.preexisting_failures and not res.new_failures


def test_context_contains_only_relevant_memories(tmp_path):
    wf, agent, tracker, mem = build(tmp_path, [(None, None, "done")])
    mem.add("constraint", "add function", "add() must keep integer semantics", reason="API contract")
    mem.add("note", "lunch", "team lunch is on friday")
    ctx = wf.build_context("change the add function")
    assert "integer semantics" in ctx and "lunch" not in ctx


def test_user_confirmed_decision_is_stored_as_approved(tmp_path):
    wf, agent, tracker, mem = build(tmp_path, [(None, None, "done")])
    e = wf.remember_decision("decision", "Use unittest", "Tests run through unittest", "single entry point")
    assert e["approved"] is True and mem.get(e["id"])["title"] == "Use unittest"


def test_cancel_propagates_to_agent(tmp_path):
    wf, agent, tracker, _ = build(tmp_path, [(None, None, "done")])
    wf.cancel()
    assert agent.cancelled
