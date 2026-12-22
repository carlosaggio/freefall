"""Fork: Drive acts first, the way Skydive does.

Upstream Freefall asks "are you sure?" whenever its gate is unsure, and in the
app an unanswered question counts as no after 60 s, so a job run while Carlos
is away ends at its first question. In Drive, `acts_first` answers those
questions with yes on the spot.

Carlos's stop policy (22 Dec 2026, carlos/drive-10x): on his own Mac Drive
does what Skydive does. It answers macOS permission and authentication prompts
and changes System Settings, signs in with saved sessions and AutoFill, sends
email and messages, deletes. Only two things still stop:

- typing into a password or credential field (skydive/guard.py
  HARD_STOP_SECRET): never, whatever else is known;
- paying: a step whose line or target names a payment (pay, buy, purchase,
  checkout, place order, transfer money, subscribe ...), or a blind step (no
  known target) in a task that asks to pay.

The gate's deny rules (dangerous shell text and the like) are unchanged and
never reach this: only a confirmation does, so nothing denied ever runs.
"""

from __future__ import annotations

import re

from ..decide.local import drop_prohibitions, normalize
from ..safety.gate import DEFENDER_REASON, ESCAPED_REASON, SYSTEM_REASON
from .guard import HARD_STOP_SECRET, SECRET_FIELD

PAY_REASON = "pays:"
# Payment words, English and Bahasa Indonesia (Carlos's languages), plus the common European ones.
PAYMENT = re.compile(
    r"\b(pay|pays|paying|payment|paypal|purchase|purchases|buy|buying|checkout|check out|place (?:the |your |my )?order"
    r"|order now|confirm (?:the |your )?order|transfer (?:the |some )?(?:money|funds)|wire (?:money|funds)|send money"
    r"|subscribe|subscription|upgrade (?:the |your |my )?plan|top ?up|donate"
    r"|bayar|pembayaran|beli|membeli|checkout|transfer uang|langganan"
    r"|kaufen|bezahlen|zahlen|acheter|payer|comprar|pagar|acquista|pagare)\b",
    re.I,
)


def pays(text: str) -> bool:
    """A payment word in `text` (a line, an element's name or a task)."""
    return bool(text) and bool(PAYMENT.search(normalize(text).replace("_", " ")))


def names_credentials(text: str) -> bool:
    return bool(text) and bool(SECRET_FIELD.search(text))

# Reasons that still ask, whatever else is known (no ordinary sends, deletes or prompts any more).
KEEP_ASKING = (
    HARD_STOP_SECRET,
    PAY_REASON,
    DEFENDER_REASON,  # Windows: turning the PC's malware protection off
    SYSTEM_REASON,  # Windows: Run box or lock screen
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
    if pays(line) or (target and pays(target)) or pays(reason):
        return False
    if line.lstrip().startswith(("type", "paste")) and names_credentials(line):
        return False  # `type "my password is x"`: credentials are typed by Carlos or AutoFill only
    blind = not target or any(b in reason for b in BLIND)
    if blind and pays(drop_prohibitions(f"Task: {task or ''}")):
        return False
    return True
