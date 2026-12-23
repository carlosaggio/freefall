"""Fork: macOS's own prompts (permission, "Open With", password) in Drive.

Run 20261223-065801 pressed "Don't Allow" on prompts another program had raised. A prompt is answered, Allow or
Don't Allow, only when it belongs to the job:

- who asks is read only from the sentences macOS writes, where the quoted name is the subject ("X" would like to
  ..., "X" wants to ..., Allow "X" to ...). Any other sentence says nothing, so it is nobody's prompt here;
- the task uses that app: it says so ("open Zoom", "in Zoom", "with Zoom", "the prompt from Zoom"), whole and in the
  same capitals, or it is the app the job is driving and the task does not speak of it otherwise. Any other mention
  ("leave Zoom alone", "close Zoom") is no use. Or the task asks in so many words for a macOS (Mac) prompt. "System
  prompt" and "system alert" are ordinary words of a page;
- a keychain prompt is never answered.

Whose it is, the Mac app reads right before a line would answer it (capability `prompts.checked`) and refuses with
`system_prompt: <its text>`; when it is the job's and the planner has seen it, the line goes out again with that
text, and counts for that prompt only.
"""

from __future__ import annotations

import re

from .guard import app_of
from .scope import _AFTER, _PAGE_NAMES, named_app

CODE, OPENED = "system_prompt", "prompt_opened"
MAX_TRIES = 2  # refused lines at such a prompt in a row before the run stops
WAITING = "a macOS prompt from {who} is waiting for you"
LEFT = "A macOS prompt from {who} was left for you."
TOLD = (
    "a macOS prompt from {who} is on the screen and has nothing to do with this task. Never press its buttons or keys "
    "for it, neither Allow nor Don't Allow. Go on with the task around it"
)
LOOK = "a macOS prompt opened while this line ran, so the rest of it was not sent. Look at the screen first"
NOT_NAMED = "this test does not open {app}: the task does not name it. Stay in the app the test runs in"

# The sentences macOS writes, from the start of the text.
_QUOTED = r"[\"\u201c\u201e\u00ab](?P<{}>[^\"\u201c\u201d\u201e\u00ab\u00bb]{{1,80}})[\"\u201c\u201d\u00bb]"
_ASKER = re.compile(
    rf"\s*(?:{_QUOTED.format('a')}\s+(?:would like\b|wants\b|is trying to\b|is requesting\b|is an app downloaded from the internet\b)"
    rf"|(?:Do you want to )?allow\s+{_QUOTED.format('b')}\s+to\b)",
    re.I,
)
_KEYCHAIN = re.compile(r"keychain|confidential information|rantai kunci", re.I)
# A task that asks for a macOS prompt, whoever raised it.
_ASKS = re.compile(
    r"\b(?:allow|deny|accept|approve|decline|answer|grant|dismiss|click|press|izinkan|tolak|jawab)\b[^.;!?\n]*?"
    r"\bmac(?: ?os|book)?(?:['\u2019]s)?\s+(?:(?:system|permission|privacy|security)\s+){0,2}(?:prompt|dialog|alert)s?"
    + _AFTER
    + r"(?!\s+(?:box|area|text|editor|input|settings?)\b)"
    r"(?P<whose>\s+(?:for|from|by|of|untuk|dari)\b)?",
    re.I,
)
# The words right before the name of an app the task uses, and what may follow after "with".
_USES = re.compile(
    r"\b(?:(?:re)?open(?:ing)?|launch|start|run|use|using|join|via|through|into|inside|in|on|within|switch to|go to|buka|jalankan|pakai|gunakan|lewat|di)\s+"
    r"(?:(?:the|my|a|an|app|aplikasi|google|microsoft)\s+){0,2}$"
    r"|\b(?:prompt|dialog|alert|request|access)s?\s+(?:for|from|by|of|to|untuk|dari)\s+(?:the\s+)?$",
    re.I,
)
_WITH = re.compile(r"\b(?:with|and|dengan)\s+(?:the\s+)?$", re.I)
_NAMED_CALL = re.compile(r"\b(?:join|start|open|answer|take|enter|use)\s+(?:the|my|a|an)\s+$", re.I)
_CLOSED = re.compile(r"\s*(?:is|was|must|should|stays?|open|closed|off|hidden|running|quit|minimi[sz]ed)\b", re.I)
_CALL = re.compile(r"\s+(?:app|call|meeting|chat|prompt|dialog|window)\b", re.I)
_NOT = r"\b(?:never|not|cannot|\w+n['\u2019]t|dont|without|except|avoid|instead of|rather than|other than|jangan|tanpa|kecuali|bukan{})\b"
_NO_APP = re.compile(_NOT.format("") + r"(?!\s+(?:quit|close|leave|exit|hide)\b)", re.I)
_NO_PROMPT = re.compile(_NOT.format("|no|ignore|skip|leave|leaving"), re.I)
_BUTTON = re.compile(
    r"\b(?:click|press|tap|choose|klik|tekan)\W+(?:on\W+)?don['\u2019]?t allow\b", re.I
)  # no prohibition
_CLAUSE = re.compile(
    r"[.;!?\n]+(?=\s|$)|,?\s+but\s+|,\s*(?=(?:use|open|launch|start|in|test|join|pakai|gunakan|buka)\b)", re.I
)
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
    return text.strip() if code in (CODE, OPENED) else None


