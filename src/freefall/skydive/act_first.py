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
from .guard import HARD_STOP_SECRET, SECRET_FIELD, SECRET_LINE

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


def order_control(name: str) -> bool:
    """A button or link of this name orders or pays."""
    plain = _plain(name)
    return bool(ORDER_CONTROL.search(plain)) or pays(_ABOUT_PAYING.sub(" ", plain))


CONTROL_ROLES = frozenset({"AXButton", "AXLink", "AXMenuButton", "AXMenuItem", "AXPopUpButton"})


def payment_control(els: list[dict]) -> dict | None:
    """The button or link among `els` that orders or pays (never plain text that says so), or None."""
    from ..commands import element_names

    for el in els:
        if el.get("role") in CONTROL_ROLES and any(order_control(n) for n in element_names(el)):
            return el
    return None


def _plain(name: str) -> str:
    return " ".join(re.sub(r"[^\w\s]+", " ", normalize(name or "").replace("_", " ")).split())


def pays_target(target: str) -> bool:
    """`target`: an element as commands.element_describe writes it (`button "Order now"`)."""
    m = _CONTROL.match(target or "")
    return order_control(m[1]) if m else pays(target)


def pays(text: str) -> bool:
    """A payment word in `text` (a line, an element's name or a task)."""
    return bool(text) and bool(PAYMENT.search(normalize(text).replace("_", " ")))


_ORDERING = re.compile(r"(?<!in )\border(?:ing|s)?\b(?! (?:by|history|list|status|details|number)\b)|\bpesanan\b|\bcheckout\b", re.I)


def wants_payment(task: str) -> bool:
    """The task asks to pay or to order something (a clause that forbids it does not count)."""
    text = drop_prohibitions(f"Task: {task or ''}")
    return pays(text) or bool(ORDERS.search(text) or _ORDERING.search(text))


# The text a task gives for a credential field: "type X into the Password field", "password: X".
_TYPE = r"\b(?:type|enter|put|write|paste|fill in|fill|input|use|key in|ketik|ketikkan|isi|masukkan|escribe|digite)"
_SAID = r"(?:[\"'\u201c](?P<q{0}>[^\"'\u201c\u201d]{{1,200}})[\"'\u201d]|(?P<t{0}>[^\s,;\n][^,;\n]{{0,100}}?))"
_FIELD_END = r"(?=[,;\n:]|\.(?:\s|$)|\b(?:then|and|but|field|box|lalu|dan)\b|$)"
_INTO_FIELD = re.compile(
    rf"{_TYPE}\s+(?:the (?:text|word|code|number)\s+)?{_SAID.format(1)}\s+(?:into|in|as|to|for|on|ke|di|sebagai)\s+(?P<field>[^,;\n]{{1,60}}?){_FIELD_END}",
    re.I,
)
_FIELD_WITH = re.compile(
    rf"(?P<field>[^,;:=\n\"]{{1,60}}?)\s*(?:\b(?:field|box)\b)?\s*(?::|=|\bwith\b|\bdengan\b)\s*{_SAID.format(1)}(?=[,;\s]|$)", re.I
)
# "password abc-1", "Email a@b.c and hunter2 in Password"
_SECRET_THEN = re.compile(r"(?P<field>\b\w+ ?\w+)\s+(?:[\"'\u201c](?P<q1>[^\"'\u201c\u201d]{1,200})[\"'\u201d]|(?P<t1>(?=\S*\d)[^\s,;]+))", re.I)
_AND_INTO = re.compile(r"\band\s+(?P<q1>(?P<t1>[^\s,;]+))\s+(?:into|in|as)\s+(?P<field>(?:the |my )?\w+(?: \w+)?)", re.I)
_JUST_CODE = re.compile(r"^\W*(?:the|my|this|a|kolom)?\W*(?:code|card|card details|kode|kartu)\W*$", re.I)


def secret_texts(task: str) -> list[str]:
    """The texts this task gives for a password, code or card field."""
    out = []
    for pattern in (_INTO_FIELD, _FIELD_WITH, _SECRET_THEN, _AND_INTO):
        for m in pattern.finditer(task or ""):
            what = m["field"]
            # "tell ana the confirmation code 4821" is a message, no field.
            field = pattern in (_INTO_FIELD, _AND_INTO) or re.search(_TYPE, what, re.I)
            if (names_credentials(what) or _JUST_CODE.match(what)) if field else SECRET_LINE.search(what):
                out.append((m["q1"] or m["t1"] or "").strip("\"'\u201c\u201d ").rstrip("."))
    return [t for t in dict.fromkeys(out) if len(t) > 2 or t.isdigit()]


def types_secret(text: str, task: str) -> bool:
    """`text` holds, as whole words, what the task gives for a credential field."""
    return any(re.search(rf"(?<!\w){re.escape(t)}(?!\w)", text or "", re.I) for t in secret_texts(task))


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
    if pays(line) or (target and pays_target(target)) or pays_target(told):
        return False
    if line.lstrip().startswith(("type", "paste")) and SECRET_LINE.search(line):
        return False  # `type "my password is x"`: credentials are typed by Carlos or AutoFill only
    # "button" alone: the control is known and its name is not. That let three orders through (23 Dec 2026).
    blind = '"' not in (target or "") or any(b in reason for b in BLIND)
    if blind and (pays(wanted := drop_prohibitions(f"Task: {task or ''}")) or ORDERS.search(wanted)):
        return False
    return True
