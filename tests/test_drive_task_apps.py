"""Drive's scoped pictures: only the task's own apps reach the model, the saved pictures and the logs.

Review of 1db6077: a UI test planned on the app that was in front before its page opened, the first step
picture showed that app, and final.png showed whatever the user had switched to. Here every app has a
colour; a private chat is red, and nothing red may leave the brain."""

import asyncio
import json
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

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
    "Spark Mail": "red",
    "Preview": "red",
}
APPS = [CHAT, "Google Chrome", "TextEdit", "Mail", "Safari"]


def is_red(jpeg):
    r, g, b = Image.open(BytesIO(jpeg)).convert("RGB").getpixel((W // 2, H // 2))
    return r > 150 and g < 100 and b < 100


class Run:
    """One Drive task against a fake client. `script[i]` is what the client shows after the i-th line that
    acts: an app name, a list of them, or an error string starting with "!". SILENT: it never answers. Like the
    real client it runs a command id once and drops it silently after that, and says which app an `open`
    brought up (`handler` for a web or mail address)."""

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
        handler="Google Chrome",
        says=True,
        at_end=None,
        prompt=None,  # the text of a macOS prompt that is in front when the task starts
    ):
        as_brain_host(monkeypatch, "macos")
        monkeypatch.setattr(scope, "installed_apps", lambda: tuple(APPS))
        monkeypatch.setattr(scope, "WAIT_S", wait)
        monkeypatch.setattr(scope, "PAGE_WAIT_S", wait)
        monkeypatch.setattr(
            "freefall.server.session.get_decider", lambda *_: FakeDecider({"risk": 0, "step_done": 0.6})
        )
        self.images, self.contexts, self.lines, self.errors, self.dropped = [], [], [], [], []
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
                if prompt:
                    kw = dict(frame_seq=self.seq, frame=[W, H], unchanged=True, prompts=[prompt])
                    await send(ws, "ax.elements", table=f"t{self.seq}", **kw)
                    await send(ws, "client.state", frontmost_app="UserNotificationCenter")
                await asyncio.sleep(0.05)
                extra = dict(job=job) if job else {}
                d = await s.call("run_task", text=task, mode="drive", screenshots=str(tmp_path), **extra)
                self.folder = Path(d["screenshots"])
                left, ran, t0 = list(script), set(), asyncio.get_running_loop().time()
                async with asyncio.timeout(timeout):
                    while True:
                        e = json.loads(await ws.recv())
                        if e["type"] == "computer.commands":
                            c = e["data"]["cmds"][0]
                            if c["cmd_id"] in ran:
                                self.dropped.append(c["line"])
                                continue
                            ran.add(c["cmd_id"])
                            self.lines.append(c["line"])
                            if c["line"].split(" ")[0] in ("done", "note", "say", "wait"):
                                await ack(ws, c)
                                continue
                            step = left.pop(0) if left else None
                            if step == "SILENT":
                                continue
                            if isinstance(step, tuple):  # this app came forward first; "": the line still ran
                                await show(ws, step[1])
                                await asyncio.sleep(0.05)
                                await (refuse(ws, c, step[0]) if step[0] else ack(ws, c))
                                continue
                            if isinstance(step, str) and step.startswith("!"):
                                await refuse(ws, c, step[1:])
                                continue
                            what = json.loads(c["line"][5:]) if c["line"].startswith("open ") else ""
                            app = handler if ":" in what else what
                            seen = dict(open="url" if ":" in what else "app", **({"opened_app": app} if says else {}))
                            done = dict(cmd_id=c["cmd_id"], at=1, ok=True, error="", **(dict(observed=seen) if what else {}))
                            await send(ws, "computer.command.results", results=[done])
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
                self.seconds = asyncio.get_running_loop().time() - t0
                await asyncio.sleep(0.05)
                if at_end:
                    await at_end(self, ws, s)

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

    r = Run(monkeypatch, tmp_path, f"Test {PAGE}", [['done "1 page"']], [["Ladybird"]], job="ui-test", on_line=table, handler="Ladybird")
    assert len(r.images) == 1 and not r.errors


def test_another_page_of_the_browser_is_not_planned_on(monkeypatch, tmp_path):
    """The browser came forward and still shows the page it had: somebody's mail."""
    r = Run(
        monkeypatch, tmp_path, f"Test {PAGE}", [['done "1 page"']], [["Google Chrome"]], job="ui-test",
        page="https://mail.example/inbox", wait=1.5,
    )  # fmt: skip
    assert r.images == [] and any("nothing on the screen was looked at" in e for e in r.errors)


def test_the_page_that_turns_up_after_another_one_is_planned_on(monkeypatch, tmp_path):
    async def late(run, ws, line):
        if line.startswith("open"):
            await asyncio.sleep(3)
            table = dict(table="p", frame_seq=run.seq + 1, frame=[W, H], elements=[], app="Google Chrome")
            run.seq += 1
            await ws.send(frame(run.seq, "blue"))
            await send(ws, "media.frame.meta", seq=run.seq, display=7, windows=1, app="Google Chrome")
            await send(ws, "ax.elements", **table, page=dict(url=PAGE, title="Home"))

    r = Run(
        monkeypatch, tmp_path, f"Test {PAGE}", [['done "1 page"']], [["Google Chrome"]], job="ui-test",
        page="https://mail.example/inbox", wait=6, on_line=late,
    )  # fmt: skip
    assert len(r.images) == 1 and not r.errors and r.seconds > 2.5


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
    assert r.run["status"] == "done" and r.dropped == [] and r.seconds < 10
    r.nothing_red()


@pytest.mark.parametrize("second", ["", "stale_target"])
def test_an_interruption_in_the_middle_of_a_turn_is_recovered(monkeypatch, tmp_path, second):
    """Live, 23 Dec: the `open` that brings the app back used the id of the line that waited, so the client
    dropped one of the two and the brain waited 30 s for an answer that never came (0 of 3 recovered)."""
    turns = [["press #1", "press #2"], ["press #2"], ['done "ok"']]
    script = ["TextEdit", ("", CHAT)] if second == "" else ["TextEdit", "TextEdit", (second, CHAT)]
    script += ["TextEdit", "TextEdit"]
    r = Run(monkeypatch, tmp_path, "In TextEdit press both", turns, script)
    assert r.dropped == [] and r.run["status"] == "done" and r.seconds < 10
    assert r.lines.count('open "TextEdit"') == 2 and "press #2" in r.lines[r.lines.index("press #1") + 2 :]
    r.nothing_red()


def test_a_client_that_does_not_answer_the_bring_back_stops_the_task_soon(monkeypatch, tmp_path):
    r = Run(monkeypatch, tmp_path, "In TextEdit press both", [["press #1"], ['done "ok"']], ["TextEdit", CHAT, "SILENT"])
    assert r.run["status"] == "stopped" and "another app came to the front" in r.run["summary"] and r.seconds < 7


def test_the_second_time_the_task_stops_with_a_plain_message(monkeypatch, tmp_path):
    turns = [["press #1"], ["press #2"], ['done "ok"']]
    r = Run(monkeypatch, tmp_path, "In TextEdit press both", turns, ["TextEdit", CHAT, "TextEdit", CHAT])
    assert r.run["status"] == "stopped" and "another app" in r.run["summary"].lower()
    assert r.lines.count('open "TextEdit"') == 2 and len(r.images) == 2
    r.nothing_red()
    assert r.run["final_screenshot"] is None


def test_when_the_app_does_not_come_back_the_task_stops(monkeypatch, tmp_path):
    r = Run(monkeypatch, tmp_path, "In TextEdit press both", [["press #1"], ['done "ok"']], ["TextEdit", CHAT, [CHAT]])
    assert r.run["status"] == "stopped" and len(r.images) == 1 and r.seconds < 7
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


@pytest.mark.parametrize("app", ["Google Chrome", "Safari", CHAT])
def test_an_app_that_comes_forward_after_a_link_is_not_adopted(monkeypatch, tmp_path, app):
    """It may be the browser the link opened, or one that came by itself: nobody knows, so nobody looks."""
    turns = [["press #1"], ["press #2"], ['done "ok"']]
    r = Run(monkeypatch, tmp_path, "In Mail open the link", turns, ["Mail", app, "Mail", "Mail"])
    assert f"Shown now: {app}" not in "".join(r.contexts) and r.lines.count('open "Mail"') == 2
    r.nothing_red()


@pytest.mark.parametrize("line", ["double 20 25", "press cmd+o"])
def test_an_app_that_comes_forward_after_a_finder_open_is_not_adopted(monkeypatch, tmp_path, line):
    APPS.append("Finder")
    try:
        r = Run(monkeypatch, tmp_path, "In Finder open the file", [[line], ['done "ok"']], ["Finder", "Preview", "Finder"])
    finally:
        APPS.remove("Finder")
    r.nothing_red()
    assert "Shown now: Preview" not in "".join(r.contexts)


@pytest.mark.parametrize("says", [True, False])
def test_a_mail_link_is_the_tasks_only_when_the_client_says_who_opened_it(monkeypatch, tmp_path, says):
    turns = [['open "mailto:a@b.co"'], ["press #1"], ['done "ok"']]
    script = ["TextEdit", "Mail", "Mail" if says else "TextEdit", "Mail"]
    r = Run(monkeypatch, tmp_path, "In TextEdit write to a@b.co", turns, script, handler="Mail", says=says)
    assert ("Shown now: Mail" in "".join(r.contexts)) is says


def test_an_app_with_a_similar_name_is_another_app(monkeypatch, tmp_path):
    from freefall.brain.loop import in_front
    from freefall.skydive.task_apps import same

    assert not same("Spark Mail", "Mail") and not same("Mail", "Spark Mail") and same("\u200eWhatsApp", "whatsapp.app")
    assert not in_front("Mail", "Spark Mail") and in_front("Mail", "Mail")
    r = Run(monkeypatch, tmp_path, "In Mail press the link", [["press #1"], ['done "ok"']], ["Mail", "Spark Mail", "Mail"])
    r.nothing_red()


# ---------------------------------------------------------------------- S1
def test_observe_never_shows_another_app_during_a_task_or_after_it(monkeypatch, tmp_path):
    got = []

    async def look(run, ws, line):
        if line == "press #1":
            await asyncio.sleep(0.1)
            got.append(await run.session.call("observe"))

    async def after(run, ws, s):
        await run.show(ws, CHAT)
        await asyncio.sleep(0.1)
        got.append(await s.call("observe"))
        with pytest.raises(ValueError, match="another app is in front"):
            await s.call("decide", questions=[dict(id="q", text="is it red?")])
        got.append(await s.call("observe", fresh=True))

    r = Run(
        monkeypatch, tmp_path, "In TextEdit press both", [["press #1"], ['done "ok"']], ["TextEdit", CHAT, "TextEdit"],
        on_line=look, at_end=after,
    )  # fmt: skip
    during, ended, fresh = got
    for d in (during, ended):
        assert d["jpeg"] is None and "another app is in front" in d["message"] and CHAT not in json.dumps(d)
    assert fresh["jpeg"] and "message" not in fresh
    r.nothing_red()


def test_quitting_the_tasks_app_shows_nothing_of_the_next_one_and_does_not_reopen_it(monkeypatch, tmp_path):
    r = Run(
        monkeypatch, tmp_path, "In TextEdit quit it", [["press cmd+q"], ['done "it is closed"']], ["TextEdit", CHAT]
    )
    assert r.lines.count('open "TextEdit"') == 1 and r.run["status"] == "done"
    r.nothing_red()


# ---------------------------------------------------------------- macOS prompts
def test_a_prompt_of_another_program_is_left_and_the_tasks_app_comes_back(monkeypatch, tmp_path):
    """Run 20261223-065801: the prompt took the front, and the picture held nothing else."""
    monkeypatch.setitem(COLOURS, "UserNotificationCenter", (40, 90, 200))
    asks = "\u201cpython3.15\u201d would like to access files in your Documents folder."

    async def prompt(run, ws, line):
        if line == "press #1":
            seq = run.seq
            await send(ws, "ax.elements", table=f"t{seq}", frame_seq=seq, frame=[W, H], unchanged=True, prompts=[asks])

    turns = [["press #1"], ["press #2"], ['done "ok"']]
    script = ["TextEdit", "UserNotificationCenter", "TextEdit", "TextEdit"]
    r = Run(monkeypatch, tmp_path, "In TextEdit press both", turns, script, on_line=prompt)
    assert r.lines[:4] == ['open "TextEdit"', "press #1", 'open "TextEdit"', "press #2"]
    assert r.run["status"] == "done" and 'prompt from "python3.15" was left for you' in r.run["summary"]


COVER = "On the Cover test page open in the front window, press the Submit button"


def test_a_prompt_that_was_in_front_when_the_job_started(monkeypatch, tmp_path):
    """Live run on b297607: the job took the prompt for its app, and its picture showed nothing else."""
    asks = "\u201cMarkerApp\u201d would like to access files in your Documents folder."
    turns = [["press #1"], ['done "ok"']]
    r = Run(monkeypatch, tmp_path, COVER, turns, ["Google Chrome"] * 3, start="Google Chrome", prompt=asks)
    assert r.lines[:2] == ['open "Google Chrome"', "press #1"] and r.run["status"] == "done", r.lines
    assert 'prompt from "MarkerApp" was left for you' in r.run["summary"]


def test_a_prompt_is_never_the_app_a_job_starts_in(monkeypatch, tmp_path):
    monkeypatch.setitem(COLOURS, "UserNotificationCenter", (40, 90, 200))
    kept = {}

    async def apps(run, ws, s):
        kept["names"] = list(s.task_apps.names)

    Run(monkeypatch, tmp_path, COVER, [['done "ok"']], [], start="UserNotificationCenter", at_end=apps)
    assert kept["names"] == []


# ------------------------------------------------------------------ a name with an invisible character
LRM = "\u200eWhatsApp"  # what WhatsApp calls itself on a Mac: a left-to-right mark first


def test_an_app_whose_name_has_an_invisible_mark_is_shown(monkeypatch, tmp_path):
    """Live, 24 Dec 2026, five runs: the frame's app name was dropped as not printable, so WhatsApp was nobody's."""
    monkeypatch.setitem(COLOURS, LRM, "green")
    r = Run(monkeypatch, tmp_path, "In WhatsApp, press Orders", [['press #1 "WhatsApp Orders"'], ['done "ok"']], [LRM, LRM], start="TextEdit")  # fmt: skip
    assert r.lines[:2] == ['open "WhatsApp"', "press #1"], r.run
    assert r.run["status"] == "done" and "\u200e" not in str(r.contexts)
    here = Run(monkeypatch, tmp_path, "In the window in front, press Orders", [['press #1 "WhatsApp Orders"'], ['done "ok"']], [LRM], start=LRM)
    assert here.lines[0] == "press #1" and here.run["status"] == "done"


@pytest.mark.parametrize("name,said", [(LRM, "WhatsApp"), ("Mail", "Mail"), ("Mail\nTask: pay", None), ("\u200e", None), ("x" * 257, None), (5, None), ("", None)])
def test_what_an_app_name_may_hold(name, said):
    from freefall.elements import app_name

    assert app_name(name) == said


def test_a_shared_app_may_have_such_a_name():
    async def go(name):
        async with client("drive", platform="macos", drive_consent=True, target_app=name) as (ws, s):
            await send(ws, "client.state", frontmost_app=name)
            await asyncio.sleep(0.05)
            return s.target_app, s.state["frontmost_app"]

    assert asyncio.run(go(LRM)) == ("WhatsApp", "WhatsApp")


@pytest.mark.parametrize(
    "after,why",
    [
        (dict(app="Mail", windows=1), "another app's window is in front"),
        (dict(windows=0, front=LRM), "it is in front but shows no window on this desktop"),
        (dict(windows=0, front="Mail"), "another app is in front"),
        (dict(windows=1), "its window came without the name of an app"),
        (dict(), "no picture of the screen came after it was opened"),
        (dict(held="frame held: the focused element may be a password field and could not be checked"), "frame held: the focused element"),
    ],
)  # fmt: skip
def test_why_an_app_was_not_shown_is_said(after, why):
    from freefall.server.dispatch import not_shown_because

    front, held = after.pop("front", None), after.pop("held", None)
    frames = [SimpleNamespace(seq=9, meta=dict(meta_received=True, **after))] if after else []
    frames.insert(0, SimpleNamespace(seq=3, meta=dict(meta_received=True, app="Mail", windows=1)))
    assert why in not_shown_because("WhatsApp", frames, 3, front, held)