def asker(text: str) -> str | None:
    """The program that asks, or None when the text is not one of macOS's own sentences."""
    m = _ASKER.match(text)
    return " ".join("".join(c for c in m["a"] or m["b"] if c.isprintable()).split())[:60] or None if m else None


def who(text: str) -> str:
    name = asker(text)
    return f'"{name}"' if name else "an unknown program"


def _short(app: str) -> str:
    return app.removeprefix("Google ").removeprefix("Microsoft ")


def _excluded(no: re.Pattern, task: str, at: int) -> bool:
    """The clause before `at` says not to."""
    start = max((m.end() for m in _CLAUSE.finditer(task, 0, at)), default=0)
    return no.search(_BUTTON.sub(" ", task[start:at])) is not None


def names(app: str, task: str) -> bool:
    """The task names this app, with or without its maker, in any capitals."""
    app = app.removesuffix(".app")
    if app.casefold() in _PAGE_NAMES:  # "the Home page" is no app
        return named_app(task, [app]) is not None
    return any(re.search(rf"(?<!\w){re.escape(n)}(?!\w)", task, re.I) for n in {app, _short(app)})


def works_with(app: str, task: str) -> bool:
    """The task says it uses this app, by its name as it is written: not in a message, an address or a page's name,
    and nowhere to stay away from it."""
    task = _QUOTES.sub(lambda m: f" {m[1]} " if m[1] in (app, _short(app)) else " ", task)
    if app.casefold() in _PAGE_NAMES and named_app(task, [app]) is None:
        return False
    found = [
        m
        for n in sorted({app, _short(app)}, key=len, reverse=True)
        for m in re.finditer(rf"(?<![\w./@:-]){re.escape(n)}(?![/@]|\.\w)(?i:{_AFTER})", task)
    ]

    def used(m) -> bool:
        before, after = task[: m.start()], task[m.end() :]
        if _CLOSED.match(after):
            return False
        return bool(
            _USES.search(before)
            or _WITH.search(before)
            and _clause_verb(before)
            or _NAMED_CALL.search(before)
            and _CALL.match(after)
        )

    return any(map(used, found)) and not any(_excluded(_NO_APP, task, m.start()) for m in found)


def _clause_verb(before: str) -> bool:
    """ "start a call with Zoom", "open Mail and Zoom": the clause opens, starts, joins or uses something."""
    clause = before[max((m.end() for m in _CLAUSE.finditer(before)), default=0) :]
    return (
        re.search(r"\b(?:open|launch|start|join|use|call|work|send|record|buka|pakai|gunakan)\b", clause, re.I)
        is not None
    )


def ours(text: str, task: str, own: list[str] | tuple = ()) -> bool:
    """May this task answer the prompt? `own`: the apps the job is driving."""
    from .task_apps import same

    name = asker(text)
    if name is None or _KEYCHAIN.search(text):
        return False
    if works_with(name, task) or (any(n and same(n, name) for n in own) and not names(name, _ADDRESSES.sub(" ", task))):
        return True
    # A prompt "from Zoom" is Zoom's only.
    return any(not m["whose"] and not _excluded(_NO_PROMPT, task, m.end()) for m in _ASKS.finditer(task))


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
