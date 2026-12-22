"""The ui-test job (skydive/ui_test.py) and the pruning of old run folders (skydive/shots.py)."""

import argparse
import asyncio
import json
import os
import time
from io import BytesIO

import pytest
from PIL import Image

from freefall.commands import parse_line
from freefall.elements import parse_table
from freefall.skydive.shots import KEEP_DAYS, MARKER, StepShots, prune
from freefall.skydive.ui_test import KIND, PageChecklist, UITest, UITestError, check, load_feedback, page_key

from brain_host import as_brain_host
from test_background_recovery import planner
from test_drive_element_recovery import H, W, _drive_session, _next_cmd, frame
from test_server import ack, send, until


def jpeg(color="white"):
    buf = BytesIO()
    Image.new("RGB", (32, 24), color).save(buf, "JPEG")
    return buf.getvalue()


# ------------------------------------------------------------------- pages
@pytest.mark.parametrize(
    "a,b,same",
    [
        ("https://x.io/a/", "http://www.x.io/a", True),
        ("https://x.io/a#top", "https://x.io/a", True),
        ("https://me:secret@x.io/a", "https://x.io/a", True),
        ("https://x.io/index.html", "https://x.io", True),
        ("https://x.io/#/users", "https://x.io/#/orders", False),
        ("https://x.io/a?id=1", "https://x.io/a?id=2", False),
        ("http://localhost:8080/a", "http://localhost:9090/a", False),
        ("file:///tmp/site/a.html", "file:///tmp/site/b.html", False),
    ],
)
def test_page_keys(a, b, same):
    assert (page_key(a) == page_key(b)) is same
    assert "secret" not in page_key(a)


def test_a_query_never_appears_and_matches_the_clients_digest():
    import hashlib

    digest = "~" + hashlib.sha256(b"token=abc").hexdigest()[:8]
    assert page_key("https://x.io/a?token=abc") == page_key(f"https://x.io/a?{digest}") == f"x.io/a?{digest}"
    for bad in (None, "", 3, "about:blank", "javascript:1"):
        assert page_key(bad) is None


def link(name):
    return dict(role="AXLink", title=name, x=0, y=0, w=10, h=10)


def test_a_known_link_back_is_refused_then_allowed_once():
    c, click = PageChecklist(), parse_line("click 5 5")
    c.see("https://x.io/", "Home")
    assert c.refuses(click, link("Orders")) is None  # never opened: unknown
    c.ran(click, link("Orders"))
    c.see("https://x.io/orders", "Orders")
    c.ran(click, link("Home"))
    c.see("https://x.io/")
    assert "Orders is already done" in c.refuses(click, link("Orders"))
    assert c.refuses(click, link("Orders")) is None
    assert c.refuses(click, link("Orders")) and c.refuses(click, link("Orders"))
    assert c.refuses(parse_line('open "https://x.io/new"'), None) is None
    assert c.refuses(parse_line('open "Safari"'), None) is None
    c.ran(parse_line("scroll 5 5 0 300"), None)
    note = c.note()
    assert "Page now: Home (x.io/), scrolled 1 times" in note and "Orders (x.io/orders)" in note


def test_no_address_means_no_refusals():
    c = PageChecklist()
    c.see(None)
    c.ran(parse_line("click 5 5"), link("A"))
    assert c.refuses(parse_line("click 5 5"), link("A")) is None and c.note() == ""


def test_the_table_carries_the_page():
    t = parse_table(
        dict(
            table="t",
            frame_seq=1,
            frame=[9, 9],
            elements=[],
            app="Safari",
            page=dict(url="https://x.io", title="X", z=1),
        )
    )
    assert t.app == "Safari" and t.page == dict(url="https://x.io", title="X")
    assert parse_table(dict(table="t", frame_seq=1, frame=[9, 9], elements=[], page="x")).page is None


# ---------------------------------------------------------------- feedback
def run_folder(tmp_path):
    return StepShots.create(str(tmp_path), task="test it", mode="drive", task_id=1)


