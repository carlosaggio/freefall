"""Reliability guards, adapted from Opensky (MIT, Copyright (c) 2026 Saad Kamal
and Opensky contributors: app/input-guard.js and app/controls/guard.js at
910c29d). Fork addition (carlos/skydive-grade).

- TakeoverGuard: stop when the user moves the pointer. Distances are in
  logical screen points; thresholds are Opensky's (sensitive 5, standard 10,
  controller 16). Always measured from where Freefall left the pointer, so an
  accepted offset never lets the next step drift farther.
- target_still_there: after a slow approval, the element the user approved
  must still be the one the action lands on; otherwise the action is refused
  ("the target changed, ask again").
- NO_CHANGE / NO_CHANGE_CLICK: the hints Opensky gives the model when an
  input changed nothing, so it does not repeat the input blindly.
- RetryBudget: one bounded retry of a line that changed nothing, then stop
  and hand back to the user.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Callable

from ..commands import element_name, element_names, quote, usable_name

LIMITS = {"sensitive": 5.0, "standard": 10.0, "controller": 16.0}

# Opensky app/controls/guard.js, verbatim apart from the product name.
NO_CHANGE = "No visible change after {line}. Inspect the next image. Do not repeat this input or assume it worked."
NO_CHANGE_CLICK = (
    "No visible change near the click ({line}). Inspect the new image for effects elsewhere. "
    "Do not repeat the click or assume it worked."
)
TARGET_CHANGED = "the target changed after approval; ask again"
# Drive (carlos/drive-privacy-typing-uitest): the same refusal is a look-again, not the end of the task.
TARGET_CHANGED_REPLAN = (
    "the screen changed and something else is at that place now. Look at this turn's screenshot and Elements "
    "list, find the control again and use its new number or position"
)
MAX_TARGET_CHANGES = 3  # refusals of that kind in a row before Drive stops
SCROLL_ENDS = "it already scrolled nothing twice, so the page ends there (or that area does not scroll). Go on"
USER_APPROVED = "(confirmed by user)"
DRIVE_APPROVED = "(Drive acts first)"
TAKEOVER = "you took control of the pointer"
FRONT_TAKEOVER = "user took over: another app came to the front while I was planning"
SECRET_WAIT_S = 2.0  # longer than server/dispatch.FOCUS_REPORT_LAG_S
FOCUS_WAIT_S = 1.0  # how long Return or Space waits for the client to name the focused field
PATH_TEXT = __import__("re").compile(r"[~/][^\n\r\t]{0,400}")
RETRY_SPENT = "no visible change after one retry"
ACTIVATE_WAIT_S = 2.0  # Drive: how long the brain waits for an app it brought forward to be frontmost
DRIVE_FORWARD_TURNS = 2  # Drive: times per task the brain brings the app forward itself instead of asking
DRIVE_FORWARD = (
    'I brought "{app}" to the front myself (Drive mode). Carry on with the task. Never ask the user to bring an '
    'app or window forward: write open "{app}" (or the app you need) and it comes to the front.'
)
# Fork (23 Dec 2026): "The app isn't showing a window. Please open it" ended a run after one step, though nobody was at the
# Mac and the planner can open windows itself. Such a line, a step on the screen handed to the user, is sent back; any other
# question ends the run at once, as before.
ACT_YOURSELF = (
    'Nobody is at the Mac to do that step, and you can do it yourself. Write open "<app>" for an app or window that does not show (it also '
    "brings back a minimised window or one on another desktop); open what is closed, scroll to what is out of view, and go on with the task. "
    "Only if it cannot be done that way, or it is the user's to decide, write the same line again."
)
MAX_ACT_YOURSELF = 3
# The whole line has to be these two shapes and nothing else: "<a window> does not show. Please open it." Looking for words
# anywhere in it sent real questions and finished work back too (two reviews, 23 Dec 2026).
_WINDOW = (
    r"(?:windows?|apps?|applications?|tabs?|pages?|forms?|launcher|browser|jendela\w*|aplikasi\w*|halaman\w*|formulir\w*"
    r"|janelas?|aplicativos?|p\u00e1ginas?|formul\u00e1rios?|abas?)"
)
_GONE = re.compile(
    rf"[^,:]{{0,40}}\b{_WINDOW} (?:(?:is|are)(?:n['\u2019]t| not)|n\u00e3o est\u00e1|tidak|belum) (?:visible|showing|shown|on (?:the )?screen|in front|vis\u00edvel|terlihat|tampil)"
    rf"(?: (?:on|in) (?:this|the) (?:desktop|screen))?"
    rf"|(?:there is|it shows|i see) no (?:\w+ ){{0,2}}windows?(?: visible| showing)?|[^,:]{{1,30}} is(?:n['\u2019]t| not) showing a window"
    rf"|(?:i can(?:['\u2019]t|not) see|n\u00e3o vejo) (?:\w+ ){{0,3}}{_WINDOW}", re.I)
_OPEN_IT = re.compile(
    r"(?:please|could you|can you|you need to|tolong|mohon|por favor|voc\u00ea pode),? "
    r"(?:open|reopen|show|restore|unhide|unminimi[sz]e|bring|switch to|buka(?:kan)?|tampilkan|abr[ae]|abrir|mostr[ae]r?) "
    rf"(?:it|(?:(?!you|me\b)[\w'\u2019]+ ){{0,3}}{_WINDOW})(?: (?:to the front|forward|first))?(?: or share its url)?", re.I)
# What the user decides, or does alone, a condition or a choice, and work that is finished. A line with one is never sent back.
_USERS_OWN = re.compile(
    r"\b(?:delet\w*|remov\w*|eras\w*|send|sent|sending|repl(?:y|ied)|post|publish|submit|accept|allow|install|sign(?:ature)?|pay\w*|buy\w*|order\w*|purchas\w*|transfer\w*|"
    r"password|passcode|(?:a|the|security|verification) code|pin|card|log ?in|sign ?in|if|sure|agree|confirm\w*|is it|which|who|should i|do you want|"
    r"done|finished|closed|hidden|no longer|any ?more|"
    r"hapus|kirim\w*|bayar|beli|sandi|masuk|yang mana|kalau|jika|yakin|setuju|selesai|lagi|sudah|"
    r"apag\w*|envi\w*|pag(?:ar|ue|amento)|senha|qual|quem|se|confirm\w*|pronto|mais|feito)\b", re.I)
_ASKS_FIRST = re.compile(
    r"\b(?:ask|check with|confirm with|wait for) me\b|\btell me (?:first|before)\b|\bbefore you\b|\b(?:ask|confirm) (?:first|before)\b|\bwait (?:for my|until i)\b"
    r"|\bmy (?:ok|okay|approval|permission|go[- ]?ahead|confirmation)\b|\btanya(?:kan)?\b|\bpergunt[ae]\b", re.I)


def hands_back_a_step(said: str, task: str) -> bool:
    """`said` hands the user a step on the screen that Drive can do itself, and nothing in it is the user's to decide."""
    if _USERS_OWN.search(said or "") or _ASKS_FIRST.search(task or ""):
        return False
    parts = [part.strip() for part in re.split(r"[.!?;]+(?:\s|$)|, (?=tolong|mohon|please)", said or "", flags=re.I) if part.strip()]
    # "I quit it, so its window is not visible" is finished work; "the right form" is a choice.
    if len(parts) != 2 or re.search(r"\b(?:so|and|because|since|e|jadi|dan|karena|porque)\b|^i (?!can|see no)", parts[0], re.I) or re.search(r"\bright\b", parts[1], re.I):
        return False
    return bool(_GONE.fullmatch(parts[0]) and _OPEN_IT.fullmatch(parts[1]))


