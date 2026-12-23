"""The label the planner writes for a control without a name is that control's name for every rule that refuses,
and the rules hold for bare numbers too. Review of 5b925df, B and C. Lines here are exactly as written."""

import pytest

from freefall.commands import parse_line
from freefall.skydive.send_once import SENT_ALREADY

from test_drive_labels_required import KEYS, drive, steps
from test_drive_send_rules import BODY, ELS, run as send_run
from test_ui_test_job import grey, refused_run, web

BARE = dict(role="AXButton")
FIELD = dict(role="AXTextField")
HELLO = f'type #{BODY} "Hello, we start at nine"'


# ------------------------------------------------------------------ B: sends
@pytest.mark.parametrize(
    "again", [['press #3 "Send"'], ["press #3"], ['focus #3 "Send"', "press space"], ['press #3 "Point"'], ["click 30 27"]]
)
def test_a_send_without_a_name_fires_once(monkeypatch, again):
    monkeypatch.setitem(ELS[2], "title", "")
    sent, told = send_run(monkeypatch, [HELLO, 'press #3 "Send"', *again])
    assert sent.count("press #3") == 1 and again[-1] not in sent[sent.index("press #3") + 1 :]
    assert SENT_ALREADY[:40] in told or "has no name in the Elements list, so it was not pressed" in told


def test_a_label_given_with_focus_is_remembered(monkeypatch):
    monkeypatch.setitem(ELS[2], "title", "")
    sent, _ = send_run(monkeypatch, [HELLO, 'focus #3 "Send"', "press space", "press #3"])
    assert sent.count("press space") == 1 and "press #3" not in sent


def test_a_label_never_makes_a_message_field_a_search_field(monkeypatch):
    monkeypatch.setitem(ELS[1], "title", "")
    turns = [f'focus #{BODY} "Search"', HELLO, "press return", f'focus #{BODY} "Search"', "press return"]
    assert send_run(monkeypatch, turns, app="WhatsApp", task="tell Ana hello")[0].count("press return") == 1


# ------------------------------------------------------------------ B: pays
@pytest.mark.parametrize("key", ["press space", "press return"])
def test_a_key_on_an_unnamed_place_order_is_refused(monkeypatch, tmp_path, key):
    _, sent, _ = drive(monkeypatch, tmp_path, [['focus #1 "Place order"'], [key]], [BARE, *KEYS])
    assert key not in sent
    _, sent, _ = drive(monkeypatch, tmp_path, [['focus #1 "Sort"'], [key]], [BARE, *KEYS])
    assert key in sent


def test_the_refused_list_of_a_ui_test_knows_it_by_its_label(monkeypatch, tmp_path):
    turns = [
        ['press #1 "Place order"'],
        ["press #1"],
        ["focus #1", "press space"],
        ["click 15 13"],
        ['press #2 "1"'],
        ['done "ok"'],
    ]
    _, fb, sent, _ = refused_run(monkeypatch, tmp_path, turns, grey, els=[BARE, *KEYS])
    assert [x for x in sent if x.startswith(("press", "click"))] == ["press #2"]
    [item] = fb["check_by_hand"]
    assert item["control"] == "Place order" and item["tries"] == 4


# ------------------------------------------------------------------ C
@pytest.mark.parametrize("label", ["Show password", "Forgot password?", "Password"])
def test_pressing_an_unnamed_password_control_goes_on(monkeypatch, tmp_path, label):
    r, sent, _ = drive(monkeypatch, tmp_path, [[f'press #1 "{label}"'], ['press #2 "1"']], [BARE, *KEYS])
    assert sent == ["press #1", "press #2"] and r["status"] == "done"


@pytest.mark.parametrize("then", ['type "hunter2"', 'type #1 "hunter2"'])
def test_nothing_is_typed_into_an_unnamed_field_called_password(monkeypatch, tmp_path, then):
    r, _, sent, _ = refused_run(
        monkeypatch, tmp_path, [['press #1 "Password"'], [then]], grey, job=None, els=[FIELD, *KEYS]
    )
    assert "press #1" in sent and then not in sent and r["status"] == "stopped"


def test_the_bare_number_runs_once_then_labels_again(monkeypatch, tmp_path):
    turns = [["press #1"], ["press #1"], ["press #1"], ["press #2"], ["press #2"], ['press #3 "8"']]
    r, sent, _ = drive(monkeypatch, tmp_path, turns, KEYS)
    assert sent == ["press #1", "press #3"]
    assert [s[3] for s in steps(r)] == ["refused", "refused", "ok", "refused", "refused", "ok"]


@pytest.mark.parametrize(
    "name",
    "Reply|Post|Publish|Submit|Forward|Share|Move to Trash|Discard|Transfer|Confirm|Approve|Uninstall|Send|Place order".split(
        "|"
    ),
)
def test_these_never_run_by_number_alone(monkeypatch, tmp_path, name):
    assert drive(monkeypatch, tmp_path, [["press #1"]] * 5, [web("AXButton", name), *KEYS])[1] == []


def test_a_bare_number_never_sends(monkeypatch):
    sent, _ = send_run(monkeypatch, [HELLO, "press #3", "press #3", "press #3"])
    assert "press #3" not in sent


def test_a_bare_number_after_a_send_sends_nothing(monkeypatch):
    sent, _ = send_run(monkeypatch, [HELLO, 'press #3 "Send"', "press #3", "press #3", "press #3", 'press #3 "Send"'])
    assert sent.count("press #3") == 1


def test_a_number_that_does_not_exist_leaves_nothing_written(monkeypatch, tmp_path):
    r, _, _ = drive(monkeypatch, tmp_path, [['press #99 "Nine"'], ['press #1 "1"']], KEYS)
    assert steps(r)[0] == ("press #99", None, None, "refused")


@pytest.mark.parametrize(
    "row, task, sends",
    [
        ("Pak Budi Santoso", "tell Ana and Budi that we start at nine", 2),
        ("Dewi, Citra", "tell Ana and Citra that we start at nine", 1),  # what follows a comma is no name
        ("You", "tell Ana that you start at nine", 1),
        ("You (Message yourself)", "tell Ana and you", 1),
        ("The Book Club", "tell Ana the start is at nine", 1),
    ],
)
def test_any_word_of_the_name_counts_and_you_is_nobody(monkeypatch, row, task, sends):
    monkeypatch.setitem(ELS[7], "title", row)
    turns = ['press #7 "Ana Pratiwi"', HELLO, "press return", f'press #8 "{row}"', HELLO, "press return"]
    assert send_run(monkeypatch, turns, task=task, app="WhatsApp")[0].count("press return") == sends


def test_the_gate_never_hears_the_label():
    cmd = parse_line('press #1 "Close"', width=9, height=9, elements={1: dict(BARE, x=1, y=1, w=2, h=2)})
    assert "label" not in cmd.args["element"] and cmd.raw == "press #1"
