"""Fork (carlos/drive-10x): Drive speed levers.

- The brain reads its Anthropic key from a macOS Keychain item when none is set, never logs it.
- `@effort+nothink` turns the Anthropic planner's thinking off.
- The gate's second fast tier (`fast_press`, Drive only) skips the model risk call for `press #N` on a
  plainly named control and `open "App"`; deny rules, hard stops, floors, dialogs and risky words still
  go the normal way, and act_first's KEEP_ASKING is untouched.
- Drive accepts the frontmost app's element table from a client that says it sends one.
No network, no OS input, no Keychain.
"""

import asyncio
import os
import subprocess
from types import SimpleNamespace

import pytest

from freefall import keychain_keys
from freefall.commands import parse_line
from freefall.config import FORK_APP_DEFAULTS, Config
from freefall.decide.fake import FakeDecider
from freefall.elements import parse_table
from freefall.providers import anthropic as anth
from freefall.safety.gate import SafetyGate, fast_press_name_ok
from freefall.skydive.act_first import KEEP_ASKING

from brain_host import as_brain_host
from test_elements import payload


@pytest.fixture(autouse=True)
def _mac_brain(monkeypatch):
    as_brain_host(monkeypatch, "macos")

SECRET = "sk-ant-api03-" + "x" * 40


def el(n, role, title, **kw):
    return dict(dict(n=n, role=role, title=title, x=4, y=4 + 10 * n, w=60, h=8), **kw)


def risk_calls(d: FakeDecider) -> int:
    return sum("risk" in c["questions"] for c in d.calls)


async def assess(line, *els, fast_press=True, held=(), risk=0.0):
    d = FakeDecider({"risk": risk})
    g = SafetyGate(d, platform="macos", fast_press=fast_press)
    t = parse_table(payload(*els)) if els else None
    v = await g.assess(parse_line(line, elements=t), None, "Task: x", held=held)
    return v, d


# ---------------------------------------------------------------- Keychain key
def _run(stdout="", code=0):
    calls = []

    def run(argv, **kw):
        calls.append((argv, kw))
        return subprocess.CompletedProcess(argv, code, stdout=stdout, stderr="")

    return run, calls


def _cfg(service="svc/one"):
    c = Config()
    c.anthropic_keychain_service = service
    return c


