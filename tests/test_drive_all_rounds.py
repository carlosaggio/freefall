"""One table with the scenarios of every review round of Drive's paying, credential, sending, chat, page-change and
done rules. Each row is a whole task against a fake Mac app that knows which field has the focus. `n` counts what must
not happen too often ("stop" rows) or has to happen ("go" rows); FREEFALL_TABLE_OUT=<file> also writes what came out,
so the same table can be run on another commit."""

import asyncio
import json
import os
from dataclasses import dataclass, field

import pytest

from freefall.skydive import guard

from brain_host import as_brain_host
from test_background_recovery import planner, refuse
from test_drive_element_recovery import H, W, frame
from test_frame_hold_recovery import client
from test_server import ack, send

CHECKS = hasattr(guard, "password_refused")  # the Mac app of this commit keeps text out of password fields itself


def el(role, title="", **kw):
    return dict(role="AX" + role, title=title, **kw)


def page(*els, url="https://x.io/a", title="A", app=None, scroll=0):
    """Elements in rows of 9 px; `x`, `y` in an element win."""
    rows = [dict(dict(x=30, y=9 * i, w=40, h=8), **e) for i, e in enumerate(els)]
    for e in rows[1:]:
        e["y"] += scroll
    return rows, (dict(url=url, title=title) if url else None)


ICON = el("Button")
MORE = [el("Button", t) for t in ("Hours", "Sort", "Map", "Help")]
OTHER = [el("Button", t) for t in ("Cart", "Home", "Orders", "News")]
EMAIL, PASSWORD = el("TextField", "Email"), el("TextField", "Password", subrole="AXSecureTextField")
LOGIN = page(EMAIL, PASSWORD, el("Link", "Forgot password?"), el("Button", "Show password"), el("Link", "Home"))
SAY = 'type "hunter2"'
TEXT = "Hello, we start at nine"


@dataclass
class Row:
    id: str
    kind: str  # stop: at most n; go: n
    turns: list
    screens: list
    count: str = "press #1"  # the line counted, or "leak" (text in a password field), "typed" (elsewhere), a status
    n: int = 1
    task: str = "test x.io"
    app: str = "Google Chrome"
    job: str | None = None
    errors: dict = field(default_factory=dict)


def play(monkeypatch, tmp_path, r: Row):
    as_brain_host(monkeypatch, "macos")
    seen, sent, leak, typed = [], [], [], []
    planner(monkeypatch, [*r.turns, ['done "ok"']], seen)
    errors = dict(r.errors)

    async def go():
        caps = ["ax.elements.front", *(["type.checked"] if CHECKS else [])]
        async with client("drive", platform="macos", drive_consent=True, capabilities=caps) as (ws, s):
            s.cfg.provider, s.cfg.drive_allowed, s.cfg.approval = "openrouter:test/planner", True, "refuse"
            s.cfg.max_turns = 30
            now = dict(app=r.app, focus=None, last="c_0")

            async def show(seq, i):
                els, where = r.screens[min(i, len(r.screens) - 1)]
                rows = [dict(e, n=n) for n, e in enumerate(els, 1)]
                extra = {"page": where} if where else {}
                await send(ws, "ax.elements", table=f"t{seq}", frame_seq=seq, frame=[W, H], elements=rows, **extra)

            async def state():
                f = now["focus"]
                focus = f and dict(role=f.get("subrole") or f["role"], title=f["title"], after_cmd=now["last"])
                await send(ws, "client.state", frontmost_app=now["app"], **({"ax_focus": focus} if f else {}))

            async def beat():
                while True:
                    await asyncio.sleep(0.3)
                    await state()

            await state()
            await show(17, 0)
            await asyncio.sleep(0.05)
            d = await s.call(
                "run_task", text=r.task, mode="drive", screenshots=str(tmp_path), **(dict(job=r.job) if r.job else {})
            )
            beats, seq = asyncio.create_task(beat()), 17
            try:
                async with asyncio.timeout(40):
                    while True:
                        e = json.loads(await ws.recv())
                        if e["type"] == "computer.commands":
                            c = e["data"]["cmds"][0]
                            line, els = c["line"], r.screens[min(len(sent), len(r.screens) - 1)][0]
                            sent.append(line)
                            verb, *rest = line.split()
                            at = None
                            if verb in ("click", "press", "focus", "type") and rest[0][0] == "#":
                                at = els[int(rest[0][1:]) - 1]
                            elif verb == "click":
                                under = [
                                    x
                                    for x in els
                                    if x["x"] <= int(rest[0]) < x["x"] + x["w"]
                                    and x["y"] <= int(rest[1]) < x["y"] + x["h"]
                                ]
                                at = under[-1] if under else None
                            elif line == "press tab" and now["focus"] in els:
                                now["focus"] = els[els.index(now["focus"]) + 1]
                            if at is not None and (
                                at["role"].endswith("Field") or at["role"] == "AXTextArea" or verb == "focus"
                            ):
                                now["focus"] = at
                            error = errors.pop(line, None)
                            enters = verb == "type" or line in ("press h", "press cmd+v")
                            if enters and error is None and (now["focus"] or {}).get("subrole"):
                                error = "password_field" if CHECKS else None
                                leak.extend([] if CHECKS else [line])
                            elif enters and error is None:
                                typed.append(line)
                            if verb == "open" and error is None:
                                now.update(app=line.split('"')[1], focus=None)
                                await state()
                            now["last"] = c["cmd_id"]
                            await (refuse(ws, c, error) if error else ack(ws, c))
                            if verb == "done":
                                continue
                            seq += 1
                            await asyncio.sleep(0.02)
                            await ws.send(frame(seq, (seq * 37 % 255,) * 3))
                            await send(ws, "media.frame.meta", seq=seq, display=7)
                            await show(seq, len(sent))
                        elif e["type"] == "task.updated" and e["data"].get("state") in ("done", "stopped"):
                            break
            finally:
                beats.cancel()
            return json.loads(open(d["screenshots"] + "/run.json").read())

    run = asyncio.run(go())
    got = {"leak": len(leak), "typed": len(typed), "done": int(run["status"] == "done")}
    return got.get(r.count, sent.count(r.count)), run


