"""Fork (carlos/drive-settings-recovery-shots): a number in a `done` answer counts once the app has shown it.

The planner may write its steps and `done "84"` in one turn, so a short task needs no second model call only
to read a result. It also wrote `done "... and 99 x 88 = 8,712"` for a sum it never entered (23 Dec 2026). So
every number the answer adds to the task must be in the accessibility text (title, label or value) of a table
of the task's own apps, read at any time in this run: a result cleared later still counts.

- All shown: confirmed; after a turn that acted no step_done model call is needed.
- One missing: the planner gets one more turn that names it, then the run ends as "unverified".
- A number only the picture shows: the answer says so ("read in the picture") and had a picture to read.
- A number the planner counted (the task asks how many, or for a total) or worked out itself: the answer says so,
  "(counted)" or "(worked out from 100 and 250)", and the app showed the two or more numbers it was worked out from.
- What the planner typed is not shown by the app while only a text field holds it.
- Nothing claimed: the usual completion check decides.

Numbers, times and dates are compared by value, not by how they are written. One-digit numbers are not checked.
Pure: no I/O.
"""

from __future__ import annotations

import re
from functools import lru_cache

from .send_once import FIELD_ROLES

MIN_DIGITS = 2  # one-digit numbers (0/1 switch values, list positions) are everywhere on screen
IN_THE_PICTURE = re.compile(r"\bread (?:\w+ )?(?:in|from|on|off) the (?:picture|screenshot|image)\b", re.I)
OWN_WORK = re.compile(r"\((?:(counted)|(?:worked out|calculated|computed) from)\b([^()]*)\)", re.I)
ASKS_COUNT = re.compile(r"\b(?:how many|count|number of|total|berapa|jumlah)\b", re.I)
_ADDRESS = re.compile(r"\b\w+://\S+")
_MONTHS = {
    m: i
    for i, names in enumerate(
        "jan january januari|feb february februari|mar march maret|apr april|may mei|jun june juni|jul july juli"
        "|aug august agu agustus|sep sept september|oct october okt oktober|nov november|dec december des desember".split("|"),
        1,
    )
    for m in names.split()
}
_M = "(?:" + "|".join(sorted(_MONTHS, key=len, reverse=True)) + r")\b\.?"
_TOKEN = re.compile(
    rf"(?P<dm>\b\d{{1,2}}(?:st|nd|rd|th)?\s(?:of\s)?{_M}(?:,?\s\d{{4}}\b)?)"
    rf"|(?P<md>\b{_M}\s\d{{1,2}}(?:st|nd|rd|th)?(?!\d|[:.,]\d)(?:,?\s\d{{4}}\b)?)"
    r"|(?P<date>(?<!\d)(?:\d{4}([-/.])\d{1,2}\4\d{1,2}|\d{1,2}([-/.])\d{1,2}\5(?:\d{4}|\d{2}))(?!\d|[.,]\d))"
    r"|(?P<time>\d{1,2}(?:[:.]\d{2}){0,2}\s?[ap]\.?m\b|\d{1,2}(?::\d{2}){1,2}(?![\d:]))"
    r"|(?P<spaced>\d{1,3}(?:[ \u00a0\u202f'\u2019]\d{3})+(?!\d)(?:[.,]\d+)?)"  # 7 006 652
    r"|\d+(?:[.,]\d+)*",
    re.I,
)


