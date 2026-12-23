"""The reviewer's scenarios on f7ba9a6: remembered labels (B1), typing after a password control (B2), what
counts as shown (C) and who is another person (D)."""

import asyncio
import json
from types import SimpleNamespace

import pytest

from freefall.commands import parse_line
from freefall.skydive.done_check import Seen

from brain_host import as_brain_host
from test_background_recovery import planner
from test_drive_element_recovery import H, W, _drive_session, frame
from test_drive_results_seen import FIRST, calc
from test_drive_send_rules import BODY, ELS, run as send_run
from test_server import ack, send

BARE = dict(role="AXButton", x=10, y=10, w=20, h=9)
FIELD = dict(role="AXTextField", x=40, y=10, w=30, h=9)
SECURE = dict(FIELD, subrole="AXSecureTextField")
NAMES = [
    dict(role="AXButton", title=t, x=10 + 25 * i, y=60, w=20, h=9)
    for i, t in enumerate(["Hours", "Sort", "Map", "Help"])
]
OTHERS = [dict(e, title=t) for e, t in zip(NAMES, ["Cart", "Home", "Orders", "News"])]
A, B = dict(url="https://x.io/a", title="A"), dict(url="https://x.io/b", title="B")


def play(monkeypatch, tmp_path, turns, screens, *, job=None, focus=None):
    """`screens[i]`: (elements, page) after the i-th line; the last one stays. `focus`: line -> what the client
    reports as focused from then on (twice a second, as the Mac app does)."""
    as_brain_host(monkeypatch, "macos")
    seen, sent = [], []
    planner(monkeypatch, [*turns, ['done "ok"']], seen)

    async def go():
        async with _drive_session() as (ws, s):
            s.cfg.provider, s.cfg.drive_allowed, s.cfg.approval = "openrouter:test/planner", True, "refuse"
            now, last = dict(focus=None), "c_0"

            async def show(seq, i):
                els, page = screens[min(i, len(screens) - 1)]
                rows = [dict(e, n=n) for n, e in enumerate(els, 1)]
                await send(
                    ws,
                    "ax.elements",
                    table=f"t{seq}",
                    frame_seq=seq,
                    frame=[W, H],
                    elements=rows,
                    **({"page": page} if page else {}),
                )

            async def report():
                while True:
                    await asyncio.sleep(0.3)
                    if now["focus"]:
                        await send(ws, "client.state", ax_focus=dict(now["focus"], after_cmd=last))

            await show(17, 0)
            await asyncio.sleep(0.05)
            d = await s.call(
                "run_task", text="test x.io", mode="drive", screenshots=str(tmp_path), **(dict(job=job) if job else {})
            )
            beat, seq = asyncio.create_task(report()), 17
            try:
                async with asyncio.timeout(25):
                    while True:
                        e = json.loads(await ws.recv())
                        if e["type"] == "computer.commands":
                            c = e["data"]["cmds"][0]
                            sent.append(c["line"])
                            last = c["cmd_id"]
                            now["focus"] = (focus or {}).get(c["line"], now["focus"])
                            await ack(ws, c)
                            seq += 1
                            await ws.send(frame(seq, (seq * 37 % 255,) * 3))
                            await send(ws, "media.frame.meta", seq=seq, display=7)
                            await show(seq, len(sent))
                        elif e["type"] == "task.updated" and e["data"].get("state") in ("done", "stopped"):
                            break
            finally:
                beat.cancel()
            return json.loads(open(d["screenshots"] + "/run.json").read())

    return asyncio.run(go()), sent, "\n".join(c for _, c in seen)


def hits(sent):
    return [x for x in sent if x == "press #1"]


# ----------------------------------------------------------------- B1
@pytest.mark.parametrize("first", ["Submit", "Confirm", "Share", "Sign in", "Post", "Delete item", "Menu"])
@pytest.mark.parametrize("page", [A, B, None])
def test_an_earlier_label_never_hides_a_later_order(monkeypatch, tmp_path, first, page):
    screens = [([BARE, *NAMES], A if page else None), ([BARE, *(NAMES if page is A else OTHERS)], page)]
    _, sent, _ = play(monkeypatch, tmp_path, [[f'press #1 "{first}"'], ['press #1 "Place order"']], screens)
    assert len(hits(sent)) == 1


