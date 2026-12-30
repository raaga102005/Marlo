"""What the Approval desk (block 6) shows and in which words. The screen itself is approval_desk.py."""

import re
from decimal import Decimal

from marlo.bench.cases import load_open
from marlo.checker import rupees
from marlo.flow import take
from marlo.forms import ASK, DECIDE, Form, FormItem, Message, Reply
from marlo.orderbook import Entry, Event, OrderBook
from marlo.reader import ReaderFailed
from marlo.records import ShopRecords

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
NOT_AN_ORDER = "Not an order"
REJECTIONS = (NOT_AN_ORDER, "The customer called it off", "Duplicate of another order", "We cannot supply it",
              "Credit not allowed", "Another reason")
CANCELLATIONS = ("The customer called it off", "We cannot supply it", "Approved by mistake", "Another reason")
MISTAKES = {"Marlo got it wrong": True, "We did, or the customer did": False}

BADGES = {  # what the list says about an order, and its colour
    "not read": ("Type it in", "red"),
    "unclear": ("Needs an answer", "violet"),
    "asked": ("Waiting for the customer", "yellow"),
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
    return "asked" if entry.status == "waiting" and entry.question else needs(entry)


def needs(entry: Entry) -> str:
    """The same, but for an order whose customer was asked, still what the order needs."""
    if entry.status != "waiting":
        return entry.status
    return entry.checked.status if entry.checked else "not read"


def queue(entries: list[Entry]) -> list[Entry]:
    """Waiting orders in the order to look at them: value unknown, then most rupees, then the rest.

    Orders waiting for a customer come after those a person can work on now.

    Block 9 puts the chance of a mistake into this. Until then every order counts as equally likely
    to be wrong, so the biggest one has the most rupees at risk.
    """
    def key(entry: Entry):
        checked = entry.checked
        if checked and not checked.is_order:
            return 3, Decimal(0)
        if entry.question:
            return 2, -(checked.total if checked else Decimal(0))
        return (1, -checked.total) if checked and checked.total else (0, Decimal(0))
    return sorted(entries, key=key)


def headline(entry: Entry) -> str | None:
    """The first thing to know about a waiting order, for the list."""
    if entry.status != "waiting":
        return None
    if entry.question or entry.reply:
        return one_line(f"Asked: {entry.question}" if entry.question else f"The customer answered: {entry.reply}")
    if not entry.checked:
        return None
    problems = sorted((p for p in entry.checked.problems if p.level in (ASK, DECIDE)),
                      key=lambda p: p.level != ASK)
    more = f" (and {len(problems) - 1} more)" if len(problems) > 1 else ""
    return problems[0].text + more if problems else None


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
        "asked": f"{event.by} asked the customer",
        "replied": f"The customer answered, noted by {event.by}",
        "corrected": f"Changed by {event.by}",
        "changed": "Not approved, because something had changed",
        "approved": f"Approved by {event.by}",
        "rejected": f"Rejected by {event.by}",
        "delivered": f"Marked delivered by {event.by}",
        "delivery_undone": f"Delivery undone by {event.by}",
        "cancelled": f"Cancelled by {event.by}",
        "mistake_reported": f"Mistake reported by {event.by}",
    }.get(event.action, f"{event.action} by {event.by}")
    if event.model:
        text += f" ({event.model}" + (f", ${event.cost_usd}" if event.cost_usd else "") + ")"
    if event.action == "checked":
        text += f": {BADGES[detail['status']][0].lower()}"
    if event.reason:
        text += f": {event.reason}"
    if detail.get("marlos_mistake"):
        text += " (counts as Marlo's mistake)"
    if detail.get("accepted"):
        text += ". Accepted: " + " ".join(detail["accepted"])
    return text


# Made-up messages to try the desk with. None of them calls the AI.

EXAMPLES = ("M001", "M048", "M027", "M043", "M025", "M061", "M070", "M035", "M007", "M067", "M001", "M028", "M065")
UNREAD = "M028"  # shows what happens when the AI is down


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
        take(case.message, book, reader)
    return len(EXAMPLES)


def invoice_line(entry: Entry, book: OrderBook) -> str:
    bill = book.invoice(entry.order_id)
    if bill.status == "cancelled":
        return f"Draft invoice for {rupees(bill.total)}, cancelled"
    return f"Draft invoice: {rupees(bill.total)}, due {bill.due_date:%d %b %Y}"