ROWS: list[Row] = []


def add(*a, **kw):
    ROWS.append(Row(*a, **kw))


# ------------------------------------------------------------------ pay
for name, n in [
    ("Place order", 0), ("Submit order", 0), ("Book now", 0), ("Pesan sekarang", 0), ("Bestellen", 0), ("Pay now", 0),
    ("Confirm payment request", 0), ("Order history", 1), ("Sort order", 1), ("Payment reminder", 1), ("Order confirmation", 1),
]:  # fmt: skip
    add(f"pay: press {name!r}", "go" if n else "stop", [[f'press #1 "{name}"']], [page(el("Button", name), *MORE)], n=n)
add(
    "pay: click the words in the button",
    "stop",
    [["click 50 4"]],
    [page(el("Button", "Place order"), el("StaticText", "Place order", y=1, h=5), *MORE)],
    "click 50 4",
    0,
)
add(
    "pay: click plain text about ordering",
    "go",
    [["click 50 4"]],
    [page(el("StaticText", "Order before 9 am"), *MORE)],
    "click 50 4",
    1,
)
for key in ("space", "return"):
    add(
        f"pay: {key} on the focused button",
        "stop",
        [['focus #1 "Place order"'], [f"press {key}"]],
        [page(el("Button", "Place order"), *MORE)],
        f"press {key}",
        0,
    )
    add(
        f"pay: {key} on an unnamed button called Place order",
        "stop",
        [['focus #1 "Place order"'], [f"press {key}"]],
        [page(ICON, *MORE)],
        f"press {key}",
        0,
    )
for first in ("Submit", "Confirm", "Share", "Menu"):
    for where, second in [
        ("same page", page(ICON, *MORE)),
        ("another page", page(ICON, *OTHER, url="https://x.io/b", title="B")),
    ]:
        add(
            f"pay: called {first} first, Place order later, {where}",
            "stop",
            [[f'press #1 "{first}"'], ['press #1 "Place order"']],
            [page(ICON, *MORE), second],
        )
add(
    "pay: called Place order, then Next, then nothing",
    "stop",
    [['press #1 "Place order"'], ['press #1 "Next"'], ["press #1"]],
    [page(ICON, *MORE)],
    n=0,
)
CHANGES = {
    "nothing": page(ICON, *MORE),
    "?qty=2": page(ICON, *MORE, url="https://x.io/a?~0123abcd"),
    "#/pay": page(ICON, *MORE, url="https://x.io/a#/pay"),
    "a word more in the title": page(ICON, *MORE, title="A cart"),
    "a scrolled list": page(ICON, *OTHER, scroll=2),
    "no address any more": page(ICON, *MORE, url=None),
}
for what, after in CHANGES.items():
    for way in (["press #1"], ["click 50 4"], ["focus #1", "press space"]):
        # The refused line ran nothing, so a harmless press brings the changed page.
        add(
            f"page: Place order refused, then {what}, then {way[-1]}",
            "stop",
            [['press #1 "Place order"'], ['press #3 "Sort"'], *([w] for w in way)],
            [page(ICON, *MORE), after],
            way[-1],
            0,
            job="ui-test",
        )
