"""Drive: a click whose target changed is looked at again, and a Send never fires twice.

Live, 22 Dec 2026 (run 20261222-224840): the planner typed the address and the subject, then clicked
Send. Typing had moved the element list on, the click was refused with "the target changed after
approval; ask again" although nobody had approved anything (Drive answers itself), and the task ended.
"""

import asyncio

import pytest

from freefall.commands import parse_line
from freefall.safety.gate import SafetyGate, Verdict
from freefall.server.dispatch import DRIVE_LOOK_HINTS, MAX_UNVERIFIED_TYPES, drive_look, stale
from freefall.skydive import guard
from freefall.skydive.send_once import SENT_ALREADY, SendOnce, send_name
from freefall.types import Frame

from brain_host import as_brain_host
from test_background_recovery import planner, refuse
from test_drive_element_recovery import H, W, _drive_session, _next_cmd, frame
from test_server import ack, send, until

FIELD = dict(n=1, role="AXTextField", title="Subject", x=10, y=10, w=60, h=8)
SEND = dict(n=2, role="AXButton", title="Send \u202a(\u2318Enter)\u202c", x=20, y=60, w=20, h=10)
BIN = dict(n=2, role="AXButton", title="Discard draft", x=20, y=60, w=20, h=10)


def table(seq, name, *els):
    return dict(table=name, frame_seq=seq, frame=[W, H], elements=[dict(e) for e in els])


async def show(ws, seq, name, *els, color="gray"):
    await asyncio.sleep(0.05)  # after the acknowledgement was read, as on screen
    await ws.send(frame(seq, color))
    await send(ws, "media.frame.meta", seq=seq, display=7)
    await send(ws, "ax.elements", **table(seq, name, *els))


def drive(monkeypatch, turns, script, seen=None):
    as_brain_host(monkeypatch, "macos")
    seen = [] if seen is None else seen
    planner(monkeypatch, turns, seen)

    async def run():
        async with _drive_session() as (ws, s):
            s.cfg.provider = "openrouter:test/planner"
            await send(ws, "ax.elements", **table(17, "t1", FIELD, SEND))
            await asyncio.sleep(0.05)
            await send(ws, "input.text.append", text="Send an email with the subject Hello")
            await script(ws, s)

    asyncio.run(run())
    return seen


def test_a_click_on_a_changed_target_is_replanned_and_never_runs(monkeypatch):
    async def script(ws, s):
        first = await _next_cmd(ws)
        assert first["line"] == 'type #1 "Hello"'
        # Typing moved the page: something else is where Send was.
        await show(ws, 18, "t2", FIELD, BIN)
        await asyncio.sleep(0.05)
        await ack(ws, first)
        await show(ws, 19, "t3", FIELD, dict(SEND, y=76))
        second = await _next_cmd(ws)
        assert second["line"] == "press #2"  # `click 30 65` was never sent
        await ack(ws, second)
        await show(ws, 20, "t4", FIELD, color="black")
        done = await _next_cmd(ws)
        await ack(ws, done)
        await until(ws, "task.updated", state="done")
        assert not s.stopped

    seen = drive(monkeypatch, [['type #1 "Hello"', "click 30 65"], ["press #2"], ['done "sent"']], script)
    assert "click 30 65 did not run: the screen changed" in seen[1][1]


def test_changed_targets_stop_after_three_in_a_row(monkeypatch):
    from test_brain import make
    from freefall.decide.fake import FakeDecider
    from freefall.elements import ElementStore
    from test_skydive_reliability import EL
    from test_skydive_reliability import table as big

    asked = []

    async def confirm(cmd, verdict):
        asked.append(cmd.raw)
        brain.elements.put(big({**EL, 4: dict(EL[4], title=f"Other {len(asked)}")}, seq=len(asked) + 1))
        return True

    lines = ["press #4\n", "click 940 715\n", "press #4\n", "click 941 715\n", "press #4\n", 'done "x"\n']
    brain, provider, backend, _ = make(lines, dry_run=False, max_turns=8, decider=FakeDecider({"risk": 4}))
    brain.elements = ElementStore()
    brain.elements.put(big())
    brain.gate.live, brain.gate.confirm = True, confirm
    result = asyncio.run(brain.run("press it"))
    assert len(asked) == guard.MAX_TARGET_CHANGES + 1
    assert not [e for e in backend.posted if e.kind == "mouse_down"]
    assert result.status == "stopped" and guard.TARGET_CHANGED in result.summary


