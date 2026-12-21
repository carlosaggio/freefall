"""Remote jobs for Hermes: approvals handed back to the caller, Carlos-only moments, a locked
screen, and progress. Fork addition (carlos/skydive-grade).

`approval = "hermes"` (not the default; "refuse" stays the default until Carlos approves the chain):
- a line the safety gate would confirm does not run and is not asked on screen. The task ends with
  outcome "needs_approval" and the caller gets the action, the app and the target;
- `resume(id, approve=True)` arms exactly that one action, once. It runs only if its target is
  unchanged (same app in front, same element under it); anything else refuses;
- passwords, credentials, sign-in, and macOS permission or authentication dialogs are never typed into
  or clicked: the task ends with outcome "needs_carlos", and resume cannot approve it.
`screen_locked()` reads whether the screen is locked or the display asleep (macOS); a task then ends
with outcome "screen_locked". Nothing ever tries to unlock.
"""

from __future__ import annotations

import contextvars
import hashlib
import re
import secrets
import time
from dataclasses import dataclass, field
from typing import Callable

from ..commands import Command, command_element, describe_command, element_describe
from .guard import target_still_there

# What only Carlos does: secrets, signing in, and the system's own permission and authentication dialogs.
CARLOS_ONLY = re.compile(
    r"pass(?:word|code|phrase)|credential|secret|api[\s_-]?key|\btoken\b|one[\s-]?time code|\botp\b|2fa|"
    r"touch id|keychain|authenticat|administrator|"
    r"privacy (?:&|and) security|screen (?:& system audio )?recording|accessibility|full disk access|"
    r"wants to (?:make changes|control|access)",
    re.I,
)
# Wider than the English list: the gate's own multilingual detector, and money and wallet secrets.
EXTRA_SENSITIVE = re.compile(
    r"\b(pin|cvv|cvc|csc|iban|ssn|social security|seed phrase|recovery phrase|recovery key|mnemonic|wallet|private key)\b", re.I
)
CARLOS_APPS = frozenset({"SecurityAgent", "UserNotificationCenter", "CoreServicesUIAgent", "coreautha", "loginwindow"})
SECURE_ROLES = ("AXSecureTextField",)
# macOS's own autofill suggestions (Passwords, iCloud Keychain): choosing one makes macOS fill the field,
# so the secret never passes through Freefall, a screenshot or the model.
AUTOFILL = re.compile(r"^(?:use (?:password|passkey) for\b|(?:icloud )?keychain\b|passwords\b|use strong password\b|autofill\b)", re.I)
AUTOFILL_ROLES = frozenset({"AXMenuItem", "AXButton", "AXRow", "AXCell", "AXStaticText"})
# Processes that draw macOS's own AutoFill and Passwords UI. The client names an element's owning
# process (`owner`, read from AX/CGWindow, never from the app's content); without it there is no bypass.
AUTOFILL_OWNERS = frozenset({"com.apple.AutoFillPanelService", "com.apple.Passwords", "com.apple.AuthenticationServicesCore.AuthenticationServicesAgent"})
ARMED_TTL_S = 60.0
# The task a resume runs its one action for, bound to that call's context (never shared state).
RESUMING: contextvars.ContextVar[int | None] = contextvars.ContextVar("freefall_resuming", default=None)


def element_at(elements: dict | None, cmd: Command) -> dict | None:
    """The element a line lands on in the given (current) table: by id for element commands, else the
    smallest element under the line's pixel point. None when nothing can be resolved."""
    from .guard import hit

    if not elements:
        return None
    if command_element(cmd) is not None:
        n = cmd.args.get("el")  # the element id as parsed; tables key elements by it
        return elements.get(n) if isinstance(n, int) else None
    if "x" in cmd.args and "y" in cmd.args:
        return hit(elements, cmd.args["x"], cmd.args["y"])
    return None


def sensitive_text(text: str) -> bool:
    from ..decide.local import readings
    from ..safety.gate import SENSITIVE_FIELD

    return bool(
        CARLOS_ONLY.search(text) or EXTRA_SENSITIVE.search(text) or any(SENSITIVE_FIELD.search(r) for r in readings(text))
    )


@dataclass
class Pending:
    id: str
    task_id: int | None
    kind: str  # needs_approval | needs_carlos
    action: str  # describe_command, untrusted app text quoted
    line: str  # the exact command line
    app: str | None
    target: dict | None
    reason: str
    digest: str
    at: float = field(default_factory=time.time)

    def public(self) -> dict:
        t = self.target
        return {
            "approval_id": self.id,
            "kind": self.kind,
            "action": self.action,
            "app": self.app,
            "target": element_describe(t) if t else None,
            "reason": self.reason,
        }


def _digest(line: str) -> str:
    return hashlib.sha256(line.encode()).hexdigest()


