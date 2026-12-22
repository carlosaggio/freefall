"""Fork: Drive acts first, the way Skydive does.

Upstream Freefall asks "are you sure?" whenever its gate is unsure, and in the
app an unanswered question counts as no after 60 s, so a job run while Carlos
is away ends at its first question. In Drive, `acts_first` answers those
questions with yes on the spot, except for the steps that cannot be taken back
afterwards (so "ask afterwards" is not possible) or that Carlos keeps for
himself:

- hard stops (skydive/guard.py): password and credential fields, macOS
  permission and authentication prompts. Never answered here.
- a step that itself sends, pays, deletes, signs in or touches credentials:
  the line or the element it lands on names it (button "Send", `press
  cmd+delete`, `type "my password ..."`), a send or delete shortcut, Return
  where it may send, a security-tool change, a system shortcut.
- a blind step (no known target: a pixel click on nothing named, Return or
  Space with the focus unknown, multi-line typing) in a task that asks to
  send, pay, delete or sign in: that blind step may be the Send.

Everything else runs: clicks, typing, opening and closing windows and apps,
quitting, scrolling, navigating, searching. Gate denials never reach this
(only a confirmation does), so nothing denied ever runs.
"""

from __future__ import annotations

from ..decide.local import drop_prohibitions, risky
from ..safety.gate import DEFENDER_REASON, ESCAPED_REASON, SYSTEM_REASON
from .guard import HARD_STOP_PROMPT, HARD_STOP_SECRET

# Reasons whose step is irreversible or protected, whatever else is known.
KEEP_ASKING = (
    HARD_STOP_PROMPT,
    HARD_STOP_SECRET,
    "deletes:",
    "sends:",
    "where Return may send",
    "target is ",
    DEFENDER_REASON,
    SYSTEM_REASON,
    ESCAPED_REASON,  # text spelled in escape codes can hide a command
    "starts another Freefall agent",
)
# Reasons that mean the gate could not see what the step lands on.
BLIND = (
    "focused element is unknown",
    "multiline text presses Return",
    "no usable risk score",
    "too long to check",
)


def acts_first(line: str, reason: str, task: str, target: str = "", backend: str = "") -> bool:
    """True: run this confirmation-bound Drive step without asking.

    `line` is the command as written, `reason` the gate's reason for asking,
    `task` the user's task text, `target` what the step lands on when known
    (element description), else "". `backend` is who scored the risk: a model
    that saw the step and scored it risky is believed (it still asks); the
    offline keyword list's score is not (it reads the task's words, not the
    step), so the checks below decide instead."""
    reason = reason or ""
    if any(k in reason for k in KEEP_ASKING):
        return False
    if reason.startswith("risk ") and not (backend or "local").startswith("local"):
        return False
    if risky(line) or (target and risky(target)):
        return False
    blind = not target or any(b in reason for b in BLIND)
    if blind and risky(drop_prohibitions(f"Task: {task or ''}")):
        return False
    return True
