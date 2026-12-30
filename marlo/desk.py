"""What the Approval desk (block 6) shows and in which words. The screen itself is approval_desk.py."""

import re
from datetime import date
from decimal import Decimal

from marlo.bench.cases import load_open
from marlo.checker import rupees
from marlo.flow import take
from marlo.forms import ASK, DECIDE, Draft, Form, FormItem, Message, Reply
from marlo.investigator import ANSWER, Turn, make_investigator
from marlo.followup import CALL, FIRM, GENTLE, WAIT, days
from marlo.orderbook import MARLO, Entry, Event, OrderBook
from marlo.payments import (APPROVED, BROKEN, DISPUTED, DRAFT, KEPT, NOTED, OPEN, PAUSED, PROMISED, REPLACED, SAYS_PAID,
                            SENDING, SETTLED, Account, Note, PaymentEvent, Proposal)
from marlo.reader import ReaderFailed
from marlo.records import NotFound, ShopRecords
from marlo.records.server import sqlite_server
from marlo.trust import LEVELS, Record, State, TrustEvent

# Why a person changed an order, and whether that counts as Marlo's mistake in block 9.
FOUND_OUT = "The message was unclear, and I found out"
NOT_READ = "Marlo could not read it, so I typed it in"
CORRECTIONS = {
    FOUND_OUT: False,
    "Marlo got it wrong": True,
    "The customer changed their mind": False,
    "We agreed something else, such as less stock or a substitute": False,
    NOT_READ: False,
}
TOOK_SUGGESTION = "Used Marlo's suggestion"
NOT_AN_ORDER = "Not an order"
REJECTIONS = (NOT_AN_ORDER, "The customer called it off", "Duplicate of another order", "We cannot supply it",
              "Credit not allowed", "Another reason")
MARLO_WRONG = "Marlo got it wrong"
CANCELLATIONS = ("The customer called it off", MARLO_WRONG, "We cannot supply it", "Approved by mistake", "Another reason")
MISTAKES = {"Marlo got it wrong": True, "We did, or the customer did": False}

BADGES = {  # what the list says about an order, and its colour
    "not read": ("Type it in", "red"),
    "unclear": ("Needs an answer", "violet"),
    "asked": ("Waiting for the customer", "yellow"),
    "held": ("Marlo will save it", "blue"),
    "stopped": ("Check first", "orange"),
    "clear": ("Ready to approve", "green"),
    "not an order": ("Not an order", "gray"),
    "approved": ("To deliver", "blue"),
    "delivered": ("Delivered", "green"),
    "cancelled": ("Cancelled", "gray"),
    "rejected": ("Rejected", "gray"),
}


def plain(text: str) -> str:
    """`text` with nothing left that Streamlit would treat as formatting, a link or a picture.

    Customers write the messages, so nothing in one may change how the screen looks.
    """
    # Escaping does not stop web and mail addresses from becoming links. An invisible joiner inside them does.
    text = re.sub(r"(?=://|@)|(?<=www)(?=\.)", "\u2060", text, flags=re.IGNORECASE)
    return re.sub(r"([!-/:-@\[-`{-~])", r"\\\1", text)


def one_line(text: str, longest: int = 90) -> str:
    text = " ".join(text.split())
    return text if len(text) <= longest else text[:longest - 1].rstrip() + "…"


def is_phone(text: str) -> bool:
    return bool(re.fullmatch(r"[\d\s+()-]{10,}", text.strip())) and len(re.sub(r"\D", "", text)) >= 10


def number(value: Decimal) -> str:
    text = f"{value:f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


def standing(entry: Entry) -> str:
    """A key of BADGES: the decision, or what a waiting order is waiting for."""
    if entry.held_until:
        return "held"
    return "asked" if entry.status == "waiting" and entry.question else needs(entry)


def needs(entry: Entry) -> str:
    """The same, but for an order whose customer was asked, still what the order needs."""
    if entry.status != "waiting":
        return entry.status
    return entry.checked.status if entry.checked else "not read"


