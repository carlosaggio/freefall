"""Desktop skills: a few built-in hints per app, for the planner. Fork addition (carlos/skydive-grade).

Kept small and stable (so they cache with the prompt). They go into the turn's context when the app is in
front or the task names it. They are Freefall's own text, not the user's per-app notes (app_notes.py),
which still reach the model only while their app is in front. They never change the safety rules.
"""

from __future__ import annotations

import re

SKILLS: dict[str, list[str]] = {
    "Finder": [
        'Go to a folder with open "<path>" (it opens in Finder). Newest file: press cmd+2 for list view, then View > Sort By > Date Modified; the top row is the newest.',
        "Read file names and dates from the element table; answer with say as soon as the question is answered, then done. Do not use Get Info, copy and paste, or column drags to read dates.",
    ],
    "Safari": ["New tab: cmd+t, type the address, press return. Read the page from the element table before clicking."],
    "TextEdit": ["New document: cmd+n, then type. Do not save or close unless asked."],
    # carlos/drive-settings-recovery-shots: the search field sent the live Dock task round in circles for
    # 191 s; panes open directly (skydive/settings_panes.py).
    "System Settings": [
        'Go to a pane with open "System Settings > <pane name>" (for example open "System Settings > Desktop & Dock"); '
        "do not use the search field. Read a switch's state (value 1 on, 0 off) from the element table before and after changing it."
    ],
    "Mail": ["Read only: answer from the element table. Never press Send or reply unless asked."],
}


def skills_for(task: str, front: str | None) -> list[str]:
    text = f" {(task or '').casefold()} "
    out: list[str] = []
    for app, lines in SKILLS.items():
        if (front and front.casefold() == app.casefold()) or re.search(rf"\b{re.escape(app.casefold())}\b", text):
            out.extend(lines)
    return out[:6]
