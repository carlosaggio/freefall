"""Send once, seen from the client: which lines go out (skydive/send_once.py). Review of 1db6077, F1 to F3."""

import asyncio
import json

import pytest

from freefall.skydive.send_once import SENT_ALREADY

from brain_host import as_brain_host
from test_background_recovery import planner, refuse
from test_drive_element_recovery import H, W, _drive_session, frame
from test_server import ack, send

ELS = [
    dict(role="AXTextField", title="To"),
    dict(role="AXTextArea", title="Message Body"),
    dict(role="AXButton", title="Send"),
    dict(role="AXTextField", title="Search mail"),
    dict(role="AXButton", title="Compose"),
    dict(role="AXSearchField", title=""),
    dict(role="AXRow", title="Ana Pratiwi, 10:24"),
    dict(role="AXRow", title="Budi Santoso, 2 unread messages"),
    dict(role="AXRow", title="Ana Pratiwi, Hello we start at nine, 10:31"),
    dict(role="AXRow", title="Ok, see you there"),
    dict(role="AXButton", title="Emoji"),
]
TO, BODY, SEND, SEARCH, COMPOSE, FIND, ANA, BUDI, ANA_NOW, BUBBLE, EMOJI = range(1, 12)
LIST = {ANA, BUDI, ANA_NOW}  # the conversation list, left of the message field


def run(monkeypatch, turns, task="Send an email to a@b.c", app="Google Chrome", errors=None):
    """The lines the client got, and what the planner was told."""
    as_brain_host(monkeypatch, "macos")
    seen, sent = [], []
    planner(monkeypatch, [[t] for t in turns] + [['done "ok"']], seen)
    errors = dict(errors or {})

    def rows(seq):
        els = [dict(e, n=i, x=2 if i in LIST else 26, y=8 * i, w=22 if i in LIST else 36, h=7) for i, e in enumerate(ELS, 1)]
        return dict(table=f"t{seq}", frame_seq=seq, frame=[W, H], elements=els)

    async def go():
        async with _drive_session() as (ws, s):
            s.cfg.provider, s.cfg.drive_allowed, s.cfg.max_turns = "openrouter:test/planner", True, 30
            await send(ws, "client.state", frontmost_app=app)
            await send(ws, "ax.elements", **rows(17))
            await asyncio.sleep(0.05)
            await s.call("run_task", text=task, mode="drive")
            seq = 17
            async with asyncio.timeout(30):
                while True:
                    e = json.loads(await ws.recv())
                    if e["type"] == "computer.commands":
                        c = e["data"]["cmds"][0]
                        sent.append(c["line"])
                        if err := errors.pop(c["line"], None):
                            await refuse(ws, c, err)
                        else:
                            await ack(ws, c)
                        seq += 1
                        await asyncio.sleep(0.02)
                        await ws.send(frame(seq, ((seq * 37) % 255,) * 3))
                        await send(ws, "media.frame.meta", seq=seq, display=7)
                        await send(ws, "ax.elements", **rows(seq))
                    elif e["type"] == "task.updated" and e["data"].get("state") in ("done", "stopped"):
                        return

    asyncio.run(go())
    return sent, "\n".join(c for _, c in seen)


FIRST = [f'type #{TO} "a@b.c"', f'type #{BODY} "Hello Ana, see you at nine"', f"press #{SEND}"]


# ---------------------------------------------------------------------- F1
@pytest.mark.parametrize("field, text", [(SEARCH, "in:sent"), (SEARCH, "Hello Ana 9"), (FIND, "a@b.c nine o'clock")])
def test_a_search_never_unlocks_a_second_send(monkeypatch, field, text):
    sent, told = run(monkeypatch, [*FIRST, f'type #{field} "{text}"', f"press #{SEND}"])
    assert sent.count(f"press #{SEND}") == 1 and SENT_ALREADY[:40] in told


def test_typing_the_unconfirmed_text_again_never_unlocks_a_second_send(monkeypatch):
    body = FIRST[1]
    turns = [FIRST[0], body, FIRST[2], body, f"press #{SEND}"]
    sent, told = run(monkeypatch, turns, errors={body: "type_unverified"})
    assert sent.count(f"press #{SEND}") == 1 and SENT_ALREADY[:40] in told


def test_the_same_text_with_a_comma_more_is_not_a_new_message(monkeypatch):
    turns = [*FIRST, f'type #{BODY} "Hello Ana,  see you at nine!"', f"press #{SEND}"]
    assert run(monkeypatch, turns)[0].count(f"press #{SEND}") == 1


def test_the_same_message_written_anew_is_sent_once(monkeypatch):
    assert run(monkeypatch, [*FIRST, f"press #{COMPOSE}", *FIRST])[0].count(f"press #{SEND}") == 1


def test_a_new_message_goes_out(monkeypatch):
    turns = [
        *FIRST,
        f"press #{COMPOSE}",
        FIRST[0],
        f'type #{BODY} "The second one: bring the papers"',
        f"press #{SEND}",
    ]
    assert run(monkeypatch, turns)[0].count(f"press #{SEND}") == 2


# ---------------------------------------------------------------------- F2
@pytest.mark.parametrize("key", ["return", "space", "enter"])
def test_a_key_on_the_focused_send_button_is_a_send(monkeypatch, key):
    sent, told = run(monkeypatch, [*FIRST, f"focus #{SEND}", f"press {key}"])
    assert f"press {key}" not in sent and SENT_ALREADY[:40] in told


