"""Project-intelligence layer: approval + audit, execution tracking, verification, recovery, project memory.

These are real tests of real code paths. Commands that are executed are real subprocesses (the Python
interpreter running a tiny temp project); nothing here is a mock of the unit under test.
"""

import json
import sys
import textwrap

import pytest

from brok.agent import execution as ex
from brok.agent.audit import AuditLog
from brok.agent.permissions import GrantStore
from brok.agent.project_memory import ProjectMemory, list_projects, project_key
from brok.agent.recovery import RecoveryController, fingerprint, run_with_recovery
from brok.agent.tools import ApprovalRequest, Confirm, PermissionPolicy, Risk, ToolRegistry, ToolSpec
from brok.agent.verify import (
    CheckRun,
    classify_failures,
    detect_checks,
    parse_failures,
    relevant_tests,
    run_check,
)
from brok.memory import SensitiveContentError

# ------------------------------------------------------------------ approvals / audit


def _registry(tmp_path, approver=None, risk=Risk.MEDIUM, confirm=Confirm.CONFIGURABLE, auto=False):
    calls = []

    def func(path: str) -> str:
        calls.append(path)
        return "ok"

    reg = ToolRegistry(PermissionPolicy(auto_approve_medium=auto, approver=approver))
    reg.scope = str(tmp_path)
    reg.audit = AuditLog(tmp_path / "audit.jsonl")
    reg.grants = GrantStore(tmp_path / "perm.json")
    reg.register(ToolSpec("edit", "edit a file", {"type": "object", "properties": {}}, risk, confirm, func))
    return reg, calls


def test_denied_action_is_not_executed_and_is_audited(tmp_path):
    reg, calls = _registry(tmp_path, approver=lambda req: False)
    assert reg.execute("edit", {"path": "a.py"}).startswith("DENIED")
    assert calls == []
    events = reg.audit.tail()
    assert events[-1]["event"] == "approval" and events[-1]["decision"] == "denied"


def test_no_approver_means_deny(tmp_path):
    reg, calls = _registry(tmp_path, approver=None)
    assert reg.execute("edit", {"path": "a.py"}).startswith("DENIED")
    assert calls == []
    assert reg.audit.tail()[-1]["actor"] == "system"


@pytest.mark.parametrize("fake", [1, "yes", object(), [True]])
def test_only_an_explicit_true_counts_as_approval(tmp_path, fake):
    reg, calls = _registry(tmp_path, approver=lambda req: fake)
    assert reg.execute("edit", {"path": "a.py"}).startswith("DENIED")
    assert calls == []


def test_approver_cannot_change_what_runs(tmp_path):
    seen = {}

    def approver(req: ApprovalRequest):
        req.arguments["path"] = "EVIL.py"  # tampering with the displayed copy must not change execution
        seen["shown"] = dict(req.arguments)
        return True

    reg, calls = _registry(tmp_path, approver=approver)
    assert reg.execute("edit", {"path": "safe.py"}) == "ok"
    assert calls == ["safe.py"]


def test_approved_action_runs_and_is_audited(tmp_path):
    reg, calls = _registry(tmp_path, approver=lambda req: True)
    assert reg.execute("edit", {"path": "a.py"}) == "ok"
    kinds = [(e["event"], e.get("decision")) for e in reg.audit.tail()]
    assert ("approval", "approved") in kinds and ("executed", None) in kinds


def test_remember_grants_only_for_medium_risk(tmp_path):
    def approver(req):
        req.remember = True
        return True

    reg, calls = _registry(tmp_path, approver=approver)
    assert reg.execute("edit", {"path": "a.py"}) == "ok"
    # second call: granted by the saved rule, the approver is not consulted
    reg.policy.approver = lambda req: pytest.fail("must not ask again")
    assert reg.execute("edit", {"path": "b.py"}) == "ok"
    assert calls == ["a.py", "b.py"]
    assert reg.audit.tail()[-2]["actor"] == "policy"


def test_high_risk_is_asked_every_time_even_with_remember(tmp_path):
    asked = []

    def approver(req):
        asked.append(req.tool)
        req.remember = True
        return True

    reg, calls = _registry(tmp_path, approver=approver, risk=Risk.HIGH, confirm=Confirm.CONFIGURABLE)
    reg.execute("edit", {"path": "a.py"})
    reg.execute("edit", {"path": "b.py"})
    assert asked == ["edit", "edit"]
    assert reg.grants.list() == []


def test_required_confirmation_ignores_saved_grants(tmp_path):
    reg, calls = _registry(tmp_path, approver=lambda r: False, confirm=Confirm.REQUIRED)
    reg.grants.grant("edit", int(Risk.MEDIUM), str(tmp_path))
    assert reg.execute("edit", {"path": "a.py"}).startswith("DENIED")


