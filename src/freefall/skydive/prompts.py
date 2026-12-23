"""Fork: macOS's own prompts (permission, "Open With", password) in Drive.

Run 20261223-065801 pressed "Don't Allow" on prompts another program had raised. A prompt is answered, Allow or
Don't Allow, only when it belongs to the job:

- who asks is read only from the sentences macOS writes, where the quoted name is the subject ("X" would like to
  ..., "X" wants to ..., Allow "X" to ...). Any other sentence says nothing, so it is nobody's prompt here;
- it is the app the job drives, or the task names it, as it is written, and no sentence that does has a word that
  excludes something ("Do nothing in Zoom"). In doubt the prompt is left. Or the task asks for a macOS, Mac, system or
  permission prompt to be answered, whoever raised it;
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
MAX_TRIES = 3  # refused lines at such a prompt in a row: it blocks the work, so the run stops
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
# A task that asks for a macOS prompt to be answered, whoever raised it.
_ASKS = re.compile(
    r"\b(?:allow|deny|accept|approve|decline|answer|grant|dismiss|izinkan|tolak|jawab"
    r"|(?:click|press|tap|choose|klik|tekan)\s+(?:[\w'\u2019\"]+\s+){1,4}?(?:on|in|at|di))\s+(?:(?:the|a|any|all|every|this|that)\s+)?"
    r"(?:(?:mac(?: ?os)?(?:['\u2019]s)?|system|permission|privacy|security)\s+)+(?:prompt|dialog|pop-?up)s?"
    r"(?=\s*(?:$|[.,;:!?)\n]|(?:and|then|when|if|that|so|to|dan|lalu)\b))",
    re.I,
)
# A sentence with one of these may exclude the app it names.
_NO = re.compile(
    r"\b(?:no|not|nothing|never|none|cannot|\w+n['\u2019]t|dont|without|except|but|avoid|skip|ignore|leave(?!\s+an?\b)|refuse|stop|closed?|quit|exit|hide"
    r"|away|off|out of|instead|rather|other than|jangan|tanpa|kecuali|bukan|tutup)\b",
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


def ours(text: str, task: str, own: list[str] | tuple = ()) -> bool:
    """May this task answer the prompt? `own`: the apps the job is driving."""
    from .task_apps import same

    name = asker(text)
    if name is None or _KEYCHAIN.search(text):
        return False
    if said := _sentences(name, task):
        return not any(map(_NO.search, said))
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
