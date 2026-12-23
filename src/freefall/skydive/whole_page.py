"""Fork (carlos/read-page): an answer about a whole page or list needs the whole of it.

Live, 23 Dec 2026: "How much is the cheapest blue mug in the open test shop?" was answered in 2.7 s with $11.90; one for
$9.75 stood further down. The planner saw a part and nothing told it so. A line in the prompt did not help, so code decides:

- The task's words say whether it needs the whole page (`needs_whole`): the cheapest, how many, all, is there, ...
- Such a task gets the text of the page in front (skydive/page_text.py) with its first turn, and again with the first turn
  on another page or after something was changed on this one, at most MAX_UNASKED times. No turn is spent on it.
- `done` while the page goes on unseen is held once. The text comes with the next turn. When it cannot be read, or was
  cut, the planner is told to scroll on.
- The lowest or highest price in an answer is held against the page's lines (`pick`). A better one sends the answer back once;
  what the lines cannot tell goes to the completion check. So does a count. "The latest", "the best" and the like are not
  checked here: what they compare is not written in one form.
- An answer after that without the whole page says that it is about a part only (`WholePage.note`).

Seen whole: the text was read and not cut; or the window shows all it has (the client says so, `unless_shown`); or the page
was scrolled to where it stops, in steps no taller than the picture. Unknown counts as going on. Without a client that can
read, only a browser page does.

A done after a press or a typed text is never held: the planner could do it twice. Then the page is one the task needed to
choose, so once in the run is enough; what was not looked at is said. Two exceptions: opening an app or a page and scrolling are
no deeds, and a task that is one plain question (`plain_question`) has none, so it needs the page in front as it is now.

A list that goes on ("Next", "Load more", "Page 1 of 5"; page_text.py) is never seen whole by one page's text, nor by scrolling.

Pure: no I/O.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from ..commands import MUTATING
from .done_check import _ADDRESS, _DO, _QUOTED_TEXT, _number, plain_question, tokens

MAX_UNASKED = 3  # texts put into a turn unasked, one run: the way to the page may lead over others

_WHOLE = re.compile(
    r"\b(?:cheapest|priciest|(?:low|high|great|larg|bigg|small|long|short|new|old|earli|fast|slow|b|lat|few|near|clos)est|worst|most|least"
    r"|how many|number of|count|total|all|every|each|any|(?:is|are) there|lists?"
    r"|mais (?:barat|car|recente|nov|antig|vendid)\w*|menor(?:es)?|maior(?:es)?|melhor(?:es)?|pior(?:es)?|[uú]ltim[oa]s?|quant[oa]s|tod[oa]s"
    r"|(?:tem|h[aá]|existem?) (?:algum(?:a|as)?|alguns)|listas?|liste"
    r"|ter(?:murah|mahal|endah|tinggi|baik|baru|lama|besar|kecil|banyak|sedikit|laris)|paling \w+|berapa banyak|jumlah|semua|seluruh|setiap"
    r"|ada berapa|(?:apakah|apa) ada|adakah|daftar)\b",
    re.I,
)
# What says nothing about a page: "select all", and what the task forbids ("do not press any other button").
_IDIOMS = re.compile(
    r"\bselect all\b|\bat all\b|\ball right\b|\b(?:first|after|above) (?:of )?all\b|\bat (?:least|most)\b"
    r"|(?:\b(?:not|never|without|jangan|tanpa|n[aã]o|sem)|n['\u2019]t)\b[^.;:!?\n]*",
    re.I,
)
_GOES = re.compile(_DO.format("open|go to|visit|navigate to|switch to|buka|abra|acesse"), re.I)
_SITE = re.compile(r"\b\w+://\S|\b[\w-]+\.(?:com|org|net|io|dev|co|id|br|gov|edu)\b", re.I)


def needs_whole(task: str) -> bool:
    """The task can only be answered, or its target only be chosen, from a whole page or list."""
    return bool(_WHOLE.search(_IDIOMS.sub(" ", _ADDRESS.sub(" ", _QUOTED_TEXT.sub(" ", task or "")))))


def wants_answer(task: str) -> bool:
    """Not "open the latest issue": getting there is all of it."""
    return plain_question(task, going=True)


def leads_elsewhere(task: str) -> bool:
    """It names a page or app to go to first, so what is in front at the start says nothing."""
    text = _QUOTED_TEXT.sub(" x ", task or "")
    return bool(_GOES.search(text) or _SITE.search(task or ""))


_IN = re.compile(r"\b(?i:in|on|from|via|using|with|di|dari|dalam|pada|lewat|pakai|em|n[oa]|d[oa]|pel[oa])\s+(?i:the\s+|o\s+|a\s+)?(?i:app\s+|aplikasi\s+)?([A-Z]\w+(?: [A-Z]\w+)*)")


def names_other_app(task: str, front: str | None, title: str = "") -> bool:
    """The task says to look in an app ("in WhatsApp") and that is not the one in front: its page is nobody's question. Any
    name with a capital counts, for the app may not be installed; not one that the page itself has in its title."""
    from . import scope
    from .task_apps import same

    text = _QUOTED_TEXT.sub(" x ", task or "")
    installed = {n.casefold(): n for n in (*scope.installed_apps(), "WhatsApp", "Mail", "Slack")}
    said = {installed.get(m[1].casefold(), m[1]) for m in _IN.finditer(text)}
    for low, name in installed.items():  # "in whatsapp"
        if re.search(rf"\b(?:in|on|from|via|using|di|dari|lewat|pakai|em|n[oa]|pel[oa])\s+(?:the\s+)?{re.escape(low)}(?!\w)", text.casefold()):
            said.add(name)
    said = {n for n in said if not re.search(rf"\b{re.escape(n)}\b", title, re.I)}
    return bool(said) and not any(same(front, n) or (front or "").casefold().endswith(" " + n.casefold()) for n in said)


_LOW = re.compile(
    r"\b(?:cheapest|lowest|smallest|least|mais barat[oa]s?|menor(?:es)?|ter(?:murah|endah|kecil)|paling murah)\b", re.I
)
_HIGH = re.compile(
    r"\b(?:priciest|highest|most expensive|largest|biggest|mais car[oa]s?|maior(?:es)?|ter(?:mahal|tinggi|besar)|paling mahal)\b",
    re.I,
)
_MONEY = re.compile(
    r"(US\$|R\$|Rp\.?|[$\u20ac\u00a3\u00a5])\s?(\d+(?:[.,]\d+)*)|(\d+(?:[.,]\d+)*)\s?([\u20ac\u00a3]|(?:USD|EUR|IDR|BRL)\b)",
    re.I,
)


# What says nothing about which thing a price is of.
_PLAIN = frozenset(
    ("price prices only now new sale from was each per harga cuma hanya baru dari mulai pre\u00e7o por apenas agora novo "
     "the and for how much many what which its this that does cost costs tell find are there with berapa yang cari saya com uma qual quanto custa").split()
)  # fmt: skip
# Colours that are surely not each other. Any other word may be one of them: a "navy" mug is blue.
_COLOURS = {
    w: ws.split()[0]  # one name for all languages: "mug biru" on an English page
    for ws in (
        "blue biru azul|red merah vermelho vermelha|green hijau verde|yellow kuning amarelo amarela|black hitam preto preta|white putih branco branca"
        "|orange oranye laranja|purple ungu roxo roxa|pink rosa|brown cokelat coklat marrom|grey gray abu cinza".split("|")
    )
    for w in ws.split()
}
_SAID = re.compile(r'(?:(\w+) )?"((?:[^"\\]|\\.)*)"')
_FROM = re.compile(r"\b(?:from|starting at|starts at|mulai(?: dari)?|dari|a partir de|desde|up to|hingga|at[e\u00e9])\W*$", re.I)
_EXTRA = r"(?:shipping|delivery|ongkir|ongkos kirim|frete|save|saved|hemat|economi[sz]e|discount|diskon|desconto)"
_NO_PRICE = re.compile(rf"\b{_EXTRA}\b(?: \w+)?\W*$", re.I)
_NO_PRICE_AFTER = re.compile(rf"\W{{0,2}}(?:off\b|de desconto\b|{_EXTRA}\b)", re.I)
_BARE = re.compile(r"(?<![\w.,])\d+(?:[.,]\d+)*(?![\w%]|[.,]\d)")


def _names(text: str) -> set[str]:
    return {_COLOURS.get(w) or w.rstrip("s") for w in re.findall(r"[^\W\d_]{3,}", text.casefold()) if w not in _PLAIN}


@dataclass(frozen=True)
class _Line:
    names: frozenset[str]
    prices: tuple  # (currency, amount, as written) of what is offered at that price
    vague: tuple  # amounts of which that cannot be told: "from $9", or no currency
    bare: tuple  # numbers without a currency that are not written like a price: "2", "12"
    whole: bool  # an item or a table row: its texts belong together


def _line(line: str) -> _Line:
    parts = [(m[1], m[2]) for m in _SAID.finditer(line)]
    text = " | ".join(t for role, t in parts if role != "button")
    prices, vague, bare, extra = [], [], [], False
    for m in _MONEY.finditer(text):
        p = ((m[1] or m[4]).rstrip(".").casefold(), float(_number(m[2] or m[3])[0]), m[0])
        if _NO_PRICE.search(text[: m.start()]) or _NO_PRICE_AFTER.match(text[m.end() :]):
            extra = True
        elif _FROM.search(text[: m.start()]):
            vague.append(p[1])
        else:
            prices.append(p)
    names = frozenset(_names(text))
    if not prices and not vague and not extra:
        for m in _BARE.finditer(text):
            (vague if re.search(r"[.,]\d\d", m[0]) else bare).append(float(_number(m[0])[0]))
    return _Line(names, tuple(prices), tuple(vague), tuple(bare), line.startswith(("| item: ", "| row: ")))


def _other_thing(line: _Line, key: set[str], asked: set[str]) -> bool:
    """This line is surely of something else than what `key` names. Not when in doubt."""
    lacks, own = key - line.names, line.names - asked
    hues = {_COLOURS[w] for w in lacks if w in _COLOURS}
    if lacks and len(hues) and {_COLOURS[w] for w in own if w in _COLOURS} - {_COLOURS[w] for w in key if w in _COLOURS}:
        return True  # red, and blue was asked for
    # No word of the thing itself, but a name of its own: the page tells a bowl from a mug.
    things = {w for w in key if w not in _COLOURS}
    return line.whole and bool(things) and not things & line.names and bool({w for w in own if w not in _COLOURS})


def pick(lines: list[str], task: str, answer: str) -> bool | str | None:
    """Is the price in the answer the lowest (or highest) the page shows for what the task names? None: the task asks for no
    such price. True: every better amount on the page is surely of something else. A str: a better one with the same of the
    task's words, as the page writes it. False: it cannot be told, so the completion check judges."""
    low, high = _LOW.search(task or ""), _HIGH.search(task or "")
    if not low and not high:
        return None
    if low and high:
        return False
    said = {f"{float(v):g}" for _, means, _, _ in tokens(answer) for v in means if re.fullmatch(r"\d+(?:\.\d+)?", v)}
    asked, sign = _names(task), 1 if low else -1
    found = [_line(t) for t in lines]
    # The line the answer is about: the one with most of the words of the task and of the answer.
    mine = [
        (len(t.names & asked) + len(t.names & _names(answer)), t.names & asked, p)
        for t in found
        for p in t.prices
        if t.names & asked and f"{p[1]:g}" in said
    ]
    if not mine:
        return False
    _, key, best = max(mine, key=lambda m: (m[0], -sign * m[2][1]))
    better, unsure = [], False
    for t in found:
        if len(t.names & asked) > len(key) and (t.prices or t.vague):
            return False  # another line fits the task better
        # A line with two prices has an old one beside the new: the lower is the one to pay.
        p = min(t.prices, key=lambda p: p[1]) if t.prices else None
        # "Blue mug 5" may be a price; "Page 2 of 2" and "12 reviews" are none.
        vague = t.vague + (t.bare if t.names & key else ())
        if key <= t.names:
            if p and p[0] == best[0]:
                better += [p] if sign * p[1] < sign * best[1] else []
            elif p:
                unsure = True  # US$ and $, Rp and IDR: not compared
            unsure = unsure or any(sign * v < sign * best[1] for v in vague)
        elif not _other_thing(t, set(key), asked):
            unsure = unsure or any(q[0] != best[0] or sign * q[1] < sign * best[1] for q in t.prices)
            unsure = unsure or any(sign * v < sign * best[1] for v in vague)
    if better:
        return min(better, key=lambda p: sign * p[1])[2]
    return not unsure


