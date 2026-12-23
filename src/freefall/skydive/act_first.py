"""Fork: Drive acts first, the way Skydive does.

Upstream Freefall asks "are you sure?" whenever its gate is unsure, and in the
app an unanswered question counts as no after 60 s, so a job run while Carlos
is away ends at its first question. In Drive, `acts_first` answers those
questions with yes on the spot.

Carlos's stop policy (22 Dec 2026, carlos/drive-10x): on his own Mac Drive
does what Skydive does. It answers the macOS prompts of its own task (prompts.py)
and changes System Settings, signs in with saved sessions and AutoFill, sends
email and messages, deletes. Only two things still stop:

- typing into a password or credential field (skydive/guard.py
  HARD_STOP_SECRET): never, whatever else is known;
- paying: a step whose line or target names a payment (pay, buy, purchase,
  checkout, place order, transfer money, subscribe ...), or a blind step (no
  known target) in a task that asks to pay.

The gate's deny rules (dangerous shell text and the like) are unchanged and
never reach this: only a confirmation does, so nothing denied ever runs.
"""

from __future__ import annotations

import re

from ..decide.local import drop_prohibitions, normalize
from ..safety.gate import DEFENDER_REASON, ESCAPED_REASON, SYSTEM_REASON
from .guard import HARD_STOP_SECRET, SECRET_FIELD

PAY_REASON = "pays:"
# Payment words, English and Bahasa Indonesia (Carlos's languages), plus the common European ones.
PAYMENT = re.compile(
    r"\b(pay|pays|paying|payment|paypal|purchase|purchases|buy|buying|checkout|check out|place (?:the |your |my )?order"
    r"|confirm (?:the |your )?order|transfer (?:the |some )?(?:money|funds)|wire (?:money|funds)|send money"
    r"|subscribe|subscription|upgrade (?:the |your |my )?plan|top ?up|donate"
    r"|bayar|pembayaran|beli|membeli|checkout|transfer uang|langganan"
    r"|kaufen|bezahlen|zahlen|acheter|payer|comprar|pagar|acquista|pagare)\b",
    re.I,
)


ORDERS = re.compile(r"\b(?:order|book|buy) (?:it |this )?now\b|\bpesan sekarang\b", re.I)  # in a task's words
# What a button or link that orders or pays is called, from its first word on. "Order history", "Sort order"
# and "Order before 9 am" are none; plain text on the page never is.
_WHAT = r"(?: (?:my|your|the|this|an?|and pay))*"
_THING = r"(?:orders?|booking|purchase|payment|reservation)"
# "Payment reminder", "order confirmation", "pay attention": a paper or a page about paying, no payment. The
# rest of the name still counts ("Pay now, see payment terms"), and so does agreeing to a request to pay.
_ABOUT = r"(?:reminders?|confirmations?|requests?|methods?|history|receipts?|status|terms|policy|policies|reports?|records?|attention)"
_ABOUT_PAYING = re.compile(rf"\b(?:pay|orders?|booking|purchases?|payments?|reservation|subscription) {_ABOUT}\b", re.I)
ORDER_CONTROL = re.compile(
    rf"^(?:(?:submit|complete|finish|confirm|place|send|make|review and place){_WHAT} {_THING}\b(?! {_ABOUT}\b)"
    rf"|(?:confirm|complete|approve|accept){_WHAT} {_THING} requests?\b"
    r"|(?:order|book|buy|reserve|pay|donate|subscribe)(?: (?:it|this|online|and pay))? now\b(?! and (?:get|save|receive))"
    r"|(?:order|book|continue|proceed|go) (?:and|to) (?:pay|payment|check ?out)\b"
    r"|(?:order|book) (?:it|this|online)$|order$"
    r"|(?:pay|buy|purchase|check ?out|beli|kaufen|bezahlen|payer|acheter|pagar|comprar)(?: (?:\d|with\b|securely|and\b).*)?$"
    r"|(?:pesan|beli|bayar|booking) (?:sekarang|langsung)\b|(?:buat|kirim|konfirmasi|selesaikan) (?:pesanan|pembayaran|pembelian)\b"
    r"|bayar\b|lanjut(?:kan)? (?:ke )?pembayaran\b"
    r"|(?:jetzt )?(?:(?:kosten|zahlungs)pflichtig )?(?:bestellen|buchen)$|bestellung (?:abschicken|abschließen|aufgeben)\b|zur kasse\b"
    r"|commander$|(?:commander|réserver) maintenant\b|(?:passer|valider|confirmer)(?: la| ma)? commande\b"
    r"|(?:finalizar|concluir|confirmar|completar|hacer|fazer|realizar|enviar)(?: el| la| o| a| su| tu| seu| mi)? (?:compra|pedido|reserva|pago|pagamento)\b"
    r"|(?:pedir|comprar|reservar) (?:ahora|agora|já)\b"
    r"|(?:ordina|acquista|prenota)(?: ora)?$|(?:nu |direct )?(?:bestellen|afrekenen)$|bestelling plaatsen\b)",
    re.I,
)
_CONTROL = re.compile(r'^(?:button|link|menubutton|menuitem|popupbutton)\b[^"]*"(.*)"\s*$', re.I | re.S)


