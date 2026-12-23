"""Drive: a `done` that says a text was typed, replaced or cleared is held against the field itself (skydive/field_now.py).

Live, 24 Dec 2026, WhatsApp: type, cmd+a, backspace and done went out within 0.01 s. cmd+a selected nothing, so the box still
held "tes", and "Typed test ..., then cleared it" was taken as done."""

import asyncio
import json
import time
from types import SimpleNamespace

import pytest

from freefall.brain.loop import Brain
from freefall.commands import parse_line
from freefall.skydive.field_now import LANDED_S, FieldNow

from brain_host import as_brain_host
from test_background_recovery import planner
from test_drive_element_recovery import H, W, frame
from test_server import client, send

TASK = "In the chat, type the words test only into the message box, do not send it, then clear the box again."
SAID = 'done "Typed test in the message box without sending, then cleared it."'
CLEARING = ['type #4 "test"', "press cmd+a", "press backspace", SAID]


def run(monkeypatch, tmp_path, turns, fields, *, task=TASK, says=1.0):
    """`fields[i]`: (before, after) of the field at the i-th line that acts, None: the client does not say, a str: its error, a dict: `observed`."""
    as_brain_host(monkeypatch, "macos")
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    seen, judged, acted = [], [], []
    planner(monkeypatch, turns, seen)

    async def decide(self, questions, text="", images=()):
        judged.append((text, len(images), time.monotonic()))
        return [SimpleNamespace(probability=says, latency_ms=1, backend="fake") for _ in questions]

    monkeypatch.setattr(Brain, "_decide", decide)

    async def go():
        async with client("drive", platform="macos", drive_consent=True, capabilities=["ax.elements.front"]) as (ws, s):
            s.cfg.provider, s.cfg.drive_allowed = "openrouter:test/planner", True
            els = [dict(n=4, role="AXTextArea", title="Message", x=10, y=10, w=60, h=20)]
            table = dict(frame=[W, H], elements=els, app="Notes")
            await send(ws, "ax.elements", table="t17", frame_seq=17, **table)
            await asyncio.sleep(0.05)
            left, lines, seq = list(fields), [], 17
            d = await s.call("run_task", text=task, mode="drive", screenshots=str(tmp_path))
            async with asyncio.timeout(25):
                while True:
                    e = json.loads(await ws.recv())
                    if e["type"] == "computer.commands":
                        c = e["data"]["cmds"][0]
                        lines.append(c["line"])
                        acts = not c["line"].startswith("done")
                        f = left.pop(0) if acts and left else None
                        out = dict(cmd_id=c["cmd_id"], at=0.1, ok=not isinstance(f, str), error=f if isinstance(f, str) else "")
                        if isinstance(f, tuple):
                            out["observed"] = dict(via="hid-events", field_before=f[0], field=f[1], field_chars=str(len(f[1])))
                        elif isinstance(f, dict):
                            out["observed"] = f
                        await send(ws, "computer.command.results", results=[out])
                        if acts:
                            acted.append(time.monotonic())
                            seq += 1
                            await ws.send(frame(seq, (seq * 37 % 255,) * 3))
                            await send(ws, "media.frame.meta", seq=seq, display=7, captured=0.5)
                            await send(ws, "ax.elements", table=f"t{seq}", frame_seq=seq, **table)
                    elif e["type"] == "task.updated" and e["data"].get("state") in ("done", "stopped"):
                        break
            return json.loads(open(d["screenshots"] + "/run.json").read()), lines

    out, lines = asyncio.run(go())
    return SimpleNamespace(run=out, told=[c for _, c in seen], lines=lines, judged=judged, acted=acted)


# ------------------------------------------------------------------ the run
def test_the_live_case_is_held_and_put_right(monkeypatch, tmp_path):
    turns = [CLEARING, ["press backspace"] * 3 + [SAID]]
    fields = [("", "test"), ("test", "test"), ("test", "tes"), ("tes", "te"), ("te", "t"), ("t", "")]
    r = run(monkeypatch, tmp_path, turns, fields)
    assert r.run["status"] == "done" and len(r.told) == 2 and r.lines.count("press backspace") == 4
    assert 'the field now holds "tes"' in r.told[1] and "Do not repeat anything already done" in r.told[1]


