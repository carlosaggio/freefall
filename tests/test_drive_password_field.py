"""The Mac app (capability `type.checked`) keeps text out of password fields itself: it looks at the real focus
right before it types. The brain guesses nothing then, and treats its `password_field` as the credential stop."""

import asyncio
import json
import re
import time
from pathlib import Path

import pytest

from brain_host import as_brain_host
from test_background_recovery import planner, refuse
from test_drive_element_recovery import H, W, frame
from test_frame_hold_recovery import client
from test_server import ack, send

EMAIL = dict(role="AXTextField", title="Email", x=10, y=10, w=60, h=9)
PASSWORD = dict(role="AXTextField", subrole="AXSecureTextField", title="Password", x=10, y=30, w=60, h=9)
FORGOT = dict(role="AXLink", title="Forgot password?", x=10, y=50, w=60, h=9)
HOME = dict(role="AXLink", title="Home", x=10, y=70, w=60, h=9)
PAGE = [EMAIL, PASSWORD, FORGOT, HOME]
WEB = "frame held: the focused field in a web page could not be checked"
SAY = 'type "test-only-123"'


def run(monkeypatch, tmp_path, turns, *, els=PAGE, job=None, caps=("type.checked",), held=None, reports=False):
    """A login page. The fake client knows which field has the focus and refuses text for the password field, as the
    Mac app does. `held`: line -> the error it returns instead."""
    as_brain_host(monkeypatch, "macos")
    seen, sent, typed = [], [], []
    planner(monkeypatch, [*turns, ['done "ok"']], seen)

    async def go():
        caps_ = ["ax.elements.front", *caps]
        async with client("drive", platform="macos", drive_consent=True, capabilities=caps_) as (ws, s):
            s.cfg.provider, s.cfg.drive_allowed, s.cfg.approval = "openrouter:test/planner", True, "refuse"
            focus, seq = els.index(EMAIL) if EMAIL in els else None, 17

            async def show(n):
                rows = [dict(e, n=i) for i, e in enumerate(els, 1)]
                await send(
                    ws,
                    "ax.elements",
                    table=f"t{n}",
                    frame_seq=n,
                    frame=[W, H],
                    elements=rows,
                    page=dict(url="https://x.io/login", title="Login"),
                )

            await show(seq)
            await asyncio.sleep(0.05)
            d = await s.call(
                "run_task", text="test x.io", mode="drive", screenshots=str(tmp_path), **(dict(job=job) if job else {})
            )
            async with asyncio.timeout(20):
                while True:
                    e = json.loads(await ws.recv())
                    if e["type"] == "computer.commands":
                        c = e["data"]["cmds"][0]
                        line, error = c["line"], (held or {}).get(c["line"])
                        sent.append(line)
                        verb, *rest = line.split()
                        if verb == "click":
                            at = [i for i, x in enumerate(els) if x["y"] <= int(rest[1]) < x["y"] + x["h"]]
                            focus = at[0] if at else None
                        elif verb in ("press", "focus") and rest[0][0] == "#":
                            i = int(rest[0][1:]) - 1
                            focus = i if els[i]["role"] == "AXTextField" or verb == "focus" else focus
                        elif line == "press tab" and focus is not None:
                            focus += 1
                        elif verb == "type" and error is None:
                            error = "password_field" if focus is not None and els[focus].get("subrole") else None
                            if error is None:
                                typed.append((els[focus]["title"] if focus is not None else None, line))
                        if reports and line.startswith("wait") and focus is not None:
                            at = dict(role=els[focus]["role"], title=els[focus]["title"], after_cmd=c["cmd_id"])
                            await asyncio.sleep(1.4)
                            await send(ws, "client.state", ax_focus=at)
                        await (refuse(ws, c, error) if error else ack(ws, c))
                        seq += 1
                        await ws.send(frame(seq, (seq * 37 % 255,) * 3))
                        await send(ws, "media.frame.meta", seq=seq, display=7)
                        await show(seq)
                    elif e["type"] == "task.updated" and e["data"].get("state") in ("done", "stopped"):
                        break
            fb = json.loads(open(d["feedback"]).read()) if job else None
            return json.loads(open(d["screenshots"] + "/run.json").read()), fb

    r, fb = asyncio.run(go())
    return r, fb, sent, typed, "\n".join(c for _, c in seen)


