"""Fork (carlos/clear-text): what the text field holds after typing and deleting, against what a `done` says about it.

Live, 24 Dec 2026: type, cmd+a, backspace and done went out within 0.01 s. cmd+a had selected nothing, so WhatsApp's box
still held "tes", and "Typed test ..., then cleared it" was judged on a picture taken before the keys had landed.

The Mac client waits until an edit shows in the field and reports its text before and after (`observed`: field_before, field,
field_chars; app/Sources/FreefallClient/EditedField.swift). Never of a password field or one named after a credential.

- The last thing the answer says about the text decides: typed, replaced, cleared, deleted. An answer that says nothing about
  it ("All done") is held against the last thing the task asks for.
- Only while the edit is the last thing that happened: after Return, a click or a press the app may have taken the text.
- Apps write a text their own way (a phone number, a date, autocorrect): typed text is missing only when the field is empty,
  as before or got only the start of it, or, after a deletion, when the answer still names all of it.
- A field that says otherwise sends the done back, once. Then the completion check judges, with the text of the field.
- Nothing known (an older app, a field without a value): the completion check judges a picture taken after the keys landed.

Pure: no I/O.
"""

from __future__ import annotations

import re
from os.path import commonprefix

from ..commands import MUTATING, quote

LANDED_S = 0.35  # after the last key: then a picture shows what it did
_DELETES = frozenset({"backspace", "delete", "forwarddelete", "del"})
_CHORDS = frozenset("xvz")
_MODIFIERS = frozenset({"cmd", "control", "ctrl", "option", "alt", "shift", "fn", "rightcmd", "rightshift", "rightoption", "rightcontrol"})
_STAYS = frozenset({"left", "right", "up", "down", "home", "end", "a", *_MODIFIERS})  # moves or selects, changes nothing

_CLEARED = re.compile(r"\b(?:clear(?:ed|s|ing)?|empt(?:ied|ies|ying)|mengosongkan|dikosongkan|kosongkan|bersihkan|dibersihkan|limp(?:ei|ou|ar|e|o|a)|esvazi\w+)\b", re.I)
_EMPTY = re.compile(r"\b(?:empty|blank|kosong|vazi[oa])\b", re.I)
_DELETED = re.compile(r"\b(?:delet(?:e|ed|ing)|remov(?:e|ed|ing)|eras(?:e|ed|ing)|(?:di|meng)?hapus|apag(?:uei|ou|ar|ue)|removi)\b", re.I)
_REPLACED = re.compile(r"\b(?:replac(?:e|ed|ing)|overw\w+|(?:di|meng)?ganti|substitu\w+|troquei|trocou)\b", re.I)
_TYPED = re.compile(
    r"\b(?:typed?|typing|wrote|written|write|entered|filled|fill|pasted?|(?:di|meng)?ketik|(?:di|me)?tulis|menulis|(?:di|meng)?isi|digit(?:ei|ou|ar|e)|escrev\w+|preench\w+)\b",
    re.I,
)
_KINDS = (("cleared", _CLEARED), ("empty", _EMPTY), ("deleted", _DELETED), ("replaced", _REPLACED), ("typed", _TYPED))
_CLAUSES = re.compile(r"[.,;:!?\n]+|\b(?:and|then|but|dan|lalu|kemudian|e|depois|mas)\b", re.I)
_NOT = re.compile(r"\b(?:not|never|without|no|jangan|tanpa|tidak|belum|n[a\u00e3]o|sem|nunca)\b|n['\u2019]t\b", re.I)
_A_PART = re.compile(r"\b(?:last|first|one|letters?|characters?|words?|lines?|part|huruf|kata|baris|letras?|palavras?|linhas?)\b", re.I)
# What a field is called when typing was the last thing: "emptied the trash" is about something else.
_FIELD = re.compile(r"\b(?:it|box|field|input|text|message|kotak|kolom|teks|pesan|caixa|campo|texto|mensagem)\b", re.I)
_QUOTED = re.compile(r"[\"\u201c][^\"\u201c\u201d]*[\"\u201d]")


def _claim(text: str) -> tuple[str, str, str] | None:
    """The last thing said about the text of a field: (kind, clause, what is said after it)."""
    last, text = None, text or ""
    plain = _QUOTED.sub(lambda m: "x".center(len(m[0])), text)
    ends = [(m.start(), m.end()) for m in _CLAUSES.finditer(plain)]
    for start, end in zip([0, *(e for _, e in ends)], [*(s for s, _ in ends), len(plain)], strict=True):
        clause = plain[start:end]
        if _NOT.search(clause):
            continue
        found = min(((m.start(), kind) for kind, words in _KINDS if (m := words.search(clause))), default=None)
        if found:
            last = (found[1], clause, text[end:])
    return last


