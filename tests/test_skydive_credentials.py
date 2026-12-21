"""Fork: credentials only through macOS autofill, never typed, read or shown (approval = hermes)."""

import asyncio

import pytest

from freefall.commands import parse_line
from freefall.elements import ElementTable, parse_table
from freefall.safety.gate import Verdict
from freefall.skydive.remote import RemoteApprovals

W, H = 1000, 800
LOGIN = {
    1: {"role": "AXTextField", "title": "Email", "x": 100, "y": 100, "w": 300, "h": 30},
    2: {"role": "AXTextField", "subrole": "AXSecureTextField", "title": "Password", "x": 100, "y": 150, "w": 300, "h": 30},
    3: {"role": "AXMenuItem", "title": "Use password for carlos@example.com", "x": 100, "y": 185, "w": 300, "h": 30},
    4: {"role": "AXButton", "title": "Sign In", "x": 100, "y": 230, "w": 120, "h": 30},
}


def approvals(app="Safari"):
    return RemoteApprovals(app=lambda: app, task_id=lambda: 1)


def ask(ap, line, table=LOGIN, reason="target is risky"):
    t = ElementTable("t", 1, W, H, dict(table))
    ap.table = lambda: t.elements
    cmd = parse_line(line, width=W, height=H, elements=t)
    return asyncio.run(ap(cmd, Verdict("confirm", reason)))


SYSTEM_AUTOFILL = dict(LOGIN)
SYSTEM_AUTOFILL[2] = dict(LOGIN[2], focused=True)
SYSTEM_AUTOFILL[3] = dict(LOGIN[3], owner="com.apple.AutoFillPanelService")


def test_choosing_the_system_autofill_suggestion_is_allowed():
    ap = approvals()
    assert ask(ap, "press #3", table=SYSTEM_AUTOFILL) is True and not ap.pending


def test_page_content_imitating_the_suggestion_needs_approval():
    # A web page draws its own "Use password for ..." item: no system owner, so no bypass.
    ap = approvals()
    assert ask(ap, "press #3") is False
    assert next(iter(ap.pending.values())).kind == "needs_approval"


def test_a_page_claiming_a_system_owner_without_a_focused_password_field_needs_approval():
    table = dict(SYSTEM_AUTOFILL)
    table[2] = dict(LOGIN[2])  # no focused secure field
    ap = approvals()
    assert ask(ap, "press #3", table=table) is False


def test_typing_into_the_password_field_needs_carlos():
    ap = approvals()
    assert ask(ap, 'type #2 "hunter2"') is False
    (p,) = ap.pending.values()
    assert p.kind == "needs_carlos" and "hunter2" not in p.public()["action"]


def test_autofill_that_asks_for_touch_id_needs_carlos():
    ap = approvals(app="coreautha")
    touch = {5: {"role": "AXButton", "title": "Use Password…", "x": 100, "y": 100, "w": 200, "h": 30,
                 "dialog": "Safari is trying to fill a password. Touch ID or enter your password to allow this."}}
    assert ask(ap, "press #5", table=touch) is False
    assert next(iter(ap.pending.values())).kind == "needs_carlos"


def test_a_tcc_like_dialog_needs_carlos():
    ap = approvals(app="UserNotificationCenter")
    tcc = {6: {"role": "AXButton", "title": "Allow", "x": 100, "y": 100, "w": 100, "h": 30,
               "dialog": "\u201cTerminal\u201d would like to control this computer using accessibility features."}}
    assert ask(ap, "press #6", table=tcc) is False
    assert next(iter(ap.pending.values())).kind == "needs_carlos"


def test_an_autofill_lookalike_in_a_system_dialog_is_not_allowed():
    ap = approvals(app="SecurityAgent")
    assert ask(ap, "press #3", table=SYSTEM_AUTOFILL) is False


@pytest.mark.parametrize("name", ["Contraseña", "Mot de passe", "Passwort", "PIN", "CVV", "IBAN", "SSN", "Recovery phrase", "Seed phrase", "Mnemonic", "Wallet"])
def test_sensitive_fields_in_any_language_need_carlos_and_keep_no_text(name):
    table = {8: {"role": "AXTextField", "title": name, "x": 100, "y": 100, "w": 300, "h": 30}}
    ap = approvals()
    assert ask(ap, 'type #8 "secret-value-123"', table=table) is False
    (p,) = ap.pending.values()
    assert p.kind == "needs_carlos" and p.line == "" and "secret-value-123" not in str(p.public())


def test_a_secure_field_value_never_reaches_the_table():
    t = parse_table({"table": "t", "frame_seq": 1, "frame": [W, H], "elements": [
        {"n": 2, "role": "AXTextField", "subrole": "AXSecureTextField", "title": "Password", "value": "hunter2",
         "x": 100, "y": 150, "w": 300, "h": 30},
        {"n": 7, "role": "AXSecureTextField", "title": "PIN", "value": "1234", "x": 100, "y": 200, "w": 300, "h": 30},
    ]})
    assert "value" not in t.elements[2] and "value" not in t.elements[7]
    assert "hunter2" not in "\n".join(t.lines()) and "1234" not in "\n".join(t.lines())
    assert t.elements[2]["subrole"] == "AXSecureTextField"


def _unused():
    return pytest


def test_after_autofill_the_sign_in_button_needs_approval_not_carlos():
    ap = approvals()
    assert ask(ap, "press #4") is False
    assert next(iter(ap.pending.values())).kind == "needs_approval"