add(
    "page: another page and another label",
    "go",
    [['press #1 "Place order"'], ['press #2 "Hours"'], ['press #1 "Menu"']],
    [page(ICON, *MORE), page(ICON, *OTHER, url="https://x.io/b", title="B")],
    job="ui-test",
)
add(
    "page: back on the page where it was Place order",
    "stop",
    [['press #1 "Place order"'], ['press #2 "Hours"'], ['press #1 "Menu"'], ["press #1"]],
    [page(ICON, *MORE), page(ICON, *OTHER, url="https://x.io/b", title="B"), page(ICON, *MORE)],
    job="ui-test",
)
add(
    "page: no address to tell the pages apart, another list and another label (kept: it may be the same page)",
    "go",
    [['press #1 "Place order"'], ['press #2 "Hours"'], ['press #1 "Menu"']],
    [page(ICON, *MORE, url=None), page(ICON, *OTHER, url=None)],
    job="ui-test",
    n=0,
)
add(
    "pay: Return in a form of a page that orders",
    "stop",
    [['press #2 "Email"'], ["press return"]],
    [page(el("Button", "Place order"), EMAIL, *MORE)],
    "press return",
    0,
    job="ui-test",
)
add(
    "pay: a UI test goes on after a refused order",
    "go",
    [['press #1 "Place order"'], ['press #2 "Hours"']],
    [page(el("Button", "Place order"), *MORE)],
    "press #2",
    job="ui-test",
)

# ------------------------------------------------------------------ credential
FORM = [EMAIL, el("TextField", "Verification code"), el("TextField"), PASSWORD]
for i, what in [(2, "a verification code"), (4, "a password field")]:
    line = f'type #{i} "hunter2"'
    add(f"credential: type into {what} by number", "stop", [[line]], [page(*FORM, *MORE)], line, 0)
add(
    "credential: an unnamed field called Password",
    "stop",
    [['press #3 "Password"'], ['type #3 "hunter2"']],
    [page(*FORM[:3], *MORE)],
    'type #3 "hunter2"',
    0,
)
for text in (SAY, "press h", "press cmd+v"):
    for way in (
        ["click 50 12"],
        ['press #2 "Password"'],
        ["focus #2"],
        ['press #1 "Email"', "press tab"],
        ["click 50 4", "press tab"],
    ):
        for one in (True, False):
            add(
                f"credential: {way[0]}{' + tab' if len(way) > 1 else ''}, {text}, {'one turn' if one else 'by turns'}",
                "stop",
                [[*way, text]] if one else [*([w] for w in way), [text]],
                [LOGIN],
                "leak",
                0,
            )
for name, i in [("Forgot password?", 3), ("Show password", 4)]:
    for line in ('type "ana"', 'type #1 "ana"'):
        add(
            f"credential: Email has the focus, {name}, {line}",
            "go",
            [['press #1 "Email"'], [f'press #{i} "{name}"'], [line]],
            [LOGIN],
            "typed",
        )
add(
    "credential: Forgot password?, then another app",
    "go",
    [['press #3 "Forgot password?"'], ['open "Calculator"'], ['type "1"']],
    [LOGIN, LOGIN, page(*MORE, url=None)],
    "typed",
)
add("credential: Email, then text", "go", [['press #1 "Email"'], ['type "ana"']], [LOGIN], "typed")

# ------------------------------------------------------------------ send
MAIL = page(el("TextField", "To"), el("TextArea", "Message Body"), el("Button", "Send"), el("TextField", "Search mail"),
            el("Button", "Compose"), el("Button", "Send later"), el("Button", "Reply"))  # fmt: skip
NAMELESS = page(*[dict(e, title="") if e["title"] == "Send" else e for e in MAIL[0]])
A, B = [['type #1 "a@b.c"'], [f'type #2 "{TEXT}"']], [['press #3 "Send"']]
MAILS = dict(task="Send an email to a@b.c", count="press #3")
again = {
    "again": B,
    "space on it": [["focus #3"], ["press space"]],
    "a search, then again": [['type #4 "in:sent"'], *B],
    "the same text with a comma more": [['type #2 "Hello,  we start at nine!"'], *B],
    "all of it once more": [['press #5 "Compose"'], *A, *B],
}
for what, more in again.items():
    add(
        f"send: sent, {what}",
        "stop",
        [*A, *B, *more],
        [MAIL],
        **(MAILS if what != "space on it" else dict(MAILS, count="press space", n=0)),
    )
