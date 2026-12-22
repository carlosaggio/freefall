"""Drive: an element line the client could not run is feedback, not the end of the task.

Found live on the Mac mini (22 Dec 2026, build e3ef421, Drive, Sonnet planner, local decider). Task: "In
System Settings, switch on 'Automatically hide and show the Dock', then switch it off again". After a
search in Settings the planner wrote `press #7` on the switch; the client refused it before acting and
the whole task stopped at 191 s ("Task stopped: command failed or denied").

Now a refused element line (element changed or gone, a table the client dropped, no AX focus on the fast
path, a covered centre) goes back to the planner with the reason and the task goes on, at most
MAX_ELEMENT_RECOVERIES times in a row. Unchanged: off_target_element (it can follow a real click), gate
denials and declined confirmations still end the step and stop the task.
"""

import asyncio

import pytest

from freefall.server.dispatch import (
    ELEMENT_HINTS,
    MAX_ELEMENT_RECOVERIES,
    element_recoverable,
)

from brain_host import as_brain_host
from test_background_recovery import planner, refuse
from test_server import HEADER, ack, client, send, until

from io import BytesIO

from PIL import Image

W, H = 128, 96
SWITCH = dict(n=1, role="AXCheckBox", title="Automatically hide and show the Dock", value="0", x=60, y=40, w=20, h=8)


def frame(seq, color="white"):
    buf = BytesIO()
    Image.new("RGB", (W, H), color).save(buf, "JPEG")
    return HEADER.pack(1, 0.5, seq) + buf.getvalue()


def table(seq, name="t1", els=(SWITCH,)):
    return dict(table=name, frame_seq=seq, frame=[W, H], elements=[dict(e) for e in els])


# ------------------------------------------------------------------ the rule
@pytest.mark.parametrize("code", sorted(ELEMENT_HINTS))
def test_element_refusals_are_feedback_in_drive(code):
    for verb in ("el_press", "el_type", "el_focus"):
        assert element_recoverable(code, "drive", verb) == ELEMENT_HINTS[code]
        assert element_recoverable(f"{code}: element gone", "drive", verb) == ELEMENT_HINTS[code]


def test_what_stays_fail_closed():
    # off_target_element can follow a real click (macOS type #N); denials carry no client error.
    for error in ("off_target_element", "denied: risky", "target_changed", "deny", "", None, "anything else"):
        assert element_recoverable(error, "drive", "el_press") is None
    # Only element lines, only Drive.
    assert element_recoverable("stale_target", "drive", "click") is None
    assert element_recoverable("stale_target", "background", "el_press") is None
    assert element_recoverable("stale_target", "guide", "el_press") is None
    assert MAX_ELEMENT_RECOVERIES >= 1


# ------------------------------------------------------------------ end to end
async def _ack_until_done(ws):
    lines = []
    while True:
        c = await _next_cmd(ws)
        lines.append(c["line"])
        await ack(ws, c)
        if c["line"].startswith("done"):
            return lines


def _drive_session():
    return client("drive", platform="macos", drive_consent=True, capabilities=["ax.elements.front"])


async def _next_cmd(ws):
    return (await until(ws, "computer.commands"))["cmds"][0]


def test_a_failed_switch_press_is_replanned_and_the_task_finishes(monkeypatch):
    as_brain_host(monkeypatch, "macos")
    seen = []
    planner(monkeypatch, [["press #1"], ["press #1", 'done "switched on"']], seen)

    async def run():
        async with _drive_session() as (ws, s):
            s.cfg.provider = "openrouter:test/planner"
            await send(ws, "ax.elements", **table(17))
            await asyncio.sleep(0.05)
            await send(
                ws, "input.text.append", text="In System Settings switch on Automatically hide and show the Dock"
            )
            first = await _next_cmd(ws)
            assert first["line"] == "press #1" and first["element"]["table"] == "t1"
            await refuse(ws, first, "stale_target")
            # The client sends the next frame and its table; the planner plans on them.
            await ws.send(frame(18, "gray"))
            await send(ws, "media.frame.meta", seq=18, display=7)
            await send(ws, "ax.elements", **table(18, "t2"))
            second = await _next_cmd(ws)
            assert second["line"] == "press #1" and second["element"]["table"] == "t2"
            await ack(ws, second)
            await ws.send(frame(19, "black"))  # the switch moved
            await send(ws, "media.frame.meta", seq=19, display=7)
            lines = await _ack_until_done(ws)
            assert lines[-1].startswith("done")
            await until(ws, "task.updated", state="done")
            assert not s.stopped

    asyncio.run(run())
    feedback = seen[1][1]
    assert "press #1 did not run (stale_target)" in feedback and "this turn's Elements list" in feedback


@pytest.mark.parametrize("code", ["ax_focus_failed", "off_target_window: blocked by another app's window"])
def test_other_element_refusals_need_no_new_frame(monkeypatch, code):
    as_brain_host(monkeypatch, "macos")
    seen = []
    planner(monkeypatch, [["press #1"], ['done "ok"']], seen)

    async def run():
        async with _drive_session() as (ws, s):
            s.cfg.provider = "openrouter:test/planner"
            await send(ws, "ax.elements", **table(17))
            await asyncio.sleep(0.05)
            await send(ws, "input.text.append", text="switch on the dock setting")
            await refuse(ws, await _next_cmd(ws), code)
            done = await _next_cmd(ws)
            assert done["line"].startswith("done")
            await ack(ws, done)
            await until(ws, "task.updated", state="done")

    asyncio.run(run())
    assert f"did not run ({code.split(':')[0]})" in seen[1][1]


def test_element_recovery_is_bounded(monkeypatch):
    as_brain_host(monkeypatch, "macos")
    seen = []
    # Different lines each turn, so the repeat guards (one retry of the same line) do not stop it first.
    planner(monkeypatch, [["press #1"], ["focus #1"], ['type #1 "a"'], ['type #1 "b"'], ['type #1 "c"']], seen)

    async def run():
        async with _drive_session() as (ws, s):
            s.cfg.provider = "openrouter:test/planner"
            await send(ws, "ax.elements", **table(17))
            await asyncio.sleep(0.05)
            await send(ws, "input.text.append", text="switch on the dock setting")
            for _ in range(MAX_ELEMENT_RECOVERIES + 1):
                await refuse(ws, await _next_cmd(ws), "ax_focus_failed")
            await until(ws, "task.updated", state="stopped")
            assert s.stopped

    asyncio.run(run())
    assert len(seen) == MAX_ELEMENT_RECOVERIES + 1


def test_off_target_element_still_stops_the_task(monkeypatch):
    as_brain_host(monkeypatch, "macos")
    seen = []
    planner(monkeypatch, [["press #1"], ['done "ok"']], seen)

    async def run():
        async with _drive_session() as (ws, s):
            s.cfg.provider = "openrouter:test/planner"
            await send(ws, "ax.elements", **table(17))
            await asyncio.sleep(0.05)
            await send(ws, "input.text.append", text="switch on the dock setting")
            await refuse(ws, await _next_cmd(ws), "off_target_element")
            await until(ws, "task.updated", state="stopped")
            assert s.stopped

    asyncio.run(run())
    assert len(seen) == 1