# What a task tells Drive to do with the keyboard or the mouse, at the start of a clause.
_DO = r"(?:^|[.,;:!\n]|\b(?:then|and|please|to|just|lalu|dan|tolong)\b)\s*(?:please\s+)?(?:{})\b(?!\s*(?:of|is|or not)\b)"
_TYPES = re.compile(_DO.format("type|paste|ketik|ketikkan|escribe|digite"), re.I)
_PRESSES = re.compile(_DO.format("press|click|tap|fill(?: in| out)?|enter|write|send|submit|tekan|klik|isi|kirim"), re.I)
# Fork (carlos/read-page): how a clause begins that only wants to know something. Anything else may be work to do, in more
# words than a list can hold ("Quickly add", "message Ana", "Archive it"), so the completion check judges it.
_POLITE = (
    r"(?:(?:please|pls|hey|hi|hello|ok(?:ay)?|freefall|now|also|then|and|so|can you|could you|would you|will you|kindly|quickly|just"
    r"|tolong|coba|bisa(?:kah)?(?: kamu| anda)?|lalu|dan|sekarang|por favor|(?:voc[e\u00ea] )?pode|e|agora)\b[\s,]*)*"
)
_LOOKS_UP = (
    r"(?:what(?:'s|\u2019s)?(?! (?:about|if|i|we|you)\b)|which|who(?:'s|\u2019s)?|whose|how (?:much|many|long|far|often|old|big|large|high|tall|is|are|does|did|was|were)"
    r"|(?:when|where|why) (?:is|are|was|were|does|do|did|will)|(?:is|are|was|were) (?:there|this|that|it|they|these|those|the|any|all)|does|did|do (?:they|you|we|i|these|those)"
    r"|has|find(?: out)?|look (?:up|for)|search for|compare|count|summari[sz]e|read|list (?:all|the|every|each|my|any|me)|check (?:if|whether|how|what|which)"
    r"|(?:tell|show|give) (?:me|us)|let (?:me|us) know"
    r"|berapa|apa(?:kah)?|siapa|kapan|di ?mana(?:kah)?|(?:yang )?mana(?:kah)?|bagaimana|ada(?:kah)?|cari(?:kan)?|temukan|bandingkan|sebutkan|hitung|baca(?:kan)?|lihat"
    r"|(?:beri ?tahu|kasih tahu|tunjukkan)(?: (?:saya|aku|kami|ke saya|kepada saya))?"
    r"|quant[oa]s?|qual|quais|quem|quando (?:[e\u00e9]|foi|ser[a\u00e1])|onde|o que(?! eu)|(?:tem|h[a\u00e1]|existem?) (?:algu\w+|quant\w+)|encontre|ache|procure|busque|compare"
    r"|diga(?:[- ]me)?|mostre(?:[- ]me)?|me (?:diga|mostre|fale)|leia|liste)\b"
)
_ASKS_CLAUSE = re.compile(rf"^\W*{_LOOKS_UP}", re.I)
_LEAD = re.compile(rf"^\W*{_POLITE}", re.I)
# Where: "On the open test shop, find ...".
_WHERE = re.compile(r"^\W*(?:on|in|at|from|for|di|dari|pada|untuk|em|n[oa]s?|d[oa]s?)\b", re.I)
_GOES_TO = re.compile(r"^\W*(?:open|go (?:back )?to|visit|switch to|navigate to|scroll|buka|pergi ke|abra|v[a\u00e1] para|acesse)\b", re.I)
_CLAUSES = re.compile(r"[.;:!?](?=\s|$)|[,\n\u2014]|\b(?:and|then|but|dan|lalu|kemudian|terus|e|depois)\b", re.I)
# Work inside such a clause: "is it possible to add", "find the mug you put in the cart", "cari mug lalu masukkan".
_WORK = (
    r"add|book|buy|order|pay|reserve|cancel|delete|remove|clear|create|make|set|change|edit|update|switch|turn|enable|disable|save|move|rename"
    r"|copy|duplicate|download|upload|install|play|start|stop|close|quit|reply|post|share|forward|sign|log|subscribe|select|choose|pick|put|insert"
    r"|replace|drag|draw|check|tick|apply|accept|confirm|approve|print|export|import|format|empty|type|paste|press|click|tap|fill|enter|write|send|submit"
    r"|archive|mark|schedule|message|email|mail|text|call|tell|invite|get|place|purchase"
)
_WORK_WORD = re.compile(rf"\b(?:{_WORK})\b", re.I)
_WORKS = re.compile(
    rf"\b(?:to|you|i|we|please|just|it|lalu|untuk)\s+(?:also\s+|now\s+)?(?:{_WORK})\b"
    r"|\b(?:(?:tambah|masuk|kirim|pesan|hapus|simpan|pindah|arsip|jadwal|batal|nyala|mati|ketik)k?an|tambah|beli(?:kan)?|bayar(?:kan)?|kirim|hapus|buat(?:kan)?|ubah|ganti|simpan|unduh|balas|pilih|klik|tekan|isi)\b"
    r"|\b(?:adicion\w+|compr(?:e|ar)|reserv(?:e|ar)|pag(?:ue|ar)|envi[ea]r?|mand[ea]r?|apag(?:ue|ar)|exclu[ai]r?|coloqu?\w+|cliqu\w+|marqu\w+|agend(?:e|ar)|cancel(?:e|ar)|respond[ae]r?)\b",
    re.I,
)
_QUOTED_TEXT = re.compile(r"[\"\u201c][^\"\u201c\u201d]*[\"\u201d]")


