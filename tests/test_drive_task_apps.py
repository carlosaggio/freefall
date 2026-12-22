"""Drive's scoped pictures: only the task's own apps reach the model, the saved pictures and the logs.

Review of 1db6077: a UI test planned on the app that was in front before its page opened, the first step
picture showed that app, and final.png showed whatever the user had switched to. Here every app has a
colour; a private chat is red, and nothing red may leave the brain."""

import asyncio
import json
from io import BytesIO
from pathlib import Path

import pytest
from PIL import Image

from freefall.decide.fake import FakeDecider
from freefall.providers.fake import FakeProvider
from freefall.skydive import scope

from brain_host import as_brain_host
from test_background_recovery import refuse
from test_drive_element_recovery import H, W, frame
from test_server import ack, client, send

CHAT, PAGE = "WhatsApp", "http://127.0.0.1:3978/index.html"
COLOURS = {
    CHAT: "red",
    "Google Chrome": "blue",
    "TextEdit": "green",
    "Mail": "yellow",
    "Finder": "gray",
    "Safari": "purple",
}
APPS = [CHAT, "Google Chrome", "TextEdit", "Mail", "Safari"]


def is_red(jpeg):
    r, g, b = Image.open(BytesIO(jpeg)).convert("RGB").getpixel((W // 2, H // 2))
    return r > 150 and g < 100 and b < 100


class Run:
    """One Drive task against a fake client. `script[i]` is what the client shows after the i-th line that
    acts: an app name, a list of them, or an error string starting with "!"."""

    def __init__(
        self,
        monkeypatch,
        tmp_path,
        task,
        turns,
        script,
        *,
        start=CHAT,
        job=None,
        page=PAGE,
        wait=1.0,
        timeout=25,
        on_line=None,
    ):
        as_brain_host(monkeypatch, "macos")
        monkeypatch.setattr(scope, "installed_apps", lambda: tuple(APPS))
        monkeypatch.setattr(scope, "WAIT_S", wait)
        monkeypatch.setattr(
            "freefall.server.session.get_decider", lambda *_: FakeDecider({"risk": 0, "step_done": 0.6})
        )
        self.images, self.contexts, self.lines, self.errors, self.logs = [], [], [], [], []
        me = self

        class Planner(FakeProvider):
            async def stream(self, messages, images=(), **kw):
                me.images.append([i.jpeg for i in images])
                me.contexts.append(messages[-1].content)
                for line in turns[min(len(me.images), len(turns)) - 1]:
                    yield line + "\n"

        monkeypatch.setattr("freefall.server.session.get_provider", lambda *_: Planner())
        monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
        self.seq = 17

        async def show(ws, app, els=("Orders", "Hours")):
            self.seq += 1
            seq = self.seq
            await ws.send(frame(seq, COLOURS[app]))
            await send(ws, "media.frame.meta", seq=seq, display=7, windows=1, app=app)
            rows = [
                dict(n=i, role="AXLink", title=f"{app} {t}", x=10, y=20 * i, w=30, h=10) for i, t in enumerate(els, 1)
            ]
            web = dict(page=dict(url=page, title="Home")) if app in ("Google Chrome", "Safari") else {}
            await send(ws, "ax.elements", table=f"t{seq}", frame_seq=seq, frame=[W, H], elements=rows, app=app, **web)
            await send(ws, "client.state", frontmost_app=app)

        self.show = show

        async def go():
            async with client(
                "drive", platform="macos", drive_consent=True, capabilities=["ax.elements.front", "capture.scoped"]
            ) as (ws, s):
                s.cfg.provider, s.cfg.drive_allowed = "openrouter:test/planner", True
                self.session = s
                await show(ws, start)
                await asyncio.sleep(0.05)
                extra = dict(job=job) if job else {}
                d = await s.call("run_task", text=task, mode="drive", screenshots=str(tmp_path), **extra)
                self.folder = Path(d["screenshots"])
                left = list(script)
                async with asyncio.timeout(timeout):
                    while True:
                        e = json.loads(await ws.recv())
                        if e["type"] == "computer.commands":
                            c = e["data"]["cmds"][0]
                            self.lines.append(c["line"])
                            if c["line"].split(" ")[0] in ("done", "note", "say", "wait"):
                                await ack(ws, c)
                                continue
                            step = left.pop(0) if left else None
                            if isinstance(step, str) and step.startswith("!"):
                                await refuse(ws, c, step[1:])
                                continue
                            await ack(ws, c)
                            for app in [step] if isinstance(step, str) else step or []:
                                if app != "NACK":
                                    await asyncio.sleep(0.05)
                                if app == "NACK":
                                    await send(ws, "computer.input.nack", scope="user_input", cmd_ids=[])
                                else:
                                    await show(ws, app)
                            if on_line:
                                await on_line(self, ws, c["line"])
                        elif e["type"] == "error":
                            self.errors.append(e["data"]["message"])
                        elif e["type"] == "task.updated" and e["data"].get("state") in ("done", "stopped"):
                            break
                await asyncio.sleep(0.05)

        asyncio.run(go())
        self.run = json.loads((self.folder / "run.json").read_text())

    def nothing_red(self):
        assert not any(is_red(j) for turn in self.images for j in turn), "the model got the private app's picture"
        for p in self.folder.glob("*.png"):
            assert not is_red(p.read_bytes()), f"{p.name} shows the private app"
        assert not any(f"{CHAT} Orders" in c for c in self.contexts), "the model got the private app's text"
        assert CHAT not in (self.folder / "run.json").read_text()


# ---------------------------------------------------------------------- B1
def test_a_ui_test_never_plans_on_the_app_that_was_in_front(monkeypatch, tmp_path):
    """The page opens slowly: another picture of the chat arrives first."""

    async def late(run, ws, line):
        if line.startswith("open"):
            await asyncio.sleep(1.5)
            await run.show(ws, "Google Chrome")

    r = Run(monkeypatch, tmp_path, f"Test {PAGE}", [['done "1 page"']], [[CHAT]], job="ui-test", wait=5, on_line=late)
    assert r.lines[0] == f'open "{PAGE}"' and len(r.images) == 1
    r.nothing_red()


def test_a_ui_test_whose_browser_never_comes_looks_at_nothing(monkeypatch, tmp_path):
    r = Run(monkeypatch, tmp_path, f"Test {PAGE}", [['done "1 page"']], [[CHAT, CHAT]], job="ui-test")
    assert r.images == [] and any("nothing on the screen was looked at" in e for e in r.errors)
    r.nothing_red()


def test_an_unknown_browser_counts_when_it_shows_the_page(monkeypatch, tmp_path):
    monkeypatch.setitem(COLOURS, "Ladybird", "cyan")

    async def table(run, ws, line):
        if line.startswith("open"):
            page = dict(url=PAGE, title="Home")
            await send(
                ws, "ax.elements", table="p", frame_seq=run.seq, frame=[W, H], elements=[], app="Ladybird", page=page
            )

    r = Run(monkeypatch, tmp_path, f"Test {PAGE}", [['done "1 page"']], [["Ladybird"]], job="ui-test", on_line=table)
    assert len(r.images) == 1 and not r.errors


# ---------------------------------------------------------------------- B2
def test_the_first_step_picture_is_never_the_app_before(monkeypatch, tmp_path):
    async def late(run, ws, line):
        if line.startswith("open"):
            await asyncio.sleep(3)
            await run.show(ws, "Google Chrome")

    r = Run(monkeypatch, tmp_path, f"Test {PAGE}", [['done "ok"']], [[]], job="ui-test", wait=8, on_line=late)
    assert not [p.name for p in r.folder.glob("001-*.png") if is_red(p.read_bytes())]


def test_an_app_that_comes_forward_is_never_planned_on_and_the_tasks_app_comes_back_once(monkeypatch, tmp_path):
    turns = [["press #1"], ["press #2"], ['done "ok"']]
    r = Run(monkeypatch, tmp_path, "In TextEdit press both", turns, ["TextEdit", CHAT, "TextEdit", "TextEdit"])
    assert r.lines[:4] == ['open "TextEdit"', "press #1", 'open "TextEdit"', "press #2"]
    assert r.run["status"] == "done"
    r.nothing_red()


def test_the_second_time_the_task_stops_with_a_plain_message(monkeypatch, tmp_path):
    turns = [["press #1"], ["press #2"], ['done "ok"']]
    r = Run(monkeypatch, tmp_path, "In TextEdit press both", turns, ["TextEdit", CHAT, "TextEdit", CHAT])
    assert r.run["status"] == "stopped" and "another app" in r.run["summary"].lower()
    assert r.lines.count('open "TextEdit"') == 2 and len(r.images) == 2
    r.nothing_red()
    assert r.run["final_screenshot"] is None


def test_when_the_app_does_not_come_back_the_task_stops(monkeypatch, tmp_path):
    r = Run(monkeypatch, tmp_path, "In TextEdit press both", [["press #1"], ['done "ok"']], ["TextEdit", CHAT, [CHAT]])
    assert r.run["status"] == "stopped" and len(r.images) == 1
    r.nothing_red()


def test_a_takeover_leaves_no_picture_of_what_the_user_opened(monkeypatch, tmp_path):
    turns = [["press #1"], ['done "ok"']]
    r = Run(monkeypatch, tmp_path, "In TextEdit press both", turns, ["TextEdit", [CHAT, "NACK"]])
    assert r.lines == ['open "TextEdit"', "press #1"]  # the focus is never pulled back
    r.nothing_red()
    assert r.run["final_screenshot"] is None


def test_a_task_without_a_name_belongs_to_the_app_in_front(monkeypatch, tmp_path):
    turns = [["press #1"], ['done "ok"']]
    r = Run(monkeypatch, tmp_path, "press the first link", turns, [CHAT, "TextEdit"], start="TextEdit")
    assert 'open "TextEdit"' in r.lines and "Shown now: TextEdit" in r.contexts[0]
    r.nothing_red()


def test_an_app_the_task_opens_is_its_own(monkeypatch, tmp_path):
    turns = [['open "Mail"'], ["press #1"], ['done "ok"']]
    r = Run(monkeypatch, tmp_path, "In TextEdit copy the text", turns, ["TextEdit", "Mail", "Mail"])
    assert "Shown now: Mail" in r.contexts[1] and r.run["status"] == "done"


@pytest.mark.parametrize("app, own", [("Google Chrome", True), (CHAT, False)])
def test_a_link_opens_a_browser_and_nothing_else(monkeypatch, tmp_path, app, own):
    turns = [["press #1"], ['done "ok"']]
    r = Run(monkeypatch, tmp_path, "In Mail open the link", turns, ["Mail", app, "Mail"])
    assert (f"Shown now: {app}" in "".join(r.contexts)) is own
    r.nothing_red()


def test_quitting_the_tasks_app_shows_nothing_of_the_next_one_and_does_not_reopen_it(monkeypatch, tmp_path):
    r = Run(
        monkeypatch, tmp_path, "In TextEdit quit it", [["press cmd+q"], ['done "it is closed"']], ["TextEdit", CHAT]
    )
    assert r.lines.count('open "TextEdit"') == 1 and r.run["status"] == "done"
    r.nothing_red()
