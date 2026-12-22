"""Accessibility-tree-first planning: send a screenshot only when needed.

Fork addition (carlos/skydive-grade). The element table names what is on
screen as text (`#2 button "Search" @734,144`). When it is usable, a planner
turn goes without the screenshot: a smaller prompt, no image upload, less
model time. A screenshot is still sent when:

- there is no table, it is truncated, or it names fewer than MIN_NAMED
  actionable elements (canvas apps, games, images, web views without AX);
- the request talks about something visual or deictic ("this", "that",
  "looks", "colour", "picture", "chart", ...);
- it is the first turn and REQUIRE_FIRST is set;
- the previous turn reported a problem (a failed or refused line, no visible
  change, a repeated action): the model re-grounds on pixels;
- every Nth turn (`refresh_every`), as a periodic check;
- the model asked to see the screen (`inspect`) or a zoom is pending.

The safety gate is untouched by this: its decider still receives the frame
for every risk question, so a turn planned on text is checked on pixels.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from ..commands import element_name
from ..elements import ACTIONABLE

VISUAL = re.compile(
    r"\b(this|these|those|here|looks?|see|seen|colou?rs?|pictures?|images?|photos?|charts?|graphs?|"
    r"icons?|screenshot|screen ?shot|draw|visible|highlight(?:ed)?|red|green|blue|yellow|left|right|top|bottom)\b",
    re.I,
)
# Fork (carlos/drive-10x): "that" and "there" left out: in typed tasks they are almost never about the
# screen ("the file there", "a folder that has"), and each match cost a screenshot upload every turn.
PROBLEM = re.compile(r"(failed|refused|denied|no visible change|did not change|same actions|not run|read it now)", re.I)
MIN_NAMED = 3


@dataclass
class AxFirstPolicy:
    refresh_every: int = 4
    require_first: bool = False
    text_turns: int = 0  # counted, for the benchmark and logs
    image_turns: int = 0

    def needs_image(
        self,
        *,
        turn: int,
        task: str,
        table,
        feedback: list[str] | tuple[str, ...] = (),
        zooms_pending: bool = False,
    ) -> tuple[bool, str]:
        why = self._why(turn=turn, task=task, table=table, feedback=feedback, zooms_pending=zooms_pending)
        if why:
            self.image_turns += 1
            return True, why
        self.text_turns += 1
        return False, "the element table names the targets"

    def _why(self, *, turn, task, table, feedback, zooms_pending) -> str:
        if table is None:
            return "no element table"
        if getattr(table, "truncated", False):
            return "the element table is truncated"
        named = sum(1 for el in table.elements.values() if el.get("role") in ACTIONABLE and element_name(el))
        if named < MIN_NAMED:
            return f"only {named} named elements"
        if zooms_pending:
            return "a zoom is pending"
        if VISUAL.search(task or ""):
            return "the request refers to something visual"
        if turn == 1 and self.require_first:
            return "first turn"
        if self.refresh_every and turn > 1 and (turn - 1) % self.refresh_every == 0:
            return "periodic check"
        if any(PROBLEM.search(f) for f in feedback):
            return "the last turn reported a problem"
        return ""


TEXT_ONLY_NOTE = (
    "This turn has no screenshot: the element table above is your view of the screen. Act on elements by #id. "
    "If you need to see the screen, write inspect with the region you need."
)