def nothing_done(task: str, ran: list) -> str | None:
    """Why a job that wrote done did nothing of what it was told to do: every line for it was refused, or the
    planner declined ("Did not type into the CVV field"). `ran`: the commands that ran. None: no such job."""
    text = _QUOTED_TEXT.sub(" ", task or "")
    did = {c.verb for c in ran}
    if did & {"answer", "el_answer"}:  # "send me the total", "which button to press", "enter the settings page and read": answered
        text = re.sub(r"\bwrite\b|\bto \w+|\b(?:send|kirim) (?:me|us|saya|kami)\b|\benter (?:the )?(?:\w+ ){0,3}(?:page|site|app|section|menu|tab|screen)\b", " ", text, flags=re.I)
    types, presses = _TYPES.search(text), _PRESSES.search(text)
    acts = did & {"click", "double", "drag", "press", "hold", "open", "copy", "el_press"}
    if (types or presses) and not (did & {"type", "el_type", "paste"} or (acts and presses) or any(c.args.get("keys") == ["cmd", "v"] for c in ran)):
        return "nothing was typed" if types and not presses else "nothing the task asks for was done"
    return None


def only_asks(task: str, going: bool = False) -> bool:
    """The task wants an answer and nothing changed: every clause of it asks or looks something up. In doubt no: then the
    completion check judges its done. `going`: opening or going somewhere on the way is no work either."""
    asked = False
    for clause in _CLAUSES.split(_QUOTED_TEXT.sub(" x ", _ADDRESS.sub(" x ", task or ""))):
        clause = _LEAD.sub("", clause)
        if not re.search(r"\w", clause):
            continue
        if _WORKS.search(clause):
            return False
        if _ASKS_CLAUSE.search(clause):
            asked = True
        elif not (_WHERE.search(clause) and len(clause.split()) < 7 and not _WORK_WORD.search(clause)) and not (going and _GOES_TO.search(clause)):
            return False
    return asked


def _number(token: str) -> list[str]:
    """What a written number may be: "1,234.50" is 1234.5; "1.234" is 1234, so never 1.2."""
    parts = re.split(r"[.,]", re.sub(r"[^\d.,]", "", token))
    marks = re.findall(r"[.,]", token)
    whole = "".join(parts).lstrip("0") or "0"
    grouped = all(len(p) == 3 for p in parts[1:]) and len(set(marks)) < 2 and len(parts[0]) < 4 and parts[0].strip("0") != ""
    if grouped or not marks:
        return [whole]
    out = []
    if marks and marks.count(marks[-1]) == 1:
        fraction = parts[-1].rstrip("0")
        out.append(("".join(parts[:-1]).lstrip("0") or "0") + ("." + fraction if fraction else ""))
    return out or [whole]


def _date(day: int, month: int, year: str | None) -> list[str]:
    if not (1 <= day <= 31 and 1 <= month <= 12):
        return []
    return [f"d{'20' + year if year and len(year) == 2 else year or ''}-{month}-{day}"]


def _time(token: str) -> list[str]:
    h, *rest = (int(x) for x in re.findall(r"\d+", token))
    m, sec = (rest + [0, 0])[:2]
    if half := re.search(r"[ap]", token, re.I):
        h = h % 12 + (12 if half[0] in "pP" else 0)
    return [f"t{h}:{m:02}:{sec:02}"] if h < 24 and m < 60 and sec < 60 else []


