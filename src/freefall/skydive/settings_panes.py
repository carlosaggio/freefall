"""Fork (carlos/drive-settings-recovery-shots): System Settings by direct route, not by search.

Live (Mac mini, 22 Dec 2026, build e3ef421): "In System Settings, switch on 'Automatically hide and show
the Dock' ..." spent most of 191 s typing into Settings' search field, scrolling the sidebar and
inspecting, then stopped on a failed press. macOS opens any pane directly from an
`x-apple.systempreferences:` URL. The planner writes `open "System Settings > Desktop & Dock"` (a plain
name: the shared line grammar, and its Rust parity fixture, still refuse every scheme but http, https
and mailto), and the brain sends the Mac client the pane's URL instead (`wire_open`). The client opens
those URLs and nothing else under that scheme (OpenTarget.isSettingsPane, the same rule as
`settings_url_ok`).

Pure: no I/O.
"""

from __future__ import annotations

import re

SCHEME = "x-apple.systempreferences"
# Pane ids are reverse-DNS names; an anchor (`?Privacy_Accessibility`) names a section in the pane.
URL = re.compile(r"x-apple\.systempreferences:[A-Za-z0-9._-]{1,100}(?:\?[A-Za-z0-9_.-]{1,60})?")

PRIVACY = "com.apple.settings.PrivacySecurity.extension"

# Pane names as Settings shows them (macOS 13 and later) -> pane id. Aliases point at the same id.
PANES: dict[str, str] = {
    "desktop & dock": "com.apple.Desktop-Settings.extension",
    "dock": "com.apple.Desktop-Settings.extension",
    "mission control": "com.apple.Desktop-Settings.extension",
    "hot corners": "com.apple.Desktop-Settings.extension",
    "stage manager": "com.apple.Desktop-Settings.extension",
    "privacy & security": PRIVACY,
    "accessibility": "com.apple.Accessibility-Settings.extension",
    "wi-fi": "com.apple.wifi-settings-extension",
    "wifi": "com.apple.wifi-settings-extension",
    "bluetooth": "com.apple.BluetoothSettings",
    "network": "com.apple.Network-Settings.extension",
    "sound": "com.apple.Sound-Settings.extension",
    "displays": "com.apple.Displays-Settings.extension",
    "night shift": "com.apple.Displays-Settings.extension",
    "appearance": "com.apple.Appearance-Settings.extension",
    "dark mode": "com.apple.Appearance-Settings.extension",
    "control center": "com.apple.ControlCenter-Settings.extension",
    "menu bar": "com.apple.ControlCenter-Settings.extension",
    "notifications": "com.apple.Notifications-Settings.extension",
    "focus": "com.apple.Focus-Settings.extension",
    "do not disturb": "com.apple.Focus-Settings.extension",
    "screen time": "com.apple.Screen-Time-Settings.extension",
    "general": "com.apple.systempreferences.GeneralSettings",
    "software update": "com.apple.Software-Update-Settings.extension",
    "storage": "com.apple.settings.Storage",
    "date & time": "com.apple.Date-Time-Settings.extension",
    "sharing": "com.apple.Sharing-Settings.extension",
    "screen sharing": "com.apple.Sharing-Settings.extension",
    "login items": "com.apple.LoginItems-Settings.extension",
    "language & region": "com.apple.Localization-Settings.extension",
    "battery": "com.apple.Battery-Settings.extension",
    "energy": "com.apple.Energy-Saver-Settings.extension",
    "lock screen": "com.apple.Lock-Screen-Settings.extension",
    "keyboard": "com.apple.Keyboard-Settings.extension",
    "trackpad": "com.apple.Trackpad-Settings.extension",
    "mouse": "com.apple.Mouse-Settings.extension",
    "wallpaper": "com.apple.Wallpaper-Settings.extension",
    "screen saver": "com.apple.ScreenSaver-Settings.extension",
    "users & groups": "com.apple.Users-Groups-Settings.extension",
    "touch id & password": "com.apple.Touch-ID-Settings.extension",
    "internet accounts": "com.apple.Internet-Accounts-Settings.extension",
    "printers & scanners": "com.apple.Print-Scanner-Settings.extension",
    "spotlight": "com.apple.Spotlight-Settings.extension",
    "siri": "com.apple.Siri-Settings.extension",
    "apple intelligence": "com.apple.Siri-Settings.extension",
}

