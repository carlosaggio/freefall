"""Fork (carlos/drive-settings-recovery-shots): confirm a `done` answer from the screen's own text.

Short Drive tasks paid for a second planner turn only to read a result the planner already knew:
"In Calculator compute 12*7" ran `open`, `type`, `press return` on turn 1, then waited a whole model
round trip for turn 2 to write `done "84"`. The Drive hint now lets the planner write the steps and
`done "84"` in one turn, and this check confirms the claim without another model call: every number
the answer adds to the task must be on screen in the app's accessibility text (an element's title,
label or value) read after the steps.

- True: confirmed; the task ends without a step_done model call.
- False: the screen's text shows none of a claimed number; the planner gets one more turn to look.
- None: nothing to check (no new number of two or more digits, no table read after the steps); the
  usual completion check decides, as before.

Pure: no I/O.
"""

from __future__ import annotations

import re

_NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
MIN_DIGITS = 2  # one-digit numbers (0/1 switch values, list positions) are everywhere on screen


def _digits(token: str) -> str:
    return re.sub(r"\D", "", token)


def numbers(text: str) -> set[str]:
    """Digit strings of the numbers in `text`, separators dropped: "1,234.5" -> "12345"."""
    return {_digits(m.group(0)) for m in _NUMBER.finditer(text or "")} - {""}


def claims(summary: str, task: str) -> set[str]:
    """The numbers a done answer adds to its task (the result, not the operands)."""
    given = numbers(task)
    # The task's operands also appear inside the answer's own numbers ("12 x 7 = 84"): split the
    # answer into single numbers first, so "12 x 7" does not read as 127.
    found = numbers(summary)
    return {n for n in found if len(n) >= MIN_DIGITS and n not in given}


def screen_numbers(elements) -> set[str]:
    """Numbers in a table's element titles, labels and values (accessibility text, untrusted)."""
    out: set[str] = set()
    for el in elements or ():
        for k in ("title", "label", "value"):
            v = el.get(k) if isinstance(el, dict) else None
            if isinstance(v, str):
                out |= {_digits(t) for t in re.findall(r"\d+(?:[.,\u00a0\u202f' ]\d+)*", v)}
    return out


def confirms(summary: str, task: str, elements) -> bool | None:
    """True, False or None, as the module says."""
    wanted = claims(summary, task)
    if not wanted or elements is None:
        return None
    seen = screen_numbers(elements)
    if not seen:
        return None  # an app that lists no text at all says nothing either way
    return wanted <= seen
