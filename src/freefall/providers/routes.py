"""An ordered chain of model routes with quiet fallback. Fork addition (carlos/skydive-grade).

Spec: `routes:` uses the user's `route_order` from the config (user config only), for example

    route_order = ["anthropic:claude-haiku-5-5", "chatgpt:"]

Each turn goes to the first route that is not resting. When a route refuses for billing or a usage
limit (Anthropic 402, "credit balance is too low", a spend or usage limit; the ChatGPT plan's usage
limit), it rests for `REST_S` (6 hours) and the same turn goes, quietly, to the next route, with one
line in the log. After the rest it is tried again. Only routes in the list are ever used: nothing
falls through to another paid route, and the ChatGPT plan runs only through the user's Codex sign-in.
The rest times are kept in `~/.freefall/route-rest.json` (0600), so new tasks follow the same order.
A route that fails for any other reason (network, a bad request) is not rested: the error is raised
as before, so the brain's own blip retry and error report still apply.
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path
from typing import AsyncIterator, Callable, Sequence

from .base import Frame, Message, ProviderError, ToolSpec

REST_S = 6 * 3600
LIMIT_TEXT = re.compile(
    r"credit balance is too low|billing|spend(?:ing)? limit|usage limit|insufficient[_ ]quota|quota exceeded|"
    r"you've hit your usage limit|usage_limit_reached|plan limit|monthly limit|out of credits?",
    re.I,
)


def limit_refusal(exc: BaseException) -> bool:
    """A refusal for money or plan limits, not a blip: move to the next route."""
    seen: set[int] = set()
    e: BaseException | None = exc
    while e is not None and id(e) not in seen:
        seen.add(id(e))
        if isinstance(e, ProviderError):
            if getattr(e, "status", None) == 402:
                return True
            if getattr(e, "status", None) in (400, 403, 429, None) and LIMIT_TEXT.search(str(e)):
                return True
        e = e.__cause__ or e.__context__
    return False


NO_KEY = re.compile(r"\bno [A-Za-z]+ API key\b|not signed in|not logged in", re.I)


def unavailable(exc: BaseException) -> bool:
    """The route cannot be used yet (no key saved, a refused key, not signed in): skip it this turn,
    without resting it, so it is used as soon as the key is there."""
    return isinstance(exc, ProviderError) and (getattr(exc, "status", None) in (401, 403) and not LIMIT_TEXT.search(str(exc)) or bool(NO_KEY.search(str(exc))))


class RestBook:
    def __init__(self, path: Path | None = None, clock: Callable[[], float] = time.time):
        self.path = path
        self.clock = clock
        self.until: dict[str, float] = {}
        if path is not None and path.exists():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                self.until = {str(k): float(v) for k, v in data.items()} if isinstance(data, dict) else {}
            except (OSError, ValueError, TypeError):
                self.until = {}

    def resting(self, name: str) -> bool:
        return self.until.get(name, 0.0) > self.clock()

    def rest(self, name: str, seconds: float = REST_S) -> None:
        self.until[name] = self.clock() + seconds
        if self.path is None:
            return
        try:
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(self.until, fh)
            os.replace(tmp, self.path)
        except OSError:
            pass


class RouteChain:
    supports_audio_in = False

    def __init__(self, routes: list, book: RestBook, log: Callable[[str], None] | None = None):
        if not routes:
            raise ProviderError("routes: route_order is empty")
        self.routes = routes
        self.book = book
        self.log = log or (lambda line: print(line, file=sys.stderr, flush=True))
        self.name = "routes:" + ">".join(r.name for r in routes)
        self.supports_images = all(getattr(r, "supports_images", False) for r in routes)
        self.coordinate_space = getattr(routes[0], "coordinate_space", "pixels")
        self.used = routes[0]

    @property
    def timing(self):
        return getattr(self.used, "timing", None)

    async def warm(self) -> None:
        for r in self.routes:
            if not self.book.resting(r.name) and hasattr(r, "warm"):
                try:
                    await r.warm()
                except Exception:
                    pass
                return

    async def stream(
        self,
        messages: list[Message],
        *,
        images: Sequence[Frame] = (),
        tools: Sequence[ToolSpec] = (),
        max_tokens: int = 800,
    ) -> AsyncIterator[str]:
        open_routes = [r for r in self.routes if not self.book.resting(r.name)]
        if not open_routes:
            raise ProviderError("every model route is resting after a billing or usage limit; it retries within 6 hours")
        last: BaseException | None = None
        for route in open_routes:
            self.used = route
            sent = False
            try:
                async for delta in route.stream(messages, images=images, tools=tools, max_tokens=max_tokens):
                    sent = True
                    yield delta
                return
            except ProviderError as exc:
                if not sent and unavailable(exc) and route is not open_routes[-1]:
                    last = exc
                    continue
                if sent or not limit_refusal(exc):
                    raise
                self.book.rest(route.name)
                self.log(f"route {route.name} hit a billing or usage limit; using the next route for 6 hours")
                last = exc
        raise ProviderError("every model route hit a billing or usage limit") from last


def create(rest: str, config) -> RouteChain:
    from . import get_provider

    order = list(getattr(config, "route_order", []) or [])
    if rest:
        order = [s.strip() for s in rest.split(">") if s.strip()]
    if any(s.split(":", 1)[0] == "routes" for s in order):
        raise ProviderError("routes: a route cannot be another route chain")
    book = RestBook(Path.home() / ".freefall" / "route-rest.json")
    return RouteChain([get_provider(s, config, chain=False) for s in order], book)
