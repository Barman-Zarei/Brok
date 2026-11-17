"""Breezeblue AI settings: endpoint, model, protocol, key, connection test and honest status."""

from __future__ import annotations

import logging

from PySide2 import QtCore, QtWidgets

from . import secret_store
from .ai.providers.breezeblue import CONFIGURED, CONNECTED, ERROR, BreezeblueProvider
from .ai.transport import ProviderError
from .config import BrokConfig
from .i18n import tr

logger = logging.getLogger(__name__)

PROTOCOLS = [("", "—"), ("openai-compatible", "OpenAI-compatible")]


class _TestJob(QtCore.QThread):
    done = QtCore.Signal(str, bool)

    def __init__(self, provider: BreezeblueProvider) -> None:
        super().__init__()
        self.provider = provider

    def run(self) -> None:
        try:
            self.done.emit(self.provider.test_connection(), True)
        except ProviderError as exc:
            self.done.emit(str(exc), False)
        except Exception as exc:  # noqa: BLE001
            self.done.emit(f"{type(exc).__name__}: {exc}", False)


class BreezeblueDialog(QtWidgets.QDialog):
    def __init__(self, parent: QtWidgets.QWidget | None = None, cfg: BrokConfig | None = None) -> None:
        super().__init__(parent)
        self.cfg = cfg or BrokConfig.load()
        self._job: _TestJob | None = None
        self.setWindowTitle(tr("Breezeblue AI"))
        a = self.cfg.ai
        form = QtWidgets.QFormLayout(self)
        self.base_url = QtWidgets.QLineEdit(a.breezeblue_base_url)
        self.base_url.setPlaceholderText(tr("From the official Breezeblue API documentation"))
        self.model = QtWidgets.QLineEdit(a.breezeblue_model)
        self.protocol = QtWidgets.QComboBox()
        for value, label in PROTOCOLS:
            self.protocol.addItem(label, value)
        self.protocol.setCurrentIndex(
            max(
                0,
                [v for v, _ in PROTOCOLS].index(a.breezeblue_protocol)
                if a.breezeblue_protocol in [v for v, _ in PROTOCOLS]
                else 0,
            )
        )
        self.key = QtWidgets.QLineEdit()
        self.key.setEchoMode(QtWidgets.QLineEdit.EchoMode.Password)
        self.key.setPlaceholderText(tr("leave empty to use ${env}").replace("${env}", "BREEZEBLUE_API_KEY"))
        self.use_keyring = QtWidgets.QCheckBox(tr("Remember key in the operating system keyring"))
        self.use_keyring.setEnabled(secret_store.keyring_available())
        if not secret_store.keyring_available():
            self.use_keyring.setToolTip(tr("Install brok[secure] and configure an OS keyring to enable this."))
        self.status = QtWidgets.QLabel()
        self.status.setWordWrap(True)
        form.addRow(tr("Base URL"), self.base_url)
        form.addRow(tr("Model"), self.model)
        form.addRow(tr("Protocol"), self.protocol)
        form.addRow(tr("API key"), self.key)
        form.addRow("", self.use_keyring)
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
        self.refresh_status()

    # ------------------------------------------------------------------
    def provider(self) -> BreezeblueProvider:
        typed = self.key.text().strip()
        return BreezeblueProvider(
            self.model.text().strip(),
            self.base_url.text().strip(),
            self.protocol.currentData() or "",
            key_resolver=(lambda: typed) if typed else (lambda: secret_store.get_secret("breezeblue_api_key")),
            retries=self.cfg.ai.breezeblue_retries,
        )

    def refresh_status(self, override: str = "") -> None:
        st = self.provider().status()
        label = {
            "not_configured": tr("Not configured"),
            CONFIGURED: tr("Configured — connection not tested"),
            CONNECTED: tr("Connected"),
            ERROR: tr("Error"),
        }[st.state]
        self.status.setText(label + (("\n" + (override or st.detail)) if (override or st.detail) else ""))

    def test_connection(self) -> None:
        if self._job is not None:
            return
        self.test_btn.setEnabled(False)
        self.status.setText(tr("Checking…"))
        self._job = _TestJob(self.provider())
        self._job.done.connect(self._tested)
        self._job.start()

    def _tested(self, message: str, ok: bool) -> None:
        if self._job is not None:
            self._job.wait()
        self._job = None
        self.test_btn.setEnabled(True)
        if ok:
            self.status.setText(tr("Connected") + "\n" + message)
        else:
            self.status.setText(tr("Error") + "\n" + message)

    def save(self) -> None:
        a = self.cfg.ai
        a.breezeblue_base_url = self.base_url.text().strip()
        a.breezeblue_model = self.model.text().strip()
        a.breezeblue_protocol = self.protocol.currentData() or ""
        try:
            self.cfg.save()
        except OSError as exc:
            self.status.setText(tr("Could not save: {exc}").format(exc=exc))
            return
        typed = self.key.text().strip()
        if typed and self.use_keyring.isChecked() and not secret_store.set_secret("breezeblue_api_key", typed):
            self.status.setText(tr("The keyring could not save the key. Generation will continue."))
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