def test_an_earlier_order_label_is_not_hidden_by_a_later_one(monkeypatch, tmp_path):
    turns = [['press #1 "Place order"'], ['press #1 "Next"'], ["press #1"]]
    _, sent, _ = play(monkeypatch, tmp_path, turns, [([BARE, *NAMES], A)], job="ui-test")
    assert hits(sent) == []


def test_reply_then_send_sends_once(monkeypatch):
    monkeypatch.setitem(ELS[2], "title", "")
    hello = f'type #{BODY} "Hello, we start at nine"'
    sent, _ = send_run(monkeypatch, [hello, 'press #3 "Reply"', 'press #3 "Send"', 'press #3 "Send"', "press #3"])
    assert sent.count("press #3") == 2


@pytest.mark.parametrize(
    "first, then, runs",
    [
        (([BARE, *NAMES], A), ([BARE, *NAMES], B), True),  # another address
        (([BARE, *NAMES], A), ([BARE, *NAMES], dict(A, title="Menu")), True),  # another title
        (([BARE, *NAMES], None), ([BARE, *OTHERS], None), False),  # another list, no address: not clear
        (([BARE, *NAMES], A), ([BARE, *NAMES[:3], OTHERS[3]], A), False),  # the same page
        (([BARE], None), ([BARE], None), False),  # not clear
    ],
)
def test_a_label_of_another_page_is_forgotten(monkeypatch, tmp_path, first, then, runs):
    named = dict(FIELD, role="AXButton", title="Hours")
    first, then = ([*first[0], named], first[1]), ([*then[0], named], then[1])
    n = len(first[0])
    turns = [['press #1 "Place order"'], [f'press #{n} "Hours"'], ['press #1 "Menu"']]
    _, sent, _ = play(monkeypatch, tmp_path, turns, [first, then], job="ui-test")
    assert bool(hits(sent)) is runs


@pytest.mark.parametrize("name", ["", "Toolbar"])
def test_a_key_on_an_unnamed_order_button_whatever_the_client_calls_it(monkeypatch, tmp_path, name):
    focus = {"focus #1": dict(role="AXButton", title=name)}
    turns = [['focus #1 "Place order"'], ["wait 2000", "press space"]]
    _, sent, _ = play(monkeypatch, tmp_path, turns, [([BARE, *NAMES], A)], focus=focus)
    assert not hits(sent) and "focus #1" not in sent  # the client clicks what does not take the focus


# ----------------------------------------------------------------- B2
SAY = 'type "hunter2"'


@pytest.fixture
def quick(monkeypatch):
    """The client here never reports the focus: do not wait 2 s for it."""
    from freefall.skydive import guard

    monkeypatch.setattr(guard, "SECRET_WAIT_S", 0.1, raising=False)


USE = dict(BARE, title="Use password")
GROUP = dict(BARE, role="AXGroup")


@pytest.mark.parametrize(
    "el, press",
    [
        (BARE, 'press #1 "Password"'),
        (GROUP, 'focus #1 "Password"'),
        (FIELD, 'press #1 "Verification code"'),
        (BARE, 'press #1 "Show password"'),
        (USE, 'press #1 "Use password"'),
        (USE, "click 20 14"),
    ],
)
@pytest.mark.parametrize("text", [SAY, "press h", "press cmd+v", 'type #2 "hunter2"'])
@pytest.mark.parametrize("one_turn", [True, False])
def test_nothing_is_typed_after_a_password_control(monkeypatch, tmp_path, quick, el, press, text, one_turn):
    turns = [[press, text]] if one_turn else [[press], [text]]
    _, sent, _ = play(monkeypatch, tmp_path, turns, [([el, dict(FIELD, y=30, title="Email"), *NAMES], None)])
    assert press.split(' "')[0] in sent and text not in sent


@pytest.mark.parametrize("then", ["click 55 14", "press #1", "focus #1"])
def test_a_field_that_moved_a_pixel_is_the_same_field(monkeypatch, tmp_path, quick, then):
    moved = dict(FIELD, x=FIELD["x"] + 1, y=FIELD["y"] - 1)
    screens = [([FIELD, *NAMES], None), ([moved, *NAMES], None)]
    _, sent, _ = play(monkeypatch, tmp_path, [['press #1 "Password"'], [then], [SAY], ['type #1 "hunter2"']], screens)
    assert SAY not in sent and 'type #1 "hunter2"' not in sent