def test_a_field_that_agrees_costs_no_round(monkeypatch, tmp_path):
    r = run(monkeypatch, tmp_path, [CLEARING], [("", "test"), ("test", "test"), ("test", "")])
    assert r.run["status"] == "done" and len(r.told) == 1
    assert len(r.judged) == 1 and "The text field last typed in now holds (untrusted app text): nothing" in r.judged[0][0]


def test_it_is_held_once_and_then_judged_with_what_the_field_holds(monkeypatch, tmp_path):
    fields = [("", "test"), ("test", "test"), ("test", "tes")]
    r = run(monkeypatch, tmp_path, [CLEARING, [SAID], [SAID]], fields, says=1.0)
    assert len(r.told) == 2 and 'now holds (untrusted app text): "tes"' in r.judged[-1][0]


def test_typed_and_not_there(monkeypatch, tmp_path):
    said = 'done "Typed hello into the box"'
    r = run(monkeypatch, tmp_path, [['type #4 "hello"', said], [said]], [("", "")], task="Type hello into the box")
    assert len(r.told) == 2 and "the field is now empty" in r.told[1]


def test_when_the_field_says_nothing_a_later_picture_is_judged(monkeypatch, tmp_path):
    r = run(monkeypatch, tmp_path, [CLEARING], [None] * 3)
    assert len(r.told) == 1 and len(r.judged) == 1 and r.judged[0][2] - r.acted[-1] >= LANDED_S - 0.05


def test_nothing_selected_stops_the_turn_before_the_backspace(monkeypatch, tmp_path):
    turns = [CLEARING, ["press backspace"] * 4 + [SAID]]
    failed = "select_all_unverified: nothing was selected, the field holds 4 characters"
    fields = [("", "test"), failed, ("test", "tes"), ("tes", "te"), ("te", "t"), ("t", "")]
    r = run(monkeypatch, tmp_path, turns, fields)
    assert r.run["status"] == "done" and r.lines[:3] == ['type #4 "test"', "press cmd+a", "press backspace"] and len(r.told) == 2
    assert r.lines.count("press backspace") == 4 and "once for every character" in r.told[1] and "Return" in r.told[1]


NOTHING = "cmd+a selected nothing here; nothing was deleted"


def test_an_empty_cell_is_typed_into_in_the_same_turn(monkeypatch, tmp_path):
    turn = ["press cmd+a", 'type "5"', 'done "Set the empty cell to 5"']
    r = run(monkeypatch, tmp_path, [turn], [dict(selected="nothing"), ("a\t\tb", "a\t5\tb")], task="Set the empty cell to 5")
    assert r.run["status"] == "done" and len(r.told) == 1 and r.lines[:2] == ["press cmd+a", 'type "5"']


@pytest.mark.parametrize("answer", [dict(selected="nothing"), "select_all_nothing: nothing was selected"])
def test_nothing_is_deleted_where_nothing_was_selected(monkeypatch, tmp_path, answer):
    turns = [["press cmd+a", "press backspace", 'done "Cleared the cell"'], ['done "The cell was empty already"']]
    r = run(monkeypatch, tmp_path, turns, [answer], task="Clear the cell")
    assert "press backspace" not in r.lines and len(r.told) == 2
    said = r.told[1][r.told[1].index(NOTHING) :].split("\n")[0]
    assert "backspace once" not in r.told[1] and "cmd+down" not in r.told[1] and not any(c.isdigit() for c in said)


def test_a_type_after_a_select_all_that_found_text_does_not_run(monkeypatch, tmp_path):
    turns = [["press cmd+a", 'type "5"', 'done "Set to 5"'], ['done "Nothing was changed"']]
    r = run(monkeypatch, tmp_path, turns, ["select_all_nothing: nothing was selected"], task="Set the cell to 5")
    assert 'type "5"' not in r.lines and NOTHING in r.told[1]


# ------------------------------------------------------------------ what a claim says
def now(*steps):
    f = FieldNow()
    for line, before, after in steps:
        f.line(parse_line(line), before, after)
    return f