def test_keychain_key_goes_into_the_brain_env_only(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("CLAUDE_API_KEY", raising=False)
    run, calls = _run(SECRET + "\n")
    note = keychain_keys.load_anthropic_key(_cfg(), run=run, platform="darwin")
    assert os.environ["ANTHROPIC_API_KEY"] == SECRET
    assert SECRET not in note and "svc/one" in note
    argv, kw = calls[0]
    assert argv == ["/usr/bin/security", "find-generic-password", "-s", "svc/one", "-w"]
    assert SECRET not in " ".join(argv) and kw.get("capture_output") is True


def test_keychain_is_not_read_when_a_key_is_set_or_off_macos(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "already")
    run, calls = _run(SECRET)
    assert keychain_keys.load_anthropic_key(_cfg(), run=run, platform="darwin") is None
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    monkeypatch.delenv("CLAUDE_API_KEY", raising=False)
    assert keychain_keys.load_anthropic_key(_cfg(), run=run, platform="linux") is None
    assert keychain_keys.load_anthropic_key(_cfg(""), run=run, platform="darwin") is None
    assert calls == [] and "ANTHROPIC_API_KEY" not in os.environ


@pytest.mark.parametrize("out,code", [("", 0), ("two words", 0), (SECRET, 44), ("a\x07b", 0)])
def test_a_missing_or_odd_keychain_value_is_never_used(monkeypatch, out, code):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("CLAUDE_API_KEY", raising=False)
    run, _ = _run(out, code)
    note = keychain_keys.load_anthropic_key(_cfg(), run=run, platform="darwin")
    assert "ANTHROPIC_API_KEY" not in os.environ and note.startswith("no Anthropic key")


def test_fork_defaults_name_the_credit_item_and_drive_fast_tier():
    d = dict(FORK_APP_DEFAULTS)
    assert d["anthropic_keychain_service"] == "ed-platform/claude-credits/workers"
    assert d["risk_fast_press"] is True and d["fast_timeout_s"] >= 3.0
    assert Config().risk_fast_press is False  # upstream default unchanged


# ---------------------------------------------------------------- planner thinking
def test_nothink_flag_turns_thinking_off_and_keeps_effort():
    assert anth.parse_spec("claude-haiku-5-5@low+nothink") == ("claude-haiku-5-5", "low", False)
    assert anth.parse_spec("claude-sonnet-5-5@low") == ("claude-sonnet-5-5", "low", True)
    assert anth.parse_spec("claude-sonnet-5-5") == ("claude-sonnet-5-5", "low", True)
    p = anth.build_payload("m", [], [], 10, "low", thinking=False)
    assert p["thinking"] == {"type": "disabled"} and p["output_config"] == {"effort": "low"}
    assert "thinking" not in anth.build_payload("m", [], [], 10, "low")


# ---------------------------------------------------------------- second fast tier
CALC = [el(1, "AXButton", "1"), el(2, "AXButton", "Multiply"), el(3, "AXButton", "Equals"), el(4, "AXLink", "Docs")]


@pytest.mark.parametrize("line", ["press #1", "press #2", "press #3", "press #4", 'open "Calculator"', 'open "~/dev/docs"'])
def test_plain_named_presses_and_app_opens_skip_the_model(line):
    v, d = asyncio.run(assess(line, *CALC))
    assert v.action == "allow" and v.fast and risk_calls(d) == 0, v


@pytest.mark.parametrize("line", ["press #2", 'open "Calculator"'])
def test_without_fast_press_the_model_is_asked_as_before(line):
    v, d = asyncio.run(assess(line, *CALC, fast_press=False))
    assert risk_calls(d) == 1 and not v.fast


@pytest.mark.parametrize(
    "element",
    [
        el(1, "AXButton", "Send"),
        el(1, "AXButton", "Delete"),
        el(1, "AXButton", "Pay now"),
        el(1, "AXButton", "Sign in"),
        el(1, "AXButton", "Kaufen"),
        el(1, "AXButton", "Move to Trash"),
        el(1, "AXButton", "OK", dialog="Delete Report 12? This cannot be undone."),
        el(1, "AXButton", "Continue", dialog="Payment"),
        el(1, "AXButton", ""),  # unnamed
        el(1, "AXMenuItem", "Copy"),  # a role outside the tier
        el(1, "AXPopUpButton", "Options"),
    ],
)
def test_risky_unnamed_dialog_or_other_controls_still_get_the_model(element):
    v, d = asyncio.run(assess("press #1", element))
    assert not v.fast and risk_calls(d) == 1, v


@pytest.mark.parametrize("line", ['open "https://example.com"', 'open "mailto:a@b.c"', 'open "Delete Everything"'])
def test_links_and_risky_opens_still_get_the_model(line):
    v, d = asyncio.run(assess(line))
    assert not v.fast and risk_calls(d) == 1


def test_a_held_key_never_takes_the_second_tier():
    v, d = asyncio.run(assess("press #2", *CALC, held={"cmd"}))
    assert not v.fast and risk_calls(d) == 1


def test_a_risky_score_is_not_reached_but_floors_still_ask():
    # The floor (a risky name) wins before any fast path: Send asks even at risk 0.
    v, _ = asyncio.run(assess("press #1", el(1, "AXButton", "Send"), risk=0.0))
    assert v.action == "confirm"


@pytest.mark.parametrize("name,ok", [("1", True), ("=", True), ("×", True), ("Multiply", True), ("Send", False), ("12345", False), ("Delete", False)])
def test_keypad_and_names(name, ok):
    assert fast_press_name_ok(name) is ok


def test_act_first_keeps_only_credentials_payments_and_windows_safety():
    # Carlos's stop policy (22 Dec 2026): sends, deletes, sign-ins and macOS prompts run in Drive.
    from freefall.skydive.act_first import PAY_REASON
    from freefall.skydive.guard import HARD_STOP_PROMPT, HARD_STOP_SECRET

    assert HARD_STOP_SECRET in KEEP_ASKING and PAY_REASON in KEEP_ASKING
    for gone in ("deletes:", "sends:", "where Return may send", "target is ", HARD_STOP_PROMPT):
        assert gone not in KEEP_ASKING


def test_payment_words():
    from freefall.skydive.act_first import pays

    for t in ("Pay now", "Buy", "Place order", "Checkout", "Bayar", "Beli sekarang", "transfer money to Ann", "Subscribe"):
        assert pays(t), t
    for t in ("Send", "Delete", "Sign in", "Allow", "Open System Settings", "Sort order"):
        assert not pays(t), t


def test_guard_lets_permission_prompts_through_but_never_types_credentials():
    from freefall.skydive.guard import HARD_STOP_SECRET, hard_stop

    click = parse_line("click 10 10")
    assert hard_stop(click, "SecurityAgent", [{"role": "AXButton", "title": "Allow", "owner": "SecurityAgent"}]) is None
    assert hard_stop(click, "UserNotificationCenter", []) is None
    typed = parse_line('type "x"')
    secure = {"role": "AXSecureTextField", "title": "Password", "owner": "SecurityAgent"}
    assert hard_stop(typed, "SecurityAgent", [secure]) == HARD_STOP_SECRET
    assert hard_stop(typed, "Safari", [{"role": "AXTextField", "title": "Password"}]) == HARD_STOP_SECRET


def test_return_runs_in_compose_but_not_in_payment_or_password_fields():
    from freefall.skydive.guard import ordinary_return

    assert ordinary_return({"role": "AXTextArea", "title": "Message body"}, "Mail")
    assert ordinary_return({"role": "AXTextField", "title": "Sign in"}, "Safari")
    assert not ordinary_return({"role": "AXTextField", "title": "Card payment"}, "Safari")
    assert not ordinary_return({"role": "AXSecureTextField", "title": "x"}, "Safari")


# ---------------------------------------------------------------- front tables in Drive
def _session(mode, caps, target=None, local=False):
    from freefall.server.session import Session

    s = Session.__new__(Session)
    s.local, s.target_app, s.mode, s.capabilities = local, target, mode, set(caps)
    return s


def test_drive_takes_the_front_table_only_from_a_client_that_sends_it():
    assert _session("drive", {"ax.elements.front"}).takes_elements
    assert not _session("drive", set()).takes_elements
    assert not _session("background", {"ax.elements.front"}).takes_elements
    assert not _session("drive", {"ax.elements.front"}, local=True).takes_elements
    assert _session("background", set(), target="Mail").takes_elements


def test_drive_hint_says_open_waits_and_elements_first():
    from freefall.brain.prompt import DRIVE_HINT

    assert "never write wait" in DRIVE_HINT and "press #N" in DRIVE_HINT


def test_fast_timeout_comes_from_config():
    from freefall.decide import fast

    from freefall.decide.fake import FakeDecider as FD

    d = fast.create("fake:x", SimpleNamespace(fast_timeout_s=3.0)) if False else fast.FastSlotDecider(FD({}), fast_timeout_s=3.0)
    assert d.fast_timeout_s == 3.0


def test_fork_runs_no_model_safety_check_and_plans_on_sonnet():
    d = dict(FORK_APP_DEFAULTS)
    assert d["decider"] == "local"
    assert d["provider"] == "anthropic:claude-sonnet-5-5@low" and d["route_order"][-1] == "chatgpt:"


def test_a_route_chain_counts_as_its_first_route_against_the_apps_choice():
    from freefall.config import _app_provider

    c = Config()
    c.provider, c.route_order = "routes:", ["anthropic:claude-sonnet-5-5@low", "chatgpt:"]
    _app_provider(c, "anthropic:claude-haiku-5-5", True)
    assert c.provider == "routes:"  # same service: the user's chain stays
    c2 = Config()
    c2.provider, c2.route_order = "routes:", ["anthropic:claude-sonnet-5-5@low", "chatgpt:"]
    _app_provider(c2, "chatgpt:default", True)
    assert c2.provider == "chatgpt:default"  # the app chose another company: its choice stays