# The only hard stop (it holds whatever the app's confirmation setting is): Freefall never types into a
# password or credential field. HARD_STOP_PROMPT is kept for old logs and callers; hard_stop no longer
# returns it (carlos/drive-10x: Drive answers the macOS prompts of its own task, see prompts.py).
HARD_STOP_PROMPT = "a macOS permission or authentication prompt: only Carlos answers it"
HARD_STOP_SECRET = "a password or credential field: Freefall never types credentials (use macOS AutoFill)"
HARD_STOP_TEXT = (
    "the task gives this text for a password, code or card field. Freefall never types credentials, into any field. "
    "Type it yourself, then tell me to continue"
)
# The Mac app looks at the real focus right before it types (capability `type.checked`) and posts nothing that would
# reach a password field: `password_field`, `password_field: <what>`. What the person is told.
_YOURS = "Type the password yourself, then tell me to continue"
PASSWORD_REFUSED = {
    "": f"a password field has the focus, so nothing was typed. {_YOURS}",
    "named": "the field with the focus is named as a password, code or card field, so nothing was typed. Fill it in yourself, "
    "then tell me to continue",
    "partly": f"the focus moved to a password field while I was typing, so the rest was not typed. {_YOURS}",
    "secure_input": "the app in front has secure keyboard entry on (a password field, or a setting of that app), so nothing "
    f"was typed. {_YOURS}, or switch that setting off",
    "other_app": "another app has secure keyboard entry on (perhaps an open password prompt), so nothing was typed. "
    "Close that prompt, then tell me to continue",
    "unchecked": "the page has a password field and it could not be told which field has the focus, so nothing was typed. "
    "Click the field the text is for, then tell me to continue",
}
SECRET_NAMED = "{field} is a password, code or card field, so nothing was typed. Fill it in yourself, then tell me to continue"
FOCUS_FIRST = (
    "the page has a password field and no field is known to have the focus, so nothing was typed. Press the field the "
    "text is for (press #N), then type. Never a password"
)
# Holds of a page's picture that rarely end by themselves: Drive gives up after PAGE_HOLD_S, not frames_held_max_s.
PAGE_HOLDS = ("web page could not be checked", "web page is too large")
PAGE_HOLD_S = 3.0  # the Mac app reports a hold after 2 s
PAGE_HELD = "this page may hold a password field that cannot be hidden, so its picture was not sent"