# A link of these names leads to an article or an offer; a button of them pays.
_OFFER = re.compile(r"\b(?:buy now pay later|subscribe (?:and )?save)\b", re.I)


def order_control(name: str, role: str = "") -> bool:
    """A button or link of this name orders or pays."""
    plain = _plain(name)
    if role.casefold().removeprefix("ax") == "link":
        plain = _OFFER.sub(" ", plain)
    return bool(ORDER_CONTROL.search(plain)) or pays(_ABOUT_PAYING.sub(" ", plain))


CONTROL_ROLES = frozenset({"AXButton", "AXLink", "AXMenuButton", "AXMenuItem", "AXPopUpButton"})


def payment_control(els: list[dict]) -> dict | None:
    """The button or link among `els` that orders or pays (never plain text that says so), or None."""
    from ..commands import element_names

    for el in els:
        if el.get("role") in CONTROL_ROLES and any(order_control(n, el["role"]) for n in element_names(el)):
            return el
    return None


def _plain(name: str) -> str:
    return " ".join(re.sub(r"[^\w\s]+", " ", normalize(name or "").replace("_", " ")).split())


def pays_target(target: str) -> bool:
    """`target`: an element as commands.element_describe writes it (`button "Order now"`)."""
    m = _CONTROL.match(target or "")
    return order_control(m[1], target.split(" ")[0]) if m else pays(target)


def pays(text: str) -> bool:
    """A payment word in `text` (a line, an element's name or a task)."""
    return bool(text) and bool(PAYMENT.search(normalize(text).replace("_", " ")))


# "Order two loaves", "place an order"; not "the orders sheet", "my orders" or "open order 12".
_ORDERING = re.compile(
    r"(?:[.,;:!\n](?: (?:in|on|with|using) \S+)?|\b(?:then|and|please|to|you|i|\w+ly|lalu|dan|tolong)\b)\s*(?:re)?order\b"
    r"(?! (?:by|history|list|status|details|number|form)\b)"
    r"|(?<!in )\b(?:re)?order (?:me|us|a|an|the|some|one|two|three|more|another|that|it|them)\b"
    r"|\b(?:place|complete|finish|submit|confirm|make|put in|buat|kirim|konfirmasi|selesaikan) (?:\w+ ){0,2}(?:order|pesanan)\b|\bordering\b",
    re.I,
)
# A page that shows an order for review, by any text on it; one that takes a payment, by its title, address or a heading.
_ORDER_REVIEW = r"(?:order|booking) (?:review|summary)|review (?:and pay|(?:your |the )?(?:order|booking))|(?:total|amount) (?:to pay|due)"
ORDER_REVIEW = re.compile(rf"\b(?:{_ORDER_REVIEW})\b", re.I)
REVIEW = re.compile(rf"\b(?:{_ORDER_REVIEW}|payment(?! (?:history|methods?))|checkout|pembayaran)\b", re.I)
# What a last step may be called that does not say it orders.
MAY_ORDER = re.compile(
    r"\b(?:submit|confirm|continue|proceed|ok(?:ay)?|yes|done|finish|complete|agree|accept|approve|authori[sz]e|send|go|check(?:mark)?|tick"
    r"|(?:last|final) step|book|reserve|register|renew|upgrade|start|place|transfer|deposit|pesan|lanjut(?:kan)?|konfirmasi|kirim|setuju|selesai(?:kan)?|ya)\b", re.I
)


