"""Headless tests of the three new windows (Project Intelligence, Breezeblue, Video Talk): real widgets, real
module calls underneath; only hardware/network are doubles."""

import sys
import time

import pytest
from fake_breeze_repo import make_repo
from PySide6 import QtCore
from test_videotalk import FakeCamera, FakeMic, FakeOrch, FakeSTT, FakeTTS, consent

from brok import i18n, pi_ui
from brok.agent.audit import AuditLog
from brok.agent.permissions import GrantStore
from brok.breezeblue_ui import BreezeblueDialog
from brok.config import BrokConfig
from brok.video_talk_ui import VideoTalkWindow
from brok.videotalk.session import VideoTalkSession


def pump(app, cond, timeout=3.0):
    end = time.time() + timeout
    while not cond() and time.time() < end:
        app.processEvents()
        time.sleep(0.01)
    app.processEvents()
    return cond()


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    """Keep audit/permissions/memory files out of the real config dir."""
    monkeypatch.setattr(pi_ui, "get_audit_log", lambda: AuditLog(tmp_path / "audit.jsonl"))
    monkeypatch.setattr(pi_ui, "GrantStore", lambda: GrantStore(tmp_path / "perm.json"))
    real = pi_ui.ProjectMemory
    monkeypatch.setattr(pi_ui, "ProjectMemory", lambda root: real(root, tmp_path / "mem"))
    return tmp_path


def project(tmp_path):
    p = tmp_path / "proj"
    p.mkdir()
    (p / "app.py").write_text("print('hi')\n")
    (p / "test_app.py").write_text("def test_x():\n    assert True\n")
    return str(p)


def test_project_intelligence_window_has_all_tabs_and_real_content(qapp, isolated):
    dlg = pi_ui.ProjectIntelligenceDialog(project(isolated), "REPORT TEXT")
    assert dlg.tabs.count() == 5
    assert "Python" in dlg.overview.toPlainText()
    assert dlg.execution.toPlainText() == "REPORT TEXT"
    assert dlg.checks and dlg.check_list.count() >= 1
    dlg.close()


def test_memory_tab_add_update_correct_remove_and_secret_refusal(qapp, isolated):
    dlg = pi_ui.ProjectIntelligenceDialog(project(isolated))
    dlg.mem_title.setText("Use httpx")
    dlg.mem_text.setPlainText("We use httpx for async")
    dlg.mem_reason.setText("needs async")
    dlg.mem_add()
    assert dlg.mem_list.count() == 1 and dlg.memory.list()[0]["approved"] is True
    dlg.mem_list.setCurrentRow(0)
    dlg.mem_text.setPlainText("We use httpx 0.27")
    dlg.mem_update()
    dlg.mem_correct()
    e = dlg.memory.list()[0]
    assert e["text"] == "We use httpx 0.27" and e["status"] == "corrected" and len(e["history"]) == 2
    dlg.mem_title.setText("key")
    dlg.mem_text.setPlainText("token sk-abcdefghijklmnopqrstuvwxyz0123456789")
    dlg.mem_add()
    assert "secret" in dlg.mem_status.text() and len(dlg.memory.list()) == 1
    dlg.mem_search.setText("httpx")
    assert dlg.mem_list.count() == 1
    dlg.mem_search.setText("")
    dlg.mem_list.setCurrentRow(0)
    dlg.mem_remove()
    assert dlg.memory.list() == []
    dlg.close()


def test_memory_is_separate_per_project(qapp, isolated):
    a = pi_ui.ProjectIntelligenceDialog(project(isolated))
    other = isolated / "other"
    other.mkdir()
    b = pi_ui.ProjectIntelligenceDialog(str(other))
    a.mem_title.setText("only A")
    a.mem_text.setPlainText("belongs to project A")
    a.mem_add()
    assert a.mem_list.count() == 1 and b.mem_list.count() == 0
    a.close()
    b.close()


