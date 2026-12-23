"""Drive acts first, like Skydive: confirmations run on the spot. Carlos's stop policy
(22 Dec 2026, carlos/drive-10x): only typing credentials and paying still wait
(skydive/act_first.py); sends, deletes, sign-ins and macOS prompts run."""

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
        # carlos/drive-10x: sends, deletes, sign-ins and macOS prompts run
        ("click 10 10", HARD_STOP_PROMPT, RESEARCH, ""),  # a permission prompt click
        ("press #9", 'target is button "Send"', "send Bob the report", 'button "Send"'),
        ("press return", 'the focused element is text field "Message", where Return may send', "reply to Ann", ""),
        ("press cmd+return", "sends: cmd+return", "write to Ann", ""),
        ("press cmd+delete", "deletes: cmd+delete", "tidy the desktop", ""),
        ("press #9", 'target is button "Delete selected"', "tidy the files", 'button "Delete selected"'),
        ("press #3", 'target is button "Sign in"', "sign in to the dashboard", 'button "Sign in"'),
        ("press return", "the focused element is unknown", "send Bob the report", ""),  # blind, in a send task
    ],
)
def test_routine_steps_act(line, reason, task, target):
    assert acts_first(line, reason, task, target)


@pytest.mark.parametrize(
    "line, reason, task, target",
    [
        ('type "hunter2"', HARD_STOP_SECRET, RESEARCH, ""),
        ("press #9", "risk 0.9 >= 0.6", "buy the tickets", 'button "Buy now"'),  # the target names a payment
        ("press #9", 'target is button "Place order"', "get the groceries", 'button "Place order"'),
        ("press #9", 'target is button "Pay"', "settle the bill", 'button "Pay"'),
        ('type "my password is hunter2"', "risk 1.00 >= 0.6", "fill the form", ""),  # the line names credentials
        ("click 812 640", "risk 0.9 >= 0.6", "pay the electricity bill", ""),  # blind click, pay task
        ("press return", "the focused element is unknown", "checkout the cart", ""),  # blind, in a pay task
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
    assert acts_first('type "..."', reason, "write the essay and send it to Ann")  # sending runs now
    assert not acts_first('type "..."', reason, "write the order and pay for it")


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


def test_drive_deletes_without_asking_now(monkeypatch):
    # carlos/drive-10x: deleting runs in Drive (Carlos, 22 Dec 2026); paying still asks.
    assert _drive_session_runs(monkeypatch, DELETE) == "ran"


def test_switch_off_restores_upstream_asking(monkeypatch):
    assert _drive_session_runs(monkeypatch, "press cmd+q", acts_first_on=False) == "asked"


# ------------------------------------------------------------ F10: ordering controls
ORDERS = [
    "Submit order", "Complete order", "Complete my order", "Order now", "Book now", "Pesan sekarang", "Bayar", "Bayar sekarang",
    "Bestellen", "Jetzt kostenpflichtig bestellen", "Place order", "Confirm booking", "Finalizar compra", "Commander", "ORDER NOW \u2192",
    "Pay", "Pay now", "Pay Rp 125.000", "Pay with saved details", "Buy", "Buy it now", "Proceed to checkout", "Checkout", "PayPal",
    "Submit payment", "Confirm and pay", "Make payment", "Confirm purchase", "Continue to payment", "Secure checkout", "Send money",
    "Subscribe", "Upgrade plan", "Top up", "Donate", "Transfer funds", "Pay now, see payment terms", "Pay $20 (terms apply)", "Confirm payment request", "Beli sekarang", "Lanjut ke pembayaran", "Kaufen", "Pagar",
]  # fmt: skip
NOT_ORDERS = [
    "Order history", "Sort order", "Order before 9 am", "My orders", "Track order", "Order details", "Book a table guide", "Pesan",
    "Reorder list", "Bestellungen", "Cancel order", "Send payment reminder", "Send order confirmation", "Submit purchase request",
    "Payment methods", "Payment history", "Pay attention", "Resend purchase confirmation",
]  # fmt: skip


@pytest.mark.parametrize("name", ORDERS)
@pytest.mark.parametrize("role", ["button", "link"])
def test_ordering_controls_are_payments(role, name):
    assert not acts_first("click 40 30", "risk 0.95 >= 0.6", "test the site", f'{role} "{name}"', "local")


@pytest.mark.parametrize("name", NOT_ORDERS)
def test_words_about_orders_are_not_payments(name):
    for role in ("button", "link"):
        assert acts_first("click 40 30", "risk 0.95 >= 0.6", "test the site", f'{role} "{name}"', "local")


@pytest.mark.parametrize("name", ["Order now and get it tomorrow", "Submit order", "Book now"])
def test_text_that_is_no_control_is_not_a_payment(name):
    assert acts_first("click 40 30", "risk 0.95 >= 0.6", "test the site", f'statictext "{name}"', "local")
