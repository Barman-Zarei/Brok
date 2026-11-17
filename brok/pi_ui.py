"""Project Intelligence window: project overview, execution history, approvals/audit, project memory, checks.

Every control here is wired to the real modules (``brok.agent.*``); nothing is decorative.
"""

from __future__ import annotations

import logging
import time
from pathlib import Path

from PySide2 import QtCore, QtWidgets

from .agent.audit import get_audit_log
from .agent.index import ProjectIndex
from .agent.permissions import GrantStore
from .agent.project import detect_project
from .agent.project_memory import KINDS, ProjectMemory
from .agent.verify import detect_checks, run_check
from .i18n import tr
from .memory import SensitiveContentError

logger = logging.getLogger(__name__)


class _CheckJob(QtCore.QThread):
    done = QtCore.Signal(str)

    def __init__(self, command: str, framework: str, kind: str, root: str) -> None:
        super().__init__()
        self.command, self.framework, self.kind, self.root = command, framework, kind, root

    def run(self) -> None:
        # approval was already given in the GUI thread (exact command shown); never run unapproved here
        res = run_check(self.command, self.root, lambda c, w: True, self.framework, self.kind)
        head = f"$ {self.command}\nexit code: {res.exit_code}  ({res.duration:.1f}s)\n"
        extra = ("\nfailing: " + ", ".join(res.failures)) if res.failures else ""
        self.done.emit(head + res.output[-6000:] + extra)


