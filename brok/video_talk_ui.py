"""Brok Video Talk window: local camera preview, status indicators, controls and privacy choices."""

from __future__ import annotations

import collections
import logging

from PySide2 import QtCore, QtGui, QtWidgets

from .config import BrokConfig
from .core import build_orchestrator
from .i18n import tr
from .videotalk.consent import ConsentManager
from .videotalk.devices import MicrophoneRecorder, QtCameraDevice
from .videotalk.session import (
    ERROR,
    LISTENING,
    SPEAKING,
    STOPPED,
    THINKING,
    SessionStatus,
    TurnResult,
    VideoTalkSession,
)

logger = logging.getLogger(__name__)


def _tr_message(text: str) -> str:
    """Translate a session message; for "<known message>: <detail>" only the known part is translated."""
    translated = tr(text)
    if translated != text or ": " not in text:
        return translated
    head, detail = text.split(": ", 1)
    return f"{tr(head)}: {detail}"


_STATE_TEXT = {
    "idle": "Idle",
    STOPPED: "Stopped",
    "starting": "Starting…",
    LISTENING: "Listening…",
    THINKING: "Thinking…",
    SPEAKING: "Speaking…",
    ERROR: "Error",
}


class VideoTalkWindow(QtWidgets.QDialog):
    # Signals carry NO Python objects: emitting Signal(object) from a worker thread can crash PySide. The worker only
    # pokes the GUI thread; the GUI thread then reads the current status / drains a thread-safe queue of results.
    state_changed = QtCore.Signal()
    turn_done = QtCore.Signal()

    def __init__(self, session: VideoTalkSession, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.session = session
        self.consent = session.consent
        self._turns: collections.deque[TurnResult] = collections.deque(maxlen=200)
        session.on_state = lambda _status: self.state_changed.emit()
        session.on_turn = self._queue_turn
        self.state_changed.connect(self._on_state)
        self.turn_done.connect(self._on_turn)
        self.setWindowTitle(tr("Video Talk"))
        self.resize(560, 640)
        lay = QtWidgets.QVBoxLayout(self)
        self.preview = QtWidgets.QLabel(tr("Camera is off"))
        self.preview.setMinimumHeight(260)
        self.preview.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self.preview)
        ind = QtWidgets.QHBoxLayout()
        self.cam_ind, self.mic_ind, self.state_ind = QtWidgets.QLabel(), QtWidgets.QLabel(), QtWidgets.QLabel()
        for w in (self.cam_ind, self.mic_ind, self.state_ind):
            ind.addWidget(w)
        lay.addLayout(ind)
        box = QtWidgets.QGroupBox(tr("Privacy — everything is off until you allow it"))
        pv = QtWidgets.QVBoxLayout(box)
        s = self.consent.settings
        self.chk_cam = self._check(pv, tr("Allow the camera (local preview)"), s.allow_camera)
        self.chk_mic = self._check(pv, tr("Allow the microphone"), s.allow_microphone)
        self.chk_frames = self._check(pv, tr("Share a camera frame with the AI provider"), s.send_frames_to_provider)
        self.chk_audio = self._check(
            pv, tr("Allow cloud speech recognition to receive recordings"), s.send_audio_to_stt
        )
        self.chk_remember = self._check(pv, tr("Remember these choices"), s.remember)
        lay.addWidget(box)
        row = QtWidgets.QHBoxLayout()
        self.start_btn = QtWidgets.QPushButton(tr("Start"))
        self.stop_btn = QtWidgets.QPushButton(tr("Stop"))
        self.mute_btn = QtWidgets.QPushButton(tr("Mute"))
        self.mute_btn.setCheckable(True)
        self.cam_btn = QtWidgets.QPushButton(tr("Camera"))
        self.cam_btn.setCheckable(True)
        self.cam_btn.setChecked(True)
        for b in (self.start_btn, self.stop_btn, self.mute_btn, self.cam_btn):
            row.addWidget(b)
        lay.addLayout(row)
        self.notes = QtWidgets.QLabel("")
        self.notes.setWordWrap(True)
        lay.addWidget(self.notes)
        self.transcript = QtWidgets.QPlainTextEdit()
        self.transcript.setReadOnly(True)
        lay.addWidget(self.transcript)
        self.start_btn.clicked.connect(self.start)
        self.stop_btn.clicked.connect(self.stop)
        self.mute_btn.toggled.connect(self.session.set_muted)
        self.cam_btn.toggled.connect(self.session.set_camera_enabled)
        self.timer = QtCore.QTimer(self)
        self.timer.timeout.connect(self._update_preview)
        self._on_state(self.session.status())

    @staticmethod
    def _check(layout: QtWidgets.QVBoxLayout, text: str, value: bool) -> QtWidgets.QCheckBox:
        c = QtWidgets.QCheckBox(text)
        c.setChecked(value)
        layout.addWidget(c)
        return c

    def _apply_privacy(self) -> None:
        s = self.consent.settings
        s.allow_camera, s.allow_microphone = self.chk_cam.isChecked(), self.chk_mic.isChecked()
        s.send_frames_to_provider, s.send_audio_to_stt = self.chk_frames.isChecked(), self.chk_audio.isChecked()
        s.remember = self.chk_remember.isChecked()
        self.consent.save()

    def start(self) -> None:
        self._apply_privacy()
        self.session.start_loop()

    def stop(self) -> None:
        self.session.stop()
        self.timer.stop()
        self.preview.clear()
        self.preview.setText(tr("Camera is off"))

    def _on_state(self, _snapshot: SessionStatus | None = None) -> None:
        # The signal can arrive late (queued from the worker thread). Always read the CURRENT status instead of the
        # snapshot that travelled with the signal, so a stale event can never overwrite a newer state.
        st = self.session.status()
        self.cam_ind.setText(("🟢 " if st.camera_on else "⚫ ") + tr("Camera"))
        self.mic_ind.setText(("🔴 " if st.mic_on and not st.muted else "⚫ ") + tr("Microphone"))
        self.state_ind.setText(tr(_STATE_TEXT.get(st.state, st.state)))
        busy = st.state in (LISTENING, THINKING, SPEAKING, "starting")
        self.start_btn.setEnabled(not busy)
        self.stop_btn.setEnabled(busy)
        lines = [_tr_message(n) for n in st.notes]
        if st.error:
            lines.insert(0, _tr_message(st.error))
        if not st.capabilities.vision:
            lines.append(tr("The current AI provider cannot analyse images: the camera is shown to you only."))
        self.notes.setText("\n".join(lines))
        if st.camera_on and not self.timer.isActive():
            self.timer.start(200)
        elif not st.camera_on:
            self.timer.stop()

    def _queue_turn(self, result: TurnResult) -> None:
        self._turns.append(result)
        self.turn_done.emit()

    def _on_turn(self) -> None:
        while self._turns:
            self._show_turn(self._turns.popleft())

    def _show_turn(self, r: TurnResult) -> None:
        if r.heard:
            self.transcript.appendPlainText(f"{tr('You')}: {r.heard}")
        if r.answer:
            self.transcript.appendPlainText(f"Brok: {r.answer}")
        if r.error:
            self.transcript.appendPlainText(f"{tr('Error')}: {_tr_message(r.error)}")
        for note in r.notes:
            self.transcript.appendPlainText("ℹ " + _tr_message(note))

    def _update_preview(self) -> None:
        data = self.session.preview_frame()
        if not data:
            return
        pm = QtGui.QPixmap()
        if pm.loadFromData(data):
            self.preview.setPixmap(pm.scaledToWidth(min(520, self.preview.width())))

    def closeEvent(self, event) -> None:  # noqa: N802
        self.stop()  # always release the camera and microphone when the window goes away
        self.session.on_state = None  # nothing may emit into a window that is going away
        self.session.on_turn = None
        super().closeEvent(event)


def build_session(cfg: BrokConfig | None = None) -> VideoTalkSession:
    from .voice.breeze_tts import build_tts
    from .voice.providers import build_stt

    cfg = cfg or BrokConfig.load()
    return VideoTalkSession(
        ConsentManager(),
        QtCameraDevice(),
        MicrophoneRecorder(),
        build_stt(cfg.voice.stt),
        build_tts(cfg.voice),
        build_orchestrator(cfg),
        cfg.voice.language or cfg.ui.language,
    )


def open_video_talk(parent: QtWidgets.QWidget | None = None) -> VideoTalkWindow:
    win = VideoTalkWindow(build_session(), parent)
    win.show()
    return win
