"""Fork: macOS's own prompts (permission, "Open With", password) in Drive.

Run 20261223-065801 pressed "Don't Allow" on prompts another program had raised. A prompt is answered, Allow or
Don't Allow, only when it belongs to the job: the app that asks is named in the task, or the task's own words ask
for the prompt. Whose it is, the Mac app reads right before a line would answer it (capability `prompts.checked`)
and refuses with `system_prompt: <its text>`; when it is the job's, the line goes out again with that text, and
counts for that prompt only.
"""

from __future__ import annotations

import re

from .guard import app_of
from .scope import _PAGE_NAMES, named_app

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

_NAME = re.compile(r"[\"\u201c\u201d\u201e\u00ab\u300c](.{1,80}?)[\"\u201c\u201d\u00bb\u300d]")
_ASKS = re.compile(
    r"\b(?:allow|deny|accept|approve|decline|answer|grant|dismiss|click|press|izinkan|tolak|jawab)\b(?P<what>(?:\W+\w+){0,6}?)"
    r"\W+(?:prompts?|dialogs?|permissions?|access|izin)\b(?P<whose>\W+(?:for|from|by|of|to|untuk|dari)\b)?",
    re.I,
)
_THE_BUTTON = re.compile(
    r"\W*(?:please\W+)?(?:click|press|tap|klik|tekan)\W+(?:on\W+)?(?:don['\u2019]?t\W+)?allow\W*", re.I
)  # the whole task
_NEVER = re.compile(r"\b(?:never|not|don['\u2019]?t|without|jangan|tanpa)\W+(?:\w+\W+)?$", re.I)
_PLAIN = frozenset(
    "the a an any this that all every macos mac os system permission permissions access on in its and or don t allow deny not".split()
)


def _words(text: str) -> list[str]:
    return re.findall(r"\w+", text.casefold())


def text_of(error: str | None) -> str | None:
    """The prompt a refused line would have answered: its text, "" when it could not be read, None for no prompt."""
    code, _, text = (error or "").partition(":")
    return text.strip() if code in (CODE, OPENED) else None


def asker(text: str) -> str | None:
    """The program that asks: the first quoted name of a prompt."""
    m = _NAME.search(text)
    return " ".join("".join(c for c in m[1] if c.isprintable()).split())[:60] or None if m else None


def who(text: str) -> str:
    name = asker(text)
    return f'"{name}"' if name else "an unknown program"


def names(app: str, task: str) -> bool:
    """The task names this app, with or without its maker."""
    app = app.removesuffix(".app")
    if app.casefold() in _PAGE_NAMES:  # "the Home page" is no app
        return named_app(task, [app]) is not None
    short = app.removeprefix("Google ").removeprefix("Microsoft ")
    return any(re.search(rf"(?<!\w){re.escape(n)}(?!\w)", task, re.I) for n in {app, short})


def ours(text: str, task: str) -> bool:
    """May this task answer the prompt? Never when it does not say who asks."""
    name = asker(text)
    if name is None:
        return False
    if names(name, task):
        return True
    if _THE_BUTTON.fullmatch(task):
        return True
    said = set(_words(text))
    for m in _ASKS.finditer(task):
        if m["whose"] or _NEVER.search(task[: m.start()]):
            continue  # it is about another program's, or forbids it
        if set(_words(m["what"])) - _PLAIN <= said:
            return True
    return False


def opens_unnamed(cmd, task: str, own: list[str]) -> str | None:
    """The app this `open` brings up when a UI test's task does not name it and the test does not run in it."""
    from .task_apps import same

    text = str(cmd.args.get("text") or "") if cmd.verb == "open" else ""
    app = app_of(text)
    if app is None or text in task or names(app, task) or any(same(n, app) for n in own):
        return None
    return app
