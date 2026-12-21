"""Fork: approval = "refuse". Nothing ever asks: a line the gate would confirm (send, delete, pay,
credentials, quit) is refused quietly with a one-line note, even if the app turned confirmations off."""

import asyncio

import pytest

from freefall.commands import parse_line
from freefall.config import Config
from freefall.safety.gate import Verdict
from freefall.server.dispatch import WireGate
from freefall.server.session import Session

SEND = parse_line("click 10 10", width=100, height=100)


def gate(approval, confirmations):
    s = Session(Config(provider="fake", decider="fake", approval=approval))
    s.mode = "background"
    s.confirmations = confirmations
    asked = []

    async def request(*a, **kw):
        asked.append(a)
        return True

    async def quiet(*a, **kw):
        return None

    s.request, s.emit, s.label, s.cmd_id = request, quiet, quiet, "c1"
    return WireGate(s, None), s, asked


def test_refuse_never_asks_and_denies():
    g, s, asked = gate("refuse", True)
    v = asyncio.run(g.finalize(SEND, Verdict("confirm", "risk 0.90 >= 0.6")))
    assert v.action == "deny" and asked == []
    assert "refused without asking" in v.reason


def test_refuse_holds_even_with_confirmations_off_in_the_app():
    g, s, asked = gate("refuse", False)
    v = asyncio.run(g.finalize(SEND, Verdict("confirm", "target is button \"Pay\"")))
    assert v.action == "deny" and asked == []


def test_ordinary_lines_still_run():
    g, s, asked = gate("refuse", True)
    v = asyncio.run(g.finalize(SEND, Verdict("allow")))
    assert v.action == "allow" and asked == []


def test_app_mode_still_asks_in_the_app():
    g, s, asked = gate("app", True)
    v = asyncio.run(g.finalize(SEND, Verdict("confirm", "risk 0.9")))
    assert v.action == "allow" and len(asked) == 1


def test_hermes_mode_hands_the_action_back_and_asks_nothing_on_screen():
    g, s, asked = gate("hermes", False)
    s.state["frontmost_app"] = "Finder"
    v = asyncio.run(g.finalize(SEND, Verdict("confirm", "target is button \"Move to Trash\"")))
    assert v.action == "deny" and asked == []
    (p,) = s.remote.pending.values()
    assert p.kind == "needs_approval" and p.app == "Finder" and p.line == "click 10 10"


def test_hermes_mode_never_approves_a_password_field():
    g, s, asked = gate("hermes", True)
    s.state["frontmost_app"] = "SecurityAgent"
    asyncio.run(g.finalize(SEND, Verdict("confirm", "risk 0.9")))
    (p,) = s.remote.pending.values()
    assert p.kind == "needs_carlos"
    with pytest.raises(ValueError, match="only Carlos"):
        s.remote.resume(p.id, True)