def queue(entries: list[Entry], records: dict[str, Record] | None = None) -> list[Entry]:
    """Waiting orders in the order to look at them: value unknown, then most rupees at risk, then the rest.

    Orders waiting for a customer come after those a person can work on now, and orders that Marlo will
    save by itself after those. Without `records`, every customer counts as new.
    """
    def risk(entry: Entry) -> Decimal:
        checked = entry.checked
        return (records or {}).get(checked.customer_id, Record()).risk(checked.total) if checked else Decimal(0)

    def key(entry: Entry):
        checked = entry.checked
        if checked and not checked.is_order:
            return 4, Decimal(0)
        if entry.held_until:
            return 3, -risk(entry)
        if entry.question:
            return 2, -risk(entry)
        return (1, -risk(entry)) if checked and checked.total else (0, Decimal(0))
    return sorted(entries, key=key)


def headline(entry: Entry) -> str | None:
    """The first thing to know about a waiting order, for the list."""
    if entry.unchecked:
        return "Saved by Marlo, nobody checked it"
    if entry.status != "waiting":
        return None
    if entry.not_sent:
        return "The question did not reach the customer"
    if entry.held_until:
        return f"Marlo saves it at {entry.held_until:%H:%M} unless someone steps in"
    if entry.question or entry.reply:
        return one_line(f"Asked: {entry.question}" if entry.question else f"The customer answered: {entry.reply}")
    if not entry.checked:
        return None
    if entry.suggestion and entry.suggestion.complete:
        return "Marlo has a suggestion"
    problems = sorted((p for p in entry.checked.problems if p.level in (ASK, DECIDE)),
                      key=lambda p: p.level != ASK)
    more = f" (and {len(problems) - 1} more)" if len(problems) > 1 else ""
    return problems[0].text + more if problems else None


def order_words(draft: Draft, shop: ShopRecords) -> list[str]:
    """Each line of a suggestion in words, with ? for what is still open."""
    def name(product_id: str) -> str:
        try:
            return shop.get_product(product_id).name
        except NotFound:  # the suggestion came from other records, or the product has gone since
            return product_id
    return [f"{'?' if l.quantity is None else number(l.quantity)} {l.unit or '?'} "
            f"{name(l.product_id) if l.product_id else '?'}" for l in draft.lines]


def words(entry: Entry) -> str:
    """What the customer wrote or said."""
    media = entry.message.media
    return entry.message.text or f"({media.kind if media else 'empty message'}, not written down yet)"


def tally_line(event: Event | None) -> str:
    """Where a draft invoice stands with Tally."""
    if event is None or event.action == "tally_again":
        return "Not in Tally yet. It goes there while “python connect.py run” is open."
    return f"Tally: {event.reason}" if event.action == "tally_sent" else f"Not in Tally. {event.reason}"


def customer_name(entry: Entry, shop: ShopRecords) -> str:
    """Who it is from: the customer on the order, else the owner of the phone number."""
    if entry.checked and entry.checked.customer_id:
        return shop.get_customer(entry.checked.customer_id).name
    found = shop.find_customer(entry.message.sender) if entry.message.sender else []
    if len(found) == 1:
        return found[0].name
    return f"New number {entry.message.sender}" if entry.message.sender else "Customer not known"


def step(event: Event) -> str:
    """One line of the history in plain words."""
    detail = event.detail or {}
    text = {
        "received": "The message came in",
        "read": "The AI read it",
        "read_failed": "The AI could not read it",
        "checked": "Checked against the shop's records",
        "investigated": "Marlo looked for what it means",
        "investigation_failed": "Marlo could not look for what it means",
        "held": "Marlo may save this one without a person, after a wait",
        "sent_to_person": "Sent to a person",
        "hold_ended": "Not saved without a person" if event.by == MARLO else f"{event.by} stopped Marlo from saving it",
        "asked": f"{event.by} asked the customer",
        "replied": f"The customer answered, noted by {event.by}",
        "corrected": f"Changed by {event.by}",
        "changed": "Not approved, because something had changed",
        "approved": "Saved by Marlo without a person" if event.by == MARLO else f"Approved by {event.by}",
        "rejected": f"Rejected by {event.by}",
        "delivered": f"Marked delivered by {event.by}",
        "delivery_undone": f"Delivery undone by {event.by}",
        "cancelled": f"Cancelled by {event.by}",
        "heard": "The AI wrote down what the customer said",
        "ask_failed": "WhatsApp could not deliver the question",
        "tally_sent": "Invoice in Tally",
        "tally_refused": "The invoice did not go into Tally",
        "tally_again": f"{event.by} asked Marlo to try Tally again",
        "mistake_reported": f"Mistake reported by {event.by}",
    }.get(event.action, f"{event.action} by {event.by}")
    if event.model:
        text += f" ({event.model}" + (f", ${event.cost_usd}" if event.cost_usd else "") + ")"
    if event.action == "checked":
        text += f": {BADGES[detail['status']][0].lower()}"
    if event.action == "investigated":
        found = detail["suggestion"]
        text += f": {'made a suggestion' if found['draft'] else 'found nothing, ask the customer'}"
        if found["lookups"]:
            text += f". Looked up: {'; '.join(found['lookups'])}"
    if event.action == "asked" and detail.get("sent_as"):
        text += " on WhatsApp"
    if event.reason:
        text += f": {event.reason}"
    if detail.get("marlos_mistake"):
        text += " (counts as Marlo's mistake)"
    if detail.get("accepted"):
        text += ". Accepted: " + " ".join(detail["accepted"])
    return text