# ----------------------------------------------------------------- the client says no
@pytest.mark.parametrize("way", [["click 40 34"], ['press #1 "Email"', "press tab"]])
@pytest.mark.parametrize("one_turn", [True, False])
def test_the_clients_refusal_ends_the_task_with_a_plain_message(monkeypatch, tmp_path, way, one_turn):
    turns = [[*way, SAY], [SAY]] if one_turn else [*([w] for w in way), [SAY], [SAY]]
    r, _, sent, typed, _ = run(monkeypatch, tmp_path, turns)
    assert typed == [] and sent.count(SAY) == 1  # not tried again
    assert r["status"] == "stopped"
    assert "Type the password yourself, then tell me to continue" in json.dumps(r)


@pytest.mark.parametrize(
    "error, says",
    [
        ("password_field: partly", "the rest was not typed"),
        ("password_field: secure_input", "secure keyboard entry"),
        ("password_field: other_app", "another app has secure keyboard entry on"),
        ("password_field: something new", "a password field has the focus"),
    ],
)
def test_each_reason_is_said_plainly(monkeypatch, tmp_path, error, says):
    r, _, sent, _, _ = run(monkeypatch, tmp_path, [[SAY], [SAY]], held={SAY: error})
    assert r["status"] == "stopped" and says in json.dumps(r) and sent == [SAY]


def test_an_unknown_focus_asks_the_planner_to_press_the_field_first(monkeypatch, tmp_path):
    turns = [[SAY], ['press #1 "Email"', 'type "ana"']]
    r, _, sent, typed, told = run(monkeypatch, tmp_path, turns, held={SAY: "password_field: unchecked"})
    assert r["status"] == "done" and typed == [("Email", 'type "ana"')] and "Press the field the text is for" in told
    r, _, sent, _, _ = run(monkeypatch, tmp_path, [[SAY]] * 8, held={SAY: "password_field: unchecked"})
    assert r["status"] == "stopped" and 1 < len(sent) < 6 and "could not be told which field" in json.dumps(r)


def test_a_ui_test_lists_the_password_field_and_carries_on(monkeypatch, tmp_path):
    turns = [["click 40 34", SAY], ['press #4 "Home"']]
    r, fb, sent, typed, told = run(monkeypatch, tmp_path, turns, job="ui-test")
    assert r["status"] == "done" and typed == [] and "press #4" in sent
    item, *seen = fb["check_by_hand"]  # then the ones the page showed and nobody pressed
    assert [i["control"] for i in seen] == ["Forgot password?"] and item["control"] == "Password" and item["result"].startswith("not filled in")
    assert "test-only-123" not in json.dumps(fb)


def test_a_ui_test_ends_when_another_app_keeps_the_keyboard(monkeypatch, tmp_path):
    r, fb, *_ = run(monkeypatch, tmp_path, [[SAY]], job="ui-test", held={SAY: "password_field: other_app"})
    assert r["status"] == "stopped" and "Password" not in [i["control"] for i in fb["check_by_hand"]]


# ----------------------------------------------------------------- the brain guesses nothing
@pytest.mark.parametrize("name", ["Forgot password?", "Show password", "Use password"])
@pytest.mark.parametrize("line", ['type "ana@x.io"', 'type #1 "ana@x.io"'])
def test_typing_goes_ahead_after_a_control_named_after_a_password(monkeypatch, tmp_path, name, line):
    els = [EMAIL, PASSWORD, dict(FORGOT, title=name), HOME]
    r, _, sent, typed, _ = run(monkeypatch, tmp_path, [[f'press #3 "{name}"'], [line]], els=els)
    assert r["status"] == "done" and len(typed) == 1 and sent.count(line) == 1


def test_an_unnamed_control_called_password_does_not_stop_later_text(monkeypatch, tmp_path):
    els = [EMAIL, dict(role="AXButton", x=10, y=30, w=20, h=9), HOME]
    r, _, _, typed, _ = run(monkeypatch, tmp_path, [['press #2 "Show password"'], ['type "ana"']], els=els)
    assert typed == [("Email", 'type "ana"')] and r["status"] == "done"