class RemoteApprovals:
    """The gate's `confirm` in "hermes" mode, and the resume side for the MCP caller.

    `app()`: the frontmost app's name; `task_id()`: the task in progress; `target_of(cmd)`: the element
    the line lands on in the newest table (None when unknown)."""

    def __init__(
        self,
        app: Callable[[], str | None] = lambda: None,
        task_id: Callable[[], int | None] = lambda: None,
        target_of: Callable[[Command], dict | None] = lambda cmd: command_element(cmd),
        ttl_s: float = 3600.0,
        table: Callable[[], dict | None] = lambda: None,
    ):
        self.app, self.task_id, self.target_of, self.ttl_s, self.table = app, task_id, target_of, ttl_s, table
        self.pending: dict[str, Pending] = {}
        self.by_task: dict[int, Pending] = {}
        self.armed: dict[str, tuple[Pending, float]] = {}  # digest -> (the one approved action, armed at), once

    def autofill_choice(self, cmd: Command, target: dict | None, app: str | None) -> bool:
        """Pressing macOS's own AutoFill suggestion: the element is owned by the system's AutoFill or
        Passwords process (as the client read it from AX/CGWindow, not from the page), a real password
        field is focused in the same table, and no system or authentication dialog is in front.
        Anything else, a page that draws a lookalike included, is not this."""
        from ..commands import element_name

        if cmd.verb not in ("el_press", "click") or not target or (app or "") in CARLOS_APPS:
            return False
        if target.get("owner") not in AUTOFILL_OWNERS or target.get("role") not in AUTOFILL_ROLES or target.get("dialog"):
            return False
        if not AUTOFILL.search(element_name(target)):
            return False
        els = self.table() or {}
        return any(
            e.get("focused") is True and (e.get("subrole") in SECURE_ROLES or e.get("role") in SECURE_ROLES)
            for e in els.values()
        )

    def classify(self, cmd: Command, verdict, target: dict | None, app: str | None) -> str:
        """needs_carlos: a system, permission or authentication dialog, a password field, or typing into
        any field that reads as sensitive (in any language the gate knows). Else needs_approval."""
        from ..commands import element_names

        t = target or {}
        if (app or "") in CARLOS_APPS or t.get("role") in SECURE_ROLES or t.get("subrole") in SECURE_ROLES:
            return "needs_carlos"
        if t.get("dialog") and sensitive_text(str(t["dialog"])):
            return "needs_carlos"
        if cmd.verb in ("type", "el_type"):
            names = " ".join(element_names(t)) if t else ""
            if sensitive_text(" ".join(filter(None, [names, getattr(verdict, "reason", "")]))) or not t:
                return "needs_carlos"  # typing where the field is sensitive, or not known at all
        return "needs_approval"

    async def __call__(self, cmd: Command, verdict) -> bool:
        digest = _digest(cmd.raw)
        entry = self.armed.pop(digest, None)
        if entry is not None:
            armed, at = entry
            # Bound to its task, its app, its target and this exact line, for ARMED_TTL_S, once.
            if (
                armed.kind == "needs_approval"
                and time.time() - at <= ARMED_TTL_S
                and armed.task_id == (RESUMING.get() if RESUMING.get() is not None else self.task_id())
                and armed.target is not None
                and armed.app == self.app()
                and target_still_there([armed.target] if armed.target else [], [self.target_of(cmd)] if armed.target else [])
            ):
                return True
            return False  # another task, stale, or the target changed since the approval: refuse
        target, app = self.target_of(cmd), self.app()
        if self.autofill_choice(cmd, target, app):
            return True
        kind = self.classify(cmd, verdict, target, app)
        action, line = describe_command(cmd), cmd.raw
        if kind == "needs_carlos" or cmd.verb in ("type", "el_type"):
            # Typed text may be a secret the model guessed or copied: it never leaves in the outcome.
            what = element_describe(target) if target else "the focused field"
            action = f"type {len(cmd.args.get('text', ''))} characters into {what}" if cmd.verb in ("type", "el_type") else action
            line = line if kind == "needs_approval" else ""
        p = Pending(
            secrets.token_hex(6), self.task_id(), kind, action, line, app, target, getattr(verdict, "reason", ""), digest,
        )
        self.pending[p.id] = p
        if p.task_id is not None:
            self.by_task[p.task_id] = p
        return False

    def outcome(self, task_id: int | None) -> dict | None:
        p = self.by_task.get(task_id) if task_id is not None else None
        return p.public() if p is not None else None

    def resume(self, approval_id: str, approve: bool) -> Pending:
        """Arms the one action for the next attempt, or drops it. Raises ValueError when it cannot."""
        p = self.pending.pop(approval_id, None)
        if p is None or time.time() - p.at > self.ttl_s:
            raise ValueError("unknown or expired approval")
        if p.task_id is not None:
            self.by_task.pop(p.task_id, None)
        if not approve:
            raise ValueError("not approved; nothing ran")
        if p.kind != "needs_approval":
            raise ValueError("only Carlos can do this on the Mac itself (password, sign-in or a system dialog)")
        if p.target is None:
            raise ValueError("the action's target could not be named, so it cannot be approved remotely; nothing ran")
        self.armed[p.digest] = (p, time.time())
        return p

    def end_task(self, task_id: int | None) -> None:
        """A task ended: its approvals, armed or waiting, go with it."""
        self.armed = {d: (p, at) for d, (p, at) in self.armed.items() if p.task_id != task_id}



def screen_locked() -> bool | None:
    """True when the screen is locked or the main display is asleep; None when unknown (not macOS)."""
    try:
        import Quartz  # type: ignore

        info = Quartz.CGSessionCopyCurrentDictionary() or {}
        if info.get("CGSSessionScreenIsLocked"):
            return True
        if Quartz.CGDisplayIsAsleep(Quartz.CGMainDisplayID()):
            return True
        return False
    except Exception:
        return None
