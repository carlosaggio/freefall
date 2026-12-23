"""Fork: macOS's own prompts (permission, "Open With", password) in Drive.

Run 20261223-065801 pressed "Don't Allow" on prompts another program had raised. A prompt is answered, Allow or
Don't Allow, only when it belongs to the job:

- who asks is read only from the sentences macOS writes, where the quoted name is the subject ("X" would like to
  ..., "X" wants to ..., Allow "X" to ...). Any other sentence says nothing, so it is nobody's prompt here;
- it is the app the job drives, or the task names it, as it is written, and no sentence that does has a word that
  excludes something ("Do nothing in Zoom"). In doubt the prompt is left. Or the task asks for a macOS, Mac, system or
  permission prompt to be answered, whoever raised it;
- a keychain prompt is never answered;
- a password box is never answered either, but a task that says to cancel one may click its Cancel (`cancels`).

Whose it is, the Mac app reads right before a line would answer it (capability `prompts.checked`) and refuses with
`system_prompt: <its text>`; when it is the job's and the planner has seen it, the line goes out again with that
text, and counts for that prompt only.
"""

from __future__ import annotations

import re

from .guard import app_of
from .scope import _AFTER, _PAGE_NAMES, named_app

CODE, OPENED, COVERS = "system_prompt", "prompt_opened", "prompt_covers"
MAX_TRIES = 3  # refused lines at such a prompt in a row: it blocks the work, so the run stops
WAITING = "a macOS prompt from {who} is waiting for you"
LEFT = "A macOS prompt from {who} was left for you."
TOLD = (
    "a macOS prompt from {who} is on the screen and has nothing to do with this task. Never press its buttons or keys "
    "for it, neither Allow nor Don't Allow. Go on with the task around it; press a control that is partly under it by its "
    'number (press #N "its name"): that uses the part that shows'
)
COVERED = (
    "the macOS prompt from {who} covers all of that control, so it was not pressed. Scroll it into view, or go on with the "
    "rest. Answer the prompt first only if it is about this task"
)
COVERS_IT = "the macOS prompt from {who} covers what this task has to press. Answer it, then try again"
LOOK = "a macOS prompt opened while this line ran, so the rest of it was not sent. Look at the screen first"
CANCEL_IT = (
    "this task asks for the macOS password box from {who} to be cancelled: send `press escape`, not a click by position. "
    "Never press OK on it and never type into it. If it comes back after it was cancelled, stop and say so"
)
CANCEL_ONLY = "a macOS password box is only ever cancelled: press escape, and send it nothing else"
NOT_NAMED = "this test does not open {app}: the task does not name it. Stay in the app the test runs in"

