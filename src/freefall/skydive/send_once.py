"""Fork (carlos/drive-privacy-typing-uitest): a Send never fires twice.

After a line that sends (a click, press, Return or Space on a Send control, cmd+return, Return in a chat
app) ran, or may have run (the client could not tell), another Send in the same task is refused until the
task has typed, in a field that is no search or address field,

- text it had not typed before: one changed word makes a new message. The same letters with other spaces,
  capitals or punctuation, or a part of what was typed, are the same text;
- or any text to somebody this task has not written to (chat apps only). Who that is, the opened conversation says:
  the row chosen in the list left of the message field, or, after a search, the name over the conversation. Its name
  stands in the task and belongs to nobody a message went to (`_differs`). After a search the task's wording never
  settles it: when a name cannot be read, it is nobody new.

When the first Send may not have worked, nothing typed before the planner has seen a newer picture counts.
Everything else goes on, so the planner can look for the message in Sent instead of pressing Send again.

One exception: a Send inside a sheet or dialog that the first Send opened ("Send without a subject?")
runs once, because it answers the first one rather than repeating it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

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
_HEADER_PX = 60  # the name of a conversation is in the first line over it, not in a message further down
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


_PHONE = re.compile(r"\+?\d(?:[\s().-]{0,2}\d){5,}")


def _phone(m: re.Match) -> str:
    """The end of a phone number: "0811-1112" and "+62 811 1112" are one."""
    return re.sub(r"\D", "", m[0])[-6:]


def _words(text: str) -> set[str]:
    return set(re.findall(r"\w+", _PHONE.sub(lambda m: f" {_phone(m)} ", text.casefold())))


def _person(name: str) -> str | None:
    """The name in a conversation row ("Ana Pratiwi, see you at nine, 10:24"), or None."""
    name = re.sub(r"[\u200b-\u200f\u202a-\u202e]", "", name).strip()
    if m := _PHONE.match(name):
        return _phone(m)
    return re.split(r"[,\n\d]|\bunread\b", name)[0].strip() or None


def _same_person(a: str, b: str) -> bool:
    x, y = _words(a), _words(b)
    return x <= y or y <= x


# Rows of a conversation list that are nobody.
_NOBODY = frozenset("all archived pinned unread favourites favorites groups chats calls status channels communities you kamu anda".split())
# Words that alone do not say who a conversation is with ("Budi Office" is Budi, "Office" and "Hello team" are nobody).
_GROUP = frozenset(
    "group grup kelompok team tim family keluarga club klub class kelas community komunitas squad crew friends teman "
    "office kantor project proyek plan plans rencana meeting rapat everyone semua hello hi halo hey news today tomorrow "
    "yesterday besok kemarin monday tuesday wednesday thursday friday saturday sunday senin selasa rabu kamis jumat "
    "sabtu minggu and the my our".split()
)


def _plain(task: str) -> str:
    return re.sub(r"[\"\u201c].*?[\"\u201d]", " ", task or "", flags=re.S)


def _said(name: str, task: str) -> set[str]:
    """The words of a conversation's name that stand in the task outside quotes; none when they name nobody. Of a
    name with a group word all the others must: "Budi Office", not "The Book Club"."""
    words, asked = _words(name), _words(_plain(task))
    if words & _NOBODY or re.search(r"[&+/]", name) or (words & _GROUP and not words - _GROUP <= asked):
        return set()
    return (words & asked) - _GROUP


def _neighbours(a: set[str], b: set[str], task: str) -> bool:
    """A word of `a` stands next to one of `b` in the task, or only capitalised words are between them: they may be
    one person's name."""
    text = _plain(task)
    found = list(re.finditer(r"\w+", text))
    for i, m in enumerate(found):
        for before, n in zip(found[i:], found[i + 1 :]):
            if not re.fullmatch(r"[ \t'\u2019-]+", text[before.end() : n.start()]):
                break
            x, y = m[0].casefold(), n[0].casefold()
            if (x in a and y in b) or (x in b and y in a):
                return True
            if not n[0][0].isupper():
                break
    return False


def _at_number(words: set[str], task: str) -> bool:
    """One of the words is the number of another: "ana on 0811 111 222", "ana (0811111222)"."""
    linked = re.finditer(rf"(\w+)\s*(?:\(|:|\b(?:on|at|via|di|no|nomor|number)\b[.:]?)\s*({_PHONE.pattern})", _plain(task))
    return any({m[1].casefold(), re.sub(r"\D", "", m[2])[-6:]} <= words for m in linked)


def _differs(new: Chat, old: Chat | None, task: str) -> bool:
    """`new` is somebody else than `old`, as the task calls them. Not decided: False."""
    if old is None or not (new.read and old.read) or _same_person(new.name, old.name):
        return False
    a, b = _said(new.name, task), _said(old.name, task)
    if not b:
        return True  # the task calls that one otherwise ("my sister")
    if a <= b or b <= a or _at_number(a | b, task):
        return False
    if not (new.row and old.row):
        return True  # found by a search: the names over the two conversations differ
    if not _neighbours(a - b, b - a, task):
        return True
    # "ana budi": two rows with full names that share no word are two people.
    return all(c.row and len(_words(c.name)) > 1 for c in (new, old)) and not _words(new.name) & _words(old.name)