@pytest.mark.parametrize("task", ["Tell Ana we meet at nine", "answer the customer"])
def test_cmd_return_is_a_send_whatever_the_task_calls_it(monkeypatch, task):
    sent, told = run(monkeypatch, [*FIRST[:2], "press cmd+return", f"press #{SEND}"], task=task)
    assert f"press #{SEND}" not in sent and SENT_ALREADY[:40] in told


# ---------------------------------------------------------------------- F3
@pytest.mark.parametrize("field", [FIND, SEARCH])
def test_return_in_a_search_box_is_no_send(monkeypatch, field):
    """Looking for the same name again after a message went out."""
    look = [f'type #{field} "Budi"', "press return"]
    turns = [*look, f'type #{BODY} "Hello"', "press return", *look]
    sent, _ = run(monkeypatch, turns, task="write Hello to Budi, then find Budi again", app="WhatsApp")
    assert sent.count("press return") == 3


def test_the_same_text_goes_to_a_second_person(monkeypatch):
    hello = [f'type #{BODY} "Hello, we start at nine"', "press return"]
    sent, _ = run(
        monkeypatch, [f"press #{ANA}", *hello, f"press #{BUDI}", *hello], task="tell Ana and Budi", app="WhatsApp"
    )
    assert sent.count("press return") == 2


def test_a_person_found_by_search_whose_name_cannot_be_read_gets_no_second_send(monkeypatch):
    def tell(name):
        return [f'type #{FIND} "{name}"', "press return", f'type #{BODY} "Hello, we start at nine"', "press return"]

    sent, _ = run(monkeypatch, [*tell("Ana"), *tell("Budi")], task="tell Ana and Budi", app="WhatsApp")
    assert sent.count("press return") == 3  # with the name over the chat both get it: test_drive_all_rounds.py
    sent, told = run(monkeypatch, [*tell("Ana"), *tell("ana ")], task="tell Ana", app="WhatsApp")
    assert sent.count("press return") == 3 and SENT_ALREADY[:40] in told


@pytest.mark.parametrize("other", [f"press #{EMOJI}", f"press #{BUBBLE}", f"press #{ANA_NOW}", f"click 40 {8 * BUBBLE + 3}"])
def test_a_button_a_bubble_or_a_relabelled_row_is_no_other_person(monkeypatch, other):
    hello = [f'type #{BODY} "Hello, we start at nine"', "press return"]
    sent, told = run(monkeypatch, [f"press #{ANA}", *hello, other, *hello], task="tell Ana", app="WhatsApp")
    assert sent.count("press return") == 1 and SENT_ALREADY[:40] in told


def test_searching_for_the_message_is_no_other_person(monkeypatch):
    hello = [f'type #{BODY} "Hello, we start at nine"', "press return"]
    look = [f'type #{FIND} "we start"', "press return"]
    sent, _ = run(monkeypatch, [f"press #{ANA}", *hello, *look, *hello], task="tell Ana we start at nine", app="WhatsApp")
    assert sent.count("press return") == 2


@pytest.mark.parametrize("second", ["Hello Ana, see you at ten", "Hello Ana, see you at nine. Please bring the papers"])
@pytest.mark.parametrize("error", [None, "press_unverified"])
def test_a_changed_text_is_a_new_message(monkeypatch, second, error):
    """After a Send that may have failed the planner has looked first: each turn starts with a new picture."""
    turns = [*FIRST, f'type #{BODY} "{second}"', f"press #{SEND}"]
    errors = {f"press #{SEND}": error} if error else None
    assert run(monkeypatch, turns, errors=errors)[0].count(f"press #{SEND}") == 2


def test_after_an_unsure_send_nothing_unlocks_before_a_look():
    from freefall.skydive.send_once import Chat, SendOnce

    for person in (None, "Budi"):
        once, field = SendOnce(), dict(ELS[1])
        once.opened = Chat("Ana", True)
        once.typed_text("See you Monday", field)
        once.ran(ELS[2], "no acknowledgement")
        once.opened = Chat(person or "Ana", True)
        once.typed_text("See you Friday", field, chat=True)
        assert once.refuses(ELS[2])
        once.looked()
        assert once.refuses(ELS[2])
        once.typed_text("See you Friday", field, chat=True)
        assert once.refuses(ELS[2]) is None


def test_going_back_to_the_first_person_is_no_new_person(monkeypatch):
    hello = [f'type #{BODY} "Hello, we start at nine"', "press return"]
    turns = [f"press #{ANA}", *hello, f"press #{BUDI}", *hello, f"press #{ANA}", *hello]
    assert run(monkeypatch, turns, task="tell Ana and Budi", app="WhatsApp")[0].count("press return") == 2


def test_the_same_text_typed_in_one_piece_after_two_is_the_same():
    from freefall.skydive.send_once import SendOnce

    once, field = SendOnce(), dict(ELS[1])
    once.typed_text("Hello Ana. ", field)
    once.typed_text("See you Monday", field)
    once.ran(ELS[2], None)
    once.typed_text("Hello Ana. See you Monday", field)
    assert once.refuses(ELS[2])


def test_the_same_text_never_goes_to_the_same_person_twice(monkeypatch):
    hello = [f'type #{BODY} "Hello, we start at nine"', "press return"]
    sent, told = run(monkeypatch, [f"press #{ANA}", *hello, f"press #{ANA}", *hello], task="tell Ana", app="WhatsApp")
    assert sent.count("press return") == 1 and SENT_ALREADY[:40] in told


def test_the_same_mail_goes_to_a_second_address(monkeypatch):
    turns = [*FIRST, f"press #{COMPOSE}", f'type #{TO} "b@b.c"', *FIRST[1:]]
    assert run(monkeypatch, turns)[0].count(f"press #{SEND}") == 2
