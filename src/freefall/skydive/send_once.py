"""Fork (carlos/drive-privacy-typing-uitest): a Send never fires twice.

After a line that sends (a click, press, Return or Space on a Send control, cmd+return, Return in a chat
app) ran, or may have run (the client could not tell), another Send in the same task is refused until the
task has written a new message:

- text it had not typed before, in a field that is no search or address field. The same text with other
  spaces, capitals or punctuation is the same text, and so is text that came back unconfirmed;
- or the same text to someone else: another conversation was chosen since.

When the first Send may not have worked (the client could not tell), the new text must also be in a new
message: Compose, Reply, cmd+n or another conversation. Everything else goes on, so the planner can look
for the message in Sent instead of pressing Send again.

One exception: a Send inside a sheet or dialog that the first Send opened ("Send without a subject?")
runs once, because it answers the first one rather than repeating it.
"""

from __future__ import annotations

import re
from difflib import SequenceMatcher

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


# cmd+return runs a cell or a query in these tasks; everywhere else it sends.
RUN_TASK = re.compile(r"\b(run|runs|running|execute|cells?|notebook|query|queries|sql|jupyter|colab|script|jalankan)\b", re.I)
SEARCHES = re.compile(
    r"\b(?:search|find|filter|cari|pencarian|buscar|pesquisar|suche\w*|rechercher|cerca|zoek\w*)\b"
    r"|^address and search bar$|^smart search field$|^address bar$",
    re.I,
)
OPERATOR = re.compile(r"^\s*(?:in|is|has|label|from|to|subject|before|after|filename)\s*:\s*\S", re.I)
NEW_MESSAGE = re.compile(
    r"^(?:compose|new (?:message|mail|e-?mail|chat|conversation)|reply(?: all)?|forward|write(?: message)?|tulis|balas"
    r"|balas semua|teruskan|pesan baru|chat baru|escrever|responder(?: a todos)?|encaminhar|nova mensagem|redactar)\b",
    re.I,
)
FIELD_ROLES = frozenset({"AXTextField", "AXTextArea", "AXComboBox", "AXSearchField"})
_PERSON_ROLES = frozenset({"AXRow", "AXCell", "AXStaticText", "AXLink", "AXButton", "AXGroup", "AXRadioButton"})
_CHAT_APPS = SEND_APPS - {"mail", "outlook"}
_UNCONFIRMED = ("type_unverified", "type_joined")


def is_chat(app: str | None) -> bool:
    return (app or "").replace("\u200e", "").strip().lower() in _CHAT_APPS


def is_search(field: dict | None) -> bool:
    """A search box or the browser's address bar: Return there looks something up."""
    if not field:
        return False
    return field.get("role") == "AXSearchField" or (
        field.get("role") in FIELD_ROLES and bool(SEARCHES.search(element_name(field)))
    )


def _letters(text: str) -> str:
    return "".join(c for c in (text or "").casefold() if c.isalnum())


def _same_text(a: str, b: str) -> bool:
    """`a` and `b` (letters and digits only) are one text, perhaps typed again with a small change."""
    if a == b:
        return True
    if min(len(a), len(b)) >= 8 and (a in b or b in a):
        return True
    if [c for c in a if c.isdigit()] != [c for c in b if c.isdigit()]:
        return False
    return SequenceMatcher(None, a, b, autojunk=False).ratio() >= 0.85


def _same_person(a: str, b: str) -> bool:
    x, y = (set(re.findall(r"\w+", s.casefold())) for s in (a, b))
    return bool(x and y) and (x <= y or y <= x)


def _in_sheet(el: dict | None) -> bool:
    return bool(el) and el.get("layer") in ("sheet", "dialog")


def _keys(cmd: Command) -> set[str]:
    return {str(k).lower() for k in cmd.args.get("keys", [])}


