"""Fork (carlos/read-page): an answer about a whole page or list needs the whole of it.

Live, 23 Dec 2026: "How much is the cheapest blue mug in the open test shop?" was answered in 2.7 s with $11.90; one for
$9.75 stood further down. The planner saw a part and nothing told it so. A line in the prompt did not help, so code decides:

- The task's words say whether it needs the whole page (`needs_whole`): the cheapest, how many, all, is there, ...
- Such a task gets the text of the page in front (skydive/page_text.py) with its first turn, and again with the first turn
  on another page or after something was changed on this one, at most MAX_UNASKED times. No turn is spent on it.
- `done` while the page goes on unseen is held once. The text comes with the next turn. When it cannot be read, or was
  cut, the planner is told to scroll on.
- An answer after that without the whole page says that it is about a part only (`WholePage.note`).

Seen whole: the text was read and not cut; or the window shows all it has (the client says so, `unless_shown`); or the page
was scrolled to where it stops, in steps no taller than the picture. Unknown counts as going on. Without a client that can
read, only a browser page does.

A task that wants an answer needs the page in front now, as it is after the last change. One that changes something
("add the cheapest to the cart") needed it to choose: once in the run is enough, and its done is never held (after the deed
that could only do it twice); what was not looked at is said.

Pure: no I/O.
"""

from __future__ import annotations

import re

from ..commands import MUTATING
from .done_check import _ADDRESS, _DO, _QUOTED_TEXT, only_asks

MAX_UNASKED = 3  # texts put into a turn unasked, one run: the way to the page may lead over others

_WHOLE = re.compile(
    r"\b(?:cheapest|priciest|(?:low|high|great|larg|bigg|small|long|short|new|old|earli|fast|slow|b|lat|few|near|clos)est|worst|most|least"
    r"|how many|number of|count|total|all|every|each|any|(?:is|are) there|lists?"
    r"|mais (?:barat|car|recente|nov|antig|vendid)\w*|menor(?:es)?|maior(?:es)?|melhor(?:es)?|pior(?:es)?|[uú]ltim[oa]s?|quant[oa]s|tod[oa]s"
    r"|(?:tem|h[aá]|existem?) (?:algum(?:a|as)?|alguns)|listas?|liste"
    r"|ter(?:murah|mahal|rendah|tinggi|baik|baru|lama|besar|kecil|banyak|sedikit|laris)|paling \w+|berapa banyak|jumlah|semua|seluruh|setiap"
    r"|ada berapa|(?:apakah|apa) ada|adakah|daftar)\b",
    re.I,
)
# What says nothing about a page: "select all", and what the task forbids ("do not press any other button").
_IDIOMS = re.compile(
    r"\bselect all\b|\bat all\b|\ball right\b|\b(?:first|after|above) (?:of )?all\b|\bat (?:least|most)\b"
    r"|(?:\b(?:not|never|without|jangan|tanpa|n[aã]o|sem)|n['\u2019]t)\b[^.;:!?\n]*",
    re.I,
)
_GOES = re.compile(_DO.format("open|go to|visit|navigate to|switch to|buka|abra|acesse"), re.I)
_SITE = re.compile(r"\b\w+://\S|\b[\w-]+\.(?:com|org|net|io|dev|co|id|br|gov|edu)\b", re.I)
_ONLY_GOES = re.compile(r"^\W*(?:please |tolong )?(?:open|go to|visit|show|play|scroll|buka|abra|acesse|mostre)\b", re.I)
_ANSWER = re.compile(r"\?|\b(?:tell|say|what|which|who|when|how|find|read|answer|diga|qual|quais|quant[oa]s?|berapa|apa|mana|sebutkan)\b", re.I)


def needs_whole(task: str) -> bool:
    """The task can only be answered, or its target only be chosen, from a whole page or list."""
    return bool(_WHOLE.search(_IDIOMS.sub(" ", _ADDRESS.sub(" ", _QUOTED_TEXT.sub(" ", task or "")))))


def wants_answer(task: str) -> bool:
    """Not "open the latest issue": getting there is all of it."""
    return only_asks(task) and not (_ONLY_GOES.search(task) and not _ANSWER.search(task))