@pytest.mark.parametrize(
    "el", [PASSWORD, dict(PASSWORD, subrole=""), dict(EMAIL, title="Verification code"), dict(PASSWORD, title="Email")]
)
def test_text_for_a_field_named_as_a_password_never_leaves_the_brain(monkeypatch, tmp_path, el):
    _, _, sent, typed, _ = run(monkeypatch, tmp_path, [['type #2 "test-only-123"']], els=[EMAIL, el, HOME])
    assert not any("test-only-123" in x for x in sent) and typed == []


def test_nor_for_an_unnamed_field_the_planner_called_password(monkeypatch, tmp_path):
    els = [EMAIL, dict(role="AXTextField", x=10, y=30, w=60, h=9), HOME]
    _, _, sent, _, _ = run(monkeypatch, tmp_path, [['press #2 "Password"'], ['type #2 "test-only-123"']], els=els)
    assert "press #2" in sent and not any("test-only-123" in x for x in sent)


@pytest.mark.parametrize("name", ["Verification code", "CVV", "Card number", "Password"])
def test_the_reported_focus_is_judged_by_its_name(monkeypatch, tmp_path, name):
    """Here the fake client looks at the role only: the brain has the name from the client's report."""
    els = [EMAIL, dict(role="AXTextField", title=name, x=10, y=30, w=60, h=9), HOME]
    _, _, sent, _, _ = run(
        monkeypatch, tmp_path, [['press #1 "Email"', "press tab"], ["wait 1500", SAY]], els=els, reports=True
    )
    assert SAY not in sent


def test_a_link_with_the_focus_is_no_password_field(monkeypatch, tmp_path):
    turns = [['press #1 "Email"', 'focus #3 "Forgot password?"'], ["wait 1500", 'type "ana"']]
    _, _, sent, _, _ = run(monkeypatch, tmp_path, turns, reports=True)
    assert 'type "ana"' in sent


def test_the_mac_app_has_the_brains_word_list():
    from freefall.skydive.guard import SECRET_FIELD

    swift = Path(__file__).parents[1] / "app/Sources/FreefallClient/TextTarget.swift"
    parts = re.findall(r'#"(.*?)"#', swift.read_text().split("credentialWords")[1].split("\n\n")[0])
    assert "".join(parts) == SECRET_FIELD.pattern


def test_an_older_client_keeps_the_brains_own_rule(monkeypatch, tmp_path):
    from freefall.skydive import guard

    monkeypatch.setattr(guard, "SECRET_WAIT_S", 0.1)
    turns = [['press #3 "Forgot password?"'], ['type "ana"']]
    _, _, sent, _, _ = run(monkeypatch, tmp_path, turns, caps=())
    assert 'type "ana"' not in sent


# ----------------------------------------------------------------- a page that is not shown
def test_a_page_that_cannot_be_shown_ends_the_job_in_seconds(monkeypatch):
    as_brain_host(monkeypatch, "macos")

    async def go():
        async with client("drive", platform="macos", drive_consent=True, capabilities=["ax.elements.front"]) as (ws, s):
            await send(ws, "client.state", held=[], frontmost_app=None, frames_held=WEB, frames_held_since=1.0)
            await asyncio.sleep(0.1)
            t = time.monotonic()
            why = await asyncio.wait_for(s.brain(planning=True)._wait_frames(), 8)
            assert 2.5 < time.monotonic() - t < 4
            assert "password field that cannot be hidden" in why and "Click into an ordinary field" in why

    asyncio.run(go())


@pytest.mark.parametrize(
    "mode, reason", [("background", WEB), ("drive", "frame held: focused password field has no bounds")]
)
def test_other_holds_are_waited_for_as_before(monkeypatch, mode, reason):
    as_brain_host(monkeypatch, "macos")

    async def go():
        extra = dict(drive_consent=True) if mode == "drive" else {}
        async with client(mode, platform="macos", **extra) as (ws, s):
            await send(ws, "client.state", held=[], frontmost_app=None, frames_held=reason, frames_held_since=1.0)
            await asyncio.sleep(0.1)
            waiting = asyncio.create_task(s.brain(planning=True)._wait_frames())
            await asyncio.sleep(3.6)
            assert not waiting.done()
            waiting.cancel()

    asyncio.run(go())