def wants_payment(task: str) -> bool:
    """The task asks to pay or to order something (a clause that forbids it does not count)."""
    text = drop_prohibitions(f"Task: {task or ''}")
    return pays(text) or bool(ORDERS.search(text) or _ORDERING.search(text))


# The text a task gives as a credential: a credential's name and a value next to it, after it ("password X", "PIN is X")
# or before it ("type X into the PIN field", "use X as the password"). A value has a digit or a symbol in it or stands in
# quotes; for a password it is any word that ends its clause after "is", ":" or "=" and does not say what state it is in, and
# anything in "use X as the password" and "type X into the password field".
_CREDENTIAL = (
    r"\b(?:pass ?(?:word|code)|passwd|pin(?: code)?|otp|cv[vc]2?|(?:verification|security) code|kode (?:verifikasi|keamanan|otp)|(?:kata )?sandi"
    r"|(?:sign|log)[ -]?in (?:with|as) \S+ (?=/))"
)
_WORD = r"(?=[^\s\"]*(?:\d|\w[!@#$%^&*+=~_|\\<>?]\w))[^\s\",;]{3,}"
_VALUE = rf"(?:[\"\u201c]([^\"\u201c\u201d]{{1,200}})[\"\u201d]|(?<!\w)'([^'\n]{{1,200}})'(?!\w)|({_WORD}))"
# Not a value: an e-mail address somebody is written to or logs in with ("mail ana@x.io for the password").
_ADDRESSED = r"(?:(?<=\bto )|(?<=\bas )|(?<=mail )|(?<=\bke )|(?<=user )|(?<=username )|(?<=login ))[\w.+-]+@(?:[a-z\d-]+\.)+[a-z]{2,}(?![^\s,;.!?)])"
_PASSWORD = r"\b(?:pass ?(?:word|code)|(?:kata )?sandi)\b"
_STATE = (
    r"(?:\w+ed|\w+ing|new|old|safe|secret|private|public|easy|unique|here|not|still|now|always|never|hidden|wrong|(?:in)?correct|(?:in)?valid|missing|shown|(?:in)?visible|empty|blank|optional|mandatory"
    r"|how|what|where|same|strong|weak|long|short|set|sent|kept|ok(?:ay)?|fine|good|ready|yes|no|field|box|manager"
    r"|belum|sudah|wajib|kosong|salah|benar|diperlukan|tersembunyi)\b"
)
# "password: tips and tricks" goes on; "password: X and log in" does not.
_NEXT = r"(?:and|dan) (?:then|log|sign|press|click|tap|hit|type|enter|submit|open|go|choose|select|use|fill|save|send|masuk|tekan|klik|buka|kirim)\b"
_ENDS = r"[^\S\n]*(?:$|[\n,;.!?()]|(?:then|lalu|so|please)\b|(?<=\s)[-\u2013\u2014]\s|\w+:|"
_LAST = rf"\s*(?!{_STATE})((?>[\w!@#$%^&*](?:[^\s\",;.!?)]|[.!?)](?=\w))*))(?={_ENDS}"
_GIVES = re.compile(
    rf"(?<!called )(?<!named )(?<!titled ){_CREDENTIAL}(?:(?: (?:field|box))?\s*(?:is\b|adalah\b|dengan\b|[:=/])?| for (?:the |my )?\w+(?: is\b| ?[:=]))\s*{_VALUE}"
    rf"|(?<![^\s(\[:,;\"'\u201c])(?!{_ADDRESSED}){_VALUE}\s+(?:in|into|as|for|on|ke|di|sebagai)\s+(?:(?:the|my|a|your)\s+)?{_CREDENTIAL}"
    r"(?= (?:field|box|on|in|for|at|to|then|and|but|or|lalu|dan)\b|\s*(?:$|[,;.!?:)\n]))"
    rf"|{_PASSWORD}\s*(?:is|adalah|dengan)\b(?!\s*:){_LAST}(?:and|dan)\b))"
    rf"|{_PASSWORD}\s*(?:(?:is|adalah|dengan)\b\s*:|[:=]){_LAST}{_NEXT}))",
    re.I,
)
# "use X as the password", "type X into the password field": X, whatever it is.
_AS_PASSWORD = re.compile(
    rf"\buse\s+(?!(?:it|this|that)\s)([^\s,;](?:(?!\.\s)[^,;\n]){{0,80}}?)\s+as\s+(?:(?:the|my|a|your)\s+)?{_PASSWORD}(?!\s+(?:manager|hint|app|policy|generator|reset)\b)"
    rf"|\b(?:type|enter|put|write|fill|input|ketik|isi|masukkan|and|then|dan|lalu)\s+(?!(?:it|this|that)\s)((?:(?!\b(?:in|into|and|then|ke|di|dan|lalu)\b|{_PASSWORD}|\.\s)[^,;\n]){{1,80}}?)"
    rf"\s+(?:in|into|ke|di)\s+(?:(?:the|my|a|your)\s+)?(?:{_PASSWORD} (?:field|box)|(?:kolom|kotak) {_PASSWORD})",
    re.I,
)
_CARD = re.compile(r"\b(?:card|kartu|visa|mastercard)\b", re.I)


