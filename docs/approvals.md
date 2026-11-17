# Approvals and security

Brok classifies every agent action and **an AI request is never an authorisation**.

| Risk | Examples | Policy |
|------|----------|--------|
| LOW | read files, list/search, analyse, suggest | allowed under the project-access policy |
| MEDIUM | edit/create files, project commands, formatters, installs | asks (setting `auto_approve_medium` can relax it) |
| HIGH / CRITICAL | delete, privileged or destructive shell commands, history rewrites, environment changes | **asked every time**; cannot be remembered or auto-approved |

* The approval dialog shows a plain description, the exact command or a BEFORE/AFTER diff, and Apply / Reject.
* Only an explicit `True` from the dialog counts; the dialog receives a copy of the arguments and the tool runs the
  original snapshot, so a callback cannot change what executes.
* *Always allow this action in this project* is offered for MEDIUM risk only (`brok/agent/permissions.py`), is scoped to the
  project folder, ignored for tools that require confirmation, and can be inspected/revoked in Project Intelligence → Approvals.
* Dangerous shell commands are blocked outright by the sandbox classifier; project test commands need approval too.
* **Audit log** (`audit.jsonl` in the config folder): every decision and execution with who decided (`user`, `policy`,
  `system`); secrets are masked; the file rotates.
* Cancel/Stop skips pending approvals safely; nothing runs after Stop.
