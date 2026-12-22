"""Fast slot for the yes/no safety check, with a cache and a fallback.

Fork addition (carlos/skydive-grade). Spec:

    fast:<provider spec>[||<fallback decider spec>]

e.g. `fast:claude-cli:haiku` or `fast:claude-cli:haiku||openai:gpt-6-luna`.
The fast slot asks the provider for JSON answers (`structured.py`), so any
provider works; the intended one is the user's own subscription through the
`claude` CLI with a small model at low effort, or the ChatGPT plan through
Codex. No local model is required.

Rules, so the gate is never weakened:
- The fast slot has its own short timeout (`fast_timeout_s`, under the gate's
  own). When it times out or cannot be reached, the fallback decider answers
  (the current path). With no fallback the error propagates and the gate uses
  its offline check, exactly as for any failed decider.
- A fast slot that answers with something unusable raises MalformedDecision:
  the gate asks. It is never sent to the fallback, so a broken model cannot
  shop for a lower score.
- The cache holds only well-formed answers, keyed by the exact questions,
  text and image bytes, for `ttl_s`. The same action on the same pixels gets
  the same score; any change in the screen or the line is a miss. The floor,
  the deny rules and the confirmations in the gate are applied after the
  score, as before, so a cached score can never skip them.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from collections import OrderedDict
from typing import Sequence

from .base import Answer, Decider, Frame, MalformedDecision, Question


# The recommended safety decider on the Claude subscription: Haiku at low effort, cached; when it is slow
# or unreachable, Sonnet at medium effort. Set it as `decider` in the user's config (with risk_timeout_s
# long enough for the fallback). The gate's threshold stays at its conservative default.
RECOMMENDED = "fast:claude-cli:haiku@low||structured:claude-cli:sonnet@medium"


def _key(questions: Sequence[Question], text: str, images: Sequence[Frame], state: dict | None) -> str:
    h = hashlib.sha256()
    spec = [(q.name, q.kind, q.instructions, q.options, q.levels) for q in questions]
    h.update(json.dumps([spec, text, state], sort_keys=True, default=str).encode())
    for f in images:
        h.update(b"\0img\0")
        h.update(f.jpeg)
    return h.hexdigest()


class FastSlotDecider:
    def __init__(
        self,
        primary: Decider,
        fallback: Decider | None = None,
        *,
        fast_timeout_s: float = 1.5,
        ttl_s: float = 120.0,
        max_entries: int = 256,
        clock=time.monotonic,
    ):
        self.primary = primary
        self.fallback = fallback
        self.fast_timeout_s = fast_timeout_s
        self.ttl_s = ttl_s
        self.max_entries = max_entries
        self._clock = clock
        self._cache: OrderedDict[str, tuple[float, list[Answer]]] = OrderedDict()
        self.hits = 0
        self.misses = 0
        self.fallbacks = 0
        fb = f"||{getattr(fallback, 'name', 'fallback')}" if fallback is not None else ""
        self.name = f"fast:{getattr(primary, 'name', 'decider')}{fb}"
        # Text-only if either side is: the gate then keeps the offline floor.
        self.text_only = bool(getattr(primary, "text_only", False) or getattr(fallback, "text_only", False))

    def _get(self, key: str) -> list[Answer] | None:
        row = self._cache.get(key)
        if row is None:
            return None
        at, answers = row
        if self._clock() - at > self.ttl_s:
            del self._cache[key]
            return None
        self._cache.move_to_end(key)
        return [Answer(**{**a.__dict__, "latency_ms": 0.0, "backend": a.backend + " (cached)"}) for a in answers]

    def _put(self, key: str, answers: list[Answer]) -> None:
        self._cache[key] = (self._clock(), answers)
        self._cache.move_to_end(key)
        while len(self._cache) > self.max_entries:
            self._cache.popitem(last=False)

    async def decide(
        self,
        questions: list[Question],
        *,
        text: str = "",
        images: Sequence[Frame] = (),
        state: dict | None = None,
    ) -> list[Answer]:
        key = _key(questions, text, images, state)
        cached = self._get(key)
        if cached is not None:
            self.hits += 1
            return cached
        self.misses += 1
        try:
            async with asyncio.timeout(self.fast_timeout_s):
                answers = await self.primary.decide(questions, text=text, images=images, state=state)
        except MalformedDecision:
            raise
        except ValueError as exc:
            # structured.py raises ValueError for a reply it cannot read: the
            # model answered, with nothing usable. Fail closed (the gate asks).
            raise MalformedDecision(f"fast slot reply unusable: {type(exc).__name__}") from None
        except asyncio.CancelledError:
            raise
        except Exception:
            if self.fallback is None:
                raise
            self.fallbacks += 1
            return await self.fallback.decide(questions, text=text, images=images, state=state)
        self._put(key, answers)
        return answers


def create(spec_rest: str, config):
    from . import get_decider
    from .structured import StructuredDecider
    from ..providers import get_provider

    primary_spec, _, fallback_spec = spec_rest.partition("||")
    primary_spec = primary_spec.strip()
    if not primary_spec:
        from ..config import ConfigError

        raise ConfigError("fast: needs a provider spec, e.g. fast:claude-cli:haiku")
    # No route chain under the safety check: the ChatGPT plan's Codex lock-down returns command lines,
    # not JSON answers (measured 21 Dec). A failed check goes to the fallback, else the offline check.
    primary = StructuredDecider(get_provider(primary_spec, config, chain=False))
    fallback = get_decider(fallback_spec.strip(), config) if fallback_spec.strip() else None
    # Fork (carlos/drive-10x): `fast_timeout_s` in the config (default 1.5 s). Measured 22 Dec on the
    # Mac mini: Haiku 5.5 answers a risk or step_done question with the screenshot in 1.2-1.5 s, so at
    # 1.5 s half the answers were lost and done could not be verified.
    timeout = float(getattr(config, "fast_timeout_s", 1.5) or 1.5)
    return FastSlotDecider(primary, fallback, fast_timeout_s=timeout)
