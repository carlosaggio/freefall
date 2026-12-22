"""Fork (carlos/drive-settings-recovery-shots): a number in a `done` answer counts once the app has shown it.

The planner may write its steps and `done "84"` in one turn, so a short task needs no second model call only
to read a result. It also wrote `done "... and 99 x 88 = 8,712"` for a sum it never entered (23 Dec 2026). So
every number the answer adds to the task must be in the accessibility text (title, label or value) of a table
of the task's own apps, read at any time in this run: a result cleared later still counts.

- All shown: confirmed; after a turn that acted no step_done model call is needed.
- One missing: the planner gets one more turn that names it, then the run ends as "unverified".
- A number only the picture shows: the answer says so ("read in the picture") and had a picture to read.
- Nothing claimed: the usual completion check decides.

One-digit numbers are not checked. Pure: no I/O.
"""

from __future__ import annotations

import re

_PLAIN = r"\d+(?:[.,]\d+)*"
_SPACED = r"\d{1,3}(?:[ \u00a0\u202f'\u2019]\d{3})+(?!\d)(?:[.,]\d+)?"  # 7 006 652
_NUMBER = re.compile(_PLAIN)
_GROUPED = re.compile(f"{_SPACED}|{_PLAIN}")
_ADDRESS = re.compile(r"\b\w+://\S+")
MIN_DIGITS = 2  # one-digit numbers (0/1 switch values, list positions) are everywhere on screen
IN_THE_PICTURE = re.compile(r"\bread (?:\w+ )?(?:in|from|on|off) the (?:picture|screenshot|image)\b", re.I)


def _digits(token: str) -> str:
    return re.sub(r"\D", "", token) if re.search(r"\D", token) else token.lstrip("0") or "0"


def numbers(text: str) -> set[str]:
    """Digit strings of the numbers in `text`, separators dropped: "1,234.5" -> "12345". "1 234" gives both
    readings: 1234, and 1 and 234."""
    return {_digits(t) for r in (_NUMBER, _GROUPED) for t in r.findall(text or "")}


def claims(summary: str, task: str) -> dict[str, str]:
    """The numbers a done answer adds to its task (the result, not the operands), with how it wrote them."""
    given = numbers(task)
    found = {_digits(t): t for t in _GROUPED.findall(summary or "")}
    return {n: t for n, t in found.items() if len(n) >= MIN_DIGITS and n not in given}


class Seen:
    """The numbers the task's apps showed in this run, and those its own lines entered."""

    def __init__(self) -> None:
        self.shown: set[str] = set()
        self.entered: set[str] = set()

    def table(self, table) -> None:
        """An element table (accessibility text, untrusted), or None."""
        for el in table.elements.values() if table is not None else ():
            for k in ("title", "label", "value"):
                if isinstance(v := el.get(k), str):
                    self.shown |= numbers(v)

    def line(self, cmd) -> None:
        """A line that ran."""
        if cmd.verb in ("type", "el_type", "paste", "open"):
            self.entered |= numbers(" ".join(v for v in cmd.args.values() if isinstance(v, str)))

    def missing(self, summary: str, task: str) -> list[str]:
        """The claimed numbers no table showed, as the answer writes them."""
        return [t for n, t in claims(summary, task).items() if n not in self.shown]

    def left_out(self, task: str) -> list[str]:
        """The task's own numbers that were neither shown nor entered while others were: a part of the task
        that was skipped. None of them seen says nothing ("the top 10 articles", an app without text)."""
        asked = {n: t for t in _GROUPED.findall(_ADDRESS.sub(" ", task or "")) if len(n := _digits(t)) >= MIN_DIGITS}
        left = [t for n, t in asked.items() if n not in self.shown | self.entered]
        return left if len(left) < len(asked) else []


def not_shown(missing: list[str]) -> str:
    """What the planner is told."""
    return (
        f"You wrote done, but the app has not shown {' or '.join(missing)} in this task. A result counts only once the "
        "app has shown it, and every part of the task has to be carried out. If a part is still to do, do it now. If "
        "the result is on the screen, read it now and write done with it as the app shows it; when only the picture "
        'shows it, add "(read in the picture)" to the answer.'
    )


def skipped(left: list[str]) -> str:
    return (
        f"You wrote done, but nothing was done yet with {' or '.join(left)} from the task. Every part of the task has "
        "to be carried out: do what is left now. If all of it is done, write done again, alone."
    )


def unverified(missing: list[str]) -> str:
    """The plain note of a run that ends without having seen its answer."""
    was = "this number was" if len(missing) == 1 else "these numbers were"
    return f"the app never showed {' or '.join(missing)}: {was} not read from the screen"