# Privacy & Security sections (the app lists with their switches) -> anchor.
PRIVACY_SECTIONS: dict[str, str] = {
    "accessibility": "Privacy_Accessibility",
    "screen recording": "Privacy_ScreenCapture",
    "screen & system audio recording": "Privacy_ScreenCapture",
    "full disk access": "Privacy_AllFiles",
    "input monitoring": "Privacy_ListenEvent",
    "automation": "Privacy_Automation",
    "microphone": "Privacy_Microphone",
    "camera": "Privacy_Camera",
    "location services": "Privacy_LocationServices",
    "contacts": "Privacy_Contacts",
    "calendars": "Privacy_Calendars",
    "photos": "Privacy_Photos",
    "files and folders": "Privacy_FilesAndFolders",
    "developer tools": "Privacy_DevTools",
}

SETTINGS_WORDS = re.compile(r"\b(system settings|system preferences|settings|preferences|privacy)\b", re.I)


PREFIX = re.compile(r"^\s*system (?:settings|preferences)\s*(?:>|›|/)\s*", re.I)


def pane_target(text: str) -> str | None:
    """The pane URL for `System Settings > <pane>[ > <section>]`, else None (also for an unknown pane)."""
    m = PREFIX.match(text or "")
    if not m:
        return None
    rest = re.sub(r"\s*(?:>|›|/)\s*", " ", text[m.end() :]).strip()
    if not rest:
        return None
    # "Privacy & Security > Accessibility" names the section; panes_in reads it the same way.
    hits = panes_in(rest)
    if not hits:
        return None
    if _has(_norm(rest), "privacy & security") and len(hits) > 1:
        sections = [u for _, u in hits if "?" in u]
        if sections:
            return sections[0]
    return hits[0][1]


def wire_open(text: str) -> str | None:
    """Fork: what the brain sends the Mac client for `open "<text>"`: a known pane's URL, plain
    "System Settings" for an unknown one, None for anything that is not `System Settings > ...`."""
    if not PREFIX.match(text or ""):
        return None
    return pane_target(text) or "System Settings"


def settings_url_ok(text: str) -> bool:
    """True for an `x-apple.systempreferences:` URL that only names a pane (and a section)."""
    return bool(URL.fullmatch((text or "").strip()))


def pane_url(pane: str, anchor: str | None = None) -> str:
    return f"{SCHEME}:{pane}" + (f"?{anchor}" if anchor else "")


def _norm(text: str) -> str:
    t = (text or "").lower().replace("\u2019", "'")
    t = re.sub(r"\band\b", "&", t)
    return re.sub(r"\s+", " ", t)


def _has(text: str, name: str) -> bool:
    return re.search(r"(?<![\w-])" + re.escape(name) + r"(?![\w-])", text) is not None


def panes_in(task: str) -> list[tuple[str, str]]:
    """(name, url) for each pane or Privacy section the task names, in the order of PANES, no repeats.
    A Privacy section is used when the task also names Privacy (& Security): "Accessibility" alone is
    the Accessibility pane."""
    t = _norm(task)
    out: list[tuple[str, str]] = []
    seen: set[str] = set()
    privacy = "privacy" in t
    if privacy:
        for name, anchor in PRIVACY_SECTIONS.items():
            if _has(t, name):
                url = pane_url(PRIVACY, anchor)
                if url not in seen:
                    seen.add(url)
                    out.append((f"Privacy & Security > {name.title()}", url))
    for name, pane in PANES.items():
        if privacy and name in PRIVACY_SECTIONS:
            continue
        if _has(t, name):
            url = pane_url(pane)
            if url not in seen:
                seen.add(url)
                out.append((name.title(), url))
    return out


SETTINGS_HINT = (
    "System Settings: go straight to a pane with its open line below (it opens the pane in front; never "
    "use Settings' search field or scroll the sidebar to find it). In a pane, a switch or checkbox is an "
    "AXCheckBox named by its label; its value is 1 when on and 0 when off. press #N flips it; read the "
    "new value in the next list before you say it is on or off. If the switch is not in the list, scroll "
    "the pane's right side (not the sidebar) and look again. Any other pane: open \"System Settings > "
    '<pane name as in the sidebar>".'
)


def settings_hint(task: str) -> str | None:
    """The Drive planner hint for a task about System Settings, else None."""
    panes = panes_in(task)
    about_settings = bool(SETTINGS_WORDS.search(task or ""))
    if not about_settings:
        # One-word pane names ("sound", "general", "focus", "mouse") are everyday words: without a
        # Settings word only a pane name of two or more words ("Desktop & Dock") counts.
        panes = [(n, u) for n, u in panes if " " in n]
    if not panes:
        if not re.search(r"\b(system settings|system preferences)\b", task or "", re.I):
            return None
        return SETTINGS_HINT
    routes = "; ".join(f'open "System Settings > {name}"' for name, _ in panes[:6])
    return f"{SETTINGS_HINT} Panes in this task: {routes}."
