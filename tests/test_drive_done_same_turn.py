"""Drive: no extra planner round trip at the end of a short task (skydive/done_check.py).

Before: "In Calculator compute 12*7" took two planner turns: the steps, then a turn only to read 84 and
write done. Now the Drive hint lets the planner end the step turn with done "84", and the brain confirms
the answer from the app's accessibility text read after the steps: no further model call. An answer
the screen contradicts gets one more planner turn; nothing to check leaves the usual path unchanged.
"""

import asyncio

import pytest

from freefall.brain.prompt import DRIVE_HINT
from freefall.skydive.done_check import claims, confirms, numbers

from brain_host import as_brain_host
from test_background_recovery import planner
from test_server import HEADER, ack, client, send, until
from test_step_shots import jpeg


# ------------------------------------------------------------------ the rule
def test_claims_are_the_numbers_the_answer_adds():
    assert claims("12 × 7 = 84", "In Calculator compute 12*7") == {"84"}
    assert claims("The result is 1,234.5", "add 1000 and 234.5") == {"12345"}
    assert claims("Done: the Dock hides again", "hide the dock") == set()
    assert claims("3 + 4 = 7", "add 3 and 4") == set()  # one digit: too common on screen to check
    assert numbers("12 x 7") == {"12", "7"}


def test_confirms():
    display = [{"role": "AXStaticText", "value": "84"}, {"role": "AXButton", "title": "7"}]
    assert confirms("12 × 7 = 84", "compute 12*7", display) is True
    assert confirms("12 × 7 = 85", "compute 12*7", display) is False
    assert confirms("all set", "compute 12*7", display) is None  # nothing claimed
    assert confirms("= 84", "compute 12*7", None) is None  # no table
    assert confirms("= 84", "compute 12*7", [{"role": "AXButton", "title": "Clear"}]) is None  # no text with numbers
    assert confirms("1,234", "x", [{"role": "AXStaticText", "value": "1.234"}]) is True  # locale separators


def test_the_drive_hint_asks_for_done_in_the_same_turn():
    assert "same turn" in DRIVE_HINT and "done" in DRIVE_HINT
    assert "never write wait" in DRIVE_HINT and "press #N" in DRIVE_HINT


# ------------------------------------------------------------------ end to end
W, H = 128, 96
KEYS = [dict(n=i + 1, role="AXButton", title=t, x=10 + 10 * i, y=60, w=8, h=8) for i, t in enumerate("17*=")]


def display(value, seq, name):
    els = [dict(n=1, role="AXStaticText", value=value, x=10, y=10, w=100, h=12)]
    els += [dict(e, n=e["n"] + 1) for e in KEYS]
    return dict(table=name, frame_seq=seq, frame=[W, H], elements=els)


async def _calculator(ws, s, result):
    """Answer like Calculator: every acting line changes the screen; the display shows `result`
    once Return is pressed. Returns the lines run, through done."""
    lines, seq = [], 18
    await send(ws, "ax.elements", **display("0", 17, "t0"))
    while True:
        c = (await until(ws, "computer.commands"))["cmds"][0]
        lines.append(c["line"])
        await ack(ws, c)
        shown = result if "press return" in lines else "0"
        await ws.send(HEADER.pack(1, 0.5, seq) + jpeg(("gray", "black", "white")[seq % 3], (W, H)))
        await send(ws, "media.frame.meta", seq=seq, display=7)
        await send(ws, "ax.elements", **display(shown, seq, f"t{seq}"))
        seq += 1
        if c["line"].startswith("done"):
            return lines


ONE_TURN = ['open "Calculator"', 'type "12*7"', "press return", 'done "12 × 7 = 84"']


@pytest.mark.parametrize("decider", ["local", "fake"])
def test_a_confirmed_answer_ends_the_task_after_one_planner_turn(monkeypatch, decider):
    as_brain_host(monkeypatch, "macos")
    seen = []
    planner(monkeypatch, [ONE_TURN, ['done "84"']], seen)
    asked = []
    if decider == "fake":
        from freefall.decide.fake import FakeDecider

        real = FakeDecider.decide

        async def decide(self, questions, **kw):
            asked.extend(q.name for q in questions)
            return await real(self, questions, **kw)

        monkeypatch.setattr(FakeDecider, "decide", decide)
        monkeypatch.setenv("FREEFALL_FAKE_ANSWERS", '{"risk": 0.0, "step_done": 0.0}')

    async def run():
        async with client("drive", platform="macos", drive_consent=True, capabilities=["ax.elements.front"]) as (ws, s):
            s.cfg.provider = "openrouter:test/planner"
            s.cfg.decider = decider
            await send(ws, "input.text.append", text="In Calculator compute 12*7")
            lines = await _calculator(ws, s, "84")
            await until(ws, "task.updated", state="done")
            return lines, s

    lines, s = asyncio.run(run())
    assert len(seen) == 1, "one planner turn"
    assert lines[-1] == 'done "12 × 7 = 84"'
    assert "step_done" not in asked  # a model decider was not asked either (it would have said not done)


def test_a_contradicted_answer_gets_one_more_turn(monkeypatch):
    as_brain_host(monkeypatch, "macos")
    seen = []
    planner(monkeypatch, [ONE_TURN, ['done "12 × 7 = 85"']], seen)

    async def run():
        async with client("drive", platform="macos", drive_consent=True, capabilities=["ax.elements.front"]) as (ws, s):
            s.cfg.provider = "openrouter:test/planner"
            await send(ws, "input.text.append", text="In Calculator compute 12*7")
            await _calculator(ws, s, "85")  # the screen disagrees with the planner's 84
            c = (await until(ws, "computer.commands"))["cmds"][0]
            assert c["line"] == 'done "12 × 7 = 85"'
            await ack(ws, c)
            await until(ws, "task.updated", state="done")

    asyncio.run(run())
    assert len(seen) == 2
    assert "does not show that answer" in seen[1][1]
