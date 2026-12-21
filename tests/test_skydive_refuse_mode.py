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
    target = {"role": "AXButton", "title": "Go", "x": 0, "y": 0, "w": 40, "h": 40}
    ap = RemoteApprovals(app=lambda: "Finder", task_id=lambda: t["id"], target_of=lambda cmd: target)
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
    from freefall.skydive.remote import RESUMING

    async def go():
        RESUMING.set(1)  # bound to this call's context only
        return await ap(SEND, Verdict("confirm", "risk 0.9"))

    assert asyncio.run(go()) is True


# -------------------------------------------------- through the real WireGate wiring (re-review 2)
from freefall.elements import ElementStore, ElementTable  # noqa: E402


def _wired(table_elements):
    g, s, asked = gate("hermes", False)
    s.state["frontmost_app"] = "Finder"
    s.elements = ElementStore()
    s.elements.put(ElementTable("t", 1, 100, 100, dict(table_elements)))
    return g, s


BUTTON = {1: {"role": "AXButton", "title": "Move to Trash", "x": 0, "y": 0, "w": 40, "h": 40}}


def test_a_pixel_click_is_approved_then_refused_when_the_content_under_it_changed():
    g, s = _wired(BUTTON)
    asyncio.run(g.finalize(SEND, Verdict("confirm", "target is button \"Move to Trash\"")))
    (p,) = s.remote.pending.values()
    assert p.target and p.target["title"] == "Move to Trash"
    s.remote.resume(p.id, True)
    s.elements.put(ElementTable("t2", 2, 100, 100, {1: dict(BUTTON[1], title="Empty Trash")}))
    from freefall.skydive.remote import RESUMING

    tok = RESUMING.set(p.task_id)
    try:
        v = asyncio.run(g.finalize(SEND, Verdict("confirm", "target is button \"Empty Trash\"")))
    finally:
        RESUMING.reset(tok)
    assert v.action == "deny"


def test_a_pixel_click_with_nothing_resolvable_under_it_cannot_be_resumed():
    g, s = _wired({})
    asyncio.run(g.finalize(SEND, Verdict("confirm", "risk 0.9")))
    (p,) = s.remote.pending.values()
    with pytest.raises(ValueError, match="target"):
        s.remote.resume(p.id, True)


def test_a_permission_dialog_in_another_language_needs_carlos():
    from freefall.skydive.remote import RemoteApprovals

    ap = RemoteApprovals(app=lambda: "Finder", task_id=lambda: 1)
    t = {"role": "AXButton", "title": "OK", "x": 0, "y": 0, "w": 40, "h": 40, "dialog": "Introduzca su contraseña para continuar"}
    ap.target_of = lambda cmd: t
    asyncio.run(ap(SEND, Verdict("confirm", "risk 0.9")))
    assert next(iter(ap.pending.values())).kind == "needs_carlos"


def test_element_commands_resolve_against_the_current_real_table():
    from freefall.commands import parse_line
    from freefall.elements import parse_table
    from freefall.skydive.remote import element_at

    data = {"table": "t", "frame_seq": 1, "frame": [100, 100],
            "elements": [{"n": 5, "role": "AXButton", "title": "Go", "x": 0, "y": 0, "w": 40, "h": 40}]}
    t = parse_table(data)
    cmd = parse_line("press #5", width=100, height=100, elements=t)
    assert element_at(t.elements, cmd)["title"] == "Go"
    data["elements"][0]["title"] = "Delete"
    assert element_at(parse_table(data).elements, cmd)["title"] == "Delete"