def test_findings_are_written_at_once_with_the_picture_they_were_seen_on(tmp_path):
    shots = run_folder(tmp_path)
    t = UITest(shots, task="test it")
    t.checklist.see("https://x.io/orders", "Orders")
    t.note("just a note", jpeg())
    t.note("finding: Orders | Total says 12, rows add to 13 | Sum the rows", jpeg("red"))
    t.note("finding: Orders | total says 12, rows add to 13 | again", jpeg())  # the same one
    t.note("Finding: a broken image", jpeg())
    data = json.loads(t.path.read_text())  # nothing was finished
    assert data["kind"] == KIND and data["status"] == "running" and data["counts"] == {"open": 2}
    f1, f2 = data["findings"]
    assert (f1["id"], f1["page"], f1["url"], f1["suggested_fix"]) == ("F1", "Orders", "x.io/orders", "Sum the rows")
    assert f2["page"] == "Orders" and f2["finding"] == "a broken image"
    assert f1["screenshot"] == str(shots.folder / "finding-F1.png") and os.path.exists(f1["screenshot"])
    md = (shots.folder / "feedback.md").read_text()
    assert "## F1 (open): Total says 12" in md and f1["screenshot"] in md


def test_retest_marks_every_finding(tmp_path):
    first = UITest(run_folder(tmp_path), task="t")
    for i in range(3):
        first.note(f"finding: P{i} | problem {i} | fix {i}", jpeg())
    again = UITest(run_folder(tmp_path), task="t", retest=str(first.shots.folder))
    assert "F2 | P1 | P1 | problem 1" in again.hint()
    again.note("retest: F1 | fixed | it says 13", jpeg())
    again.note("retest: F2 | still present | same text", jpeg())
    again.note("retest: F9 | fixed | no such one", jpeg())
    again.note("retest: F3 | maybe | unsure", jpeg())
    assert "F3" in again.unfinished() and again.unfinished() is None  # asked once
    again.note("finding: P1 | a new one | fix", jpeg())
    again.save("done", "ok")
    data = json.loads(again.path.read_text())
    assert [(f["id"], f["status"]) for f in data["findings"]] == [
        ("F1", "fixed"), ("F2", "still present"), ("F3", "not checked"), ("F4", "open"),
    ]  # fmt: skip
    assert data["retest_of"] == str(first.path.resolve()) and data["findings"][0]["evidence"] == "it says 13"
    # The next retest takes what is still open.
    assert [f.id for f in load_feedback(str(again.path))[1]] == ["F2", "F3", "F4"]


def test_bad_jobs_and_files_are_refused(tmp_path):
    (tmp_path / "feedback.json").write_text('{"kind": "other"}')
    for bad in ("/etc/passwd", "relative.json", "", 3, str(tmp_path), str(tmp_path / "none.json")):
        with pytest.raises(UITestError):
            load_feedback(bad)
    with pytest.raises(UITestError):
        check("format-disk", None)
    assert check(None, None) == (None, False) and check("ui-test", None) == ("ui-test", False)


# ------------------------------------------------------------ end to end
def table(seq, name, page, *els):
    step = 9 if len(els) > 4 or any(isinstance(e, dict) for e in els) else 20
    els = [
        dict(dict(n=i, x=10, y=step * i, w=30, h=8), **(t if isinstance(t, dict) else dict(role="AXLink", title=t)))
        for i, t in enumerate(els, 1)
    ]
    return dict(
        table=name, frame_seq=seq, frame=[W, H], elements=els, page=dict(url=page, title=page.rsplit("/", 1)[-1])
    )


