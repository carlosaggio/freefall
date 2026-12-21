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


def _armed(task=1):
    from freefall.skydive.remote import RemoteApprovals

    t = {"id": task}
    ap = RemoteApprovals(app=lambda: "Finder", task_id=lambda: t["id"])
    asyncio.run(ap(SEND, Verdict("confirm", "risk 0.9")))
    (p,) = ap.pending.values()
    ap.resume(p.id, True)
    return ap, t


def test_an_armed_approval_does_not_replay_in_another_task():
    ap, t = _armed()
    t["id"] = 2
    assert asyncio.run(ap(SEND, Verdict("confirm", "risk 0.9"))) is False


def test_an_armed_approval_expires_after_60_seconds(monkeypatch):
    import time as _time

    ap, t = _armed()
    now = _time.time()
    monkeypatch.setattr("freefall.skydive.remote.time.time", lambda: now + 61)
    assert asyncio.run(ap(SEND, Verdict("confirm", "risk 0.9"))) is False


def test_an_armed_approval_is_cleared_when_its_task_ends():
    ap, t = _armed()
    ap.end_task(1)
    assert asyncio.run(ap(SEND, Verdict("confirm", "risk 0.9"))) is False


def test_an_armed_approval_runs_once_in_its_task():
    ap, t = _armed()
    assert asyncio.run(ap(SEND, Verdict("confirm", "risk 0.9"))) is True
    assert asyncio.run(ap(SEND, Verdict("confirm", "risk 0.9"))) is False


def test_a_resume_runs_its_action_for_its_own_task_after_the_task_ended():
    ap, t = _armed()
    t["id"] = None  # the task is no longer active
    ap.resuming = 1
    assert asyncio.run(ap(SEND, Verdict("confirm", "risk 0.9"))) is True