def password_refused(error: str | None) -> str | None:
    """What the client found when it refused to type (a key of PASSWORD_REFUSED), or None for any other answer."""
    code, _, what = (error or "").partition(":")
    return None if code != "password_field" else what.strip() if what.strip() in PASSWORD_REFUSED else ""


SYSTEM_PROMPT_APPS = frozenset(
    {"SecurityAgent", "UserNotificationCenter", "CoreServicesUIAgent", "coreautha", "loginwindow", "tccd", "universalAccessAuthWarn"}
)
_TYPING = frozenset({"type", "el_type", "paste"})
# What a field is called that takes a credential. The Mac app has the same list (TextTarget.swift). Closed: a wrong
# answer here only asks the person to type that field.
SECRET_FIELD = __import__("re").compile(
    r"pass(?:word|code|phrase)(?! ?hint)|passwort|mot de passe|\bsenha\b|kata ?sandi|contrase|^(?![\s\S]*\b(?:postal|zip)\b)[\s\S]*\bpin\b|one[- ]time"
    r"|\b(?:authentication|sms|log ?in|confirmation|access|6[- ]digit|two[- ]factor) code|verification code|security code|enter the code|kode verifikasi"
    r"|\b2fa\b|\botp\b|\bcvv2?\b|\bcvc\b|card number(?! of \w+s\b)|\bcard no\b|credit card|debit card|nomor kartu|\bapi key\b"
    r"|private key|seed phrase|recovery (?:key|phrase|code)",
    __import__("re").I,
)
# The same for a line that types: `type "my password is x"`. A message may speak of a confirmation code or a card.
SECRET_LINE = __import__("re").compile(
    r"pass(?:word|code|phrase)|kata ?sandi|contrase|\bpin\b|one[- ]time|verification code|security code|\b2fa\b|\botp\b"
    r"|\bcvv\b|\bcvc\b|card number|private key|seed phrase|recovery (?:key|phrase|code)",
    __import__("re").I,
)