def test_approvals_tab_shows_audit_and_revokes_grants(qapp, isolated):
    AuditLog(isolated / "audit.jsonl").record("approval", tool="edit", risk="MEDIUM", decision="approved", actor="user")
    GrantStore(isolated / "perm.json").grant("edit", 2, "/p")
    dlg = pi_ui.ProjectIntelligenceDialog(project(isolated))
    assert dlg.audit_table.rowCount() == 1 and dlg.audit_table.item(0, 2).text() == "edit"
    assert dlg.grant_list.count() == 1
    dlg.grant_list.setCurrentRow(0)
    dlg.revoke_selected()
    assert dlg.grant_list.count() == 0 and GrantStore(isolated / "perm.json").list() == []
    dlg.close()


# ------------------------------------------------------------------ Breezeblue (Breeze TTS)


@pytest.fixture
def breeze(tmp_path, monkeypatch):
    from brok.voice import breeze_tts

    repo = make_repo(tmp_path)
    state = tmp_path / "state"
    state.mkdir()
    monkeypatch.setenv("FAKE_STATE", str(state))
    monkeypatch.setattr(breeze_tts.platform, "system", lambda: "Linux")
    real = breeze_tts.shutil.which
    monkeypatch.setattr(breeze_tts.shutil, "which", lambda n: "/usr/bin/nvidia-smi" if n == "nvidia-smi" else real(n))
    return repo, tmp_path / "checkpoint"


def test_breezeblue_dialog_lists_what_is_missing(qapp):
    dlg = BreezeblueDialog(cfg=BrokConfig())
    assert dlg.status.text().startswith("Needs:") and "repository" in dlg.status.text()
    assert dlg.use.isChecked() is False  # nothing is switched on by default
    dlg.close()


def test_breezeblue_dialog_reports_ready_once_folders_are_set(qapp, breeze):
    repo, ckpt = breeze
    dlg = BreezeblueDialog(cfg=BrokConfig())
    dlg.repo.setText(str(repo))
    dlg.checkpoint.setText(str(ckpt))
    dlg.python.setText(sys.executable)
    assert "Ready" in dlg.status.text()
    dlg.close()


def test_breezeblue_test_button_really_synthesises(qapp, breeze):
    repo, ckpt = breeze
    dlg = BreezeblueDialog(cfg=BrokConfig())
    dlg.repo.setText(str(repo))
    dlg.checkpoint.setText(str(ckpt))
    dlg.python.setText(sys.executable)
    dlg.keep.setChecked(False)
    dlg.test_connection()
    assert pump(qapp, lambda: dlg._job is None, timeout=30)
    assert dlg.status.text().startswith("Test passed"), dlg.status.text()
    dlg.close()


def test_breezeblue_test_failure_shows_the_real_reason(qapp, breeze):
    repo, ckpt = breeze
    dlg = BreezeblueDialog(cfg=BrokConfig())
    dlg.repo.setText(str(repo))
    dlg.checkpoint.setText(str(ckpt))
    dlg.python.setText(sys.executable)
    dlg.keep.setChecked(False)
    (repo / "infer.py").write_text("import sys\nsys.stderr.write('CUDA out of memory\\n')\nsys.exit(1)\n")
    dlg.test_connection()
    assert pump(qapp, lambda: dlg._job is None, timeout=30)
    assert "Test failed" in dlg.status.text() and "CUDA out of memory" in dlg.status.text()
    dlg.close()


def test_breezeblue_save_writes_voice_config(qapp, breeze):
    repo, ckpt = breeze
    saved = {}
    cfg = BrokConfig()
    cfg.save = lambda *a, **k: saved.setdefault("cfg", cfg)  # type: ignore[method-assign]
    dlg = BreezeblueDialog(cfg=cfg)
    dlg.use.setChecked(True)
    dlg.repo.setText(str(repo))
    dlg.checkpoint.setText(str(ckpt))
    dlg.instruction.setText("a calm voice")
    dlg.keep.setChecked(False)
    dlg.save()
    v = saved["cfg"].voice
    assert (v.tts, v.breeze_repo, v.breeze_checkpoint, v.breeze_instruction, v.breeze_keep_loaded) == (
        "breeze",
        str(repo),
        str(ckpt),
        "a calm voice",
        False,
    )
    dlg.close()


