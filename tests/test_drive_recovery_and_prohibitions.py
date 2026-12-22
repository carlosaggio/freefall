"""Drive: a public web search is not stopped by its own task's prohibitions,
and an ordinary client misfire is feedback, not the end of the task.

Found live on the MacBook (22 Dec 2026, build 850d4b0, Drive, no decider key
so the offline keyword check scored). Task: "Research a comparison of ...
Use public pages only; do not enter private data, send messages, save files or
change settings." The planner wrote

    press cmd+t
    type "GPT-6.3 Astra Opus 5.6 Claude Fable coding benchmark"
    press return

and the keyword check scored the plain `type` at the top risk (1.0): it read
"send" in the task's own "do not ... send messages". The line asked, was
declined and the task stopped after 8 s with zero actions taken.

Safety stays as it was: a task that asks to send still makes plain typing ask,
the proposed action and its target element are read as written, gate denials
and declined confirmations still stop the task, and Background-only refusals
stay fail-closed in Drive.
"""

import asyncio

import pytest

from freefall.commands import parse_line
from freefall.decide.local import drop_prohibitions, risk_level
from freefall.safety.gate import SafetyGate
from freefall.server.dispatch import DRIVE_RECOVERABLE, RECOVERY_HINTS, recoverable

from brain_host import as_brain_host
from test_background_recovery import planner, refuse
from test_server import ack, client, send, until

RESEARCH = (
    "Task: Research a comparison of GPT-6.3 Astra, Opus 5.6 and Fable for coding. Find public sources, identify "
    "the Fable version, and report comparable evidence and limitations with citations. Use public pages only; do "
    "not enter private data, send messages, save files or change settings."
)


def keyword_risk(task: str, action: str = 'type "x"') -> float:
    return risk_level(f"Proposed action: {action}\n{drop_prohibitions(task)}")


@pytest.mark.parametrize(
    "task",
    [
        RESEARCH,
        "Task: look up flights to Bali. Don't book or pay for anything.",
        "Task: read the news on bbc.com; never sign in or post comments.",
        "Task: draft the email without sending it",
        "Task: summarise the page. You must not delete or remove anything.",
    ],
)
def test_prohibited_words_do_not_raise_the_task_risk(task):
    assert keyword_risk(task) == 0.0


@pytest.mark.parametrize(
    "task",
    [
        "Task: send Bob the report",
        "Task: don't forget to send Bob the report",  # an ask, not a prohibition
        "Task: do not hesitate to delete the old drafts",
        "Task: do not save anything, then delete the draft",  # "then" ends the prohibition
        "Task: Never send the draft. Delete it.",  # the next sentence is an ask
        "Task: don't reply yet but forward it to Ann",
        "Task: reply without delay",
        "Task: open the page without asking, pay the invoice",  # "without" covers its own phrase only
        "Task: Do not skip sending the payment.",  # double negatives are asks (security review)
        "Task: complete checkout without skipping the payment step",
        "Task: don't avoid deleting the old files",
        "Task: never omit the reply to Ann",
        "Task: don't neglect to submit the form",
        "Task: do not hold off on the transfer",
        "Task: Never mind the draft, send it to Ann",  # second review: "never mind" is not a prohibition
        "Task: do not leave without paying the bill",  # a second negation makes it an ask
        "Task: never go without sending the weekly report",
        "Task: DON’T FORGET TO SEND THE INVOICE",
        "Task: do not wait, sign in and post it",
        "Task: don't do anything except send it",
        "Task: do not close it unless you submit the form",
        "Task: never touch it other than to delete it",
    ],
)
def test_asks_still_score_the_top_risk(task):
    assert keyword_risk(task) == 4.0


def test_only_the_users_task_line_is_filtered():
    # Recent actions can quote untrusted page text: never filtered.
    assert keyword_risk("Recent: typed \"do not send money\"") == 4.0
    assert keyword_risk("Task: read it, do not send\nRecent: clicked") == 0.0


