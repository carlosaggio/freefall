"""Fork (carlos/drive-privacy-typing-uitest): a Send never fires twice.

After a line that sends (a click or press on a Send control, cmd+return, Return in a chat app) ran, or
may have run (the client could not tell), another Send in the same task is refused until the task has
typed text it had not typed before it: that is a new message. Everything else goes on, so the planner
can look for the message in Sent instead of pressing Send again.

One exception: a Send inside a sheet or dialog that the first Send opened ("Send without a subject?")
runs once, because it answers the first one rather than repeating it.
"""

from __future__ import annotations

import re

from ..commands import Command, element_name
from .guard import SEND_APPS

LOOK_BEFORE_SEND = (
    "text was just typed and could not be confirmed. Look at the message in the new screenshot first: the whole text "
    "once, at the right place. Put it right if it is not, then send"
)
SENT_ALREADY = (
    "a message was already sent (or may have been) in this task and nothing new was typed since. It is never sent "
    "twice. Look for it in Sent (or in the conversation) and write done, or say what you see"
)
SEND_NAMES = frozenset(
    {
        "send", "send now", "send message", "send email", "send e-mail", "send mail", "send reply", "send anyway",
        "enviar", "enviar agora", "enviar mensagem", "enviar mensaje", "enviar e-mail",
        "kirim", "kirim pesan", "kirim email",
        "envoyer", "senden", "invia", "verzenden",
    }
)  # fmt: skip
MAIL_TASK = re.compile(
    r"\b(send|sends|sending|e-?mails?|mail|messages?|reply|dm|kirim|pesan|enviar|envie|mensagem|mensaje|envoyer|senden)\b",
    re.I,
)
# Client errors that say nothing was posted; after any other error the Send may have gone out.
NOT_POSTED = frozenset(
    {
        "stale_target", "hidden_window", "off_target_window", "no_target_app", "open_not_found", "element_disabled",
        "ax_focus_failed", "no_frame_mapping", "off_target_app", "bad_command", "dry_run_only", "denied", "held",
        "no element table", "guide_mode", "mode_unavailable",
    }
)  # fmt: skip


def send_name(name: str | None) -> bool:
    """An element name that is a Send control: `Send`, `Send \u202a(\u2318Enter)\u202c`, `Kirim`."""
    text = re.sub(r"[\u200b-\u200f\u202a-\u202e\u2066-\u2069]", "", name or "")
    text = re.sub(r"\(.*?\)|[\u2318\u2303\u21e7\u23ce\u21a9].*$", "", text)
    return re.sub(r"\s+", " ", text).strip(" .\u2026").lower() in SEND_NAMES


def _in_sheet(el: dict | None) -> bool:
    return bool(el) and el.get("layer") in ("sheet", "dialog")


class SendOnce:
    def __init__(self) -> None:
        self.typed: set[str] = set()
        self.sent = False
        self.new_text = False
        self.first_in_sheet = False
        self.answered = False  # the one follow-up dialog's Send ran

    def is_send(self, cmd: Command, el: dict | None, app: str | None, task: str) -> bool:
        if cmd.verb in ("click", "double", "el_press"):
            return bool(el) and send_name(element_name(el))
        if cmd.verb != "press":
            return False
        keys = {str(k).lower() for k in cmd.args.get("keys", [])}
        front = (app or "").strip().lower()
        if "return" in keys or "enter" in keys:
            if keys & {"cmd", "ctrl", "control"}:
                return front in SEND_APPS or bool(MAIL_TASK.search(task or ""))
            return front in SEND_APPS and front not in ("mail", "outlook") and len(keys) == 1
        return front == "mail" and keys == {"cmd", "shift", "d"}

    def refuses(self, el: dict | None) -> str | None:
        """Why this Send must not run, or None. Call only for a line `is_send` names."""
        if not self.sent or self.new_text:
            return None
        if _in_sheet(el) and not self.first_in_sheet and not self.answered:
            return None
        return SENT_ALREADY

    def ran(self, el: dict | None, error: str | None) -> None:
        """A Send went to the client: count it unless the client says it posted nothing."""
        if error and error.split(":")[0].strip() in NOT_POSTED:
            return
        if self.sent and not self.new_text:
            self.answered = True
        else:
            self.first_in_sheet, self.answered = _in_sheet(el), False
        self.sent, self.new_text = True, False

    def typed_text(self, text: str) -> None:
        text = " ".join((text or "").split())
        if not text:
            return
        if self.sent and text not in self.typed:
            self.new_text = True
        self.typed.add(text)