# ------------------------------------------------------------------ Video Talk


def make_vt(c=None, **kw):
    s = VideoTalkSession(c or consent(), FakeCamera(), FakeMic(), FakeSTT(), FakeTTS(), kw.get("orch") or FakeOrch())
    return s, VideoTalkWindow(s)


def test_video_talk_window_start_stop_and_indicators(qapp, tmp_path):
    s, w = make_vt(consent(allow_microphone=True, allow_camera=True))
    s.consent.path = tmp_path / "p.json"
    w.chk_cam.setChecked(True)
    w.chk_mic.setChecked(True)
    w.start()
    assert pump(qapp, lambda: "🟢" in w.cam_ind.text())
    assert "🔴" in w.mic_ind.text() and not w.start_btn.isEnabled() and w.stop_btn.isEnabled()
    w.stop()
    assert pump(qapp, lambda: "⚫" in w.cam_ind.text())
    assert s.camera.closed >= 1 and s.mic.closed >= 1
    w.close()


def test_video_talk_start_without_permission_shows_error_and_opens_nothing(qapp, tmp_path):
    s, w = make_vt(consent())  # everything off
    s.consent.path = tmp_path / "p.json"
    w.start()
    assert pump(qapp, lambda: "permission" in w.notes.text())
    assert s.camera.opened == 0
    w.close()


def test_video_talk_checkboxes_drive_consent_and_remember(qapp, tmp_path):
    s, w = make_vt(consent())
    s.consent.path = tmp_path / "p.json"
    for box in (w.chk_cam, w.chk_mic, w.chk_frames, w.chk_remember):
        box.setChecked(True)
    w._apply_privacy()
    st = s.consent.settings
    assert st.allow_camera and st.allow_microphone and st.send_frames_to_provider and st.remember
    assert (tmp_path / "p.json").exists()
    w.chk_remember.setChecked(False)
    w._apply_privacy()
    assert not (tmp_path / "p.json").exists()
    w.close()


def test_video_talk_transcript_and_close_releases_devices(qapp, tmp_path):
    s, w = make_vt(consent(allow_microphone=True))
    s.consent.path = tmp_path / "p.json"
    w.chk_mic.setChecked(True)
    w.start()
    assert pump(qapp, lambda: "Brok:" in w.transcript.toPlainText())
    assert "You: hello" in w.transcript.toPlainText()
    w.close()
    assert s.mic.closed >= 1


def test_new_windows_follow_layout_direction(qapp, isolated, tmp_path):
    try:
        i18n.set_language("fa", tmp_path / "c.ini")
        s, w = make_vt(consent())
        d = BreezeblueDialog(cfg=BrokConfig())
        assert w.layoutDirection() == QtCore.Qt.RightToLeft and d.layoutDirection() == QtCore.Qt.RightToLeft
        assert w.start_btn.text() == i18n.tr("Start") and w.start_btn.text() != "Start"
        i18n.set_language("fr", tmp_path / "c.ini")
        s2, w2 = make_vt(consent())
        assert w2.layoutDirection() == QtCore.Qt.LeftToRight and w2.start_btn.text() == "Démarrer"
        for win in (w, d, w2):
            win.close()
    finally:
        i18n.set_language("en", tmp_path / "c.ini")


def test_window_titles_are_localised(qapp, isolated, tmp_path):
    try:
        i18n.set_language("ja", tmp_path / "c.ini")
        d = pi_ui.ProjectIntelligenceDialog(project(isolated))
        assert d.windowTitle().startswith("プロジェクトインテリジェンス")
        assert d.tabs.tabText(0) == i18n.tr("Project") and d.tabs.tabText(3) == "プロジェクトメモリ"
        d.close()
    finally:
        i18n.set_language("en", tmp_path / "c.ini")
