"""A press names its control, and the run's record shows what the planner wrote. Review of d48ec3b.

Live, 23 Dec 2026, Calculator: wrong digits were still pressed, and run.json could not say whether the
planner had written a label."""

import json
from pathlib import Path

import pytest

from freefall.brain.prompt import DRIVE_HINT, ELEMENT_PROMPT
from freefall.commands import Command, Rejected, parse_line
from freefall.elements import parse_table

from test_drive_send_rules import BODY, ELS, run as send_run
from test_drive_task_apps import CHAT, PAGE, Run
from test_ui_test_job import grey, refused_run, web

KEYS = [web("AXButton", t) for t in ("1", "4", "8", "Add")]


def steps(r):
    return [
        (s["action"], s["written"], s["label"], s["outcome"]) for s in r["steps"] if s["action"].startswith("press")
    ]


def drive(monkeypatch, tmp_path, turns, els):
    r, _, sent, seen = refused_run(monkeypatch, tmp_path, [*turns, ['done "ok"']], grey, job=None, els=els)
    return r, [x for x in sent if x.startswith("press")], "\n".join(c for _, c in seen)


# ------------------------------------------------------------------ 1a, 1b, 1c
def test_the_record_shows_the_label_as_written(monkeypatch, tmp_path):
    r, sent, _ = drive(monkeypatch, tmp_path, [['press #1 "1"'], ['press #3 "4"']], KEYS)
    assert sent == ["press #1", "press #2"]
    assert steps(r) == [
        ("press #1", 'press #1 "1"', "matched", "ok"),
        ("press #2", 'press #3 "4"', "re-resolved", "ok"),
    ]
    assert '`press #3 "4"` (label re-resolved)' in (Path(r["folder"]) / "summary.md").read_text()


def test_a_bare_number_presses_nothing_and_ends_the_reply(monkeypatch, tmp_path):
    r, sent, told = drive(monkeypatch, tmp_path, [["press #3", 'press #4 "Add"'], ['press #2 "4"']], KEYS)
    assert sent == ["press #2"] and 'press #N "8"' in told and "did not run" in told
    assert steps(r)[0] == ("press #3", "press #3", "refused", "refused")


def test_a_control_without_a_name_is_pressed_once_it_was_said_what_it_is(monkeypatch, tmp_path):
    turns = [["press #1"], ['press #1 "Point"']]
    r, sent, _ = drive(monkeypatch, tmp_path, turns, [dict(role="AXButton", ancestor="Toolbar"), *KEYS])
    assert sent == ["press #1"] and [s[2] for s in steps(r)] == ["missing", "matched"]


@pytest.mark.parametrize(
    "name, runs",
    [("8", True), ("Hours", True), ("Send", False), ("Delete draft", False), ("Order now", False), ("Sign in", False)],
)
def test_after_two_refusals_the_number_will_do_for_a_harmless_control(monkeypatch, tmp_path, name, runs):
    r, sent, _ = drive(monkeypatch, tmp_path, [["press #1"]] * 3, [web("AXButton", name), *KEYS])
    assert sent == (["press #1"] if runs else []) and (r["status"] == "done") is runs


def test_a_label_starts_the_count_again(monkeypatch, tmp_path):
    turns = [["press #1"], ['press #1 "1"', "press #2"], ["press #2"], ["press #2"]]
    assert drive(monkeypatch, tmp_path, turns, KEYS)[1] == ["press #1", "press #2"]


def test_a_password_field_leaves_no_label_in_the_record(monkeypatch, tmp_path):
    field = dict(role="AXTextField", subrole="AXSecureTextField", title="Password")
    r, _, _ = drive(
        monkeypatch, tmp_path, [["press #1"], ['press #1 "hunter2"'], ['press #1 "Password"']], [field, *KEYS]
    )
    assert steps(r) and all(s[1:3] == (None, None) for s in steps(r)) and "hunter2" not in json.dumps(r["steps"])


def test_the_prompt_says_it_is_required_and_shows_one():
    assert "label is required" in ELEMENT_PROMPT and 'press #11 "4"' in ELEMENT_PROMPT and "required" in DRIVE_HINT