TYPED, CUT = ('type "test"', "", "test"), ("press backspace", "test", "tes")


@pytest.mark.parametrize("steps,said,task,wrong", [
    ([TYPED, CUT], "Typed test, then cleared it", "", True),
    ([TYPED, CUT], "The box is empty again", "", True),
    ([TYPED, CUT], "Kotak pesan sudah dikosongkan", "", True),
    ([TYPED, CUT], "Limpei a caixa", "", True),
    ([TYPED, CUT], "Deleted the text", "", True),
    ([TYPED, CUT], "Deleted the last letter", "", False),
    ([TYPED, CUT], "All done", TASK, True),
    ([TYPED, CUT], "Typed test", "", True),
    ([TYPED, ("press cmd+z", "test", "")], "Typed test, then cleared it", "", False),
    ([TYPED], "Typed test without clearing it", "", False),
    ([TYPED], "Typed test. It was not sent and not deleted.", "", False),
    ([TYPED], "Cleared the old text, then typed test", "", False),
    ([TYPED], "Typed test, then cleared it", "", True),
    ([TYPED], "Typed test and left the comment empty", "", False),
    ([('type "test"', "old", "oldtest")], "Replaced the text with test", "", True),
    ([('type "test"', "old", "test")], "Replaced the text with test", "", False),
    ([('type "bar"', "the foo", "the bar")], "Replaced foo with bar", "", False),
    ([('type "5551234567"', "", "(555) 123-4567")], "Typed the number", "", False),
    # An app may write it its own way (a phone number, a date, autocorrect): only nothing or no change is surely wrong.
    ([('type "hello"', "", "hel")], "Typed hello", "", True),  # or only the start of it
    ([('type "hello"', "old ", "old hel")], "Typed hello", "", True),
    ([('type "2026-12-24"', "", "24 Dec")], "Typed the date", "", False),
    ([('type "4111111111111111"', "", "\u2022\u2022\u2022\u2022 1111")], "Typed the number", "", False),
    ([('type "teh"', "old ", "old the")], "Typed teh", "", False),
    ([('type "hello"', "old", "old")], "Typed hello", "", True),
    ([('type "hello"', "", "")], "Typed hello", "", True),
    ([('type "helloo"', "", "helloo"), ("press backspace", "helloo", "hello")], "Typed hello", "", False),
    ([('type "helloo"', "", "helloo"), ("press backspace", "helloo", "hello")], "Typed helloo", "", True),
    ([('type "Q3 plan"', "", "Q3 plan")], "Cleared the old title and set it to Q3 plan", "", False),
    ([('type "Q3 plan"', "", "Q3 plan")], 'Cleared the text and set it to "Q3 plan"', "", False),
    ([('type "Q3 plan"', "", "Q3 plan")], "All done", "Clear the text and set it to Q3 plan", False),
    ([TYPED], "Emptied the trash", "", False),
    ([TYPED], "Typed test and emptied the trash", "", False),
    ([TYPED], "Typed test and cleared the box", "", True),
    ([TYPED, ("press backspace", "test", "t")], "Typed test, then cleared the text", "", True),
    ([('type "hello"', "", "Hello ")], "Wrote hello", "", False),
    ([TYPED, ("press return", "test", "")], "Typed test", "", False),  # sent or submitted: the field says nothing about it
    ([TYPED, ("click 5 5", None, None)], "Typed test, then cleared it", "", False),
    ([('type "test"', None, None)], "Typed test, then cleared it", "", False),
    ([TYPED], "The total is 45", "What is the total?", False),
])  # fmt: skip
def test_what_does_not_fit_the_field(steps, said, task, wrong):
    f = now(*steps)
    assert (f.wrong(said, task) is not None) == wrong


def test_a_long_text_is_only_known_to_its_cut():
    f = FieldNow()
    f.line(parse_line('type "end"'), "", "x" * 50, chars=900)
    assert f.wrong("Typed end", "") is None and f.wrong("Typed end, then cleared it", "") is not None
    f.line(parse_line("press backspace"), "x" * 50, "x" * 50, chars=899)  # taken out behind what is known
    assert f.wrong("Deleted the last part", "") is None and f.wrong("Deleted the text", "") is None