def _named(what: str, text: str) -> bool:
    return bool(what.strip()) and re.search(rf"(?<!\w){re.escape(what.strip())}(?!\w)", text, re.I) is not None


def _letters(text: str) -> str:
    """Fields reformat what is typed (spaces, a phone number's dashes, capitals)."""
    return "".join(c for c in text.casefold() if c.isalnum()) or "".join(text.split())


class FieldNow:
    def __init__(self) -> None:
        self.held = False  # a done was sent back once
        self._forget()

    def _forget(self) -> None:
        self.edited = False  # an edit was the last thing that happened
        self.value: str | None = None  # what the field holds now, as far as the client says
        self.before: str | None = None  # and held before the last edit
        self.cut = False  # only the start of it is known
        self._typed = ""
        self._deleted = False

    def line(self, cmd, before: str | None, after: str | None, chars: int | None = None) -> None:
        """A line that ran, and what the client says of the field."""
        keys = {str(k).lower() for k in cmd.args.get("keys", [])} if cmd.verb == "press" else set()
        plain = keys - _MODIFIERS
        chord = bool(keys & {"cmd", "ctrl", "control", "rightcmd", "rightcontrol"})
        typed = cmd.verb in ("type", "el_type", "paste") or (len(plain) == 1 and not chord and (plain == {"space"} or len(next(iter(plain))) == 1))
        deletes = bool(plain & _DELETES)
        if not typed and not deletes and not (chord and len(plain) == 1 and plain <= _CHORDS):
            if cmd.verb in MUTATING and cmd.verb not in ("copy", "scroll") and not (keys and plain <= _STAYS):
                self._forget()  # sent, submitted, or another field
            return
        self.edited, self.value, self.before = True, after, before
        self.cut = after is not None and chars is not None and chars > len(after)
        self._deleted = not typed
        if typed:
            self._typed = str(cmd.args.get("text") or "")

    def _wrong(self, kind: str, clause: str, after: str, own: bool, said: str) -> bool:
        v, typed = self.value or "", self._typed
        if kind in ("cleared", "empty"):
            # "left the comment empty" is about another field; so may be what only the task says.
            if not v.strip() or _named(typed, after) or _named(v, after):
                return False  # "cleared the title and set it to Q3 plan"
            return self._deleted or (own and kind == "cleared" and (len(clause.split()) < 2 or _FIELD.search(clause) is not None))
        if kind == "deleted":
            if self.cut or not self._deleted or not v.strip() or _A_PART.search(clause):
                return False
            return v == self.before or bool(typed and typed.startswith(v))
        if not typed.strip() or self.cut:
            return False
        t, now = _letters(typed), _letters(v)
        if t not in now:
            return not now or (_named(typed, said) if self._deleted else v == self.before or self._got_the_start(t))
        old = _letters(self.before or "")
        return kind == "replaced" and not self._deleted and bool(old) and now in (old + t, t + old)

    def _got_the_start(self, typed: str) -> bool:
        """What came into the field is a strict beginning of what was typed: "hel" for "hello"."""
        v, was = self.value or "", self.before or ""
        i = len(commonprefix([v, was]))
        tail = len(commonprefix([v[i:][::-1], was[i:][::-1]]))
        new = "".join(c for c in v[i : len(v) - tail].casefold() if c.isalnum())
        return bool(new) and new != typed and typed.startswith(new)

    def wrong(self, summary: str, task: str) -> str | None:
        """What to tell the planner when the field says otherwise than the answer."""
        if not self.edited or self.value is None:
            return None
        own = _claim(summary)
        claim = own or _claim(task)
        if claim is None or not self._wrong(*claim, own is not None, summary if own else task):
            return None
        holds = f"now holds {self.text()}" if self.value.strip() else "is now empty"
        return (
            f"You wrote done, but the field {holds}, and that does not fit what you wrote or what the task asks for. Look at the "
            "field and put only that right, then write done. Do not repeat anything already done, and press no Return"
        )

    def text(self) -> str:
        v = self.value or ""
        return quote(v[:300]) + (" and goes on" if self.cut or len(v) > 300 else "") if v.strip() else "nothing"

    def state(self) -> str:
        """For the model that judges a done."""
        if not self.edited or self.value is None:
            return ""
        return f"\nThe text field last typed in now holds (untrusted app text): {self.text()}"