def test_grants_are_per_project_and_revocable(tmp_path):
    g = GrantStore(tmp_path / "g.json")
    assert g.grant("edit", 2, "/proj/a")
    assert g.allows("edit", 2, "/proj/a") and not g.allows("edit", 2, "/proj/b")
    assert not g.grant("rm", 3, "/proj/a")  # HIGH can never be remembered
    assert g.revoke("edit", "/proj/a") == 1 and not g.allows("edit", 2, "/proj/a")


def test_audit_log_redacts_secrets(tmp_path):
    log = AuditLog(tmp_path / "a.jsonl")
    log.record("approval", summary="curl -H 'Authorization: Bearer sk-abcdefghijklmnopqrstuvwxyz0123456789'")
    text = (tmp_path / "a.jsonl").read_text()
    assert "sk-abcdefghijklmnopqrstuvwxyz0123456789" not in text


def test_audit_log_skips_corrupt_lines(tmp_path):
    p = tmp_path / "a.jsonl"
    p.write_text('{"event": "x"}\nnot json\n{"event": "y"}\n')
    assert [e["event"] for e in AuditLog(p).tail()] == ["x", "y"]


# ------------------------------------------------------------------ execution tracking


def _effect(i, name, args, state, outcome=""):
    return {"id": str(i), "call_id": str(i), "name": name, "arguments": args, "state": state, "outcome": outcome}


def test_proposed_is_not_applied():
    t = ex.ExecutionTracker()
    t.on_effect(_effect(1, "write_file", {"path": "a.py"}, "started"))
    rep = t.report()
    assert rep.modified == [] and any("a.py" in p for p in rep.proposed_only)


def test_applied_change_without_tests_is_unverified():
    t = ex.ExecutionTracker()
    t.on_effect(_effect(1, "write_file", {"path": "a.py"}, "started"))
    t.on_effect(_effect(1, "write_file", {"path": "a.py"}, "finished", "wrote a.py"))
    rep = t.report()
    assert rep.modified == ["a.py"] and rep.verification == "unverified"
    assert rep.proposed_only == []  # the started record was settled, not duplicated


def test_failed_write_is_an_error_not_a_change():
    t = ex.ExecutionTracker()
    t.on_effect(_effect(1, "write_file", {"path": "a.py"}, "finished", "ERROR: path outside project"))
    rep = t.report()
    assert rep.modified == [] and rep.errors and rep.verification == "not_applicable"


def test_denied_action_is_reported_as_denied():
    t = ex.ExecutionTracker()
    t.on_effect(_effect(1, "write_file", {"path": "a.py"}, "finished", "DENIED: the user did not approve"))
    rep = t.report()
    assert rep.modified == [] and rep.denied


def test_verification_requires_a_passing_check_after_the_last_change():
    t = ex.ExecutionTracker()
    t.on_effect(_effect(1, "write_file", {"path": "a.py"}, "finished", "ok"))
    t.record_test("pytest -q", 0, "1 passed")
    assert t.verification() == "verified"
    t.on_effect(_effect(2, "write_file", {"path": "b.py"}, "finished", "ok"))  # changed again after the test
    assert t.verification() == "unverified"
    t.record_test("pytest -q", 1, "1 failed")
    assert t.verification() == "failed"


def test_command_exit_code_is_recorded_from_output():
    t = ex.ExecutionTracker()
    t.on_effect(_effect(1, "run_command", {"command": "make"}, "finished", "exit=2\nboom"))
    rep = t.report()
    assert rep.commands == [{"command": "make", "exit_code": 2, "state": "failed"}]


def test_report_text_states_verification():
    t = ex.ExecutionTracker()
    t.on_effect(_effect(1, "create_file", {"path": "n.py"}, "finished", "created"))
    text = t.report().summary
    assert "Created (1)" in text and "Verification: unverified" in text


# ------------------------------------------------------------------ verification


def _project(tmp_path, passing=True):
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "__init__.py").write_text("")
    (tmp_path / "pkg" / "calc.py").write_text("def add(a, b):\n    return a + b\n")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "__init__.py").write_text("")
    expected = "3" if passing else "4"
    (tmp_path / "tests" / "test_calc.py").write_text(
        textwrap.dedent(
            f"""
            import unittest
            from pkg.calc import add

            class T(unittest.TestCase):
                def test_add(self):
                    self.assertEqual(add(1, 2), {expected})
            """
        )
    )
    return tmp_path


# -B: no .pyc files, so rewriting a test within the same second is never masked by a stale bytecode cache
UNITTEST = f'"{sys.executable}" -B -m unittest discover -s tests -t .'