def hard_stop(cmd, front: str | None, elements: list[dict]) -> str | None:
    """Why `cmd` must not run whatever the confirmation setting, or None. `elements`: what the line
    lands on and, for keys and typing, the focused field (as the client or the plan knows them)."""
    from .remote import SECURE_ROLES

    # carlos/drive-10x (Carlos, 22 Dec 2026): macOS permission, admin and authentication prompts are no
    # longer a stop; Drive may click Allow or Open System Settings like Skydive. A password box in one of
    # those prompts is still a credential field below. macOS may ignore synthetic input on some of them.
    for el in elements:
        if not el:
            continue
        if cmd.verb in _TYPING or (cmd.verb == "press" and cmd.args.get("keys") not in (["return"], ["tab"], ["escape"])):
            if el.get("role") in SECURE_ROLES or el.get("subrole") in SECURE_ROLES:
                return HARD_STOP_SECRET
            if cmd.verb in _TYPING and SECRET_FIELD.search(" ".join(str(el.get(k) or "") for k in ("title", "label", "placeholder", "description"))):
                return HARD_STOP_SECRET
    return None


# Drive: Return in a known field runs unless the field or its app is a send, pay, delete or sign-in context.
SEND_APPS = frozenset(
    {"messages", "mail", "slack", "whatsapp", "telegram", "discord", "microsoft teams", "teams", "signal", "outlook", "messenger", "wechat", "line"}
)
# carlos/drive-10x: Return sends, signs in and deletes in Drive; it still asks where it may pay or where
# the field is a password.
SEND_CONTEXT = __import__("re").compile(
    r"\b(pay|payment|purchase|buy|checkout|order|transfer|password|passcode|bayar|beli)\b",
    __import__("re").I,
)


def ordinary_return(field: dict | None, front: str | None) -> bool:
    """A known focused field where Return runs in Drive: anything but a payment or password field
    (carlos/drive-10x: sending from Mail or Messages runs too; SEND_APPS is kept for callers)."""
    if not field or not field.get("role"):
        return False
    if field.get("role") in ("AXSecureTextField",) or field.get("subrole") == "AXSecureTextField":
        return False
    text = " ".join(str(field.get(k) or "") for k in ("title", "label", "placeholder", "description", "dialog", "context"))
    return not SEND_CONTEXT.search(text)


def app_of(opened: str | None) -> str | None:
    """The app an `open` brought up: a folder or file path opens in Finder; a URL names no app."""
    if not opened:
        return None
    t = opened.strip()
    if t.lower().startswith("x-apple.systempreferences:") or t.lower().startswith("system settings >"):
        return "System Settings"  # fork: a Settings pane opens System Settings (settings_panes.py)
    if "://" in t or t.startswith(("mailto:", "tel:")):
        return None
    return "Finder" if t.startswith(("/", "~")) else t


def approved(reason: str) -> bool:
    """A line the gate asked about and that got a yes, from the user or from Drive (act_first.py)."""
    return USER_APPROVED in reason or DRIVE_APPROVED in reason


def no_change_hint(line: str, click: bool) -> str:
    return (NO_CHANGE_CLICK if click else NO_CHANGE).format(line=line)


def _distance(a: tuple[float, float], b: tuple[float, float]) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])


@dataclass
class TakeoverGuard:
    """`cursor()` returns the pointer in logical screen points. `settle()`
    after each of Freefall's own actions records where it left the pointer;
    `moved()` before the next one says whether someone else moved it."""

    cursor: Callable[[], tuple[float, float]]
    mode: str = "sensitive"
    expected: tuple[float, float] | None = None
    tripped: bool = False

    @property
    def limit(self) -> float:
        return LIMITS.get(self.mode, LIMITS["sensitive"])

    def _read(self) -> tuple[float, float] | None:
        try:
            x, y = self.cursor()
            return float(x), float(y)
        except Exception:
            return None

    def settle(self) -> None:
        self.expected = self._read()

    def moved(self) -> bool:
        if self.tripped:
            return True
        if self.expected is None:
            self.settle()
            return False
        now = self._read()
        if now is None:
            return False
        if _distance(self.expected, now) > self.limit:
            self.tripped = True
        return self.tripped