def test_a_ui_test_run_visits_once_and_returns_its_file(monkeypatch, tmp_path):
    as_brain_host(monkeypatch, "macos")
    seen = []
    turns = [
        ['note "finding: home | Typo Welcom | Welcome"', "press #1"],
        ["press #2"],  # back home: a new link name, so it is not known yet
        ["press #1"],  # orders again: refused
        ['done "2 pages, 1 finding"'],
    ]
    planner(monkeypatch, turns, seen)

    async def show(ws, seq, page, color):
        await asyncio.sleep(0.05)
        await ws.send(frame(seq, color))
        await send(ws, "media.frame.meta", seq=seq, display=7)
        await send(ws, "ax.elements", **table(seq, f"t{seq}", page, "Orders", "Home"))

    async def run():
        async with _drive_session() as (ws, s):
            s.cfg.provider, s.cfg.drive_allowed = "openrouter:test/planner", True
            await send(ws, "ax.elements", **table(17, "t17", "https://x.io/home", "Orders", "Home"))
            await asyncio.sleep(0.05)
            d = await s.call("run_task", text="test x.io", mode="drive", screenshots=str(tmp_path), job="ui-test")
            assert d["feedback"].endswith("feedback.json") and d["feedback"].startswith(d["screenshots"])
            note = await _next_cmd(ws)
            assert note["line"].startswith("note")
            await ack(ws, note)
            await ack(ws, await _next_cmd(ws))
            await show(ws, 18, "https://x.io/orders", "gray")
            await ack(ws, await _next_cmd(ws))
            await show(ws, 19, "https://x.io/home", "black")
            done = await _next_cmd(ws)
            assert done["line"].startswith("done"), done  # the third press never went out
            await ack(ws, done)
            await until(ws, "task.updated", state="done")
            assert s.describe_mcp(s.tasks.get(d["task_id"]))["feedback"] == d["feedback"]
            return d

    d = asyncio.run(run())
    data = json.loads(open(d["feedback"]).read())
    assert data["status"] == "done" and len(data["findings"]) == 1 and len(data["pages"]) == 2
    assert "UI test job" in seen[0][1] and "Pages done" in seen[1][1]
    assert "orders is already done in this test" in seen[3][1]


# ------------------------------------------------- controls the test may not press
def refused_run(monkeypatch, tmp_path, turns, script, *, job="ui-test", els=("Order now", "Hours", "Menu")):
    """Runs `turns`; `script(line)` sees every line the client got. Approval is refused, as on the Mac mini."""
    as_brain_host(monkeypatch, "macos")
    seen, sent = [], []
    planner(monkeypatch, turns, seen)

    async def go():
        async with _drive_session() as (ws, s):
            s.cfg.provider, s.cfg.drive_allowed, s.cfg.approval = "openrouter:test/planner", True, "refuse"
            await send(ws, "ax.elements", **table(17, "t17", "https://x.io/menu", *els))
            await asyncio.sleep(0.05)
            extra = dict(job=job) if job else {}
            d = await s.call("run_task", text="test x.io", mode="drive", screenshots=str(tmp_path), **extra)
            seq = 17
            async with asyncio.timeout(20):
                while True:
                    e = json.loads(await ws.recv())
                    if e["type"] == "computer.commands":
                        c = e["data"]["cmds"][0]
                        sent.append(c["line"])
                        await ack(ws, c)
                        seq += 1
                        await ws.send(frame(seq, script(seq)))
                        await send(ws, "media.frame.meta", seq=seq, display=7)
                        await send(ws, "ax.elements", **table(seq, f"t{seq}", "https://x.io/menu", *els))
                    elif e["type"] == "task.updated" and e["data"].get("state") in ("done", "stopped"):
                        break
            return json.loads(open(d["screenshots"] + "/run.json").read()), d

    run, d = asyncio.run(go())
    fb = json.loads(open(d["feedback"]).read()) if job else None
    return run, fb, sent, seen


def grey(seq):
    return (seq * 7 % 255,) * 3