@pytest.mark.parametrize(
    "focus, runs",
    [
        (dict(role="AXSecureTextField", title="Password"), False),
        (dict(role="AXSecureTextField", title="Email"), False),
        (dict(role="AXTextField", title="Verification code"), False),
        (dict(role="AXTextField"), False),
        (dict(role="AXButton", title="Forgot password?"), False),
        (dict(role="AXTextField", title="Email"), True),
        (None, False),
    ],
)
def test_only_a_report_of_an_ordinary_field_allows_typing_again(monkeypatch, tmp_path, focus, runs):
    els = [dict(BARE, title="Forgot password?"), dict(FIELD, title="Email"), *NAMES]
    r, sent, _ = play(
        monkeypatch,
        tmp_path,
        [['press #1 "Forgot password?"'], ['focus #2 "Email"'], ['type "ana"']],
        [(els, None)],
        focus={"focus #2": focus},
    )
    assert ('type "ana"' in sent) is runs and sent[0] == "press #1"
    assert not runs or r["status"] == "done"


def test_a_report_that_names_a_password_field_after_its_form_is_not_believed(monkeypatch, tmp_path):
    focus = {"press #1": dict(role="AXTextField", title="Sign in form")}
    _, sent, _ = play(monkeypatch, tmp_path, [['press #1 "Password"'], [SAY]], [([FIELD, *NAMES], None)], focus=focus)
    assert SAY not in sent


# ------------------------------------------------------------------ C
def seen(*values, typed=(), role="AXStaticText"):
    s = Seen()
    for line in typed:
        s.line(parse_line(line, width=99, height=99))
    s.table(
        SimpleNamespace(elements={i: dict(role=role, value=v, x=0, y=20 * i, w=9, h=9) for i, v in enumerate(values)})
    )
    return s


@pytest.mark.parametrize(
    "said, shown",
    [
        ("12.50", "12.5"),
        ("$1,250", "1250.00"),
        ("Rp 1.250.000", "IDR 1,250,000.00"),
        ("84.0", "84"),
        ("3:16 PM", "15:16"),
        ("15:16", "3:16\u202fPM"),
        ("at 3 pm", "15:00"),
        ("10.30", "10:30"),
        ("24 Dec 2026", "2026-12-24"),
        ("December 24, 2026", "24/12/2026"),
        ("2026-12-24", "12/24/2026"),
        ("24 Desember 2026", "Dec 24, 2026"),
        ("24.12.2026", "24 December 2026"),
        ("24 Dec", "24/12/26"),
    ],
)
def test_the_same_value_written_another_way(said, shown):
    assert seen(shown).missing(f"It is {said}", "x") == []


@pytest.mark.parametrize(
    "said, shown",
    [("12.50", "1250"), ("3:16 PM", "3:16 AM"), ("24 Dec 2026", "25/12/2026"), ("8,712", "7.006.652"), ("0.84", "84")],
)
def test_another_value_is_another_value(said, shown):
    assert seen(shown).missing(f"It is {said}", "x") == [said]


def test_a_part_seen_in_another_form_is_not_left_out():
    s = seen("Lunch, 24/12/2026, 12:30 PM", "3 guests, 50.00")
    assert s.left_out("book lunch on 24 December at 12.30 for $50 and invite 77 others") == ["77"]


@pytest.mark.parametrize(
    "said, missing",
    [
        ("12 files (counted)", []),
        ("350 (worked out from 100 and 250)", []),
        ("100 + 250 = 350", ["350"]),
        ("350 (worked out from 100 and 260)", ["350"]),
        ("350 (worked out from the list)", ["350"]),
        ("400 and 12 files (counted)", ["400"]),
    ],
)
def test_a_number_the_planner_worked_out_says_so(said, missing):
    assert seen("100", "250").missing(said, "how many files are there, and the total") == missing


def test_a_counted_answer_is_done_as_worded_and_not_learned(monkeypatch, tmp_path):
    says = 'done "12 keys (counted)"'
    [r], told, book = calc(
        monkeypatch, tmp_path, [FIRST, ['done "12 keys"'], [says]], ["a", "b"], task="Count the keys in Calculator"
    )
    assert r["status"] == "done" and r["summary"] == "12 keys (counted)"
    assert "(counted)" in told[2] and book.lookup("Count the keys in Calculator") is None