def _readings(m: re.Match) -> tuple[list[str], set[str]]:
    """(the values this token may stand for, more that it shows)."""
    text, found = m[0], re.findall(r"\d+", m[0])
    plain = {d.lstrip("0") or "0" for d in found}
    if m["dm"] or m["md"]:
        month = _MONTHS[next(w for w in re.findall(r"[a-z]+", text.lower()) if w in _MONTHS)]
        year = found[1] if len(found) > 1 else None
        return _date(int(found[0]), month, year) or sorted(plain), plain | set(_date(int(found[0]), month, None))
    if m["date"]:
        a, b, c = found
        y, orders = (a, [(c, b)]) if len(a) == 4 else (c, [(a, b), (b, a)])
        days = [(int(d), int(mo)) for d, mo in orders]
        return [r for d in days for r in _date(*d, y)], plain | {r for d in days for r in _date(*d, None)}
    if m["time"]:
        bare = re.sub(r"[^\d:.]", "", text).strip(".")
        # "u3:05" is five past three with nothing said about morning or afternoon.
        clock = _time(bare) + _time(":".join(re.split(r"[:.]", bare)[:2])) if ":" in text else []
        half = re.search(r"[ap]", text, re.I)
        return _time(text) + ([] if half else ["u" + t[1:] for t in clock]), {"u" + t[1:] if half else t for t in clock}
    out = _number(text)
    if re.fullmatch(r"\d{1,2}\.\d{2}", text):
        out += [k + t[1:] for t in _time(text) for k in "tu"]  # 10.30
    return out, plain if m["spaced"] else set()


@lru_cache(maxsize=4096)
def tokens(text: str) -> tuple[tuple[str, frozenset[str], frozenset[str], int], ...]:
    """The numbers, times and dates in `text`: as written, what each may stand for, what it shows, its end."""
    if not re.search(r"\d", text or ""):
        return ()
    out = []
    for m in _TOKEN.finditer(text):
        means, more = _readings(m)
        out.append((m[0].strip(), frozenset(means or {d.lstrip("0") or "0" for d in re.findall(r"\d+", m[0])}), frozenset(means) | more, m.end()))
    return tuple(out)


def values(text: str) -> set[str]:
    return {v for _, _, shows, _ in tokens(text) for v in shows}


def _checked(means: frozenset[str]) -> bool:
    return any(not v[0].isdigit() for v in means) or min(len(re.sub(r"\D", "", v)) for v in means) >= MIN_DIGITS


def claims(summary: str, task: str) -> list[tuple[str, frozenset[str], int]]:
    """The numbers a done answer adds to its task (the result, not the operands), as it wrote them."""
    given, out = values(task), {}
    text = OWN_WORK.sub(lambda m: " " * len(m[0]), summary or "")
    for t, means, _, end in tokens(text):
        if _checked(means) and not means & given:
            out[t] = (t, means, end)
    return list(out.values())


def unnamed(summary: str, programs) -> str:
    """The answer without the names of the programs whose macOS prompts were on the screen: the 3.15 of "the
    python3.15 prompt is still open" is no result. Written with a space or without; a 3.15 alone stays."""
    for name in sorted(programs, key=len, reverse=True):
        said = r"\s?".join(map(re.escape, re.findall(r"[^\W\d]+|\d+(?:[.,]\d+)*|[^\w\s]", name)))
        if re.search(r"[^\W\d]", name) and said:
            summary = re.sub(rf"(?<!\w){said}(?!\w)", " ", summary, flags=re.I)
    return summary