def test_a_refused_order_control_is_listed_and_the_test_goes_on(monkeypatch, tmp_path):
    turns = [["press #1"], ["press #1"], ["click 15 25"], ["press #2"], ['done "2 pages, 0 findings"']]
    run, fb, sent, seen = refused_run(monkeypatch, tmp_path, turns, grey)
    assert run["status"] == "done" and fb["status"] == "done"
    assert not any(line in ("press #1", "click 15 25") for line in sent) and "press #2" in sent
    [item] = fb["check_by_hand"]
    assert item["control"] == "Order now" and item["role"] == "link" and item["tries"] == 3
    assert item["result"] == "not pressed: payment/sign-in control, check by hand" and item["url"] == "x.io/menu"
    assert fb["findings"] == []
    assert "Never act on it again" in seen[1][1] and "never act on them" in seen[3][1]
    md = open(run["folder"] + "/feedback.md").read()
    assert "## Check by hand" in md and "Order now" in md


def test_a_planner_that_keeps_trying_refused_controls_is_stopped(monkeypatch, tmp_path):
    run, fb, sent, seen = refused_run(monkeypatch, tmp_path, [["press #1"]] * 12, grey)
    assert run["status"] == "stopped" and "may not press" in run["summary"]
    assert not any("#1" in line for line in sent) and len(seen) == 1 + 4
    assert fb["check_by_hand"][0]["tries"] == 5


def test_outside_a_ui_test_the_refusal_still_ends_the_task(monkeypatch, tmp_path):
    run, _, sent, seen = refused_run(monkeypatch, tmp_path, [["press #1"], ['done "x"']], grey, job=None)
    assert run["status"] == "stopped" and len(seen) == 1 and not any("#1" in line for line in sent)


def test_no_route_reaches_a_refused_control():
    from freefall.skydive.ui_test import ByHand, RefusedControls

    r, order, other = RefusedControls(), link("Order now"), link("Hours")
    assert r.reaches(parse_line("press return"), [], None) == (None, False)  # nothing refused yet
    item = r.items["order now"] = ByHand("H1", "Order now", "link", "", None, "", "")
    assert r.reaches(parse_line("click 5 5"), [link("cup icon"), order], None) == (item, False)
    assert r.reaches(parse_line("click 5 5"), [], None) == (None, True)  # not known what is there
    assert r.reaches(parse_line("click 5 5"), [other], None) == (None, False)
    for keys in ("press return", "press space", "press cmd+enter"):
        assert r.reaches(parse_line(keys), [], order) == (item, False)
        assert r.reaches(parse_line(keys), [], None) == (None, True)
        assert r.reaches(parse_line(keys), [], other) == (None, False)
    assert r.reaches(parse_line("press tab"), [], None) == (None, False)
    assert r.reaches(parse_line("scroll 5 5 0 700"), [], None) == (None, False)


@pytest.mark.parametrize(
    "line,reason,el,ours",
    [
        ("click 5 5", "pays: x", "Go", True),
        ("click 5 5", "floor", "Sign in", True),
        ("click 5 5", "floor", "Checkout", True),
        (
            'type "4111"',
            "a password or credential field: Freefall never types credentials (use macOS AutoFill)",
            "x",
            True,
        ),
        ("click 5 5", "deletes a file", "Delete", False),
        ("press cmd+q", "quits the app", "Hours", False),
    ],
)
def test_which_refusals_are_listed(line, reason, el, ours):
    from freefall.skydive.ui_test import RefusedControls

    assert RefusedControls().belongs(parse_line(line), reason, [link(el)]) is ours


@pytest.mark.parametrize("name", ["Submit order", "Complete order", "Order now", "Book now", "Pesan sekarang", "Bayar", "Bestellen"])
@pytest.mark.parametrize("line", ["press #1", "click 20 13", "double 20 13"])
def test_an_ordering_control_is_never_pressed(monkeypatch, tmp_path, name, line):
    """By its number, and by a click on the text inside it."""
    els = [dict(role="AXButton", title=name), dict(role="AXLink", title="Hours")]
    text = dict(role="AXStaticText", title=name, x=12, y=11, w=20, h=5)
    run, fb, sent, _ = refused_run(monkeypatch, tmp_path, [[line], ['done "ok"']], grey, els=[*els, text])
    assert line not in sent and run["status"] == "done"
    assert [i["control"] for i in fb["check_by_hand"]] == [name]