# The sentences macOS writes, from the start of the text.
_QUOTED = r"[\"\u201c\u201e\u00ab](?P<{}>[^\"\u201c\u201d\u201e\u00ab\u00bb]{{1,80}})[\"\u201c\u201d\u00bb]"
_ASKER = re.compile(
    rf"\s*(?:{_QUOTED.format('a')}\s+(?:would like\b|wants\b|is trying to\b|is requesting\b|is an app downloaded from the internet\b)"
    rf"|(?:Do you want to )?allow\s+{_QUOTED.format('b')}\s+to\b)",
    re.I,
)
_KEYCHAIN = re.compile(r"keychain|confidential information|rantai kunci", re.I)
# A task that asks for a macOS prompt to be answered, whoever raised it.
_ASKS = re.compile(
    r"\b(?:allow|deny|accept|approve|decline|answer|grant|dismiss|izinkan|tolak|jawab"
    r"|(?:click|press|tap|choose|klik|tekan)\s+(?:[\w'\u2019\"]+\s+){1,4}?(?:on|in|at|di))\s+(?:(?:the|a|any|all|every|this|that)\s+)?"
    r"(?:(?:mac(?: ?os)?(?:['\u2019]s)?|system|permission)\s+)+(?:prompt|dialog|pop-?up)s?"
    r"(?=\s*(?:$|[.,;:!?)\n]|(?:and|then|when|if|that|so|to|dan|lalu)\b))",
    re.I,
)
# macOS asks for the user's password. A keychain question is none of these: it has an Allow button.
_PASSWORD_BOX = re.compile(r"\bneeds to authenticate\b|\benter (?:the|your|an administrator['\u2019]s) (?:\w+ )?(?:password|name and password)\b", re.I)
_LOCKED = re.compile(r"\s*([^.\n]{1,60}?) needs to authenticate\b", re.I)
_BOX = r"(?:prompt|dialog|box|pop-?up|window|request|sheet)(?:s|es)?"
_PBOX = (
    rf"(?:(?:password|authenticat\w+|system|mac(?: ?os)?(?:['\u2019]s)?)\s+(?:\w+\s+)?{_BOX}|(?:kotak|dialog|jendela|box)\s+(?:kata sandi|sandi|password))\b"
)
_ABOUT_A_BOX = re.compile(rf"\b{_PBOX}|\bneeds to authenticate\b", re.I)
# "cancel the password box", "click Cancel on the password box", and right after a sentence about the box "click its Cancel button". The
# order has to open its clause: "ask me before you cancel ..." and "find out how to cancel ..." are no orders.
_LEAD = r"\s*(?:[-*\u2022]\s+)?(?:(?:please|kindly|ok|okay|now|first|next|also|and|then|tolong|mohon|silakan|lalu|dan)\b,?\s+)*"
_WHEN = r"(?P<when>(?:if|when|whenever|once|kalau|jika|bila|ketika)\b[^,]*,\s*)?"
_CLICK = r"(?:click|press|tap|hit|choose|klik|tekan)\s+(?:on\s+)?"
_NAMED = r"[\"\u201c]?(?:cancel|batal(?:kan)?|escape|esc)[\"\u201d]?(?:\s+(?:button|key|once|sekali))*"
_ITEMS = r"(?:(?:the|a|an|any|all|every|this|that|macos|mac|chrome|google)\s+){0,4}"
_ORDER = re.compile(
    rf"{_LEAD}{_WHEN}{_LEAD}(?:(?P<box>(?:cancel|dismiss|close|batalkan|tutup)\s+{_ITEMS}{_PBOX}|{_CLICK}(?:the\s+)?{_NAMED}\s+(?:on|in|at|of|di|pada)\s+{_ITEMS}{_PBOX})"
    rf"|(?P<its>(?:cancel|dismiss|close)\s+it\b|{_CLICK}(?:its|the)\s+{_NAMED}))(?P<rest>[^,]*)",
    re.I,
)
_TURNS = re.compile(r",\s*(?:just|but|only|instead|then|and then)\b", re.I)  # after one of these a "not" no longer counts
_NOT = (
    r"\b(?:not|nothing|none|never|cannot|\w+n['\u2019]t|dont|avoid|skip|ignore|except|refuse|deny|forget about|instead of|rather than|other than|jangan|kecuali|bukan"
    r"|(?:stay|keep) (?:off|out of|away from))\b(?! (?:quit|close|exit|stop|leave|hide)\b)|(?<!with )\bno\b"
)
_NO = re.compile(_NOT, re.I)
_NO_BOX = re.compile(rf"{_NOT}|\b(?:tidak|tak|dilarang|tanpa|hindari|forbidden|without|unless|until|after|before|later|ask|my|(?:if|when|once) (?:i|we|he|she|they|saya|aku))\b", re.I)
_LEAVE_IT = re.compile(
    rf"\b(?:leave|ignore|skip|biarkan|abaikan)\b.*?\b{_PBOX}|\b{_PBOX}.*?\b(?:alone|untouched)\b"
    rf"|(?:{_NO_BOX.pattern}).*?\b(?:cancel|batal(?:kan)?|dismiss|close|tutup|touch|answer|escape)\b.*?\b{_PBOX}",
    re.I,
)
_FROM = re.compile(rf"\b{_PBOX}\s+(?:from|by|for|of|dari)\s+([^,]+)", re.I)
# What rules out the app at \0: a negative before its name in the clause, quitting it, or "stays closed" right after it.
_RULED_OUT = re.compile(
    rf"(?:{_NOT})[^\0]*\0|\b(?:without|tanpa)(?: \w+ing)?(?: the)? \0"
    r"|(?<!not )(?<!n't )(?<!never )\b(?:quit|close|exit|stop|hide|tutup)(?: the| using)? \0(?=\s*(?:$|(?:app|first|before|now|please|if|when)\b))"
    r"|(?<!if )\0 (?:app )?(?:(?:must|should|shall|may|can|will|has to|is to|needs to) (?:not|never)\b"
    r"|(?:(?:must|should|shall|will|has to|is to|needs to) )?(?:(?:stays?|remains?|be|is|kept) )?(?:shut|closed|off|alone|untouched)\b)",
    re.I,
)
_DONT_ALLOW = re.compile(
    r"\b(?:click|press|tap|choose|klik|tekan)\W+(?:on\W+)?don['\u2019]?t allow\b", re.I
)  # a button
_ADDRESSES = re.compile(r"\b\w+://\S+")
_QUOTES = re.compile(r"[\"\u201c]([^\"\u201c\u201d]*)[\"\u201d]")
# A UI test may open one of these before it has seen its first page.
BROWSERS = (
    "Safari", "Safari Technology Preview", "Google Chrome", "Google Chrome Beta", "Google Chrome Canary", "Chromium", "Microsoft Edge",
    "Brave Browser", "Firefox", "Arc", "Dia", "Vivaldi", "Opera", "Orion", "Zen", "ChatGPT Atlas", "Comet",
)  # fmt: skip