class Seen:
    """The numbers the task's apps showed in this run, and those its own lines entered."""

    def __init__(self) -> None:
        self.outside: set[str] = set()  # anywhere but in a text field
        self.in_fields: set[frozenset[str]] = set()
        self.entered: set[str] = set()
        self.read: set[str] = set()  # fork (carlos/read-page): in the text of a whole page, on screen or not
        self._keys = ""  # typed or pressed in a row

    def table(self, table) -> None:
        """An element table (accessibility text, untrusted), or None."""
        els = list(table.elements.values()) if table is not None else []
        boxes = [e for e in els if e.get("role") in FIELD_ROLES and "x" in e]

        def inside(e, f) -> bool:  # a browser lists a field's text once more inside the field
            return e is not f and "x" in e and f["x"] <= e["x"] and f["y"] <= e["y"] and (
                e["x"] + e["w"] <= f["x"] + f["w"] and e["y"] + e["h"] <= f["y"] + f["h"]
            )

        for el in els:
            for k in ("title", "label", "value"):
                if not isinstance(v := el.get(k), str) or not (found := tokens(v)):
                    continue
                if (k == "value" and el.get("role") in FIELD_ROLES) or any(inside(el, f) for f in boxes):
                    self.in_fields |= {shows for _, _, shows, _ in found}
                else:
                    self.outside |= values(v)

    def page(self, text) -> None:
        """What `read page` gave (skydive/page_text.py, untrusted). A field's text follows the rule for fields."""
        for t in (*text.headings, *text.texts):
            self.read |= values(t)
        for t in text.fields:
            self.in_fields |= {shows for _, _, shows, _ in tokens(t)}

    def line(self, cmd) -> None:
        """A line that ran."""
        keys = [str(k) for k in cmd.args.get("keys", [])]
        if cmd.verb in ("type", "el_type", "paste", "open"):
            text = " ".join(v for v in cmd.args.values() if isinstance(v, str))
            self._keys = (self._keys if cmd.verb == "type" else "") + text
            self.entered |= values(text) | values(self._keys)
        elif cmd.verb == "press" and len(keys) == 1 and len(keys[0]) == 1:
            self._keys += keys[0]
            self.entered |= values(self._keys)
        elif cmd.verb in ("press", "click", "el_press", "el_focus"):
            self._keys = ""

    def shown(self) -> set[str]:
        """What the planner typed itself does not count while only a text field holds it."""
        return self.outside.union(self.read, *(t for t in self.in_fields if not t & self.entered))

    def missing(self, summary: str, task: str) -> list[str]:
        """The claimed numbers the app did not show, as the answer writes them, but for those the answer says
        it counted (when the task asks how many, or for a total), or worked out from two or more numbers the
        app did show."""
        shown, found, own = self.shown(), claims(summary, task), set()
        for m in OWN_WORK.finditer(summary or ""):
            source = [means for _, means, _, _ in tokens(m[2])]
            before = [means for _, means, end in found if end <= m.start()]
            if before and ((m[1] and ASKS_COUNT.search(task or "")) or (len(source) > 1 and all(s & shown for s in source))):
                own.add(before[-1])
        return [t for t, means, _ in found if not means & shown and means not in own]

    def only_read(self, summary: str, task: str, text=None) -> list[str]:
        """The claimed numbers that only the text of a page showed: they stand somewhere on it, which says nothing about what
        was done. `text`: a reading that counts for this answer."""
        here = Seen()
        if text is not None:
            here.page(text)
        known = self.outside.union(here.read, *(t for t in self.in_fields if not t & self.entered))
        return [t for t, means, _ in claims(summary, task) if means & self.read and not means & known]

    def left_out(self, task: str) -> list[str]:
        """The task's own numbers that were neither shown nor entered while others were: a part of the task
        that may have been skipped. None of them seen says nothing ("the top 10 articles", an app without text)."""
        known = self.outside.union(self.entered, self.read if only_asks(task) else (), *self.in_fields)
        asked = {t: means for t, means, _, _ in tokens(_ADDRESS.sub(" ", task or "")) if _checked(means)}
        left = [t for t, means in asked.items() if not means & known]
        return left if len(left) < len(asked) else []


def not_shown(missing: list[str]) -> str:
    """What the planner is told."""
    return (
        f"You wrote done, but the app has not shown {' or '.join(missing)} in this task. A result counts only once the "
        "app has shown it, and every part of the task has to be carried out. Look first and read it now; do not repeat "
        "anything already done. If a part is still to do, do it, then write done with the result as the app shows it. "
        'A number you worked out yourself needs "(worked out from 100 and 250)", with the two or more numbers the app '
        'showed, right after it, and one you counted because the task asks how many needs "(counted)"; one that '
        'only the screenshot shows needs "(read in the picture)".'
    )


def skipped(left: list[str]) -> str:
    return (
        f"I could not see {' or '.join(left)} from the task on screen. Look first and read it now; do not repeat anything "
        "already done. The app may show it in another form: then write done again, alone. Only if a part of the task was "
        "really left out, do that part."
    )


def unverified(missing: list[str]) -> str:
    """The plain note of a run that ends without having seen its answer."""
    was = "this number was" if len(missing) == 1 else "these numbers were"
    return f"the app never showed {' or '.join(missing)}: {was} not read from the screen"