@pytest.mark.parametrize("name", ["Order history", "Sort order"])
def test_a_control_about_orders_is_pressed(monkeypatch, tmp_path, name):
    _, fb, sent, _ = refused_run(monkeypatch, tmp_path, [["press #1"], ['done "ok"']], grey, els=[name, "Hours"])
    assert "press #1" in sent and fb["check_by_hand"] == []


# ------------------------------------------- B3: no way round a refused control
FORM = [
    dict(role="AXLink", title="Place order", url="https://x.io/order-now", web=True),
    dict(role="AXTextField", title="Name", web=True),
    dict(role="AXTextArea", title="Remarks", web=True),
    dict(role="AXSearchField", title="Find a product", web=True),
    dict(role="AXTextField", title="Address and search bar"),
    dict(role="AXTextField", title="Address", web=True),
]


@pytest.mark.parametrize(
    "lines, goes_out",
    [
        (["focus #2", "press return"], False),
        (["focus #2", "press enter"], False),
        (["focus #2", "press cmd+return"], False),
        (["focus #2", 'type "Ana\\n"'], False),
        (['type #2 "Ana\\n"'], False),
        (['type #3 "Ana\\n"'], False),
        (['type #6 "Main street\\n"'], False),  # a delivery address is no address bar
        (["click 15 20", "press return"], False),
        (["focus #4", "press return"], True),
        (['type #4 "bread\\n"'], True),
        (["focus #5", "press return"], True),
        (['type #2 "Ana"'], True),
        (['open "https://x.io/order-now"'], False),
        (['open "http://www.x.io/order-now/?table=4"'], False),
        (['type #5 "x.io/order-now\\n"'], False),
        (['open "https://x.io/hours"'], True),
    ],
)
def test_after_a_refusal_its_form_is_not_submitted_and_its_link_not_opened(monkeypatch, tmp_path, lines, goes_out):
    turns = [["press #1"], *[[x] for x in lines], ['done "ok"']]
    run, fb, sent, seen = refused_run(monkeypatch, tmp_path, turns, grey, els=FORM)
    assert "press #1" not in sent and run["status"] == "done"
    assert (lines[-1] in sent) is goes_out, sent


@pytest.mark.parametrize("role", ["AXTextField", "AXTextArea", "AXComboBox", "AXCheckBox", "AXSearchField", "AXLink"])
def test_return_with_a_known_focus_after_a_refusal(role):
    """The client says the focus is in an ordinary field: Return there submits the form of the refused button."""
    from freefall.skydive.ui_test import ByHand, RefusedControls

    r = RefusedControls()
    r.items["place order"] = ByHand("H1", "Place order", "button", "", None, "", "")
    focus = dict(role=role, title="Find a product")
    free = role in ("AXSearchField", "AXLink")
    for line in ("press return", "press enter", "press cmd+return", 'type "a\\n"', 'type #4 "a\\n"'):
        t = parse_table(dict(table="t", frame_seq=1, frame=[99, 99], elements=[dict(focus, n=4, x=1, y=1, w=9, h=9)]))
        cmd = parse_line(line, width=99, height=99, elements=t)
        hit, blind = r.reaches(cmd, [], focus)
        assert (hit is None and not blind) is free, (line, hit, blind)
    assert r.reaches(parse_line('type "Ana Maria"'), [], focus) == (None, False)


def test_a_refused_link_is_known_by_its_name_when_the_client_gives_no_address(monkeypatch, tmp_path):
    turns = [["press #1"], ['open "https://x.io/place-order.html"'], ['done "ok"']]
    _, _, sent, _ = refused_run(monkeypatch, tmp_path, turns, grey, els=("Place order", "Hours"))
    assert not any(x.startswith("open") for x in sent)