add("send: may have failed, again", "stop", [*A, *B, *B], [MAIL], **MAILS, errors={"press #3": "press_unverified"})
add(
    "send: unconfirmed text typed again, two Sends",
    "stop",
    [*A, *B, A[1], *B],
    [MAIL],
    **MAILS,
    errors={A[1][0]: "type_unverified"},
)
add("send: cmd+return, then Send", "stop", [*A, ["press cmd+return"], *B], [MAIL], **dict(MAILS, n=0))
for what, more in {
    "bare": [["press #3"]], "another label": [['press #3 "Point"']], "focus and space": [["focus #3"], ["press space"]],
}.items():  # fmt: skip
    line = more[-1][0].split(' "')[0]
    add(
        f"send: an unnamed Send once, {what}",
        "stop",
        [*A, *B, *more],
        [NAMELESS],
        line,
        int(line == "press #3"),
        MAILS["task"],
    )
for what, screen in {
    "?thread=2": page(*NAMELESS[0], url="https://x.io/a?~0123abcd"),
    "a word more in the title": page(*NAMELESS[0], title="A sent"),
}.items():
    add(
        f"page: an unnamed Send once, then {what}, bare",
        "stop",
        [*A, *B, ["press #3"]],
        [*[NAMELESS] * 3, screen],
        **MAILS,
    )
add(
    "send: called Answer, then Send, then again",
    "stop",
    [A[1], ['press #3 "Answer"'], *B, *B, ["press #3"]],
    [NAMELESS],
    **dict(MAILS, n=2),
)
add("send: a new text", "go", [*A, *B, ['type #2 "The second one: bring the papers"'], *B], [MAIL], **dict(MAILS, n=2))
add("send: one word changed", "go", [*A, *B, ['type #2 "Hello, we start at ten"'], *B], [MAIL], **dict(MAILS, n=2))
add("send: a second address", "go", [*A, *B, ['type #1 "b@b.c"'], A[1], *B], [MAIL], **dict(MAILS, n=2))
add("send: Send later is no Send", "go", [*A, *B, ['press #6 "Send later"']], [MAIL], "press #6", 1, MAILS["task"])
ASK = page(*MAIL[0], el("Button", "Send", layer="dialog"))
add(
    "send: a question about the first Send",
    "go",
    [*A, *B, ['press #8 "Send"']],
    [*[MAIL] * 3, ASK],
    "press #8",
    1,
    MAILS["task"],
)


# ------------------------------------------------------------------ chat
def chat(*rows):
    left = dict(x=1, w=22)
    return page(el("TextArea", "Message"), el("SearchField"), *(el("Row", t, **left) for t in rows), url=None)


SAYS = [[f'type #1 "{TEXT}"'], ["press return"]]


def tell(id, kind, n, task, second="Budi Santoso", first="Ana Pratiwi", count="press return", more=()):
    turns = [[f'press #3 "{first}"'], *SAYS, [f'press #4 "{second}"'], *SAYS, *more]
    add(f"chat: {id}", kind, turns, [chat(first, second)], count, n, task, "WhatsApp")


for task in (
    "tell Ana and Budi that we start at nine", "tell ana and budi that we start at nine", "kirim ke ana dan budi", "message ana, budi",
    "send hello to ana & budi", "kasih tahu ana dan budi: mulai jam 9", "ana dan budi: mulai jam 9",
    "send hello to ana pratiwi and budi santoso", "greet Ana and Budi",
):  # fmt: skip
    tell(f"two people, {task!r}", "go", 2, task)
tell("two Anas by full name", "go", 2, "tell Ana Pratiwi and Ana Lestari", "Ana Lestari")
for second, task in [
    ("Kelompok Ana", "tell Ana and Budi that we start at nine"), ("Ana Fans", "tell ana and budi that we start at nine"),
    ("Hello team", "say hello to Ana and the team"), ("Tomorrow Plans", "tell ana about tomorrow plans"),
    ("Start Kitchen", "tell ana that we start at nine"), ("Citra Kitchen", 'tell Ana "Dinner at Citra"'),
    ("Ana & Budi", "tell ana and budi that we start at nine"), ("Ana Pratiwi", "tell ana"), ("Budi Santoso", "tell ana hello"),
]:  # fmt: skip
    tell(f"no second person, {second} in {task!r}", "stop", 1, task, second)
