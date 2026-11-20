"""Breezeblue AI settings: BreezeBlue's open-source Breeze TTS 2 code, used locally (no web API)."""

from __future__ import annotations

import logging
import os
import tempfile
import wave

from PySide6 import QtCore, QtWidgets

from .config import BrokConfig
from .i18n import tr
from .voice.breeze_tts import BreezeTTS
from .voice.providers import VoiceUnavailable

logger = logging.getLogger(__name__)


class _TestJob(QtCore.QThread):
    done = QtCore.Signal(str, bool)

    def __init__(self, tts: BreezeTTS) -> None:
        super().__init__()
        self.tts = tts

    def run(self) -> None:
        fd, path = tempfile.mkstemp(prefix="brok-breeze-test-", suffix=".wav")
        os.close(fd)
        try:
            self.tts.synthesize("Hello from Brok.", path)
            with wave.open(path) as w:
                seconds = w.getnframes() / float(w.getframerate() or 1)
            self.done.emit(tr("Test passed: {seconds:.1f} s of audio").format(seconds=seconds), True)
        except VoiceUnavailable as exc:
            self.done.emit(tr("Test failed: {message}").format(message=exc), False)
        except Exception as exc:  # noqa: BLE001 - not a WAV, etc.
            self.done.emit(tr("Test failed: {message}").format(message=f"{type(exc).__name__}: {exc}"), False)
        finally:
            try:
                os.remove(path)
            except OSError:
                pass
            self.tts.close()


class BreezeblueDialog(QtWidgets.QDialog):
    def __init__(self, parent: QtWidgets.QWidget | None = None, cfg: BrokConfig | None = None) -> None:
        super().__init__(parent)
        self.cfg = cfg or BrokConfig.load()
        self._job: _TestJob | None = None
        self.setWindowTitle(tr("Breezeblue AI"))
        v = self.cfg.voice
        form = QtWidgets.QFormLayout(self)
        self.use = QtWidgets.QCheckBox(tr("Use Breeze TTS for spoken replies"))
        self.use.setChecked(v.tts == "breeze")
        self.repo = self._path_row(form, tr("Repository folder"), v.breeze_repo, folder=True)
        self.checkpoint = self._path_row(form, tr("Model checkpoint folder"), v.breeze_checkpoint, folder=True)
        self.python = self._path_row(form, tr("Python interpreter"), v.breeze_python, folder=False)
        self.ref_audio = self._path_row(form, tr("Reference audio (optional)"), v.breeze_ref_audio, folder=False)
        self.ref_text = QtWidgets.QLineEdit(v.breeze_ref_text)
        self.instruction = QtWidgets.QLineEdit(v.breeze_instruction)
        self.keep = QtWidgets.QCheckBox(tr("Keep the model loaded between replies"))
        self.keep.setChecked(v.breeze_keep_loaded)
        form.addRow(self.use)
        form.addRow(tr("Reference transcript"), self.ref_text)
        form.addRow(tr("Voice description (optional)"), self.instruction)
        form.addRow(self.keep)
        for note in (
            tr("Breeze TTS speaks English and Chinese only; other languages use the system voice."),
            tr("Model weights are licensed for research and non-commercial use only."),
        ):
            label = QtWidgets.QLabel(note)
            label.setWordWrap(True)
            form.addRow(label)
        self.status = QtWidgets.QLabel()
        self.status.setWordWrap(True)
        form.addRow(tr("Status"), self.status)
        row = QtWidgets.QHBoxLayout()
        self.test_btn = QtWidgets.QPushButton(tr("Test"))
        self.test_btn.clicked.connect(self.test_connection)
        save = QtWidgets.QPushButton(tr("Save"))
        save.clicked.connect(self.save)
        close = QtWidgets.QPushButton(tr("Close"))
        close.clicked.connect(self.close)
        for b in (self.test_btn, save, close):
            row.addWidget(b)
        form.addRow(row)
        for edit in (self.repo, self.checkpoint, self.python, self.ref_audio, self.ref_text):
            edit.textChanged.connect(lambda _t: self.refresh_status())
        self.refresh_status()

    def _path_row(self, form: QtWidgets.QFormLayout, label: str, value: str, folder: bool) -> QtWidgets.QLineEdit:
        edit = QtWidgets.QLineEdit(value)
        browse = QtWidgets.QPushButton(tr("Browse…"))

        def pick() -> None:
            start = edit.text() or os.path.expanduser("~")
            chosen = (
                QtWidgets.QFileDialog.getExistingDirectory(self, label, start)
                if folder
                else QtWidgets.QFileDialog.getOpenFileName(self, label, start)[0]
            )
            if chosen:
                edit.setText(chosen)

        browse.clicked.connect(pick)
        row = QtWidgets.QHBoxLayout()
        row.addWidget(edit)
        row.addWidget(browse)
        form.addRow(label, row)
        return edit

    # ------------------------------------------------------------------
    def provider(self) -> BreezeTTS:
        return BreezeTTS(
            self.repo.text(),
            self.checkpoint.text(),
            self.python.text(),
            self.ref_audio.text(),
            self.ref_text.text(),
            self.instruction.text(),
            self.cfg.voice.breeze_cfg_scale,
            self.keep.isChecked(),
            self.cfg.voice.breeze_fast_all,
        )

    def refresh_status(self, message: str = "") -> None:
        if message:
            self.status.setText(message)
            return
        missing = self.provider().problems()
        self.status.setText(
            tr("Needs: {items}").format(items="; ".join(missing)) if missing else tr("Ready — not tested yet")
        )

    def test_connection(self) -> None:
        if self._job is not None:
            return
        self.test_btn.setEnabled(False)
        self.status.setText(tr("Checking…"))
        self._job = _TestJob(self.provider())
        self._job.done.connect(self._tested)
        self._job.start()

    def _tested(self, message: str, _ok: bool) -> None:
        if self._job is not None:
            self._job.wait()
        self._job = None
        self.test_btn.setEnabled(True)
        self.status.setText(message)

    def save(self) -> None:
        v = self.cfg.voice
        v.tts = "breeze" if self.use.isChecked() else "system"
        v.breeze_repo, v.breeze_checkpoint = self.repo.text().strip(), self.checkpoint.text().strip()
        v.breeze_python, v.breeze_ref_audio = self.python.text().strip(), self.ref_audio.text().strip()
        v.breeze_ref_text, v.breeze_instruction = self.ref_text.text().strip(), self.instruction.text().strip()
        v.breeze_keep_loaded = self.keep.isChecked()
        try:
            self.cfg.save()
        except OSError as exc:
            self.status.setText(tr("Could not save: {exc}").format(exc=exc))
            return
        self.refresh_status(tr("Saved"))

    def closeEvent(self, event) -> None:  # noqa: N802
        if self._job is not None:
            self._job.wait(5000)
        super().closeEvent(event)


def open_breezeblue(parent: QtWidgets.QWidget | None = None) -> BreezeblueDialog:
    dlg = BreezeblueDialog(parent)
    dlg.show()
    return dlg