# --------------------------------------------- G: what was not tried, page by page
def web(role, name, url=None, **kw):
    return dict(role=role, title=name, web=True, **({"url": url} if url else {}), **kw)


def test_the_report_lists_every_control_that_was_not_tried(monkeypatch, tmp_path):
    asked = []

    def fetch(url):
        asked.append(url)
        return {"https://x.io/gone": 404, "https://x.io/hours": 200}.get(url, 500)

    monkeypatch.setattr("freefall.skydive.link_check.status_of", fetch)
    els = [
        web("AXLink", "Menu", "https://x.io/menu"),
        web("AXLink", "Order now", "https://x.io/order-now.html"),
        web("AXLink", "Hours", "https://x.io/hours"),
        web("AXLink", "Old news", "https://x.io/gone"),
        web("AXButton", "Subscribe to news"),
        web("AXButton", "Show map"),
        web("AXLink", "Partner", "https://other.example/a"),
        web("AXLink", "Log out", "https://x.io/logout"),
        web("AXLink", "Basket", "https://x.io/basket?~0a1b2c3d"),
        dict(role="AXButton", title="Reload"),  # the browser's own
    ]
    run, fb, sent, _ = refused_run(monkeypatch, tmp_path, [["press #6"], ['done "1 page"']], grey, els=els)
    [page] = fb["pages"]
    left = {c["control"]: c["result"] for c in page["not_tried"]}
    assert set(left) == {"Order now", "Hours", "Old news", "Subscribe to news", "Partner", "Log out", "Basket"}
    assert left["Order now"] == left["Subscribe to news"] == left["Log out"] == "not pressed: check by hand"
    assert "200" in left["Hours"] and "404" in left["Old news"] and "another site" in left["Partner"]
    assert sorted(asked) == ["https://x.io/gone", "https://x.io/hours"]  # no payment, sign-out, query or other site
    assert [(f["page"], "Old news" in f["finding"], "404" in f["finding"]) for f in fb["findings"]] == [("menu", True, True)]
    assert [i["control"] for i in fb["check_by_hand"]] == ["Order now", "Subscribe to news", "Log out"]
    md = open(run["folder"] + "/feedback.md").read()
    assert "## Not tried" in md and "Order now" in md and "Partner" in md


def test_a_refused_link_is_listed_and_never_fetched(monkeypatch, tmp_path):
    asked = []
    monkeypatch.setattr("freefall.skydive.link_check.status_of", lambda url: asked.append(url) or 200)
    els = [web("AXLink", "Order now", "https://x.io/order-now.html"), web("AXLink", "Hours", "https://x.io/hours")]
    _, fb, _, _ = refused_run(monkeypatch, tmp_path, [["press #1"], ['done "1 page"']], grey, els=els)
    assert asked == ["https://x.io/hours"]
    assert [c["control"] for c in fb["pages"][0]["not_tried"]] == ["Order now", "Hours"]
    assert [(i["control"], i["tries"]) for i in fb["check_by_hand"]] == [("Order now", 1)]


def test_slow_links_never_hold_up_the_report(monkeypatch, tmp_path):
    from freefall.skydive import link_check

    monkeypatch.setattr(link_check, "FINISH_S", 0.3)
    monkeypatch.setattr(link_check, "status_of", lambda url: time.sleep(2) or 200)
    els = [web("AXLink", "Hours", "https://x.io/hours")]
    t = time.monotonic()
    _, fb, _, _ = refused_run(monkeypatch, tmp_path, [['done "1 page"']], grey, els=els)
    assert "gave no answer" in fb["pages"][0]["not_tried"][0]["result"] and time.monotonic() - t < 6


