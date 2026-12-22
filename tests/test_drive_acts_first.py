"""Drive acts first, like Skydive: routine confirmations run on the spot;
irreversible or protected steps still wait (skydive/act_first.py)."""

import pytest

from freefall.safety.gate import CLOSE_REASON, DEFENDER_REASON, ESCAPED_REASON, SYSTEM_REASON
from freefall.skydive.act_first import acts_first
from freefall.skydive.guard import HARD_STOP_PROMPT, HARD_STOP_SECRET

RESEARCH = "Research coding models on public pages; do not send messages or save files."


@pytest.mark.parametrize(
    "line, reason, task, target",
    [
        ('type "GPT-6.3 Astra coding benchmark"', "risk 1.00 >= 0.6", RESEARCH, ""),
        ("press return", "the focused element is unknown", RESEARCH, ""),
        ("click 400 300", "risk 0.75 >= 0.6", "open the settings page and check the theme", ""),
        ("press cmd+w", f"{CLOSE_REASON}: cmd+w", "tidy up the windows", ""),
        ("press cmd+q", f"{CLOSE_REASON}: cmd+q", "quit Calculator", ""),
        ('type "a\\nb"', "multiline text presses Return", "write two lines in TextEdit", ""),
        ("press #4", "risk 0.80 >= 0.6", "send Bob the report", 'button "Attach file"'),  # named, not a send
        ("click 10 10", "no usable risk score: x", "scroll the news", ""),
    ],
)
def test_routine_steps_act(line, reason, task, target):
    assert acts_first(line, reason, task, target)


@pytest.mark.parametrize(
    "line, reason, task, target",
    [
        ('type "hunter2"', HARD_STOP_SECRET, RESEARCH, ""),
        ("click 10 10", HARD_STOP_PROMPT, RESEARCH, ""),
        ("press cmd+delete", "deletes: cmd+delete", "tidy the desktop", ""),
        ("press cmd+return", "sends: cmd+return", "write to Ann", ""),
        ("press return", 'the focused element is text field "Message", where Return may send', RESEARCH, ""),
        ("press #9", 'target is button "Delete selected"', "tidy the files", ""),
        ("press #9", "risk 0.9 >= 0.6", "tidy the files", 'button "Send"'),  # the target names it
        ('type "my password is x"', "risk 1.00 >= 0.6", "fill the form", ""),  # the line names it
        ("press return", "the focused element is unknown", "send Bob the report", ""),  # blind, in a send task
        ("click 812 640", "risk 0.9 >= 0.6", "pay the electricity bill", ""),  # blind click, pay task
        ("press cmd+r", DEFENDER_REASON, "check the PC", ""),
        ("press win+l", f"{SYSTEM_REASON}: win+l", "lock it", ""),
        ("type \"$'\\x73h'\"", ESCAPED_REASON, "write a note", ""),  # security review
        ('type "freefall run x"', "starts another Freefall agent", "write a note", ""),
    ],
)
def test_irreversible_or_protected_steps_still_ask(line, reason, task, target):
    assert not acts_first(line, reason, task, target)


def test_a_model_that_saw_the_step_and_scored_it_risky_is_believed():
    # Security review: only the offline keyword list's score is overridden.
    assert not acts_first("click 400 300", "risk 0.95 >= 0.6", "tidy the page", "", "fast:anthropic:claude-haiku-5-5")
    assert not acts_first("click 400 300", "risk 0.95 >= 0.6", "tidy the page", "", "structured:chatgpt:default")
    assert acts_first("click 400 300", "risk 0.95 >= 0.6", "tidy the page", "", "local")
    assert acts_first('type "kites"', "risk 1.00 >= 0.6", RESEARCH, "", "local (decider failed: TimeoutError)")


def test_long_typing_is_blind():
    reason = "the typed line is over 2000 characters, too long to check"
    assert acts_first('type "..."', reason, "write the essay in TextEdit")
    assert not acts_first('type "..."', reason, "write the essay and send it to Ann")


import asyncio

from brain_host import as_brain_host
from test_server import DELETE, ack, client


def _drive_session_runs(monkeypatch, line, acts_first_on=True):
    """Run one line through a Drive session: "ran" if it went out unasked, "asked" if a question came first."""
    import json

    as_brain_host(monkeypatch, "macos")

    async def run():
        async with client("drive", platform="macos", drive_consent=True) as (ws, s):
            s.cfg.drive_acts_first = acts_first_on
            work = asyncio.create_task(s.call("act", lines=[line]))
            async with asyncio.timeout(5):
                while True:
                    event = json.loads(await ws.recv())
                    if event["type"] == "computer.commands":
                        await ack(ws, event["data"]["cmds"][0])
                        await work
                        return "ran"
                    if event["type"] == "confirm.request":
                        work.cancel()
                        return "asked"

    return asyncio.run(run())


def test_drive_quits_an_app_without_asking(monkeypatch):
    assert _drive_session_runs(monkeypatch, "press cmd+q") == "ran"


def test_drive_still_asks_before_deleting(monkeypatch):
    assert _drive_session_runs(monkeypatch, DELETE) == "asked"


def test_switch_off_restores_upstream_asking(monkeypatch):
    assert _drive_session_runs(monkeypatch, "press cmd+q", acts_first_on=False) == "asked"