def _in_sheet(el: dict | None) -> bool:
    return bool(el) and el.get("layer") in ("sheet", "dialog")


def _keys(cmd: Command) -> set[str]:
    return {str(k).lower() for k in cmd.args.get("keys", [])}


@dataclass(frozen=True)
class Chat:
    name: str
    row: bool  # its row in the list was chosen; else it was looked up
    read: bool = True  # `name` is what the app calls it; else only what was typed into the search field


def _over(looked_up: str, field: dict | None, shown: list[dict]) -> str | None:
    """The name over the conversation `field` writes into, when it holds what was looked up. `shown`: the newest
    Elements list."""
    if not field or "x" not in field:
        return None
    above = [
        (e["y"], name)
        for e in shown
        if e.get("role") in ("AXStaticText", "AXHeading", "AXGroup", "AXLink")
        and e["x"] + e["w"] / 2 >= field["x"]
        and e["y"] + e["h"] <= field["y"]
        and (name := element_name(e) or str(e.get("value") or "").strip())
    ]
    top = min((y for y, _ in above), default=0)
    names = [_person(name) for y, name in sorted(above) if y <= top + _HEADER_PX]
    return next((n for n in names if n and _words(looked_up) <= _words(n)), None)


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
        self.opened: Chat | None = None  # the conversation chosen last
        self._opening: dict | str | None = None  # the row or searched name it may be, until text goes in
        self.sent_to: list[Chat | None] = []  # the conversations a message went to, None when it is not known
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

    def refuses(self, el: dict | None, text: str = "", chat: bool = False, task: str = "", shown: list[dict] = ()) -> str | None:
        """Why this Send must not run, or None. Call only for a line `is_send` names; `text`: what the line
        itself types before it sends. `shown`: the newest Elements list."""
        if text and chat:
            self._open(el or self.field, shown)
        if not self.sent or self.new_text or (text and self._unlocks(text, el or self.field, chat, task)):
            return None
        if _in_sheet(el) and not self.first_in_sheet and not self.answered:
            return None
        reached = [c.name for c in self.sent_to if c]
        if self.opened and not any(_same_person(self.opened.name, n) for n in [*reached, *self.unsent]):
            self.unsent.append(self.opened.name)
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
        self.sent_to.append(self.opened)
        if self.opened:
            self.unsent = [n for n in self.unsent if n != self.opened.name]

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
            elif is_chat(app) and self.searched and _words(self.searched) <= _words(_person(element_name(el)) or ""):
                self._looked_up()

    def _looked_up(self) -> None:
        if self.searched:
            self._opening = self.searched
        self.field = self.searched = None

    def _open(self, field: dict | None, shown: list[dict] = ()) -> None:
        """Text goes into `field`: the row chosen left of it, or the name over it after a search, is the conversation."""
        one, self._opening = self._opening, None
        if one and field and "x" not in field:  # the client's focus report gives no place
            same = [e for e in shown if e.get("role") == field.get("role") and element_name(e) == element_name(field)]
            field = same[0] if len(same) == 1 else field
        row = isinstance(one, dict)
        if row:
            left = field and {"x", "w"} <= one.keys() and "x" in field and one["x"] + one["w"] <= field["x"]
            one = _person(element_name(one)) if left else None
        elif one and _letters(one) in " ".join(self.typed):
            return  # the message was looked for, not a person
        if one and not _words(one) & _NOBODY:
            name = one if row else _over(one, field, shown)
            self.opened = Chat(name or one, row, bool(name))

    def _somebody_new(self, text: str, task: str) -> bool:
        """The task names the opened conversation, not only the message, and nobody it wrote to is the same."""
        new = self.opened
        return bool(new and _said(new.name, task) - _words(text)) and all(_differs(new, c, task) for c in self.sent_to)

    def _typed_before(self, said: str) -> bool:
        if len(said) >= _PART and said in "".join(self.typed):
            return True
        n = len(self.typed)
        return any(said == "".join(self.typed[i:j]) for i in range(n) for j in range(i + 1, n + 1))

    def _unlocks(self, text: str, field: dict | None, chat: bool, task: str) -> bool:
        """This text, typed into `field`, makes a new message."""
        said = _letters(text)
        if self.unsure or not said or is_search(field) or OPERATOR.match(text) or (field is None and not chat):
            return False
        return (chat and self._somebody_new(text, task)) or not self._typed_before(said)

    def typed_text(
        self,
        text: str,
        field: dict | None = None,
        chat: bool = False,
        error: str | None = None,
        task: str = "",
        shown: list[dict] = (),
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
        self._open(field, shown)
        if self.sent and self._unlocks(text, field, chat, task):
            self.new_text = True
        if self.unsure and not self._typed_before(said):
            return  # typed before the look: it does not count, so the same words typed after it still can
        self.typed.append(said)
