"""Tool registry with risk levels, schemas and a permission gate."""

from __future__ import annotations

import copy
import enum
import inspect
import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from ..ai.messages import INVALID_ARGS_KEY, ToolSchema

logger = logging.getLogger(__name__)


class Risk(enum.IntEnum):
    LOW = 1
    MEDIUM = 2
    HIGH = 3
    CRITICAL = 4


class Confirm(enum.Enum):
    NEVER = "never"
    CONFIGURABLE = "configurable"  # asked unless the user enabled auto-approve for MEDIUM tools
    REQUIRED = "required"
    ALWAYS = "always"  # cannot be auto-approved by any setting


@dataclass
class ApprovalRequest:
    tool: str
    arguments: dict[str, Any]
    risk: Risk
    summary: str
    diff: str | None = None  # BEFORE/AFTER preview for edits
    # Set by the approval dialog when the user ticks "remember". Honoured only for MEDIUM risk (see permissions.py).
    remember: bool = False


class ToolError(Exception):
    """Expected, model-visible failure (bad path, denied, ...)."""


@dataclass
class ToolSpec:
    name: str
    description: str
    parameters: dict[str, Any]
    risk: Risk
    confirm: Confirm
    func: Callable[..., str]
    # Optional dynamic override, e.g. run_command depends on the command text.
    dynamic: Callable[[dict[str, Any]], tuple[Risk, Confirm, str]] | None = None
    preview: Callable[[dict[str, Any]], str | None] | None = None
    # Runs BEFORE any approval prompt; returns an error string to refuse outright (e.g. blocked commands).
    precheck: Callable[[dict[str, Any]], str | None] | None = None


@dataclass
class PermissionPolicy:
    """Decides whether a tool call needs the user. Dangerous tools can never be silent."""

    auto_approve_medium: bool = False
    approver: Callable[[ApprovalRequest], bool] | None = None  # None => deny anything needing approval

    def needs_confirmation(self, risk: Risk, confirm: Confirm) -> bool:
        if confirm in (Confirm.ALWAYS, Confirm.REQUIRED):
            return True
        if risk >= Risk.HIGH:
            return True
        if confirm is Confirm.CONFIGURABLE:
            return not self.auto_approve_medium
        return False


def _tool_schema(spec: ToolSpec) -> ToolSchema:
    return ToolSchema(spec.name, spec.description, spec.parameters)


class ToolRegistry:
    def __init__(self, policy: PermissionPolicy | None = None) -> None:
        self.policy = policy or PermissionPolicy()
        self._tools: dict[str, ToolSpec] = {}
        self.cancel_event: threading.Event | None = None  # set by AgentLoop for the duration of a run
        self.scope = ""  # project folder; scopes saved grants and audit entries
        self.audit: Any = None  # brok.agent.audit.AuditLog or None
        self.grants: Any = None  # brok.agent.permissions.GrantStore or None

    def _audit(self, event: str, **fields: Any) -> None:
        if self.audit is not None:
            try:
                self.audit.record(event, scope=self.scope, **fields)
            except Exception:  # noqa: BLE001 - auditing must never break a tool call
                logger.exception("audit failed")

    def register(self, spec: ToolSpec) -> None:
        if spec.name in self._tools:
            raise ValueError(f"duplicate tool {spec.name}")
        self._tools[spec.name] = spec

    def unregister(self, name: str) -> None:
        self._tools.pop(name, None)

    def names(self) -> list[str]:
        return sorted(self._tools)

    def get(self, name: str) -> ToolSpec:
        return self._tools[name]

    def schemas(self) -> list[ToolSchema]:
        return [_tool_schema(s) for s in self._tools.values()]

    def execute(self, name: str, arguments: dict[str, Any]) -> str:
        """Run a tool through the permission gate. Always returns text for the model."""
        spec = self._tools.get(name)
        if spec is None:
            return f"ERROR: unknown tool '{name}'"
        if not isinstance(arguments, dict):
            return f"ERROR: bad arguments for {name}: expected a JSON object"
        if INVALID_ARGS_KEY in arguments:
            return (
                f"ERROR: the arguments of {name} were not valid JSON (the reply may have been cut off). "
                "The tool was NOT run; send the call again with complete arguments."
            )
        try:
            # Check the call shape up front, so a TypeError raised *inside* a tool is a crash, not "bad arguments".
            inspect.signature(spec.func).bind(**arguments)
        except TypeError as exc:
            return f"ERROR: bad arguments for {name}: {exc}"
        except (ValueError, KeyError):  # signature not introspectable: fall through to the call itself
            pass
        try:
            if spec.precheck:
                refusal = spec.precheck(arguments)
                if refusal:
                    self._audit("blocked", tool=name, arguments=arguments, reason=refusal, actor="system")
                    return f"ERROR: {refusal}"
            risk, confirm, why = spec.risk, spec.confirm, spec.description
            if spec.dynamic:
                risk, confirm, why = spec.dynamic(arguments)
            # What was shown to the user is exactly what runs: the approver gets a copy it cannot alter, and the
            # tool is executed with its own frozen snapshot of the arguments.
            frozen = copy.deepcopy(arguments)
            if self.policy.needs_confirmation(risk, confirm):
                grant_ok = (
                    self.grants is not None
                    and confirm is Confirm.CONFIGURABLE
                    and self.grants.allows(name, int(risk), self.scope)
                )
                if grant_ok:
                    self._audit(
                        "approval",
                        tool=name,
                        arguments=frozen,
                        risk=risk.name,
                        decision="approved",
                        actor="policy",
                        summary=why,
                        remembered=True,
                    )
                else:
                    diff = spec.preview(copy.deepcopy(frozen)) if spec.preview else None
                    req = ApprovalRequest(name, copy.deepcopy(frozen), risk, why, diff)
                    # `is True`: only a real, explicit True from the approval UI counts. A truthy object, a string or
                    # anything a model could have smuggled into a callback does not.
                    approved = self.policy.approver is not None and self.policy.approver(req) is True
                    if not approved:
                        self._audit(
                            "approval",
                            tool=name,
                            arguments=frozen,
                            risk=risk.name,
                            decision="denied",
                            actor="user" if self.policy.approver is not None else "system",
                            summary=why,
                        )
                        if self.cancel_event is not None and self.cancel_event.is_set():
                            return "SKIPPED: not executed (run cancelled)."  # Stop pressed while the prompt was open
                        logger.info("tool %s denied (risk=%s)", name, risk.name)
                        return f"DENIED: the user did not approve '{name}'."
                    remembered = bool(
                        req.remember
                        and self.grants is not None
                        and confirm is Confirm.CONFIGURABLE
                        and self.grants.grant(name, int(risk), self.scope, note=why)
                    )
                    self._audit(
                        "approval",
                        tool=name,
                        arguments=frozen,
                        risk=risk.name,
                        decision="approved",
                        actor="user",
                        summary=why,
                        remembered=remembered,
                    )
            logger.info("tool %s executing (risk=%s)", name, risk.name)
            out = spec.func(**frozen)
            self._audit("executed", tool=name, arguments=frozen, risk=risk.name, ok=not str(out).startswith("ERROR"))
            return out
        except ToolError as exc:
            return f"ERROR: {exc}"
        except Exception as exc:  # noqa: BLE001 - never crash the agent loop
            logger.exception("tool %s crashed", name)
            return f"ERROR: {type(exc).__name__}: {exc}"