class SendOnce:
    def __init__(self) -> None:
        self.typed: list[str] = []  # letters of every text typed into an ordinary field, confirmed or not
        self.sent = False
        self.unsure = False  # the last Send came back with an error that may have been a success
        self.new_text = False
        self.first_in_sheet = False
        self.answered = False  # the one follow-up dialog's Send ran
        self.new_message = False  # Compose, Reply or cmd+n since the last Send
        self.field: dict | None = None  # the field the task last clicked, focused or typed in
        self.person: str | None = None  # the conversation it last chose
        self.sent_to: str | None = None

    def is_send(
        self, cmd: Command, el: dict | None, app: str | None, task: str, focus: dict | None = None, visible: bool = False
    ) -> bool:
        """`focus`: the focused element, when known. `visible`: the element list shows a Send control."""
        focus = focus or self.field
        if cmd.verb in ("click", "double", "el_press"):
            return bool(el) and send_name(element_name(el))
        if cmd.verb in ("type", "el_type"):  # a typed line break is a Return
            field = el or focus
            return is_chat(app) and any(c in str(cmd.args.get("text") or "") for c in "\r\n") and not is_search(field)
        if cmd.verb != "press":
            return False
        keys, front = _keys(cmd), (app or "").strip().lower()
        if keys <= {"return", "enter", "space"} and focus and send_name(element_name(focus)):
            return True
        if keys & {"return", "enter"}:
            if is_search(focus):
                return False
            if keys & {"cmd", "ctrl", "control"}:
                return front in SEND_APPS or visible or bool(MAIL_TASK.search(task or "")) or not RUN_TASK.search(task or "")
            return is_chat(app) and len(keys) == 1
        return front == "mail" and keys == {"cmd", "shift", "d"}

    def refuses(self, el: dict | None, text: str = "", chat: bool = False) -> str | None:
        """Why this Send must not run, or None. Call only for a line `is_send` names; `text`: what the line
        itself types before it sends."""
        if not self.sent or self.new_text or (text and self._unlocks(text, el or self.field, chat)):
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
        self.sent, self.new_text, self.new_message = True, False, False
        self.unsure, self.sent_to = bool(error), self.person

    def acted(self, cmd: Command, el: dict | None, app: str | None = None) -> None:
        """Any other line that ran: does it start a new message, choose a person or move to another field?"""
        if cmd.verb == "open":
            self.field = None
            self.new_message |= str(cmd.args.get("text") or "").lower().startswith("mailto:")
        elif cmd.verb == "press":
            keys = _keys(cmd)
            self.new_message |= keys == {"cmd", "n"}
            if "tab" in keys or keys & {"cmd", "ctrl"} or keys == {"/"}:
                self.field = None  # the focus may be elsewhere now
        elif cmd.verb in ("click", "double", "el_press", "el_focus", "el_type"):
            self.field = el if el and (el.get("role") in FIELD_ROLES or cmd.verb == "el_focus") else None
            name = element_name(el) if el else ""
            if cmd.verb in ("el_focus", "el_type") or not name or send_name(name) or self.field is not None:
                return
            if NEW_MESSAGE.search(name):
                self.new_message = True
            elif el.get("role") in _PERSON_ROLES and (is_chat(app) or el.get("role") in ("AXRow", "AXCell")):
                self.person = name

    def _unlocks(self, text: str, field: dict | None, chat: bool) -> bool:
        """This text, typed into `field`, makes a new message."""
        if is_search(field) or OPERATOR.match(text or ""):
            return False
        if field is None and not (chat or self.new_message):
            return False  # it cannot be told where the text went
        someone_else = bool(self.person and self.sent_to) and not _same_person(self.person, self.sent_to)
        if someone_else and (chat or self.new_message):
            return True
        if self.unsure and not self.new_message:
            return False
        said = _letters(text)
        return bool(said) and not any(_same_text(said, t) for t in self.typed)

    def typed_text(self, text: str, field: dict | None = None, chat: bool = False, error: str | None = None) -> None:
        """Text went into `field`. `error`: the client typed it and could not confirm it."""
        field = field or self.field
        said = _letters(text)
        if not said or is_search(field) or OPERATOR.match(text or ""):
            return
        if error is not None and not error.startswith(_UNCONFIRMED):
            return
        if error is None and self.sent and self._unlocks(text, field, chat):
            self.new_text = True
        self.typed.append(said)