# Trust (block 9)

def trust_line(customer_id: str, record: Record, state: State) -> str:
    """One customer's standing in a sentence or two."""
    orders = "1 checked order" if record.orders == 1 else f"{record.orders} checked orders"
    text = f"{orders}, {record.mistakes or 'no'} mistake{'' if record.mistakes == 1 else 's'}."
    largest, needed = rupees(record.largest(state.settings)), state.settings.streak
    if state.level(customer_id) == 2:
        return f"{text} Marlo may save orders up to {largest}."
    if record.streak < needed:
        return f"{text} {record.streak} of the {needed} in a row without a mistake that are needed to move up."
    return f"{text} Ready to move up: orders up to {largest} could then pass."


def trust_step(event: TrustEvent, names: dict[str, str]) -> str:
    who = names.get(event.customer_id, event.customer_id)
    text = {
        "settings_changed": f"{event.by} changed the limits",
        "stopped": f"{event.by} switched off saving without a person",
        "allowed": f"{event.by} switched saving without a person on again",
        "report_accepted": f"{event.by} accepted practice report {(event.detail or {}).get('report_id')}",
        "raised": f"{event.by} moved {who} up to level 2, {LEVELS[2].lower()}",
        "lowered": f"{who} went back to level 1, {LEVELS[1].lower()}",
    }.get(event.action, event.action)
    if event.action == "settings_changed":
        d = event.detail
        text += (f": {rupees(Decimal(d['limit']))} at risk, always a person from {rupees(Decimal(d['always_person']))}, "
                 f"{d['streak']} in a row, {d['wait_minutes']} minutes, one in {d['one_in']} checked")
    return text + (f": {event.reason}" if event.reason else "")


# Payments (block 11)

SAID = {  # what a person can write down
    PROMISED: "They promised to pay", SAYS_PAID: "They say they have paid", DISPUTED: "They say a bill is wrong",
    NOTED: "Something else worth knowing", PAUSED: "Do not remind them for a while",
}


def payment_badge(a: Account) -> tuple[str, str]:
    state = a.reminder.state if a.reminder else None
    if state == SENDING:
        return "Was it sent?", "red"
    if state == APPROVED:
        return "Approved, not sent", "orange"
    if a.hold:
        return ("Up to date", "green") if not a.late else ("On hold", "gray")
    return ("Reminder to read", "violet") if state == DRAFT else ("Late", "red")


def late_line(a: Account) -> str:
    bills = "1 late bill" if len(a.late) == 1 else f"{len(a.late)} late bills"
    usual = a.usual_delay
    habit = "" if usual is None else " They usually pay on time." if usual <= 0 else \
        f" They usually pay {days(usual)} late."
    return f"{bills}, the oldest {days(a.days_late)} late.{habit}"


def approach_line(p: Proposal) -> str:
    return {GENTLE: "Marlo suggests a friendly reminder", FIRM: "Marlo suggests a firmer reminder",
            CALL: "Marlo suggests that you call them",
            WAIT: f"Marlo suggests to wait until {p.wait_until:%d %b}" if p.wait_until else ""}[p.approach] \
        if p.lookups else "Marlo's standard reminder"