def text_of(error: str | None) -> str | None:
    """The prompt a refused line would have answered: its text, "" when it could not be read, None for no prompt."""
    code, _, text = (error or "").partition(":")
    return text.strip() if code in (CODE, OPENED, COVERS) else None


def asker(text: str) -> str | None:
    """The program that asks, or None when the text is not one of macOS's own sentences."""
    m = _ASKER.match(text)
    return " ".join("".join(c for c in m["a"] or m["b"] if c.isprintable()).split())[:60] or None if m else None


def who(text: str) -> str:
    name = asker(text)
    if name is None and (m := _LOCKED.match(text)):  # only for the wording: it makes the prompt nobody's
        name = " ".join("".join(c for c in m[1] if c.isprintable() and c != '"').split())
    return f'"{name}"' if name else "an unknown program"


def _short(app: str) -> str:
    return app.removeprefix("Google ").removeprefix("Microsoft ")


def names(app: str, task: str) -> bool:
    """The task names this app, with or without its maker, in any capitals."""
    app = app.removesuffix(".app")
    if app.casefold() in _PAGE_NAMES:  # "the Home page" is no app
        return named_app(task, [app]) is not None
    return any(re.search(rf"(?<!\w){re.escape(n)}(?!\w)", task, re.I) for n in {app, _short(app)})


def _sentences(app: str, task: str) -> list[str]:
    """The task's sentences that name this app as it is written: not in a message, an address or a page's name."""
    task = _DONT_ALLOW.sub(" ", _QUOTES.sub(lambda m: f" {m[1]} " if m[1] in (app, _short(app)) else " ", task))
    if app.casefold() in _PAGE_NAMES and named_app(task, [app]) is None:
        return []
    name = "|".join(map(re.escape, {app, _short(app)}))
    return [
        s
        for s in re.split(r"[.;!?](?=\s|$)|\n", task)
        if re.search(rf"(?<![\w./@:-])(?:{name})(?![/@]|\.\w)(?i:{_AFTER})", s)
    ]


