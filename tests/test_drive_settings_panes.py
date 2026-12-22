"""Drive: System Settings by direct pane URL (skydive/settings_panes.py).

Live (Mac mini, 22 Dec 2026, build e3ef421): "In System Settings, switch on 'Automatically hide and show
the Dock', then switch it off again" spent its time in Settings' search field and sidebar, then stopped
on a failed press at 191 s. Now the planner is told the exact `open "System Settings > <pane>"` line for
the panes a task names; the brain sends the Mac client the pane's `x-apple.systempreferences:` URL for
it, and Drive waits for System Settings to be in front. The shared line grammar is unchanged: an
`open` of that scheme written by the planner is still refused (tests/test_open_links_release_checks.py).
"""

import asyncio

import pytest

from freefall.commands import Command, parse_line
from freefall.open_links import link_error
from freefall.skydive.guard import app_of
from freefall.skydive.settings_panes import (
    SETTINGS_HINT,
    pane_target,
    panes_in,
    settings_hint,
    settings_url_ok,
    wire_open,
)

from brain_host import as_brain_host
from test_background_recovery import planner
from test_server import ack, client, send, until

DOCK = "x-apple.systempreferences:com.apple.Desktop-Settings.extension"
AX_LIST = "x-apple.systempreferences:com.apple.settings.PrivacySecurity.extension?Privacy_Accessibility"
LIVE_TASK = (
    "Open System Settings, go to Privacy & Security, open Accessibility and tell me which apps are listed and "
    "which are switched on. Then go to Desktop & Dock, switch on 'Automatically hide and show the Dock', then "
    "switch it off again so it ends as it started, and tell me it is back off."
)


@pytest.mark.parametrize("url", [DOCK, AX_LIST, "x-apple.systempreferences:com.apple.BluetoothSettings"])
def test_pane_urls_are_well_formed(url):
    assert settings_url_ok(url)


def test_the_planner_still_cannot_write_the_scheme():
    assert link_error(DOCK).startswith("open_scheme_refused")


@pytest.mark.parametrize(
    "text, url",
    [
        ("System Settings > Desktop & Dock", DOCK),
        ("system settings > desktop and dock", DOCK),
        ("System Settings > Privacy & Security > Accessibility", AX_LIST),
        ("System Preferences › Bluetooth", "x-apple.systempreferences:com.apple.BluetoothSettings"),
    ],
)
def test_pane_names_map_to_urls(text, url):
    assert pane_target(text) == url and wire_open(text) == url
    p = parse_line(f'open "{text}"')
    assert isinstance(p, Command) and p.verb == "open"  # a plain name for the grammar


def test_unknown_panes_and_other_names():
    assert pane_target("System Settings > Frobnicator") is None
    assert wire_open("System Settings > Frobnicator") == "System Settings"
    assert wire_open("Safari") is None and wire_open("https://example.com") is None


@pytest.mark.parametrize(
    "url",
    [
        "x-apple.systempreferences:",
        "x-apple.systempreferences:com.apple.x?a=b",  # an anchor is a name, never a query
        "x-apple.systempreferences:com.apple.x?a&b",
        "x-apple.systempreferences:com.apple.x/../../etc",
        "x-apple.systempreferences://evil.example.com/x",
        "x-apple.systempreferences:com.apple.x;rm -rf",
        "x-apple.systempreferences:" + "a" * 101,
    ],
)
def test_anything_else_under_that_scheme_is_malformed(url):
    assert not settings_url_ok(url)


def test_other_schemes_stay_refused():
    assert link_error("file:///etc/passwd").startswith("open_scheme_refused")
    assert link_error("x-apple.something:com.apple.x").startswith("open_scheme_refused")


def test_a_pane_opens_system_settings():
    assert app_of("System Settings > Desktop & Dock") == "System Settings"
    assert app_of(DOCK) == "System Settings"
    assert app_of("https://example.com") is None


def test_the_live_task_gets_both_routes():
    hint = settings_hint(LIVE_TASK)
    assert hint and hint.startswith(SETTINGS_HINT)
    assert 'open "System Settings > Privacy & Security > Accessibility"' in hint
    assert 'open "System Settings > Desktop & Dock"' in hint
    # "Accessibility" with Privacy named is the app list, not the Accessibility pane.
    assert 'open "System Settings > Accessibility"' not in hint
    assert "search field" in hint and "AXCheckBox" in hint


def test_pane_matching():
    assert panes_in("turn on Dark Mode in System Settings") == [
        ("Dark Mode", "x-apple.systempreferences:com.apple.Appearance-Settings.extension")
    ]
    assert panes_in("System Settings > Accessibility > Zoom")[0][1].endswith("Accessibility-Settings.extension")
    assert panes_in("desktop and dock")[0][1] == DOCK  # "and" for "&"


@pytest.mark.parametrize(
    "task",
    [
        "write a general summary of the meeting in Notes",
        "play a sound when the timer ends",
        "open Safari and search for kites",
        "Research GPT-6 benchmarks; do not change settings",  # a Settings word, but no pane named
    ],
)
def test_ordinary_tasks_get_no_settings_hint(task):
    assert settings_hint(task) is None


def test_two_word_pane_needs_no_settings_word():
    assert "System Settings > Desktop & Dock" in (
        settings_hint("hide the dock: turn on auto-hide in Desktop & Dock") or ""
    )


def test_drive_task_carries_the_hint_and_the_open_goes_out(monkeypatch):
    as_brain_host(monkeypatch, "macos")
    seen = []
    planner(monkeypatch, [['open "System Settings > Desktop & Dock"', 'done "opened"']], seen)

    async def run():
        async with client("drive", platform="macos", drive_consent=True) as (ws, s):
            s.cfg.provider = "openrouter:test/planner"
            await send(
                ws, "input.text.append", text="In System Settings, switch on 'Automatically hide and show the Dock'"
            )
            c = (await until(ws, "computer.commands"))["cmds"][0]
            assert c["line"] == f'open "{DOCK}"'  # the Mac client gets the pane's URL
            await ack(ws, c)
            done = (await until(ws, "computer.commands"))["cmds"][0]
            await ack(ws, done)

    asyncio.run(run())
    assert 'open "System Settings > Dock"' in seen[0][1]
    assert "search field (cmd+f)" not in seen[0][1]


def test_background_tasks_get_no_settings_hint(monkeypatch):
    as_brain_host(monkeypatch, "macos")
    seen = []
    planner(monkeypatch, [['done "ok"']], seen)

    async def run():
        async with client("background", platform="macos") as (ws, s):
            s.cfg.provider = "openrouter:test/planner"
            await send(ws, "input.text.append", text="In System Settings, open Desktop & Dock")
            c = (await until(ws, "computer.commands"))["cmds"][0]
            await ack(ws, c)

    asyncio.run(run())
    assert SETTINGS_HINT not in seen[0][1]
