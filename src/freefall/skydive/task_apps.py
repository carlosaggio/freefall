"""Fork (carlos/drive-privacy-typing-uitest): which apps belong to a Drive task, and nothing else shown.

The client's scoped picture holds the front window of whatever app is in front. That is not always the
task's: the app before the first `open`, one that comes forward by itself, or the one the user switches
to. TaskApps keeps the set of apps the task may look at:

- the app it started in (the one it names, else the one in front at the start);
- every app it opens with `open`; for a web or mail address, the app the client says opened it;
- macOS's own permission and password prompts.

Nothing is guessed: an app that comes forward after a link or a file was pressed may have come by itself.
The planner opens it by name when it needs it. Names are compared whole ("Mail" is not "Spark Mail").

The brain reads the screen only through TaskFrames and TaskElements. A frame of any other app comes out
of them as a black one of the same size, with no app name, and its element table not at all, so no model,
step picture, final picture or log can get it. A frame counts as another app's until the client has said
whose it is.
"""

from __future__ import annotations

import asyncio
import plistlib
import re
from functools import lru_cache
from io import BytesIO
from pathlib import Path
from urllib.parse import urlsplit

from ..capture.ring import FrameRing
from ..commands import element_name
from ..types import Frame
from .guard import SYSTEM_PROMPT_APPS

PROMPTS = {
    n.casefold() for n in SYSTEM_PROMPT_APPS | {"coreauthd", "LocalAuthenticationRemoteService", "authorizationhost"}
}
JUDGE_S = 1.0  # how long a frame may wait for the client to say whose it is
BACK_WAIT_S = 3.0  # to bring the task's app back, the client's answer included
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


def _name(name: str) -> str:
    return " ".join(name.replace("\u200e", "").split()).casefold().removesuffix(".app")


def same(shown: str | None, wanted: str | None) -> bool:
    """The app `shown` in a picture is the one called `wanted`: the whole name, or what that app's bundle
    calls itself."""
    if not shown or not wanted:
        return False
    return _name(shown) in {_name(n) for n in (wanted, *_bundle_names(wanted))}


def host_name(host: str | None) -> str:
    """One name for one host: without "www.", and this Mac is 127.0.0.1 however it is written."""
    host = (host or "").casefold().removeprefix("www.")
    return "127.0.0.1" if host in ("localhost", "::1") else host


def same_site(a: str | None, b: str | None) -> bool:
    """Two web addresses of one site: the same host ("www." aside) on the same port. A subdomain is another
    site: mail.google.com is not what a test of google.com asked for."""

    def host(url):
        try:
            u = urlsplit(url or "")
            return host_name(u.hostname), u.port if u.port not in (80, 443) else None
        except ValueError:
            return "", None

    (x, p), (y, q) = host(a), host(b)
    return bool(x) and (x, p) == (y, q)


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


class TaskApps:
    def __init__(self, ring: FrameRing) -> None:
        self.raw = ring
        self.names: list[str] = []
        self.floor = 0  # frames before this one are not the task's
        self.used_back = False
        self.closed_t: float | None = None
        self._ready = asyncio.Event()

    # ------------------------------------------------------------ the set
    def own(self, name: str | None) -> None:
        if name and not any(_name(n) == _name(name) for n in self.names):
            self.names.append(name)

    def start(self, seq: int = 0) -> None:
        """The task's first app is known: from frame `seq` on its pictures may be used."""
        self.floor = max(self.floor, seq)
        self._ready.set()

    def nothing(self) -> None:
        """The task ended before its app came up: no picture is its own."""
        if not self._ready.is_set():
            self.names, self.floor = [], 1 << 40
            self._ready.set()

    async def started(self, timeout: float) -> bool:
        try:
            async with asyncio.timeout(timeout):
                await self._ready.wait()
        except TimeoutError:
            return False
        return True

    def acting(self, cmd, el: dict | None, t: float) -> None:
        """Just before a line runs on `el`: does it close the task's own window?"""
        if closes(cmd, el):
            self.closed_t = t
        elif cmd.verb == "open":
            self.closed_t = None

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
        return self.owns(app)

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

    def owner(self, table) -> bool | None:
        """Is this table one of the task's apps'? None while nothing says whose it is."""
        if not self._apps._ready.is_set():
            return None
        if table.app is not None:
            return self._apps.owns(table.app)
        f = next((f for f in self._apps.raw.latest(1 << 16) if f.seq == table.frame_seq), None)
        return self._apps.belongs(f) if f is not None and self._apps.judged(f) else None

    def mine(self, table):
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
        return self.mine(self._store.latest)

    def for_frame(self, width: int, height: int):
        return self.mine(self._store.for_frame(width, height))

    async def wait_for(self, seq: int, width: int, height: int, timeout: float = 0.3):
        return self.mine(await self._store.wait_for(seq, width, height, timeout=timeout))