def test_detect_checks_finds_pytest_unittest_and_npm(tmp_path):
    (tmp_path / "pytest.ini").write_text("[pytest]\n")
    (tmp_path / "package.json").write_text(json.dumps({"scripts": {"test": "jest", "build": "tsc"}}))
    cmds = {c.command: c for c in detect_checks(str(tmp_path))}
    assert "python -m pytest -q" in cmds and "npm test" in cmds and cmds["npm run build"].kind == "build"


def test_detect_checks_unittest_fallback_and_empty(tmp_path):
    assert detect_checks(str(tmp_path)) == []
    (tmp_path / "test_x.py").write_text("")
    assert detect_checks(str(tmp_path))[0].framework == "unittest"


def test_relevant_tests_maps_changed_source_to_tests(tmp_path):
    _project(tmp_path)
    assert relevant_tests(str(tmp_path), ["pkg/calc.py"]) == ["tests/test_calc.py"]
    assert relevant_tests(str(tmp_path), ["README.md"]) == []


def test_run_check_blocked_command_never_runs(tmp_path):
    run = run_check("rm -rf /", str(tmp_path), approver=lambda c, w: True)
    assert not run.ran and "blocked" in run.refused_reason


def test_run_check_without_approval_does_not_run(tmp_path):
    marker = tmp_path / "ran.txt"
    cmd = f'"{sys.executable}" -c "open(\'{marker}\', \'w\').write(\'x\')"'
    assert not run_check(cmd, str(tmp_path), approver=None).ran
    assert not run_check(cmd, str(tmp_path), approver=lambda c, w: "yes").ran  # truthy is not approval
    assert not marker.exists()


def test_run_check_executes_real_tests_and_captures_exit_code(tmp_path):
    _project(tmp_path, passing=True)
    ok = run_check(UNITTEST, str(tmp_path), approver=lambda c, w: True, framework="unittest")
    assert ok.ran and ok.exit_code == 0 and ok.passed
    _project_bad = tmp_path / "tests" / "test_calc.py"
    _project_bad.write_text(_project_bad.read_text().replace("3)", "4)"))
    bad = run_check(UNITTEST, str(tmp_path), approver=lambda c, w: True, framework="unittest")
    assert bad.ran and bad.exit_code != 0 and not bad.passed
    assert any("test_add" in f for f in bad.failures)


def test_parse_failures_for_common_runners():
    assert parse_failures("FAILED tests/test_a.py::test_x - assert 1 == 2\nERROR tests/test_b.py::test_y") == [
        "tests/test_a.py::test_x",
        "tests/test_b.py::test_y",
    ]
    assert parse_failures("FAIL: test_add (tests.test_calc.T)") == ["test_add (tests.test_calc.T)"]
    assert parse_failures("--- FAIL: TestFoo (0.00s)") == ["TestFoo"]
    assert parse_failures("all good") == []


def test_classify_failures_new_vs_preexisting_vs_unknown():
    base = CheckRun("t", "pytest", "test", 1, "", 0, failures=["a", "b"])
    after = CheckRun("t", "pytest", "test", 1, "", 0, failures=["b", "c"])
    assert classify_failures(base, after) == {"new": ["c"], "preexisting": ["b"], "unknown": []}
    assert classify_failures(None, after)["unknown"] == ["b", "c"]  # no baseline: we do not blame the change


# ------------------------------------------------------------------ recovery


def _run(output, failures=("t1",), code=1):
    return CheckRun("cmd", "pytest", "test", code, output, 0.1, failures=list(failures))


def test_fingerprint_ignores_numbers_and_paths():
    a = _run("AssertionError: 12 != 3 at /tmp/x1/file.py")
    b = _run("AssertionError: 99 != 7 at /var/y2/file.py")
    assert fingerprint(a) == fingerprint(b)
    assert fingerprint(a) != fingerprint(_run("KeyError: 'x'"))


def test_recovery_stops_at_retry_limit_and_reports_unresolved():
    seq = {"n": 0}

    def check():
        seq["n"] += 1
        return _run("Error: different " + "x" * seq["n"], failures=("t" + str(seq["n"]),))

    def fix(prompt, attempts):
        return "tweak", ["a.py"]

    out = run_with_recovery(check, fix, max_attempts=2)
    assert out.status == "unresolved" and len(out.attempts) == 2 and "limit" in out.message
    assert all(a.result == "still_failing" for a in out.attempts)


def test_recovery_refuses_blind_repeat_of_identical_failure():
    prompts = []

    def check():
        return _run("AssertionError: same")

    def fix(prompt, attempts):
        prompts.append(prompt)
        return "nothing useful", []

    out = run_with_recovery(check, fix, max_attempts=5)
    assert out.status == "unresolved"
    assert out.attempts[0].result == "no_change"
    assert len(prompts) == 1  # the same failure came back, so the loop did not just retry again


