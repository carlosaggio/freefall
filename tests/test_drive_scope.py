"""Drive's scoped pictures, on the brain's side (capability capture.scoped): the planner is told what is
shown, and a task that names an app never plans on the window that was in front before."""

import asyncio
import json

import pytest

from freefall.skydive import scope

from brain_host import as_brain_host
from test_background_recovery import planner, refuse
from test_drive_element_recovery import _ack_until_done, _next_cmd, frame
from test_server import ack, client, send, until

APPS = ["Google Chrome", "TextEdit", "Notes", "Mail", "Calendar", "System Settings", "Calculator"]


@pytest.mark.parametrize(
    "task, app",
    [
        ("In System Settings, switch on the Dock setting", "System Settings"),
        ("use Chrome to look it up", "Google Chrome"),
        ("type 5 in TextEdit, then open Mail", "TextEdit"),
        ("in Notes section of the CRM add a line", None),
        ("send an email with subject Calendar", None),
        ("scroll down", None),
    ],
)
def test_named_app(task, app):
    assert scope.named_app(task, APPS) == app


@pytest.mark.parametrize(
    "task",
    [
        "click on Home, then on Contact",
        "click on News",
        'Click on "News" and read the first line',
        "open the menu, press on Maps and tell me the address",
        "On the website, go to News and then to Contacts",
        "klik on Home",
        "scroll down to News",
    ],
)
def test_the_name_of_a_click_target_opens_no_app(task):
    assert scope.named_app(task, [*APPS, "Home", "News", "Contacts", "Maps"]) is None


@pytest.mark.parametrize(
    "task, app",
    [
        ("click Send in Mail", "Mail"),
        ("open News and read the first line", "News"),
        ("switch to Notes and write hello", "Notes"),
        ("click on the red button in Notes", "Notes"),
        ("on Chrome, click on Home", "Google Chrome"),
        ("click on News in Chrome", "Google Chrome"),
    ],
)
def test_an_app_is_still_named(task, app):
    assert scope.named_app(task, [*APPS, "Home", "News"]) == app


def test_note_says_what_is_shown():
    assert "Shown now: TextEdit." in scope.note({"windows": 1, "app": "TextEdit"})
    assert "No window is shown" in scope.note({"windows": 0}) and "No window" in scope.note({})


def _run(monkeypatch, task, turns, drive, caps=("ax.elements.front", "capture.scoped")):
    as_brain_host(monkeypatch, "macos")
    monkeypatch.setattr(scope, "installed_apps", lambda: tuple(APPS))
    monkeypatch.setattr(scope, "WAIT_S", 0.5)
    seen = []
    planner(monkeypatch, turns, seen)

    async def go():
        async with client("drive", platform="macos", drive_consent=True, capabilities=list(caps)) as (ws, s):
            s.cfg.provider = "openrouter:test/planner"
            await send(ws, "media.frame.meta", seq=17, display=7, windows=1, app="Google Chrome")
            await asyncio.sleep(0.05)
            await send(ws, "input.text.append", text=task)
            await drive(ws, s)

    asyncio.run(go())
    return seen


async def _show(ws, seq, app, color="gray"):
    await ws.send(frame(seq, color))
    await send(ws, "media.frame.meta", seq=seq, display=7, windows=1, app=app)


def test_a_named_app_is_opened_before_the_model_sees_anything(monkeypatch):
    async def drive(ws, s):
        first = await _next_cmd(ws)
        assert first["line"] == 'open "TextEdit"'
        await ack(ws, first)
        await _show(ws, 18, "TextEdit")
        assert (await _ack_until_done(ws))[-1].startswith("done")
        await until(ws, "task.updated", state="done")
        assert [f.seq for f in s.ring.latest(9)] == [18]  # the browser's picture is gone

    seen = _run(monkeypatch, "In TextEdit write hello", [['done "ok"']], drive)
    assert len(seen) == 1 and "Shown now: TextEdit." in seen[0][1]


@pytest.mark.parametrize("refused", [True, False])
def test_when_the_app_does_not_come_up_nothing_is_looked_at(monkeypatch, refused):
    """Refused by the client, or acknowledged while the old window stays in front."""

    async def drive(ws, s):
        async with asyncio.timeout(15):
            while True:
                event = json.loads(await ws.recv())
                if event["type"] == "computer.commands":
                    c = event["data"]["cmds"][0]
                    assert c["line"].startswith(("open ", "release"))
                    await (refuse(ws, c, "open_not_found") if refused else ack(ws, c))
                elif event["type"] == "error":
                    assert "nothing on the screen was looked at" in event["data"]["message"]
                    return

    assert _run(monkeypatch, "In TextEdit write hello", [['done "ok"']], drive) == []


def test_no_name_or_an_older_client_plans_on_what_is_there(monkeypatch):
    async def drive(ws, s):
        assert (await _ack_until_done(ws)) == ['done "ok"']

    seen = _run(monkeypatch, "look at the totals", [['done "ok"']], drive)
    assert "Shown now: Google Chrome." in seen[0][1]
    seen = _run(monkeypatch, "In TextEdit write hello", [['done "ok"']], drive, caps=["ax.elements.front"])
    assert "Shown now" not in seen[0][1]


def test_a_live_cli_run_shows_only_the_front_window():
    from freefall.capture.backends import front_windows

    def row(number, pid, title="", layer=0, rect=(0, 30, 800, 600), alpha=1.0):
        return dict(number=number, pid=pid, title=title, layer=layer, rect=rect, alpha=alpha)

    chat, page, mail = row(1, 20, "Client chat"), row(2, 10, "Report"), row(3, 10, "Inbox")
    menu, far = row(4, 10, layer=101), row(5, 10, rect=(900, 700, 50, 50))
    assert [w[0] for w in front_windows([chat, menu, far, page, mail], 10)] == [4, 2]
    assert front_windows([chat, page], None) == [] == front_windows([chat, page], 30)
    assert front_windows([row(2, 10, "Report", alpha=0.0)], 10) == []


def test_a_link_tells_where_it_leads_and_that_it_is_on_the_page():
    from freefall.elements import parse_table

    el = dict(n=1, role="AXLink", title="Hours", x=1, y=1, w=5, h=5)
    rows = [dict(el, web=True, url="https://x.io/hours"), dict(el, n=2, web="yes", url="javascript:pay()"), dict(el, n=3)]
    t = parse_table(dict(table="t", frame_seq=1, frame=[9, 9], elements=rows)).elements
    assert (t[1]["web"], t[1]["url"]) == (True, "https://x.io/hours")
    assert not ({"web", "url"} & (t[2].keys() | t[3].keys()))