def test_drives_own_yes_is_not_logged_as_the_users():
    async def run(reason):
        async def yes(cmd, v):
            v.reason += reason
            return True

        gate = SafetyGate(None, live=True, confirm=yes)
        return await gate.finalize(parse_line("click 4 4"), Verdict("confirm", "risk"))

    own, user = asyncio.run(run(" (Drive acts first)")), asyncio.run(run(""))
    assert own.action == "allow" and "confirmed by user" not in own.reason and guard.approved(own.reason)
    assert user.reason == "risk (confirmed by user)" and guard.approved(user.reason)
    assert not guard.approved("risk")


# ----------------------------------------------------------------- send once
def test_a_second_send_is_never_posted(monkeypatch):
    async def script(ws, s):
        first = await _next_cmd(ws)
        assert first["line"] == "press #2"
        await ack(ws, first)
        await show(ws, 18, "t2", FIELD, SEND)
        done = await _next_cmd(ws)
        assert done["line"].startswith("done")
        await ack(ws, done)
        await until(ws, "task.updated", state="done")

    seen = drive(monkeypatch, [["press #2"], ["click 30 65"], ['done "sent"']], script)
    assert SENT_ALREADY[:40] in seen[2][1]


@pytest.mark.parametrize("error", ["press_unverified", "no acknowledgement", "timeout"])
def test_a_send_that_may_have_gone_out_counts(error):
    once = SendOnce()
    once.ran(SEND, error)
    assert once.refuses(SEND) == SENT_ALREADY


def test_a_send_the_client_refused_does_not_count():
    once = SendOnce()
    for error in ("stale_target", "hidden_window: x", "off_target_window: blocked"):
        once.ran(SEND, error)
        assert once.refuses(SEND) is None


def test_new_text_starts_a_new_message_and_old_text_does_not():
    once = SendOnce()
    once.typed_text("a@b.c")
    once.typed_text("One")
    once.ran(SEND, None)
    once.typed_text("a@b.c", FIELD)
    assert once.refuses(SEND)
    once.typed_text("Two", FIELD)
    assert once.refuses(SEND) is None
    once.ran(SEND, None)
    assert once.refuses(SEND)


def test_the_dialog_a_send_opened_is_answered_once():
    once, sheet = SendOnce(), dict(SEND, layer="sheet")
    once.ran(SEND, None)
    assert once.refuses(sheet) is None
    once.ran(sheet, None)
    assert once.refuses(sheet) and once.refuses(SEND)


@pytest.mark.parametrize(
    "line,el,app,task,yes",
    [
        ("click 30 65", SEND, "Google Chrome", "", True),
        ("click 30 65", BIN, "Google Chrome", "send it", False),
        ("press cmd+return", None, "Google Chrome", "email Ana", True),
        ("press cmd+return", None, "Google Chrome", "run the notebook", False),
        ("press return", None, "Slack", "", True),
        ("press return", None, "Mail", "send it", False),
        ("press return", None, "Google Chrome", "send it", False),
        ("press cmd+shift+d", None, "Mail", "", True),
    ],
)
def test_what_counts_as_a_send(line, el, app, task, yes):
    assert SendOnce().is_send(parse_line(line), el, app, task) is yes


def test_send_names():
    assert send_name("Send") and send_name("Kirim") and send_name("Send \u202a(Ctrl-Enter)\u202c")
    assert not send_name("Send feedback") and not send_name("Sender") and not send_name(None)


# -------------------------------------------------------------- look again
@pytest.mark.parametrize("code", sorted(DRIVE_LOOK_HINTS))
def test_look_again_codes_are_drive_only(code):
    assert drive_look(f"{code}: x", "drive") and drive_look(code, "background") is None
    assert drive_look("off_target_element", "drive") is None