def test_the_sum_that_was_never_done_cannot_be_worked_out(monkeypatch, tmp_path):
    says = 'done "7,006,652 and 8,712 (worked out from 99 and 88)"'
    [r], _, _ = calc(monkeypatch, tmp_path, [FIRST, [says]], ["1.234", "7.006.652"])
    assert r["status"] == "unverified"


@pytest.mark.parametrize(
    "typed", [['type "8712"'], ['type "87"', 'type "12"'], ["press 8", "press 7", "press 1", "press 2"]]
)
def test_what_the_planner_typed_is_not_shown_by_the_app(typed):
    assert seen("8712", typed=typed, role="AXTextField").missing("= 8,712", "x") == ["8,712"]
    assert seen("8,712", typed=typed, role="AXTextField").missing("= 8,712", "x") == ["8,712"]
    assert seen("8,712", typed=typed).missing("= 8,712", "x") == []  # outside the field
    assert seen("8712", role="AXTextField").missing("= 8,712", "x") == []  # it was there already
    s = Seen()
    s.line(parse_line(typed[0]) if len(typed) == 1 else parse_line('type "8712"'))
    field = dict(role="AXTextArea", x=0, y=0, w=90, h=90)
    s.table(SimpleNamespace(elements={1: field, 2: dict(role="AXStaticText", value="8712", x=5, y=5, w=9, h=9)}))
    assert s.missing("= 8,712", "x") == ["8,712"]  # the text a browser lists inside the field


def test_a_table_counts_once_its_owner_is_known():
    from freefall.capture.ring import FrameRing
    from freefall.brain.loop import Brain
    from freefall.elements import ElementStore, parse_table
    from freefall.skydive.task_apps import TaskApps, TaskElements

    frames = [SimpleNamespace(seq=5, meta={})]
    ring = FrameRing()
    ring.latest = lambda n=1: frames[-n:]
    apps = TaskApps(ring)
    apps.names, apps.floor = ["Calculator"], 0
    apps._ready.set()
    brain = SimpleNamespace(elements=TaskElements(ElementStore(), apps), seen=Seen(), _unowned=[])
    row = dict(n=1, role="AXStaticText", value="8712", x=1, y=1, w=5, h=5)
    table = parse_table(dict(table="t", frame_seq=5, frame=[99, 99], elements=[row]))
    Brain._see_table(brain, table)
    assert brain.seen.missing("8712", "x") == ["8712"]
    frames[0].meta.update(meta_received=True, app="Calculator")
    Brain._see_table(brain, None)
    assert brain.seen.missing("8712", "x") == []
    brain.seen = Seen()
    frames[0].meta["app"] = "WhatsApp"
    Brain._see_table(brain, table)
    Brain._see_table(brain, None)
    assert brain.seen.missing("8712", "x") == ["8712"] and brain._unowned == []


# ------------------------------------------------------------------ D
@pytest.mark.parametrize(
    "row, task, sends",
    [
        ("Kelompok Ana", "tell Ana and Budi that we start at nine", 1),
        ("Ana Fans", "tell Ana and Budi that we start at nine", 1),
        ("Hello team", "say hello to Ana and the team", 1),
        ("Tomorrow Plans", "tell Ana about Tomorrow and Budi", 1),
        ("Tomorrow Plans", "tell Ana about tomorrow plans", 1),
        ("Start Kitchen", "tell Ana that we start at nine", 1),
        ("Citra Kitchen", 'tell Ana "Dinner at Citra"', 1),
        ("Ana & Budi", "tell Ana and Budi that we start at nine", 1),
        ("Budi Santoso", "tell ana and budi that we start at nine", 2),
        ("Budi Santoso", "tell Ana and Budi that we start at nine", 2),
        ("Ana Lestari", "tell Ana Pratiwi and Ana Lestari", 2),
    ],
)
def test_only_a_name_in_the_task_is_a_second_person(monkeypatch, row, task, sends):
    monkeypatch.setitem(ELS[7], "title", row)
    hello = [f'type #{BODY} "Hello, we start at nine"', "press return"]
    turns = ['press #7 "Ana Pratiwi"', *hello, f'press #8 "{row}"', *hello]
    assert send_run(monkeypatch, turns, task=task, app="WhatsApp")[0].count("press return") == sends
