"""Fork (carlos/drive-privacy-typing-uitest): what Drive's pictures show, on the brain's side.

The Mac client (capability `capture.scoped`) sends only the front window of the app in front; all else is
black (app/Sources/FreefallCore/DriveScope.swift). Two things follow here: the planner is told so, and a task
that names its app starts in that app, so whatever happened to be in front before is never in a picture.
"""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path

APP_FOLDERS = ("/Applications", "/Applications/Utilities", "/System/Applications", "/System/Applications/Utilities")
WAIT_S = 6.0  # for the first picture of the app just opened
PAGE_WAIT_S = 2.0  # and in a browser, for the page itself, before whatever the browser shows counts

_BEFORE = r"(?:\b(?P<how>in|on|using|use|open|launch|start|via|with|to)\s+(?:the\s+)?(?P<app>app\s+)?[\"'“‘]?)"
# "in Notes field", "open Calendar tab": a part of some other app that shares an app's name.
_AFTER = r"(?![\w-])(?!\s+(?:tab|page|section|field|column|panel|menu|button|folder|view|list|sheet|link)s?\b)"
_URL = re.compile(r"https?://[^\s\"'<>)\]]+")


@lru_cache(maxsize=1)
def installed_apps() -> tuple[str, ...]:
    names = set()
    for folder in (*APP_FOLDERS, str(Path.home() / "Applications")):
        try:
            names.update(p.stem for p in Path(folder).iterdir() if p.suffix == ".app")
        except OSError:
            continue
    names.discard("Freefall")
    return tuple(sorted(names, key=len, reverse=True))


# "click on Home, then on Contact", "scroll down to News", "go to News": the name is a place on a page.
_CLICKS = re.compile(
    r"\b(?:(?:double-?|right-?)?click|tap|press|hit|select|choose|pick|hover|scroll|klik|tekan|pilih|clique|clica|clic)\b", re.I
)
_WEB = re.compile(r"\b(?:web ?site|web ?page|site|page|navigation|menu|links?|tab|situs|halaman)\b|https?://", re.I)
# Apps whose names are also ordinary page names.
_PAGE_NAMES = frozenset(
    {"home", "news", "contacts", "books", "music", "photos", "maps", "stocks", "weather", "tips", "podcasts", "tv", "games",
     "phone", "journal", "store", "calendar", "messages", "notes", "reminders", "shortcuts", "image playground", "clock"}
)  # fmt: skip


def _place_on_a_page(task: str, m: re.Match, name: str) -> bool:
    """The name after "on" or "to" is something to click, not the app to work in."""
    if m.group("app"):
        return False  # "the app News"
    how = m.group("how").lower()
    sentence = re.split(r"[.;!?\n]", task[: m.start()])[-1]
    if how in ("on", "to"):
        return bool(_CLICKS.search(sentence)) or (name.lower() in _PAGE_NAMES and bool(_WEB.search(task)))
    return False


def named_app(task: str, names=None) -> str | None:
    """The installed app `task` says to work in, the first one named; None when it names none."""
    best = None
    for name in installed_apps() if names is None else sorted(names, key=len, reverse=True):
        short = name.removeprefix("Google ").removeprefix("Microsoft ")
        for said in dict.fromkeys((name, short)):
            for m in re.finditer(rf"(?i:{_BEFORE}){re.escape(said)}{_AFTER}", task):
                if _place_on_a_page(task, m, name):
                    continue
                at = m.end()
                if best is None or at < best[0]:
                    best = (at, name)
                break
    return best[1] if best else None


def first_url(task: str) -> str | None:
    m = _URL.search(task)
    return m.group(0).rstrip(".,;:") if m else None


def same_app(a: str | None, b: str | None) -> bool:
    return bool(a and b) and a.casefold().removesuffix(".app") == b.casefold().removesuffix(".app")


def note(meta: dict) -> str:
    app = meta.get("app")
    if meta.get("windows") == 0 or not app:
        shown = "No window is shown now, so the screenshot is black."
    else:
        shown = f"Shown now: {app}."
    return (
        f"Screenshots show only the front window of the app in front; the rest of the screen is black on purpose. {shown} "
        'To work in another app write open "App name"; never click a black area.'
    )