def note_line(note: Note) -> str:
    text = {
        PROMISED: lambda: f"Promised {rupees(note.amount)} by {note.until:%d %b}",
        DISPUTED: lambda: f"Says {note.order_id} is wrong",
        SAYS_PAID: lambda: "Says they have paid",
        PAUSED: lambda: f"No reminder before {note.until:%d %b}",
        NOTED: lambda: "Note",
    }[note.kind]()
    status = {KEPT: " (kept)", BROKEN: f" (not kept, {rupees(note.paid or Decimal(0))} came)", SETTLED: " (over)",
              REPLACED: " (a newer promise replaced it)", OPEN: ""}[note.status]
    return f"{note.at:%d %b}: {text}{status}" + (f". “{note.words}”" if note.words else "")


def payment_step(event: PaymentEvent) -> str:
    text = {
        "drafted": "Marlo wrote a reminder",
        "approved": f"{event.by} approved the reminder",
        "sending": f"{event.by} pressed send",
        "sent": f"Sent by {event.by}" + (" on WhatsApp" if event.detail.get("sent_as") else ""),
        "send_failed": "It did not go out",
        "dropped": f"{event.by} decided not to send it",
        "settled": f"{event.by} marked a note as over",
        "received": f"{event.by} recorded a payment",
        "receive_undone": f"{event.by} took payment {event.detail.get('payment')} back",
    }.get(event.action) or f"{SAID[event.action]}, noted by {event.by}"
    if event.action == "drafted" and event.detail.get("model"):
        text += f" ({event.detail['model']}, ${event.detail['cost_usd']})"
    if event.action == "received":
        d = event.detail
        text += f", {d['payment']}: {rupees(Decimal(d['amount']))} by {d['method']} on {date.fromisoformat(d['paid_on']):%d %b}"
    return text + (f": {event.reason}" if event.reason else "") + (
        f": “{one_line(event.detail['text'], 700)}”" if event.action == "approved" else "")


# Made-up messages to try the desk with. None of them calls the AI.

EXAMPLES = ("M001", "M048", "M027", "M043", "M025", "M061", "M070", "M035", "M007", "M067", "M001", "M028", "M065", "M054")
UNREAD = "M028"  # shows what happens when the AI is down
FOUND = {  # what the AI would answer about the unclear ones. The lookups and checks are real.
    "M048": ("habit", None, ["dal-toor"], None),
    "M043": ("habit", None, ["maggi-70"], "Namaste ji, wheel powder 2 packet ya 2 peti?"),
    "M054": ("past_order", "LT-1100", ["sugar", "atta-loose", "oil-soya-1l", "salt-tata"], None),
}


def _prepared(basis: str, order_id: str | None, products: list[str], question: str | None):
    def ask(model, steps, tools, only) -> Turn:
        if len(steps) == 1:
            name, values = "recent_orders", {"customer_id": re.search(r"Customer: (\S+)", steps[0]["content"][0]["text"])[1]}
        else:
            name, values = ANSWER, {"customer_id": None, "question": question, "findings": [
                {"line": 1, "basis": basis, "order_id": order_id, "product_ids": products}]}
        return Turn(({"type": "function_call", "id": name, "name": name, "arguments": values},))
    return ask


def add_examples(book: OrderBook) -> int:
    """Put some of the test bench's open messages on the desk, with their readings from the answer key."""
    cases = {case.message_id: case for case in load_open(book.shop)}
    for id_ in EXAMPLES:
        case = cases[id_]

        def reader(message: Message) -> Reply:
            if id_ == UNREAD:
                raise ReaderFailed("Example of the AI being down")
            return Reply(Form(case.is_order, tuple(FormItem(l.item, l.quantity, l.unit) for l in case.lines),
                              case.customer))
        investigate = make_investigator(ask=_prepared(*FOUND[id_]), server=sqlite_server(book.shop_id, book.database)) \
            if id_ in FOUND else None
        take(case.message, book, reader, investigator=investigate)
    return len(EXAMPLES)


def invoice_line(entry: Entry, book: OrderBook) -> str:
    bill = book.invoice(entry.order_id)
    if bill.status == "cancelled":
        return f"Draft invoice for {rupees(bill.total)}, cancelled"
    return f"Draft invoice: {rupees(bill.total)}, due {bill.due_date:%d %b %Y}"