def _ruled_out(app: str, sentence: str) -> bool:
    """A clause of the sentence rules this app out. A bare name goes with the clause before it ("never touch Mail and Zoom")."""
    name = "|".join(map(re.escape, sorted({app, _short(app)}, key=len, reverse=True)))
    no = False
    for clause in re.split(r"[,;:]|\b(?:but|and|then|or|tapi|dan|lalu|atau)\b", sentence, flags=re.I):
        said = re.sub(rf"(?<!\w)(?:{name})(?!\w)", "\0", clause).strip()
        if _RULED_OUT.search(said) or (no and said == "\0"):
            return True
        no = bool(_NO.search(said)) or (no and len(said.split()) < 3)
    return False


def cancels(text: str, task: str) -> bool:
    """The prompt asks for the user's password and a sentence of the task plainly orders it cancelled. Any doubt is a no: the
    box then stays, and the result says so. Words in quotes are somebody's text, not an order."""
    if not _PASSWORD_BOX.search(text) or _KEYCHAIN.search(text):
        return False
    task = _QUOTES.sub(lambda m: m[0] if re.fullmatch(_NAMED, m[0], re.I) else " ", task)
    # A line that breaks off after a "not" goes on in the next one.
    task = re.sub(r"(?m)^([^\n]*[^\s.;:!?])[ \t]*\n(?=[ \t]*\w)(?![ \t]*\d+[.)])", lambda m: f"{m[1]} " if _NO_BOX.search(m[1]) else m[0], task)
    program = (m[1].strip() if (m := _LOCKED.match(text)) else asker(text) or "").strip()
    ordered = about = banned = listed = False  # banned: under "never do any of these:", up to an empty line after its list
    for part in re.split(r"(?<=[.;!?])(?=\s|$)|(?=\n)", task):
        if re.fullmatch(r"\n[ \t]*", part):
            banned = banned and not listed
            continue
        listed = listed or bool(part.strip())
        for clause in _TURNS.split(part):
            m = _ORDER.match(clause)
            if _LEAVE_IT.search(clause) or (banned and m):
                return False
            if m is None or part.rstrip().endswith("?") or _NO_BOX.search(m["rest"]):
                continue
            if m["its"] and not (about or _ABOUT_A_BOX.search(m["when"] or "")):
                continue
            whose = _FROM.search(clause)
            if whose and program and not names(program, whose[1]):
                continue
            ordered = True
        if part.rstrip().endswith(":") and _NO_BOX.search(part):
            banned, listed = True, False
        if part.strip():
            about = bool(_ABOUT_A_BOX.search(part))
    return ordered


def cancel_only(cmd, label: str | None) -> bool:
    """May this line go to a password box the task cancels? Escape, or a control read as Cancel. Never a click by
    position: what lies under it is not known, and OK is beside Cancel."""
    if cmd.verb == "press" and [k.casefold() for k in cmd.args.get("keys") or []] in (["escape"], ["esc"]):
        return True
    return cmd.verb == "el_press" and (label or "").strip().casefold() in ("cancel", "batal", "batalkan")


def ours(text: str, task: str, own: list[str] | tuple = ()) -> bool:
    """May this task answer the prompt? `own`: the apps the job is driving."""
    from .task_apps import same

    name = asker(text)
    if name is None or _KEYCHAIN.search(text):
        return False
    if said := _sentences(name, task):
        return not any(_ruled_out(name, s) for s in said)
    if any(n and same(n, name) for n in own) and not names(name, _ADDRESSES.sub(" ", task)):
        return True
    return any(_ASKS.search(s) and not _NO.search(s) for s in re.split(r"[.;!?\n]", _DONT_ALLOW.sub("click it", task)))


def opens_unnamed(cmd, task: str, own: list[str], started: bool = True) -> str | None:
    """The app this `open` brings up when a UI test's task does not name it and the test does not run in it.
    `started`: the test has seen its first page. Until then any browser may be opened."""
    from .task_apps import same

    text = str(cmd.args.get("text") or "") if cmd.verb == "open" else ""
    app = app_of(text)
    if app is None or text in task or names(app, task) or any(same(n, app) for n in own):
        return None
    if not started and any(same(b, app) or same(_short(b), app) for b in BROWSERS):
        return None
    return app