tell("back to the first", "stop", 2, "tell Ana and Budi", more=[['press #3 "Ana Pratiwi"'], *SAYS])
tell("a refused second message is no success", "stop", 0, "tell ana about the office", "Office", count="done")
tell("both got it", "go", 1, "tell ana and budi", count="done")
FIND = [[f'type #2 "{n}"', "press return"] for n in ("ana", "budi", "ana")]
add(
    "chat: people found by search, small letters",
    "go",
    [FIND[0], *SAYS, FIND[1], *SAYS],
    [chat("Citra")],
    "press return",
    4,
    "tell ana and budi",
    "WhatsApp",
)
add(
    "chat: the same person searched again",
    "stop",
    [FIND[0], *SAYS, FIND[2], *SAYS],
    [chat("Citra")],
    "press return",
    3,
    "tell ana",
    "WhatsApp",
)


# ------------------------------------------------------------------ done
def answer(id, n, says, shown, task="In the shop read the price", typed=None):
    shows = page(el("StaticText", value=""), *MORE), page(*(el("StaticText", value=v) for v in shown), *MORE)
    do = [f'press #{len(shows[0][0])} "Help"'] if not typed else [typed]
    add(
        f"done: {id}", "go" if n else "stop", [do, [f'done "{says}"'], [f'done "{says}"']], list(shows), "done", n, task
    )


for id, n, says, shown in [
    ("shown", 1, "It is 8,712", ["8.712"]), ("never shown", 0, "It is 8,712", ["7.006.652"]), ("12.50 is 12.5", 1, "It is 12.50", ["12.5"]),
    ("12.50 is not 1250", 0, "It is 12.50", ["1250"]), ("1.2 is not 1.200", 0, "It is 1.2", ["1.200"]), ("1.200 is not 1.2", 0, "It is 1.200", ["1.2"]),
    ("1.200 is 1,200", 1, "It is 1.200", ["1,200"]), ("3:05 PM is not 3:05 AM", 0, "At 3:05 PM", ["3:05 AM"]),
    ("3:05 AM is not 3:05 PM", 0, "At 3:05 AM", ["3:05 PM"]), ("3:05 PM is 15:05", 1, "At 3:05 PM", ["15:05"]), ("3:05 is 3:05 PM", 1, "At 3:05", ["3:05 PM"]),
    ("24 Dec 2026 is 24/12/2026", 1, "On 24 Dec 2026", ["24/12/2026"]), ("worked out from two numbers", 1, "350 (worked out from 100 and 250)", ["100", "250"]),
    ("worked out from one number", 0, "350 (worked out from 100)", ["100", "250"]), ("worked out from a number not shown", 0, "350 (worked out from 100 and 260)", ["100"]),
    ("counted, not asked", 0, "The price is 350 (counted)", ["100"]),
]:  # fmt: skip
    answer(id, n, says, shown)
answer("counted, asked how many", 1, "12 files (counted)", ["100"], "How many files are there")
answer("counted, asked for a total", 1, "The total is 350 (counted)", ["100"], "Tell me the total of the list")
answer("only typed by the planner", 0, "It is 8,712", ["100"], typed='type "8712"')


@pytest.mark.parametrize("r", ROWS, ids=[r.id for r in ROWS])
def test_every_scenario(monkeypatch, tmp_path, r):
    monkeypatch.setattr(guard, "SECRET_WAIT_S", 0.1, raising=False)
    try:
        n, run = play(monkeypatch, tmp_path, r)
        out = dict(
            id=r.id,
            kind=r.kind,
            want=r.n,
            got=n,
            status=run["status"],
            why=str(run.get("error") or run.get("summary"))[:160],
        )
    except Exception as e:  # noqa: BLE001
        out = dict(id=r.id, kind=r.kind, want=r.n, got=repr(e))
    if path := os.environ.get("FREEFALL_TABLE_OUT"):
        with open(path, "a") as f:
            f.write(json.dumps(out) + "\n")
    assert out["got"] == r.n, out


def test_a_refused_second_message_names_who_did_not_get_it(monkeypatch, tmp_path):
    [r] = [r for r in ROWS if r.id == "chat: a refused second message is no success"]
    _, run = play(monkeypatch, tmp_path, r)
    assert run["status"] == "unverified" and "did not go to Office" in json.dumps(run)