def test_an_unverified_type_is_told_and_bounded(monkeypatch):
    async def script(ws, s):
        for i in range(MAX_UNVERIFIED_TYPES):
            c = await _next_cmd(ws)
            assert c["line"].startswith("type")
            await refuse(ws, c, "type_unverified")
            if i < MAX_UNVERIFIED_TYPES - 1:
                await ack(ws, await _next_cmd(ws))
                await show(ws, 18 + i, f"u{i}", FIELD, SEND, color=("gray", "black")[i])
        await until(ws, "task.updated", state="stopped")

    typed = 'type #1 "Hello"'
    seen = drive(monkeypatch, [[typed], ["press cmd+a"], [typed], ["press cmd+a"], [typed], [typed]], script)
    assert "ran but is not confirmed (type_unverified)" in seen[1][1] and "Never type it again on top" in seen[1][1]
    assert len(seen) == 5


# ------------------------------------------------------------------- scroll
@pytest.mark.parametrize("error", ["type_unverified", "type_joined: against the signature"])
def test_no_send_before_a_new_look_at_unconfirmed_text(monkeypatch, error):
    """Run 20261222-235929: Send went out right after a text that could not be confirmed. A Send planned on
    the picture from before the text is refused; the next picture settles it. Nothing is typed twice."""
    lines, told = [], []

    async def script(ws, s):
        first = await _next_cmd(ws)
        lines.append(first["line"])
        await refuse(ws, first, error)
        # No new picture yet: the planner's next turn still has the old one.
        for _ in range(400):
            if len(told) > 1:
                break
            await asyncio.sleep(0.02)
        await asyncio.sleep(0.2)
        await show(ws, 18, "t2", FIELD, SEND)
        while True:
            c = await _next_cmd(ws)
            lines.append(c["line"])
            await ack(ws, c)
            if c["line"].startswith("done"):
                break
            await show(ws, 19, "t3", FIELD, color="black")
        await until(ws, "task.updated", state="done")

    seen = drive(
        monkeypatch, [['type #1 "Hello"', "press #2"], ["press #2"], ["press #2"], ['done "sent"']], script, told
    )
    assert lines[0] == 'type #1 "Hello"' and lines.count("press #2") == 1 and sum("type" in x for x in lines) == 1
    assert "Never type it again on top" in seen[1][1] or "directly against text" in seen[1][1]
    assert "Look at the message in the new screenshot first" in seen[2][1]


def _f(color, seq, t, size=(W, H), display=1):
    from test_drive_element_recovery import frame as wire
    from freefall.server.session import HEADER

    return Frame(
        jpeg=wire(seq, color)[HEADER.size :], width=size[0], height=size[1], t=t, seq=seq, meta={"display": display}
    )


def test_a_scroll_needs_no_unchanged_picture_only_from_a_client_that_checks_the_window():
    scroll, click = parse_line("scroll 40 40 0 300"), parse_line("click 40 40")
    old, new = _f("white", 1, 0.0), _f("black", 2, 4.0)
    assert stale(scroll, old, new, 5.0)
    assert not stale(scroll, old, new, 5.0, scoped=True)
    assert stale(click, old, new, 5.0, scoped=True)
    assert stale(scroll, old, _f("black", 2, 4.0, size=(64, 48)), 5.0, scoped=True)
    assert stale(scroll, old, _f("black", 2, 4.0, display=2), 5.0, scoped=True)


def test_a_scroll_at_the_end_of_the_page_does_not_stop_the_task():
    from test_brain import make
    from freefall.decide.fake import FakeDecider

    lines = ["scroll 10 10 0 300\n", "click 50 50\n", "scroll 10 10 0 300\n", "scroll 10 10 0 300\n", 'done "x"\n']
    brain, provider, backend, _ = make(
        lines, dry_run=False, app_response_timeout_s=0.01, decider=FakeDecider({"risk": 0, "step_done": 0.9}),
        early_done_threshold=None, max_turns=6,
    )  # fmt: skip
    result = asyncio.run(brain.run("read it"))
    assert result.status != "stopped", result
    assert guard.SCROLL_ENDS[:30] in provider.calls[4]["messages"][1].content