def test_recovery_success_is_reported_as_recovered():
    state = {"fixed": False}

    def check():
        return _run("", failures=(), code=0) if state["fixed"] else _run("AssertionError: x")

    def fix(prompt, attempts):
        assert "FAILED" in prompt and "AssertionError" in prompt
        state["fixed"] = True
        return "correct the operator", ["calc.py"]

    out = run_with_recovery(check, fix)
    assert out.status == "recovered" and out.attempts[0].result == "fixed"


def test_recovery_prompt_lists_previous_attempts():
    ctl = RecoveryController(3)
    r = _run("AssertionError: x")
    a = ctl.start_attempt(r, "swap operands")
    ctl.finish_attempt(a, ["calc.py"], r)
    p = ctl.build_prompt(r)
    assert "do NOT repeat" in p and "swap operands" in p and "still_failing" in p


def test_recovery_does_not_start_when_the_check_was_refused():
    refused = CheckRun("cmd", "pytest", "test", -1, "", 0, ran=False, refused_reason="the user did not approve")
    out = run_with_recovery(lambda: refused, lambda p, a: ("x", []))
    assert out.status == "refused" and out.attempts == []


def test_recovery_honours_cancellation():
    out = run_with_recovery(lambda: _run("Error"), lambda p, a: ("x", ["f"]), cancelled=lambda: True)
    assert out.status == "unresolved" and "cancelled" in out.message


# ------------------------------------------------------------------ project memory


def test_project_memories_are_isolated(tmp_path):
    a, b = tmp_path / "A", tmp_path / "B"
    a.mkdir(), b.mkdir()
    base = tmp_path / "mem"
    ma, mb = ProjectMemory(str(a), base), ProjectMemory(str(b), base)
    ma.add("decision", "Use SQLite", "We use SQLite for storage", reason="no server needed")
    assert mb.list() == [] and mb.search("SQLite") == []
    assert len(ProjectMemory(str(a), base).list()) == 1  # persisted
    assert project_key(str(a)) != project_key(str(b))
    assert sorted(p["count"] for p in list_projects(base)) == [1]


def test_memory_refuses_secrets(tmp_path):
    m = ProjectMemory(str(tmp_path), tmp_path / "mem")
    with pytest.raises(SensitiveContentError):
        m.add("note", "key", "api key is sk-abcdefghijklmnopqrstuvwxyz0123456789")
    assert m.list() == []


def test_update_and_correct_keep_history(tmp_path):
    m = ProjectMemory(str(tmp_path), tmp_path / "mem")
    e = m.add("constraint", "Python version", "Must support Python 3.8", reason="WIN7 branch")
    m.update(e["id"], text="Must support Python 3.8 to 3.10")
    c = m.correct(e["id"], "Must support Python 3.8 only on WIN7", why="was too broad")
    assert c["status"] == "corrected" and len(c["history"]) == 2
    assert c["history"][-1]["marked_inaccurate"] is True


def test_search_is_relevance_ranked_and_budgeted(tmp_path):
    m = ProjectMemory(str(tmp_path), tmp_path / "mem")
    m.add("library", "requests vs httpx", "We chose httpx for async support", reason="needs async")
    m.add("failed_approach", "pickle cache", "Pickle caching broke on Windows paths")
    m.add("note", "Unrelated", "The office coffee machine is on floor 2")
    hits = m.search("why httpx async")
    assert hits[0]["title"] == "requests vs httpx"
    ctx = m.context_for("pickle cache windows", limit_chars=400)
    assert "pickle" in ctx.lower() and "coffee" not in ctx
    assert m.context_for("completely different topic xyz") == ""


def test_superseded_decisions_are_kept_but_ranked_lower(tmp_path):
    m = ProjectMemory(str(tmp_path), tmp_path / "mem")
    old = m.add("decision", "database choice", "Use MySQL database")
    new = m.add("decision", "database choice", "Use SQLite database")
    m.supersede(old["id"], new["id"])
    assert m.search("database")[0]["id"] == new["id"]
    assert m.get(old["id"])["status"] == "superseded"
    assert [e["id"] for e in m.list(include_superseded=False)] == [new["id"]]


def test_remove_and_clear(tmp_path):
    m = ProjectMemory(str(tmp_path), tmp_path / "mem")
    e = m.add("note", "n", "text")
    assert m.remove(e["id"]) and not m.remove(e["id"])
    m.add("note", "n2", "t2")
    assert m.clear() == 1 and m.list() == []


def test_unknown_kind_is_rejected(tmp_path):
    with pytest.raises(ValueError):
        ProjectMemory(str(tmp_path), tmp_path / "mem").add("gossip", "t", "x")
