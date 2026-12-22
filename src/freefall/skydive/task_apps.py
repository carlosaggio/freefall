"""Fork (carlos/drive-privacy-typing-uitest): which apps belong to a Drive task, and nothing else shown.

The client's scoped picture holds the front window of whatever app is in front. That is not always the
task's: the app before the first `open`, one that comes forward by itself, or the one the user switches
to. TaskApps keeps the set of apps the task may look at:

- the app it started in (the one it names, else the one in front at the start);
- every app it opens with `open`, and the browser its web address opens in;
- an app a line of its own opens directly: a link opens a browser or a mail message, a file in Finder
  opens in its app, a control that names an app ("Show in Finder") opens that one;
- macOS's own permission and password prompts.

The brain reads the screen only through TaskFrames and TaskElements. A frame of any other app comes out
of them as a black one of the same size, with no app name, and its element table not at all, so no model,
step picture, final picture or log can get it. A frame counts as another app's until the client has said
whose it is.
"""

from __future__ import annotations

import asyncio
import plistlib
import re
from dataclasses import dataclass
from functools import lru_cache
from io import BytesIO
from pathlib import Path
from typing import Callable
from urllib.parse import urlsplit

from ..capture.ring import FrameRing
from ..commands import element_name
from ..types import Frame
from .guard import SYSTEM_PROMPT_APPS

BROWSERS = frozenset(
    {
        "safari", "safari technology preview", "google chrome", "google chrome beta", "google chrome dev",
        "google chrome canary", "chromium", "microsoft edge", "brave browser", "vivaldi", "opera", "arc", "dia",
        "firefox", "firefox developer edition", "firefox nightly", "orion", "zen", "zen browser", "chatgpt atlas",
        "comet",
    }
)  # fmt: skip
MAILERS = frozenset(
    {"mail", "microsoft outlook", "outlook", "spark", "spark mail", "airmail", "thunderbird", "mimestream"}
)
PROMPTS = {
    n.casefold() for n in SYSTEM_PROMPT_APPS | {"coreauthd", "LocalAuthenticationRemoteService", "authorizationhost"}
}
OPENS_WITHIN_S = 5.0  # an app that comes forward this long after the line that opens it is its result
URL_WITHIN_S = 15.0
JUDGE_S = 1.0  # how long a frame may wait for the client to say whose it is
BACK_WAIT_S = 3.0
_CLOSES = re.compile(r"^(?:quit|close|hide|minimi[sz]e|exit|keluar|tutup|sair|fechar|cerrar|salir)\b", re.I)
_CLOSE_KEYS = {"q", "w", "h", "m"}

OTHER_APP = "another app came to the front and stayed there. That app was not looked at or saved"
BACK = "Another app came to the front, so I brought {app} back once. It is in front now; look at it again and go on"
CLOSED = (
    "The task's window is closed or hidden and another app is in front, which is not shown: the picture is black on "
    'purpose. If that was the task, write done; else write open "App name" for the app you need'
)
BLACK = 'the picture this was planned on shows no app of this task. Write open "App name" first, or done'


@lru_cache(maxsize=256)
def _bundle_names(name: str) -> frozenset[str]:
    """What an installed app calls itself ("Visual Studio Code.app" runs as "Code")."""
    from . import scope

    out = set()
    for folder in (*scope.APP_FOLDERS, str(Path.home() / "Applications")):
        try:
            info = plistlib.loads((Path(folder) / f"{name}.app" / "Contents" / "Info.plist").read_bytes())
        except (OSError, ValueError, plistlib.InvalidFileException):
            continue
        out |= {v for k in ("CFBundleName", "CFBundleDisplayName") if isinstance(v := info.get(k), str) and v.strip()}
    return frozenset(out)


def _words(name: str) -> frozenset[str]:
    return frozenset(re.findall(r"\w+", name.casefold().removesuffix(".app")))


def same(shown: str | None, wanted: str | None) -> bool:
    """The app `shown` in a picture is the one called `wanted` ("Chrome" is "Google Chrome")."""
    if not shown or not wanted:
        return False
    a = _words(shown)
    for name in (wanted, *_bundle_names(wanted)):
        b = _words(name)
        if a and b and (a <= b or b <= a):
            return True
    return False


