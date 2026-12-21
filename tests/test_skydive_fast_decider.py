"""Fork: the fast slot for the safety check (decide/fast.py). Fake deciders only."""

import asyncio

import pytest

from freefall.decide import get_decider
from freefall.decide import base as q
from freefall.decide.base import Answer, MalformedDecision
from freefall.decide.fast import FastSlotDecider
from freefall.decide.fake import FakeDecider
from freefall.safety.gate import SafetyGate
from freefall.commands import parse_line
from freefall.types import Frame


class Slow:
    name = "slow"

    def __init__(self, delay=5.0):
        self.delay = delay
        self.n = 0

    async def decide(self, questions, **kw):
        self.n += 1
        await asyncio.sleep(self.delay)
        return [Answer(questions[0].name, "score", score=0)]


class Broken:
    name = "broken"

    async def decide(self, questions, **kw):
        raise ValueError("Decision reply is not a JSON answers object")


class Counting(FakeDecider):
    def __init__(self, answers):
        super().__init__(answers)
        self.n = 0

    async def decide(self, questions, **kw):
        self.n += 1
        return await super().decide(questions, **kw)


def test_spec_builds_a_fast_slot_with_a_fallback():
    d = get_decider("fast:claude-cli:haiku||local")
    assert isinstance(d, FastSlotDecider)
    assert d.name.startswith("fast:structured:claude-cli:haiku||")


def test_a_timeout_falls_back_to_the_current_path():
    fb = Counting({"risk": 4})
    d = FastSlotDecider(Slow(), fb, fast_timeout_s=0.05)
    a = asyncio.run(d.decide([q.risk()], text="click Send"))
    assert a[0].score == 4 and fb.n == 1 and d.fallbacks == 1


def test_without_a_fallback_the_error_reaches_the_gate():
    d = FastSlotDecider(Slow(), None, fast_timeout_s=0.05)
    with pytest.raises(TimeoutError):
        asyncio.run(d.decide([q.risk()], text="x"))


def test_an_unusable_answer_fails_closed_and_never_shops_the_fallback():
    fb = Counting({"risk": 0})
    d = FastSlotDecider(Broken(), fb)
    with pytest.raises(MalformedDecision):
        asyncio.run(d.decide([q.risk()], text="x"))
    assert fb.n == 0


def test_cache_hits_only_on_identical_text_and_pixels():
    inner = Counting({"risk": 1})
    d = FastSlotDecider(inner)
    f1, f2 = Frame(b"a", 1, 1, 0.0), Frame(b"b", 1, 1, 0.0)

    async def go():
        await d.decide([q.risk()], text="click 1 1", images=[f1])
        await d.decide([q.risk()], text="click 1 1", images=[f1])
        await d.decide([q.risk()], text="click 1 1", images=[f2])
        await d.decide([q.risk()], text="click 2 2", images=[f1])

    asyncio.run(go())
    assert inner.n == 3 and d.hits == 1


def test_cache_expires():
    now = [0.0]
    inner = Counting({"risk": 1})
    d = FastSlotDecider(inner, ttl_s=10, clock=lambda: now[0])

    async def go():
        await d.decide([q.risk()], text="x")
        now[0] = 11
        await d.decide([q.risk()], text="x")

    asyncio.run(go())
    assert inner.n == 2


def test_a_cached_low_score_never_skips_the_name_floor():
    # The fast slot scores button "Delete selected" as harmless; the gate's
    # floor still asks, also on the cached second call.
    d = FastSlotDecider(Counting({"risk": 0}))
    gate = SafetyGate(d)
    table_el = {"n": 4, "role": "AXButton", "title": "Delete selected", "x": 10, "y": 10, "w": 50, "h": 20}
    from freefall.elements import ElementTable

    table = ElementTable("t", 1, 100, 100, {4: table_el})
    cmd = parse_line("press #4", width=100, height=100, elements=table)

    async def go():
        return [await gate.assess(cmd), await gate.assess(cmd)]

    v1, v2 = asyncio.run(go())
    assert v1.action == v2.action == "confirm"
    assert d.hits == 1
