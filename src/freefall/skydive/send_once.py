"""Fork (carlos/drive-privacy-typing-uitest): a Send never fires twice.

After a line that sends (a click, press, Return or Space on a Send control, cmd+return, Return in a chat
app) ran, or may have run (the client could not tell), another Send in the same task is refused until the
task has typed, in a field that is no search or address field,

- text it had not typed before: one changed word makes a new message. The same letters with other spaces,
  capitals or punctuation, or a part of what was typed, are the same text;
- or any text to somebody this task has not written to (chat apps only): a conversation row in the list left
  of the message field was chosen, or a name was looked up in the search field; the task says that name. Only the name
  counts. When it is not clear who was chosen, it is nobody new.

When the first Send may not have worked, nothing typed before the planner has seen a newer picture counts.
Everything else goes on, so the planner can look for the message in Sent instead of pressing Send again.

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
        "no element table", "guide_mode", "mode_unavailable", "password_field",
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
FIELD_ROLES = frozenset({"AXTextField", "AXTextArea", "AXComboBox", "AXSearchField"})
_PART = 8  # letters: a shorter text inside an earlier one ("ok" in "book") is no part of it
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


def _words(text: str) -> set[str]:
    return set(re.findall(r"\w+", text.casefold()))


def _person(name: str) -> str | None:
    """The name in a conversation row ("Ana Pratiwi, see you at nine, 10:24"), or None."""
    return re.split(r"[,\n\d]|\bunread\b", re.sub(r"[\u200b-\u200f\u202a-\u202e]", "", name))[0].strip() or None


def _same_person(a: str, b: str) -> bool:
    x, y = _words(a), _words(b)
    return x <= y or y <= x


# Rows of a conversation list that are nobody.
_NOBODY = frozenset("all archived pinned unread favourites favorites groups chats calls status channels communities you kamu anda".split())
# Words that say a row is a group or no person at all.
_GROUP = frozenset(
    "group grup kelompok team tim family keluarga club klub class kelas community komunitas squad crew friends teman "
    "office kantor project proyek plan plans rencana meeting rapat everyone semua hello hi halo hey news today tomorrow "
    "yesterday besok kemarin monday tuesday wednesday thursday friday saturday sunday senin selasa rabu kamis jumat "
    "sabtu minggu and dan".split()
)


_TO = re.compile(r"\b(?:tell|send\b[^.!?]*?\bto|message(?: to)?|ke|kasih tahu)\s+", re.I)
_AND = re.compile(r"\s*(?:,\s*(?:and|dan)\b|,|&|\band\b|\bdan\b)\s*", re.I)


def _recipients(task: str) -> set[str]:
    """Whom the task writes to, in capitals or not: the names after "tell", "send ... to", "message", "ke" and
    "kasih tahu", and before a colon, joined by "and", "dan", "&" or commas. A name has one or two words
    before the next one; only its first word says that the last name of the row belongs to it."""
    first = set()
    for m in _TO.finditer(task):
        for part in _AND.split(re.split(r"[.!?:;\n]", task[m.end() :])[0]):
            words = re.findall(r"\w+", part.casefold())
            first.update(words[:1])
            if len(words) != 1 and len(words) != 2:
                break
    if (m := re.match(r"[^:.!?\n]+(?=:(?!\d|//))", task)) and len(parts := _AND.split(m[0])) > 1:
        first.update(w for part in parts for w in re.findall(r"\w+", part.casefold())[-2:])
    return first


def _meant(name: str, task: str, text: str) -> str | None:
    """The words of `name` that the task uses as somebody's name: a recipient (`_recipients`) or written with a
    capital inside a sentence, outside quotes, and not part of the message. None for a group, or when it is
    not clear."""
    if _words(name) & (_NOBODY | _GROUP) or re.search(r"[&+/]", name):
        return None
    plain = re.sub(r"[\"\u201c].*?[\"\u201d]", " ", task or "", flags=re.S)
    names = {
        m[0].casefold()
        for m in re.finditer(r"\w+", plain)
        if m[0][0].isupper() and (before := plain[: m.start()].rstrip()) and before[-1] not in ".!?"
    }
    if _words(name) & _recipients(plain):
        names |= _words(plain)  # and the rest of that name
    return " ".join(sorted((_words(name) & names) - _words(text))) or None


def _in_sheet(el: dict | None) -> bool:
    return bool(el) and el.get("layer") in ("sheet", "dialog")


def _keys(cmd: Command) -> set[str]:
    return {str(k).lower() for k in cmd.args.get("keys", [])}


class SendOnce:
    def __init__(self) -> None:
        self.typed: list[str] = []  # letters of every text typed into an ordinary field, confirmed or not
        self.sent = False
        self.unsure = False  # the last Send may have been a success, and nobody has looked since
        self.new_text = False
        self.first_in_sheet = False
        self.answered = False  # the one follow-up dialog's Send ran
        self.field: dict | None = None  # the field the task last clicked, focused or typed in
        self.searched: str | None = None  # what the search field holds, until something is chosen
        self._chosen: list[dict | str] = []  # rows and names chosen since text was last typed
        self.person: str | None = None  # who gets the message, None when it is not clear
        self.sent_to: list[str | None] = []
        self.opened: str | None = None  # the conversation chosen last, as its row or the search calls it
        self._opening: dict | str | None = None  # the row or searched name it may be, until text goes in
        self.reached: list[str] = []  # the conversations a message went to
        self.unsent: list[str] = []  # those a refused Send was meant for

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

    def refuses(self, el: dict | None, text: str = "", chat: bool = False, task: str = "") -> str | None:
        """Why this Send must not run, or None. Call only for a line `is_send` names; `text`: what the line
        itself types before it sends."""
        if text and chat:
            self._open(el or self.field)
            self._choose(el or self.field, text, task)
        if not self.sent or self.new_text or (text and self._unlocks(text, el or self.field, chat)):
            return None
        if _in_sheet(el) and not self.first_in_sheet and not self.answered:
            return None
        if self.opened and not any(_same_person(self.opened, n) for n in [*self.reached, *self.unsent]):
            self.unsent.append(self.opened)
        return SENT_ALREADY

    def ran(self, el: dict | None, error: str | None) -> None:
        """A Send went to the client: count it unless the client says it posted nothing."""
        if error and error.split(":")[0].strip() in NOT_POSTED:
            return
        if self.sent and not self.new_text:
            self.answered = True
        else:
            self.first_in_sheet, self.answered = _in_sheet(el), False
        self.sent, self.new_text, self.unsure = True, False, bool(error)
        self.sent_to.append(self.person)
        if self.opened:
            self.reached.append(self.opened)
            self.unsent = [n for n in self.unsent if n != self.opened]

    def looked(self) -> None:
        """The planner has a picture taken after the last Send."""
        self.unsure = False

    def acted(self, cmd: Command, el: dict | None, app: str | None = None) -> None:
        """Any other line that ran: does it choose a person or move to another field?"""
        if cmd.verb == "open":
            self.field = None
        elif cmd.verb == "press":
            keys = _keys(cmd)
            if keys & {"return", "enter"} and is_search(self.field):
                self._looked_up()
            if keys & {"tab", "cmd", "ctrl"} or keys == {"/"}:
                self.field = None  # the focus may be elsewhere now
        elif cmd.verb in ("click", "double", "el_press", "el_focus", "el_type"):
            self.field = el if el and (el.get("role") in FIELD_ROLES or cmd.verb == "el_focus") else None
            if cmd.verb in ("el_focus", "el_type") or not el or self.field is not None:
                return
            if el.get("role") in ("AXRow", "AXCell"):
                self._opening = el
            if not is_chat(app):
                return
            if el.get("role") in ("AXRow", "AXCell"):
                self._chosen.append(el)
            elif self.searched and _words(self.searched) <= _words(_person(element_name(el)) or ""):
                self._looked_up()

    def _looked_up(self) -> None:
        if self.searched:
            self._chosen.append(self.searched)
            self._opening = self.searched
        self.field = self.searched = None

    def _open(self, field: dict | None) -> None:
        """Text goes into `field`: the row chosen left of it, or the name looked up, is the conversation."""
        one, self._opening = self._opening, None
        if isinstance(one, dict):
            left = field and {"x", "w"} <= one.keys() and "x" in field and one["x"] + one["w"] <= field["x"]
            one = _person(element_name(one)) if left else None
        if one and not _words(one) & _NOBODY:
            self.opened = one

    def _choose(self, field: dict | None, text: str, task: str) -> None:
        """Who the text now typed into `field` is for."""
        written = " ".join(self.typed) + " " + _letters(text)
        for one in self._chosen:
            if isinstance(one, str):  # the task's own word for somebody, and not a word of the message
                who = _meant(one, task, text) or ""
                self.person = who if _words(one) == _words(who) and _letters(one) not in written else None
            elif not field or not {"x", "w"} <= one.keys() or "x" not in field:
                self.person = None
            elif one["x"] + one["w"] <= field["x"]:
                name = _person(element_name(one)) or ""
                if not _words(name) & _NOBODY:
                    self.person = _meant(name, task, text)
        self._chosen = []

    def _somebody_new(self) -> bool:
        return bool(self.person) and all(p and not _same_person(self.person, p) for p in self.sent_to)

    def _typed_before(self, said: str) -> bool:
        if len(said) >= _PART and said in "".join(self.typed):
            return True
        n = len(self.typed)
        return any(said == "".join(self.typed[i:j]) for i in range(n) for j in range(i + 1, n + 1))

    def _unlocks(self, text: str, field: dict | None, chat: bool) -> bool:
        """This text, typed into `field`, makes a new message."""
        said = _letters(text)
        if self.unsure or not said or is_search(field) or OPERATOR.match(text) or (field is None and not chat):
            return False
        return (chat and self._somebody_new()) or not self._typed_before(said)

    def typed_text(
        self, text: str, field: dict | None = None, chat: bool = False, error: str | None = None, task: str = ""
    ) -> None:
        """Text went into `field`. `error`: the client typed it and could not confirm it (the planner has to
        look at it before it can send it)."""
        field, text = field or self.field, text or ""
        if error is not None and not error.startswith(_UNCONFIRMED):
            return
        if is_search(field):
            self.searched = text.strip()
            if text.endswith(("\n", "\r")):
                self._looked_up()
            return
        said = _letters(text)
        if not said or OPERATOR.match(text):
            return
        self._open(field)
        if chat:
            self._choose(field, text, task)
        if self.sent and self._unlocks(text, field, chat):
            self.new_text = True
        if self.unsure and not self._typed_before(said):
            return  # typed before the look: it does not count, so the same words typed after it still can
        self.typed.append(said)