# --------------------------------------------------------------------------- 2
def table(*names):
    els = [
        dict(n=i, x=9 * i, y=9, w=8, h=8, **(n if isinstance(n, dict) else dict(role="AXButton", title=n)))
        for i, n in enumerate(names, 1)
    ]
    return parse_table(dict(table="t", frame_seq=1, frame=[99, 99], elements=els))


@pytest.mark.parametrize(
    "line, names, n",
    [
        ('press #1 "Delete"', ["Do not delete", "Delete"], 2),
        ('press #1 "Send"', ["Send later", "Send"], 2),
        ('press #1 "Delete"', ["Do not delete"], None),
        ('press #1 "Send"', ["Send later"], None),
        ('press #1 "Send later"', ["Send"], None),
        ('press #1 "Send"', ["Send (\u2318Enter)"], 1),
        ('press #1 "Inbox"', ["Inbox, 3 unread", dict(role="AXHeading", title="Inbox")], 1),
        ('press #1 "The minister said on Tuesday that the"', ["The minister said on Tuesday that the road opens"], 1),
        ('press #1 "4"', [dict(role="AXButton"), "4"], 2),
        ('press #1 "4"', [dict(role="AXButton"), dict(role="AXStaticText", title="4")], 1),
        (f'press #1 "{"long name " * 15}"', ["long name " * 15], 1),
    ],
)
def test_an_exact_label_goes_before_a_loose_one(line, names, n):
    got = parse_line(line, width=99, height=99, elements=table(*names))
    assert isinstance(got, Rejected) if n is None else isinstance(got, Command) and got.args["el"] == n


# --------------------------------------------------------------------------- 3
@pytest.mark.parametrize("label", ["Place order", "Pay now"])
@pytest.mark.parametrize("then", ["press #1", "click 15 13"])
def test_a_paying_label_on_an_unnamed_button_is_refused(monkeypatch, tmp_path, label, then):
    els = [dict(role="AXButton"), *KEYS]
    turns = [[f'press #1 "{label}"'], [then], ['press #2 "1"'], ['done "ok"']]
    r, fb, sent, _ = refused_run(monkeypatch, tmp_path, turns, grey, els=els)
    assert "press #1" not in sent and then not in sent and "press #2" in sent
    assert fb["check_by_hand"] and not drive(monkeypatch, tmp_path, [[f'press #1 "{label}"']], els)[1]


# --------------------------------------------------------------------------- 4
@pytest.mark.parametrize("row", ["Archived", "All chats", "Pinned, Ana", "Citra Dewi, 9:12"])
def test_a_row_the_task_does_not_name_is_no_other_person(monkeypatch, row):
    monkeypatch.setitem(ELS[7], "title", row)
    hello = [f'type #{BODY} "Hello, we start at nine"', "press return"]
    turns = ['press #7 "Ana Pratiwi"', *hello, f'press #8 "{row.split(",")[0]}"', *hello]
    assert (
        send_run(monkeypatch, turns, task="tell Ana and all of the team", app="WhatsApp")[0].count("press return") == 1
    )


# --------------------------------------------------------------------------- 5
def test_another_address_is_said_and_not_named(monkeypatch, tmp_path):
    r = Run(
        monkeypatch,
        tmp_path,
        f"Test {PAGE}",
        [['done "x"']],
        [["Google Chrome"]],
        job="ui-test",
        page="https://login.other.example/a",
    )
    assert r.images == [] and any("a different address showed up" in e for e in r.errors)
    assert not any("other.example" in e for e in r.errors)
    r = Run(monkeypatch, tmp_path, f"Test {PAGE}", [['done "x"']], [[CHAT]], job="ui-test")
    assert not any("different address" in e for e in r.errors)


def test_a_first_page_gets_fifteen_seconds():
    from freefall.skydive import scope

    assert scope.PAGE_WAIT_S == 15


# --------------------------------------------------------------------------- 6
@pytest.mark.parametrize("role, goes_out", [("AXLink", True), ("AXButton", False)])
def test_only_a_button_can_be_what_return_presses(monkeypatch, tmp_path, role, goes_out):
    els = [web("AXTextField", "Name"), web(role, "Subscribe")]
    _, _, sent, _ = refused_run(monkeypatch, tmp_path, [["focus #1"], ["press return"], ['done "ok"']], grey, els=els)
    assert ("press return" in sent) is goes_out