def site(url: str | None) -> str | None:
    """host:port of a web address."""
    try:
        u = urlsplit(url or "")
        return (
            f"{u.hostname}:{u.port or (443 if u.scheme == 'https' else 80)}".removeprefix("www.")
            if u.hostname
            else None
        )
    except ValueError:
        return None


def closes(cmd, el: dict | None) -> bool:
    """A line that closes, hides or quits a window or app: what comes forward after it is nobody's wish."""
    if cmd.verb == "press":
        keys = {str(k).lower() for k in cmd.args.get("keys", [])}
        return "cmd" in keys and bool(keys & _CLOSE_KEYS)
    return cmd.verb in ("click", "double", "el_press") and bool(el) and bool(_CLOSES.match(element_name(el)))


@lru_cache(maxsize=4)
def _black(width: int, height: int) -> bytes:
    from PIL import Image

    buf = BytesIO()
    Image.new("RGB", (width, height), "black").save(buf, "JPEG", quality=30)
    return buf.getvalue()


@dataclass
class _Expected:
    t: float
    until: float
    front: str | None  # in front before the line: it was not opened by it
    fits: Callable[[str], bool]


class TaskApps:
    def __init__(self, ring: FrameRing, elements=None) -> None:
        self.raw = ring
        self.store = elements  # the unfiltered element store
        self.names: list[str] = []
        self.floor = 0  # frames before this one are not the task's
        self.used_back = False
        self.closed_t: float | None = None
        self._expected: _Expected | None = None
        self._site: str | None = None
        self._ready = asyncio.Event()

    # ------------------------------------------------------------ the set
    def own(self, name: str | None) -> None:
        if name and not any(n.casefold() == name.casefold() for n in self.names):
            self.names.append(name)

    def start(self, seq: int = 0) -> None:
        """The task's first app is known: from frame `seq` on its pictures may be used."""
        self.floor = max(self.floor, seq)
        self._ready.set()

    def nothing(self) -> None:
        """The task ended before its app came up: no picture is its own."""
        if not self._ready.is_set():
            self.names, self._expected, self.floor = [], None, 1 << 40
            self._ready.set()

    async def started(self, timeout: float) -> bool:
        try:
            async with asyncio.timeout(timeout):
                await self._ready.wait()
        except TimeoutError:
            return False
        return True

    def acting(self, cmd, under: list[dict], t: float) -> None:
        """Just before a line runs: what may it open? `under`: the elements it lands on, smallest first."""
        front = (f.meta.get("app") if (f := self.raw.newest()) is not None else None) or None
        el = under[0] if under else None
        if closes(cmd, el):
            self.closed_t, self._expected = t, None
            return
        fits, wait = None, OPENS_WITHIN_S
        if cmd.verb == "open":
            self.closed_t = None
            text = str(cmd.args.get("text") or "").strip()
            if re.match(r"https?://", text, re.I):
                self._site, wait, front = site(text), URL_WITHIN_S, None
                fits = self._shows_site
            elif text.lower().startswith("mailto:"):
                fits, wait = (lambda a: a.casefold() in MAILERS | BROWSERS), URL_WITHIN_S
            elif text.lower().startswith("x-apple.systempreferences:"):
                self.own("System Settings")
        elif cmd.verb in ("click", "double", "el_press"):
            says = " ".join(element_name(e) for e in under if e.get("role") != "AXStaticText").casefold()
            if front and front.casefold() == "finder" and (cmd.verb == "double" or re.match(r"open\b", says)):
                fits = lambda a: True  # noqa: E731  (a document opens in an app only macOS knows)
            elif any(e.get("role") == "AXLink" for e in under):
                fits = lambda a: a.casefold() in BROWSERS | MAILERS  # noqa: E731
            elif re.search(r"\b(?:open|show|reveal|view|edit|buka)\b", says):
                fits = lambda a: a.casefold() in says  # noqa: E731
        elif cmd.verb == "press" and front and front.casefold() == "finder":
            keys = {str(k).lower() for k in cmd.args.get("keys", [])}
            if keys in ({"cmd", "o"}, {"cmd", "down"}):
                fits = lambda a: True  # noqa: E731
        if fits is not None:
            self._expected = _Expected(t, t + wait, front, fits)

    def _shows_site(self, app: str) -> bool:
        if app.casefold() in BROWSERS:
            return True
        t = getattr(self.store, "latest", None)
        return bool(t is not None and self._site and t.app == app and site((t.page or {}).get("url")) == self._site)

    def owns(self, app: str | None) -> bool:
        return bool(app) and (app.casefold() in PROMPTS or any(same(app, n) for n in self.names))

    @staticmethod
    def judged(f: Frame) -> bool:
        return bool(f.meta.get("meta_received"))

    def belongs(self, f: Frame) -> bool:
        if not self._ready.is_set() or f.seq < self.floor or not self.judged(f):
            return False
        app = f.meta.get("app")
        if not app:
            return f.meta.get("windows") == 0  # the client's own black picture
        if self.owns(app):
            return True
        e = self._expected
        if e is not None and e.t <= f.t <= e.until and app != e.front and e.fits(app):
            self.own(app)
            return True
        return False

    # ------------------------------------------------------------ frames
    def view(self, f: Frame | None) -> Frame | None:
        if f is None or self.belongs(f):
            return f
        kept = {
            k: f.meta[k]
            for k in ("display", "client_ts", "captured", "hold_generation", "meta_received")
            if k in f.meta
        }
        return Frame(
            _black(f.width, f.height), f.width, f.height, f.t, seq=f.seq, display=f.display, changed=f.changed,
            meta={**kept, "windows": 0, "withheld": True},
        )  # fmt: skip

    async def newest(self, timeout: float = JUDGE_S) -> Frame | None:
        """The newest frame as the client sent it, once it is known whose it is."""
        last = self.raw.newest()
        if last is None or self.judged(last):
            return last
        await self.raw.wait_for(lambda f: f.seq >= last.seq and self.judged(f), timeout)
        return self.raw.newest()

    def here(self) -> bool:
        """The newest frame that says whose it is belongs to the task."""
        f = next((f for f in reversed(self.raw.latest(1 << 16)) if self.judged(f)), None)
        return f is None or self.belongs(f)