def leads_elsewhere(task: str) -> bool:
    """It names a page or app to go to first, so what is in front at the start says nothing."""
    text = _QUOTED_TEXT.sub(" x ", task or "")
    return bool(_GOES.search(text) or _SITE.search(task or ""))


def same(a: tuple, b: tuple) -> bool:
    """One page, as far as both sides name it (a Private table names none)."""
    return all(not x or not y or x == y for x, y in zip(a, b))


class WholePage:
    """What this run has seen of the page in front, to its end or not."""

    def __init__(self, task: str = "") -> None:
        self.needed = needs_whole(task)
        self.answers = wants_answer(task)
        self.elsewhere = leads_elsewhere(task)
        self.held = False  # a done was held once
        self.unasked = 0
        self._changes = 0  # lines that may have changed the page
        self._seen: tuple | None = None  # (page, changes) seen whole
        self._cut: tuple | None = None  # (page, changes) read, but not to its end
        self._at: tuple | None = None  # (page, changes) the scrolling below is about
        self._rows = self._pictures = None
        self._down = self._up = 0
        self._moved = self._jumped = False
        self._still = 0

    # -------------------------------------------------------------- what happens
    def line(self, cmd) -> None:
        """A line that ran."""
        keys = {str(k) for k in cmd.args.get("keys", [])} if cmd.verb == "press" else set()
        if cmd.verb == "scroll":
            dy = cmd.args.get("dy") or 0
            self._down, self._up = self._down + max(dy, 0), self._up + max(-dy, 0)
        elif keys and keys <= {"pagedown", "down"}:
            self._down += 1
        elif "end" in keys or keys == {"cmd", "down"}:
            self._down = float("inf")  # over everything in between
        elif cmd.verb in MUTATING and cmd.verb != "copy" and not (keys and keys <= {"pageup", "up", "home", "cmd"}):
            self._changes += 1

    def turn(self, page: tuple, rows, pictures: int | None, height: int) -> None:
        """A turn starts. `rows`: the element table, None without one; `pictures`: how often the picture changed so far."""
        was, down, up = self._rows, self._down, self._up
        moved = rows != was if rows and was else pictures != self._pictures
        self._rows, self._pictures, self._down, self._up = rows, pictures, 0, 0
        if self._at is None or self._at[1] != self._changes or not same(self._at[0], page):
            self._moved = self._jumped = False
            self._still = 0
        elif down and not up:
            if moved:
                self._moved, self._still = True, 0
                self._jumped = self._jumped or down > height
            else:
                self._still += 1
                # One scroll that moved nothing may have been over the wrong part of the window.
                if not self._jumped and (self._moved or self._still > 1):
                    self._seen = (page, self._changes)
        elif up and not down and not moved:
            self._jumped = False  # back at the top
        self._at = (page, self._changes)

    def read(self, page: tuple, cut: bool) -> None:
        """Its text was read, or (nothing cut) it is known to show all it has."""
        if cut:
            self._cut = (page, self._changes)
        else:
            self._seen = (page, self._changes)

    # -------------------------------------------------------------- what follows
    def _now(self, at: tuple | None, page: tuple) -> bool:
        return at is not None and (not self.answers or (at[1] == self._changes and same(at[0], page)))

    def unseen(self, page: tuple) -> bool:
        """The task needs a page of which a part may still be unseen."""
        return self.needed and not self._now(self._seen, page)

    def cut(self, page: tuple) -> bool:
        return self._now(self._cut, page)

    def note(self, page: tuple) -> str:
        """What an answer has to say, "" when nothing."""
        if not self.unseen(page):
            return ""
        return PART_READ if self.cut(page) else PART_SEEN


PART_SEEN = "Only the part of the page that was on the screen was looked at; it may go on further down."
PART_READ = "The page was longer than one reading holds; what comes after that was not looked at."
HOLD = (
    "You gave an answer, but the task needs the whole page and you had seen only a part of it, so it did not count yet. The text of the "
    "whole page is here now: check your answer against it, then write done with the right one"
)
_STEPS = "Scroll down in steps no taller than the screenshot until nothing moves any more, then write done"
HOLD_CUT = "You gave an answer, but the task needs the whole page and its text was cut: what comes after it is still unseen. " + _STEPS
HOLD_SCROLL = "You gave an answer, but the task needs the whole page and you have seen only a part of it. " + _STEPS