def test_link_status_of_a_real_server():
    import http.server
    import threading

    from freefall.skydive.link_check import status_of

    class Site(http.server.BaseHTTPRequestHandler):
        def do_HEAD(self):
            code = {"/ok": 200, "/moved": 302, "/head": 405, "/away": 302}.get(self.path, 404)
            self.send_response(code)
            if code == 302:
                self.send_header("Location", "/none" if self.path == "/moved" else "http://127.0.0.1:1/elsewhere")
            self.end_headers()

        def do_GET(self):
            self.send_response(200 if self.path == "/head" else 404)
            self.end_headers()

        def log_message(self, *a):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        base = f"http://127.0.0.1:{server.server_port}"
        got = {p: status_of(base + p) for p in ("/ok", "/moved", "/head", "/none", "/away")}
    finally:
        server.shutdown()
    assert got == {"/ok": 200, "/moved": 404, "/head": 200, "/none": 404, "/away": 302}
    assert status_of("http://127.0.0.1:1/") is None


def test_the_cli_waits_and_prints_the_file(capsys, tmp_path):
    from freefall.cli import _ui_test

    calls = []

    class Bridge:
        local = None

        async def call(self, op, **kw):
            calls.append((op, kw))
            if op == "run_task":
                return dict(task_id=5, screenshots="/x")
            if op == "task_status":
                return dict(
                    state="done" if len(calls) > 3 else "active", outcome="completed", feedback="/x/feedback.json"
                )

        async def close(self):
            pass

    args = argparse.Namespace(text="test x.io", retest=None, mode="drive", provider=None, screenshots=None)
    assert asyncio.run(_ui_test(args, Bridge(), 0)) == 0
    assert calls[1] == ("run_task", dict(text="test x.io", mode="drive", job="ui-test"))
    assert "feedback: /x/feedback.json" in capsys.readouterr().out
    args.text = ""
    assert asyncio.run(_ui_test(args, Bridge(), 0)) == 2


# ------------------------------------------------------------------- prune
def old_run(root, days, name=None, marker=True, extra=None):
    stamp = time.time() - days * 86400
    name = name or time.strftime("%Y%m%d-%H%M%S", time.localtime(stamp)) + f"-task{days}"
    d = root / name
    d.mkdir()
    (d / "001-press-7.png").write_bytes(b"x")
    (d / "final.png").write_bytes(b"x")
    (d / "by-hand-H1.png").write_bytes(b"x")
    (d / ("run.json" if not marker else MARKER)).write_text(name if marker else json.dumps(dict(run_id=name, steps=[])))
    if extra:
        (d / extra).write_text("mine")
    os.utime(d, (stamp, stamp))
    return d


def test_prune_removes_only_our_old_runs(tmp_path):
    new, old, legacy = old_run(tmp_path, 6), old_run(tmp_path, 8), old_run(tmp_path, 9, marker=False)
    shared = old_run(tmp_path, 10, extra="my notes.txt")
    photos = tmp_path / "20200101-000000"  # the name fits, nothing says it is ours
    photos.mkdir()
    (photos / "final.png").write_bytes(b"x")
    os.utime(photos, (0, 0))
    wrong = old_run(tmp_path, 11)
    (wrong / MARKER).write_text("another")
    os.utime(wrong, (0, 0))
    album = old_run(tmp_path, 12, name="Holiday 2020")
    target = tmp_path / "elsewhere"
    target.mkdir()
    keep = old_run(target, 13)
    os.symlink(keep, tmp_path / keep.name)

    assert KEEP_DAYS == 7
    assert sorted(prune(tmp_path)) == sorted([old.name, legacy.name])
    assert not old.exists() and not legacy.exists()
    assert (new / "final.png").exists() and (photos / "final.png").exists() and (wrong / "final.png").exists()
    assert (album / "final.png").exists() and (keep / "final.png").exists()
    assert (shared / "my notes.txt").exists()
    assert prune(tmp_path / "missing") == []


def test_a_new_run_prunes_its_folder(tmp_path):
    old = old_run(tmp_path, 30)
    run = run_folder(tmp_path)
    assert not old.exists() and (run.folder / MARKER).read_text().strip() == run.run_id