def _same(a: dict, b: dict, tolerance: float = 5.0) -> bool:
    if a.get("role") != b.get("role") or element_name(a) != element_name(b):
        return False
    ca = (a["x"] + a["w"] / 2, a["y"] + a["h"] / 2)
    cb = (b["x"] + b["w"] / 2, b["y"] + b["h"] / 2)
    return _distance(ca, cb) <= tolerance and abs(a["w"] - b["w"]) <= tolerance and abs(a["h"] - b["h"]) <= tolerance


def target_still_there(before: list[dict], now_hits: list[dict | None]) -> bool:
    """Each approved target (role, name, place) is still what the action
    lands on in the newest table. `now_hits` is, per target, the element the
    newest table has there (None when nothing). No targets known: True (the
    caller has nothing to compare; the gate already asked)."""
    if not before:
        return True
    if len(now_hits) != len(before):
        return False
    return all(h is not None and _same(b, h) for b, h in zip(before, now_hits))


def hit(elements: dict[int, dict], x: float, y: float) -> dict | None:
    hits = [
        (el["w"] * el["h"], n, el)
        for n, el in elements.items()
        if el["x"] <= x < el["x"] + el["w"] and el["y"] <= y < el["y"] + el["h"]
    ]
    return min(hits, key=lambda h: (h[0], h[1]))[2] if hits else None


@dataclass
class RetryBudget:
    """Lines (as written) that ran and changed nothing. The same line may run
    once more (one bounded retry); a third time it is refused."""

    no_change: dict[str, int] = field(default_factory=dict)

    def record_no_change(self, line: str) -> None:
        self.no_change[line] = self.no_change.get(line, 0) + 1

    def record_change(self, line: str) -> None:
        self.no_change.pop(line, None)

    def allows(self, line: str) -> bool:
        return self.no_change.get(line, 0) < 2


SECRET_BEFORE = (
    "a password control was used just before, and it is not known that an ordinary field has the focus. Freefall "
    "never types credentials. If this text is for another field, focus that field first, then type"
)


def enters_text(cmd) -> bool:
    """A line that types or pastes: not a shortcut, Return, Tab or an arrow."""
    if cmd.verb in _TYPING:
        return True
    if cmd.verb not in ("press", "hold"):
        return False
    keys = [str(k).lower() for k in cmd.args.get("keys") or [cmd.args.get("key")]]
    if {"cmd", "ctrl", "control"} & set(keys[:-1]):
        return keys[-1] == "v"
    return len(keys[-1]) == 1 or keys[-1] == "space"


# A control the app gives no usable name for (run 20261223-095330 placed three orders with a button whose text was only
# in its picture): it is never pressed before the planner writes what it says.
NAME_IT = (
    "{what} has no name in the Elements list, so it was not pressed. Read it in the picture and write what it says, "
    "for an icon what it does: {how}. Its colour or place is not enough"
)
NAME_REVIEW = (
    "{what} has no name in the Elements list and this page takes a payment or an order, so it was not pressed: here one "
    "that may be the last step has to stand in the task. Go on another way, or say what is left"
)
MAX_BARE = 2  # Drive: bare `press #N` lines refused in a row before one may run
_SENDS = __import__("re").compile(
    r"\b(?:send|enviar|kirim|envoyer|senden|invia|verzenden|reply|post|publish|submit|forward|share|trash|discard|transfer"
    r"|confirm|approve|uninstall)\b",
    __import__("re").I,
)


def acts_for_good(name: str, url: str | None = None) -> bool:
    """A control of this name sends, deletes, orders, signs in or the like: never pressed by number alone."""
    from .ui_test import by_hand

    return bool(name) and (bool(_SENDS.search(name)) or by_hand(name, url))


def label_missing(el: dict, refused: int) -> str | None:
    """Why `press #N` without a label must not run on this control, or None. `refused`: how many were
    refused in a row before it. A control without a name has no label to write. After MAX_BARE refusals the
    number alone will do for one press, except for a control that sends, deletes, orders, signs in and the like."""
    name = usable_name(el)
    if not name:
        return None  # NAME_IT asks for that
    if refused >= MAX_BARE and not any(acts_for_good(t, el.get("url")) for t in element_names(el)):
        return None
    return f"a press needs the control's name: press #N {quote(name[:60])} if that is the one you mean"