class ProjectIntelligenceDialog(QtWidgets.QDialog):
    def __init__(self, root: str, report_text: str = "", parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.root = root
        self.memory = ProjectMemory(root)
        self.grants = GrantStore()
        self.audit = get_audit_log()
        self._job: _CheckJob | None = None
        self.setWindowTitle(tr("Project Intelligence") + " — " + Path(root).name)
        self.resize(900, 620)
        lay = QtWidgets.QVBoxLayout(self)
        self.tabs = QtWidgets.QTabWidget()
        lay.addWidget(self.tabs)
        self._build_overview()
        self._build_execution(report_text)
        self._build_approvals()
        self._build_memory()
        self._build_checks()

    # ------------------------------------------------------------ overview
    def _build_overview(self) -> None:
        w = QtWidgets.QWidget()
        v = QtWidgets.QVBoxLayout(w)
        self.overview = QtWidgets.QPlainTextEdit()
        self.overview.setReadOnly(True)
        btn = QtWidgets.QPushButton(tr("Refresh"))
        btn.clicked.connect(self.refresh_overview)
        v.addWidget(self.overview)
        v.addWidget(btn)
        self.tabs.addTab(w, tr("Project"))
        self.refresh_overview()

    def refresh_overview(self) -> None:
        info = detect_project(self.root)
        lines = [self.root]
        for label, vals in (
            (tr("Languages"), info.languages),
            (tr("Frameworks"), info.frameworks),
            (tr("Dependency files"), info.config_files),
            (tr("Entry points"), info.entry_points),
        ):
            if vals:
                lines.append(f"{label}: {', '.join(vals)}")
        if info.test_command:
            lines.append(f"{tr('Test command')}: {info.test_command}")
        lines.append("")
        lines.append(ProjectIndex(self.root).build().summary())
        self.overview.setPlainText("\n".join(lines))

    # ------------------------------------------------------------ execution history
    def _build_execution(self, report_text: str) -> None:
        self.execution = QtWidgets.QPlainTextEdit(report_text or tr("No task has been run yet."))
        self.execution.setReadOnly(True)
        self.tabs.addTab(self.execution, tr("Execution history"))

    def set_report(self, text: str) -> None:
        self.execution.setPlainText(text or tr("No task has been run yet."))

    # ------------------------------------------------------------ approvals
    def _build_approvals(self) -> None:
        w = QtWidgets.QWidget()
        v = QtWidgets.QVBoxLayout(w)
        self.audit_table = QtWidgets.QTableWidget(0, 6)
        self.audit_table.setHorizontalHeaderLabels(
            [tr("Time"), tr("Event"), tr("Tool"), tr("Risk"), tr("Decision"), tr("Decided by")]
        )
        self.audit_table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.audit_table.horizontalHeader().setStretchLastSection(True)
        v.addWidget(QtWidgets.QLabel(tr("Audit log (most recent first)")))
        v.addWidget(self.audit_table)
        v.addWidget(QtWidgets.QLabel(tr("Saved permissions (medium-risk actions only)")))
        self.grant_list = QtWidgets.QListWidget()
        v.addWidget(self.grant_list)
        row = QtWidgets.QHBoxLayout()
        for label, slot in (
            (tr("Refresh"), self.refresh_approvals),
            (tr("Revoke selected"), self.revoke_selected),
            (tr("Revoke all"), self.revoke_all),
        ):
            b = QtWidgets.QPushButton(label)
            b.clicked.connect(slot)
            row.addWidget(b)
        v.addLayout(row)
        self.tabs.addTab(w, tr("Approvals"))
        self.refresh_approvals()

    def refresh_approvals(self) -> None:
        events = list(reversed(self.audit.tail(300)))
        self.audit_table.setRowCount(len(events))
        for r, e in enumerate(events):
            when = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(e.get("ts", 0)))
            vals = [
                when,
                e.get("event", ""),
                e.get("tool", ""),
                e.get("risk", ""),
                e.get("decision", ""),
                e.get("actor", ""),
            ]
            for c, val in enumerate(vals):
                self.audit_table.setItem(r, c, QtWidgets.QTableWidgetItem(str(val)))
        self.grant_list.clear()
        for g in self.grants.list():
            item = QtWidgets.QListWidgetItem(f"{g['tool']}  ·  {g['scope']}")
            item.setData(QtCore.Qt.ItemDataRole.UserRole, (g["tool"], g["scope"]))
            self.grant_list.addItem(item)

    def revoke_selected(self) -> None:
        for item in self.grant_list.selectedItems():
            tool, scope = item.data(QtCore.Qt.ItemDataRole.UserRole)
            self.grants.revoke(tool, scope)
        self.refresh_approvals()

    def revoke_all(self) -> None:
        self.grants.clear()
        self.refresh_approvals()

    # ------------------------------------------------------------ project memory
    def _build_memory(self) -> None:
        w = QtWidgets.QWidget()
        v = QtWidgets.QVBoxLayout(w)
        top = QtWidgets.QHBoxLayout()
        self.mem_search = QtWidgets.QLineEdit()
        self.mem_search.setPlaceholderText(tr("Search memories…"))
        self.mem_search.textChanged.connect(self.refresh_memory)
        top.addWidget(self.mem_search)
        v.addLayout(top)
        self.mem_list = QtWidgets.QListWidget()
        self.mem_list.currentItemChanged.connect(self._mem_selected)
        v.addWidget(self.mem_list)
        form = QtWidgets.QFormLayout()
        self.mem_kind = QtWidgets.QComboBox()
        self.mem_kind.addItems(list(KINDS))
        self.mem_title = QtWidgets.QLineEdit()
        self.mem_text = QtWidgets.QPlainTextEdit()
        self.mem_text.setFixedHeight(70)
        self.mem_reason = QtWidgets.QLineEdit()
        form.addRow(tr("Type"), self.mem_kind)
        form.addRow(tr("Title"), self.mem_title)
        form.addRow(tr("Memory"), self.mem_text)
        form.addRow(tr("Why"), self.mem_reason)
        v.addLayout(form)
        self.mem_status = QtWidgets.QLabel("")
        v.addWidget(self.mem_status)
        row = QtWidgets.QHBoxLayout()
        for label, slot in (
            (tr("Add"), self.mem_add),
            (tr("Update selected"), self.mem_update),
            (tr("Mark as incorrect"), self.mem_correct),
            (tr("Remove selected"), self.mem_remove),
        ):
            b = QtWidgets.QPushButton(label)
            b.clicked.connect(slot)
            row.addWidget(b)
        v.addLayout(row)
        self.tabs.addTab(w, tr("Project memory"))
        self.refresh_memory()

    def _selected_id(self) -> str:
        item = self.mem_list.currentItem()
        return str(item.data(QtCore.Qt.ItemDataRole.UserRole)) if item else ""

    def refresh_memory(self) -> None:
        selected = self._selected_id()  # keep the selection across edits so Update -> Mark as incorrect works
        q = self.mem_search.text().strip()
        entries = self.memory.search(q, 50) if q else self.memory.list()
        self.mem_list.blockSignals(True)
        self.mem_list.clear()
        for e in entries:
            flag = "" if e["status"] == "active" else f" [{e['status']}]"
            item = QtWidgets.QListWidgetItem(f"({e['kind']}){flag} {e['title']}")
            item.setData(QtCore.Qt.ItemDataRole.UserRole, e["id"])
            self.mem_list.addItem(item)
            if e["id"] == selected:
                self.mem_list.setCurrentItem(item)
        self.mem_list.blockSignals(False)

    def _mem_selected(self) -> None:
        e = self.memory.get(self._selected_id()) if self._selected_id() else None
        if e:
            self.mem_kind.setCurrentText(e["kind"])
            self.mem_title.setText(e["title"])
            self.mem_text.setPlainText(e["text"])
            self.mem_reason.setText(e["reason"])

    def _mem_guard(self, fn) -> None:
        try:
            fn()
            self.mem_status.setText("")
        except SensitiveContentError:
            self.mem_status.setText(tr("This looks like a secret or password and was not saved."))
        except (ValueError, KeyError) as exc:
            self.mem_status.setText(str(exc))
        self.refresh_memory()

    def mem_add(self) -> None:
        self._mem_guard(
            lambda: self.memory.add(
                self.mem_kind.currentText(),
                self.mem_title.text(),
                self.mem_text.toPlainText(),
                self.mem_reason.text(),
                approved=True,
            )
        )

    def mem_update(self) -> None:
        eid = self._selected_id()
        if eid:
            self._mem_guard(
                lambda: self.memory.update(
                    eid, text=self.mem_text.toPlainText(), reason=self.mem_reason.text(), title=self.mem_title.text()
                )
            )

    def mem_correct(self) -> None:
        eid = self._selected_id()
        if eid:
            self._mem_guard(lambda: self.memory.correct(eid, self.mem_text.toPlainText(), self.mem_reason.text()))

    def mem_remove(self) -> None:
        eid = self._selected_id()
        if eid:
            self.memory.remove(eid)
            self.refresh_memory()

    # ------------------------------------------------------------ tests & builds
    def _build_checks(self) -> None:
        w = QtWidgets.QWidget()
        v = QtWidgets.QVBoxLayout(w)
        self.check_list = QtWidgets.QListWidget()
        self.checks = detect_checks(self.root)
        for c in self.checks:
            self.check_list.addItem(f"{c.command}   ({c.framework}: {c.reason})")
        if not self.checks:
            self.check_list.addItem(tr("No test or build command was detected."))
        v.addWidget(self.check_list)
        self.run_btn = QtWidgets.QPushButton(tr("Run selected"))
        self.run_btn.clicked.connect(self.run_selected_check)
        v.addWidget(self.run_btn)
        self.check_output = QtWidgets.QPlainTextEdit()
        self.check_output.setReadOnly(True)
        v.addWidget(self.check_output)
        self.tabs.addTab(w, tr("Tests and builds"))

    def run_selected_check(self) -> None:
        row = self.check_list.currentRow()
        if self._job is not None or row < 0 or row >= len(self.checks):
            return
        chk = self.checks[row]
        box = QtWidgets.QMessageBox(self)
        box.setWindowTitle(tr("Approval required"))
        box.setText(tr("Run this command?") + "\n\n" + chk.command)
        yes = box.addButton(tr("Apply"), QtWidgets.QMessageBox.ButtonRole.AcceptRole)
        no = box.addButton(tr("Reject"), QtWidgets.QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(no)
        box.exec()
        approved = box.clickedButton() is yes
        self.audit.record(
            "approval",
            tool="run_check",
            arguments={"command": chk.command},
            decision="approved" if approved else "denied",
            actor="user",
            scope=self.root,
        )
        if not approved:
            return
        self.run_btn.setEnabled(False)
        self.check_output.setPlainText(tr("Running…"))
        self._job = _CheckJob(chk.command, chk.framework, chk.kind, self.root)
        self._job.done.connect(self._check_done)
        self._job.start()

    def _check_done(self, text: str) -> None:
        self.check_output.setPlainText(text)
        if self._job is not None:
            self._job.wait()
        self._job = None
        self.run_btn.setEnabled(True)

    def closeEvent(self, event) -> None:  # noqa: N802
        if self._job is not None:
            self._job.wait(5000)
        super().closeEvent(event)


def open_project_intelligence(
    parent: QtWidgets.QWidget | None = None, root: str = "", report_text: str = ""
) -> ProjectIntelligenceDialog | None:
    if not root:
        root = QtWidgets.QFileDialog.getExistingDirectory(parent, tr("Select a project folder"), str(Path.home()))
        if not root:
            return None
    dlg = ProjectIntelligenceDialog(root, report_text, parent)
    dlg.show()
    return dlg