def _digits_joined(text: str) -> str:
    """A card number without its spaces and dashes."""
    return re.sub(r"(?<=\d)[ -](?=\d)", "", text or "")


def secret_texts(task: str) -> list[str]:
    """What this task gives as a password, code or card number."""
    task = _digits_joined(task)
    out = [next(filter(None, m.groups())).strip(" .!?)'") for m in _GIVES.finditer(task)]
    out += {next(filter(None, m.groups())).strip(" .!?)'\"\u201c\u201d") for m in _AS_PASSWORD.finditer(task)} - {*out, ""}
    if _CARD.search(task):
        out += re.findall(r"(?<!\d)\d{12,19}(?!\d)", task)
    # The same number may be the postcode or the quantity too: then only the field says which it is.
    return [x for x in dict.fromkeys(out) if not (x.isdigit() and len(x) < 12 and len(re.findall(rf"\b{x}\b", task)) > out.count(x))]


def types_secret(text: str, task: str) -> bool:
    """`text` holds, as whole words, what the task gives as a credential."""
    return any(re.search(rf"(?<!\w){re.escape(t)}(?!\w)", _digits_joined(text), re.I) for t in secret_texts(task))


def names_credentials(text: str) -> bool:
    return bool(text) and bool(SECRET_FIELD.search(text))

# Reasons that still ask, whatever else is known (no ordinary sends, deletes or prompts any more).
KEEP_ASKING = (
    HARD_STOP_SECRET,
    PAY_REASON,
    DEFENDER_REASON,  # Windows: turning the PC's malware protection off
    SYSTEM_REASON,  # Windows: Run box or lock screen
    ESCAPED_REASON,  # text spelled in escape codes can hide a command
    "starts another Freefall agent",
)
# Reasons that mean the gate could not see what the step lands on.
BLIND = (
    "focused element is unknown",
    "multiline text presses Return",
    "no usable risk score",
    "too long to check",
)


def acts_first(line: str, reason: str, task: str, target: str = "", backend: str = "") -> bool:
    """True: run this confirmation-bound Drive step without asking.

    `line` is the command as written, `reason` the gate's reason for asking,
    `task` the user's task text, `target` what the step lands on when known
    (element description, with its name or the one the planner wrote for it), else "". `backend` is who scored the risk: a model
    that saw the step and scored it risky is believed (it still asks); the
    offline keyword list's score is not (it reads the task's words, not the
    step), so the checks below decide instead."""
    reason = reason or ""
    if any(k in reason for k in KEEP_ASKING):
        return False
    if reason.startswith("risk ") and not (backend or "local").startswith("local"):
        return False
    told = reason.removeprefix("target is ")
    # A press names its target: that decides, not the words of the line.
    presses = line.lstrip().startswith(("press #", "click", "double", "focus")) and _CONTROL.match(target or "")
    if (pays(line) and not presses) or (target and pays_target(target)) or pays_target(told):
        return False
    if line.lstrip().startswith(("type", "paste")) and secret_texts(line.replace('"', " ")):
        return False  # `type "my password is x"`: credentials are typed by Carlos or AutoFill only
    # "button" alone: the control is known and its name is not. That let three orders through (23 Dec 2026).
    blind = '"' not in (target or "") or any(b in reason for b in BLIND)
    if blind and (pays(wanted := drop_prohibitions(f"Task: {task or ''}")) or ORDERS.search(wanted)):
        return False
    return True