def same(a: tuple, b: tuple) -> bool:
    """One page, as far as both sides name it (a Private table names none)."""
    return all(not x or not y or x == y for x, y in zip(a, b))


class WholePage:
    """What this run has seen of the page in front, to its end or not."""

    def __init__(self, task: str = "") -> None:
        self.needed = needs_whole(task)
        self.answers = wants_answer(task)
        self.elsewhere = leads_elsewhere(task)
        self.held = False  # a done was held once
        self.did = False  # something was pressed or typed: more than going somewhere
        self.more = False  # the list went on behind a page that was read
        self.unasked = 0
        self._changes = 0  # lines that may have changed the page
        self._seen: tuple | None = None  # (page, changes) seen whole
        self._cut: tuple | None = None  # (page, changes) read, but not to its end
        self._more: tuple | None = None  # (page, changes) whose list goes on elsewhere
        self._at: tuple | None = None  # (page, changes) the scrolling below is about
        self._rows = self._pictures = None
        self._down = self._up = 0
        self._moved = self._jumped = False
        self._still = 0

    # -------------------------------------------------------------- what happens
    def line(self, cmd) -> None:
        """A line that ran."""
        keys = {str(k) for k in cmd.args.get("keys", [])} if cmd.verb == "press" else set()
        if cmd.verb == "scroll":
            dy = cmd.args.get("dy") or 0
            self._down, self._up = self._down + max(dy, 0), self._up + max(-dy, 0)
        elif keys and keys <= {"pagedown", "down"}:
            self._down += 1
        elif "end" in keys or keys == {"cmd", "down"}:
            self._down = float("inf")  # over everything in between
        elif cmd.verb in MUTATING and cmd.verb != "copy" and not (keys and keys <= {"pageup", "up", "home", "cmd"}):
            self._changes += 1
            self.did = self.did or cmd.verb != "open"

    def turn(self, page: tuple, rows, pictures: int | None, height: int) -> None:
        """A turn starts. `rows`: the element table, None without one; `pictures`: how often the picture changed so far."""
        was, down, up = self._rows, self._down, self._up
        moved = rows != was if rows and was else pictures != self._pictures
        self._rows, self._pictures, self._down, self._up = rows, pictures, 0, 0
        if self._at is None or self._at[1] != self._changes or not same(self._at[0], page):
            self._moved = self._jumped = False
            self._still = 0
        elif down and not up:
            if moved:
                self._moved, self._still = True, 0
                self._jumped = self._jumped or down > height
            else:
                self._still += 1
                # One scroll that moved nothing may have been over the wrong part of the window.
                if not self._jumped and (self._moved or self._still > 1) and not self._now(self._more, page):
                    self._seen = (page, self._changes)
        elif up and not down and not moved:
            self._jumped = False  # back at the top
        self._at = (page, self._changes)

    def read(self, page: tuple, cut: bool, more: bool = False) -> None:
        """Its text was read, or (nothing cut) it is known to show all it has. `more`: its list goes on elsewhere."""
        at = (page, self._changes)
        if more:
            self._more, self.more = at, True
        elif not cut and self._more is not None and self._now(self._more, page):
            self._more, self.more = None, False  # it was still loading
        if cut:
            self._cut = at
        else:
            self._seen, self._cut = at, None

    # -------------------------------------------------------------- what follows
    def _now(self, at: tuple | None, page: tuple) -> bool:
        return at is not None and (not self.may_hold or (at[1] == self._changes and same(at[0], page)))

    @property
    def may_hold(self) -> bool:
        """A done can be sent back: nothing was done that could then be done twice."""
        return self.answers or not self.did

    def unseen(self, page: tuple) -> bool:
        """The task needs a page of which a part may still be unseen."""
        return self.needed and not self._now(self._seen, page)

    def cut(self, page: tuple) -> bool:
        return self._now(self._cut, page)

    def note(self, page: tuple) -> str:
        """What an answer has to say, "" when nothing."""
        if self.needed and self.more:
            return PART_MORE
        if not self.unseen(page):
            return ""
        return PART_READ if self.cut(page) else PART_SEEN


PART_SEEN = "Only the part of the page that was on the screen was looked at; it may go on further down."
PART_READ = "The page was longer than one reading holds; what comes after that was not looked at."
PART_MORE = "The list goes on over more pages or loads more; it was not checked that all of it was looked at."
AGAIN = "Do not repeat anything already done."
NOT_THE_BEST = (
    "You wrote done, but the page also shows {price} for something with the same words. The page text is here again: check every "
    "line that fits the task, then write done with the right one. " + AGAIN
)
HOLD = (
    "You gave an answer, but the task needs the whole page and you had seen only a part of it, so it did not count yet. The text of the "
    "whole page is here now: check your answer against it, then write done with the right one. " + AGAIN
)
_STEPS = "Scroll down in steps no taller than the screenshot until nothing moves any more, then write done. " + AGAIN
HOLD_MORE = (
    "You gave an answer, but the task needs the whole list and it goes on after this page (Next, Load more, or it is still loading). "
    "Look at the rest of it, then write done. " + AGAIN
)
HOLD_CUT = (
    "You gave an answer, but the task needs the whole page and its text was cut: what comes after it is still unseen. "
    + _STEPS
)
HOLD_SCROLL = "You gave an answer, but the task needs the whole page and you have seen only a part of it. " + _STEPS