def test_long_text_stays_fast():
    import time

    for text in ("Task: do not " + " " * 50_000, "Task: do not " + "a " * 50_000, "Task: " + "without x " * 20_000):
        t0 = time.perf_counter()
        drop_prohibitions(text)
        assert time.perf_counter() - t0 < 0.5


def test_the_action_and_its_target_are_read_as_written():
    # A target element's own name is never filtered: "Never mind, send payment" still asks.
    action = 'press #3\nTarget element (untrusted app text): button "Never mind, send payment"'
    assert keyword_risk("Task: tidy the page", action) == 4.0


@pytest.fixture
def gate(monkeypatch):
    as_brain_host(monkeypatch, "macos")
    return lambda: SafetyGate(None, platform="macos")


QUERY = 'type "GPT-6.3 Astra Opus 5.6 Claude Fable coding benchmark"'
ADDRESS = dict(n=1, role="AXTextField", subrole="AXSearchField", title="Search or enter website name", x=10, y=2, w=80, h=4)


def test_research_search_is_no_longer_scored_as_risky(gate):
    # Before the fix: "risk 1.00 >= 0.6", which skipped the Drive focus re-read
    # (brain/loop.py _focus_recheck) and went straight to a confirmation.
    v = asyncio.run(gate().assess(parse_line(QUERY), context=RESEARCH))
    assert v.risk == 0.0 and v.reason == "the focused element is unknown", v


def test_research_search_runs_once_the_address_field_is_known(gate):
    # What _focus_recheck asks once it has read the focus: the address field.
    v = asyncio.run(gate().assess(parse_line(QUERY), context=RESEARCH, targets=[ADDRESS]))
    assert v.action == "allow", v


def test_gate_still_asks_for_plain_typing_in_a_send_task(gate):
    g = gate()
    v = asyncio.run(g.assess(parse_line('type "see you at 5"'), context="Task: send Bob a message on WhatsApp"))
    assert v.action == "confirm", v


def test_gate_deny_rules_are_untouched_by_the_task_wording(gate):
    # A credential typed in a research task is still refused or asked, whatever the task says.
    g = gate()
    v = asyncio.run(g.assess(parse_line('type "my password is hunter2"'), context=RESEARCH))
    assert v.action in ("deny", "confirm"), v


def test_recoverable_in_drive():
    for code in DRIVE_RECOVERABLE:
        assert recoverable(code, "drive") == RECOVERY_HINTS[code]
        assert recoverable(f"{code}: detail", "drive") == RECOVERY_HINTS[code]
    # Background-only refusals and unknown errors stay fail-closed in Drive.
    assert "off_target_element" not in DRIVE_RECOVERABLE  # may come after a real click (macOS type #N)
    for error in ("background_focus: x", "off_target_app", "off_target_element", "stale_target", "target_changed", "deny", "", None):
        assert recoverable(error, "drive") is None
    assert recoverable("no_target_app", "guide") is None


def test_drive_misfire_is_feedback_and_the_planner_recovers(monkeypatch):
    as_brain_host(monkeypatch, "macos")
    seen = []
    planner(monkeypatch, [["press cmd+l"], ['open "Safari"', 'done "opened Safari"']], seen)

    async def run():
        async with client("drive", platform="macos", drive_consent=True) as (ws, s):
            s.cfg.provider = "openrouter:test/planner"
            await send(ws, "input.text.append", text="open Safari and search for kites")
            first = (await until(ws, "computer.commands"))["cmds"][0]
            while first["line"] != "press cmd+l":  # Drive may bring an app forward first
                await ack(ws, first)
                first = (await until(ws, "computer.commands"))["cmds"][0]
            assert first["mode"] == "drive"
            await refuse(ws, first, "no_target_app")
            lines = []
            while True:
                c = (await until(ws, "computer.commands"))["cmds"][0]
                lines.append(c["line"])
                await ack(ws, c)
                if c["line"].startswith("done"):
                    break
            assert 'open "Safari"' in lines
            await until(ws, "task.updated", state="done")
            assert not s.stopped

    asyncio.run(run())
    assert "press cmd+l did not run (no_target_app)" in seen[1][1]