def withheld(f: Frame | None) -> bool:
    return f is None or bool(f.meta.get("withheld"))


class TaskFrames:
    """The frame ring as a task may see it. Same interface; another app's frame is black."""

    def __init__(self, apps: TaskApps) -> None:
        self.apps, self.raw = apps, apps.raw

    seq = property(lambda self: self.raw.seq)
    changes = property(lambda self: self.raw.changes)
    last_changed_t = property(lambda self: self.raw.last_changed_t)

    def notify(self) -> None:
        self.raw.notify()

    def drop_before(self, seq: int) -> None:
        self.raw.drop_before(seq)

    def latest(self, n: int = 1) -> list[Frame]:
        if n <= 0:
            return []
        every = self.raw.latest(1 << 16)
        known = [f for f in every if self.apps.judged(f)] or every[-1:]
        out = [self.apps.view(f) for f in known[-n:]]
        return [f for f in out[:-1] if not withheld(f)] + out[-1:]

    def newest(self) -> Frame | None:
        return next(iter(self.latest(1)), None)

    def changed_after(self, t: float) -> Frame | None:
        return next((self.apps.view(f) for f in self.raw.latest(1 << 16) if f.changed and f.t > t), None)

    async def wait_for(self, predicate, timeout: float, poll: float | None = None) -> Frame | None:
        found = await self.raw.wait_for(lambda f: self.apps.judged(f) and predicate(self.apps.view(f)), timeout, poll)
        return self.apps.view(found)

    async def wait_first(self, timeout: float = 5.0) -> Frame | None:
        if await self.raw.wait_first(timeout) is None:
            return None
        await self.apps.newest()
        return self.newest()

    wait_change_after = FrameRing.wait_change_after


class TaskElements:
    """The element store as a task may see it: no table of another app."""

    def __init__(self, store, apps: TaskApps) -> None:
        self._store, self._apps = store, apps

    def __getattr__(self, name):
        return getattr(self._store, name)

    def _mine(self, table):
        if table is None:
            return None
        if table.app is not None:
            ok = self._apps.owns(table.app)
        else:  # the frame it was read for says whose it is
            f = next((f for f in self._apps.raw.latest(1 << 16) if f.seq == table.frame_seq), None)
            ok = not len(table) or f is None or self._apps.belongs(f)
        return table if ok else None

    @property
    def latest(self):
        return self._mine(self._store.latest)

    def for_frame(self, width: int, height: int):
        return self._mine(self._store.for_frame(width, height))

    async def wait_for(self, seq: int, width: int, height: int, timeout: float = 0.3):
        return self._mine(await self._store.wait_for(seq, width, height, timeout=timeout))
