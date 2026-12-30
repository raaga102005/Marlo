"""Block 11, Payments: who is late, what they said about it, and which reminder a person approved.

    with OrderBook() as book:
        account = book.payments.account("balaji-mart")       what is late, and whether they may be reminded
        book.payments.promise("balaji-mart", Decimal(5000), date(2027, 1, 4), "Will send on Monday", by="Asha")
        book.payments.approve(draft_id, text, by="Asha")     only an approved reminder can go out

Plain code only. Which bills are late and for how much is counted from the shop's records each time. The words of a
reminder come from marlo/followup.py. No reminder leaves without a person: sending needs an approval with their name,
for exactly these words, and the bills must still be as they were.

Payments come from the shop's records (payments.csv), and a person can record one here with `receive`. A rebuild keeps
those, and leaves out a row of the spreadsheet that is the same payment.
"""

import json
import re
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from statistics import median_low
from typing import TYPE_CHECKING

from marlo.checker import rupees
from marlo.people import MARLO, person, reason
from marlo.records import ShopRecords
from marlo.records.lookups import DESK, Customer, Payment

if TYPE_CHECKING:
    from marlo.orderbook import OrderBook

REST = 3        # days to leave a customer in peace after a reminder
HABIT = 12      # how many of their last paid bills show a habit
FEWEST = 3      # and with fewer than this there is none
LONGEST_PAUSE = 60  # days

PROMISED, DISPUTED, SAYS_PAID, NOTED, PAUSED = "promised", "disputed", "says_paid", "noted", "paused"
METHODS = ("UPI", "cash", "bank", "cheque")
NOTES = (PROMISED, DISPUTED, SAYS_PAID, NOTED, PAUSED)
OPEN, KEPT, BROKEN, REPLACED, SETTLED = "open", "kept", "broken", "replaced", "settled"

DRAFT, APPROVED, SENDING, SENT, DROPPED = "draft", "approved", "sending", "sent", "dropped"
STANDS = {"drafted": DRAFT, "approved": APPROVED, "sending": SENDING, "send_failed": APPROVED, "sent": SENT,
          "dropped": DROPPED}


class NotNow(ValueError):
    """This reminder cannot be written, approved or sent as things stand. The text can be shown to a person."""


@dataclass(frozen=True)
class OpenBill:
    order_id: str
    order_date: date
    due_date: date
    amount: Decimal
    left: Decimal


@dataclass(frozen=True)
class PaidBill:
    order_id: str
    due_date: date
    paid_on: date  # the last payment

    @property
    def days_late(self) -> int:  # below zero when it was early
        return (self.paid_on - self.due_date).days


@dataclass(frozen=True)
class Note:
    """Something the customer said about paying, written down by a person."""
    note_id: str
    at: datetime
    kind: str                     # one of NOTES
    by: str
    words: str
    status: str                   # OPEN or SETTLED, and for a promise also KEPT, BROKEN or REPLACED
    order_id: str | None = None   # the bill they dispute
    amount: Decimal | None = None  # what they promised
    until: date | None = None     # the promised day, or the day a pause ends
    paid: Decimal | None = None   # what came in by the promised day


@dataclass(frozen=True)
class Proposal:
    """What Marlo suggests: how to go about it and the words. Made by marlo/followup.py."""
    approach: str                    # "gentle", "firm", "call" or "wait"
    text: str
    because: tuple[str, ...] = ()    # what the records say, in the words of plain code
    wait_until: date | None = None
    standard: bool = False           # Marlo's fixed text, not the AI's
    lookups: tuple[str, ...] = ()
    why_standard: str | None = None


@dataclass(frozen=True)
class Reminder:
    draft_id: int
    customer_id: str
    at: datetime
    state: str                       # DRAFT, APPROVED, SENDING, SENT or DROPPED
    proposal: Proposal
    text: str                        # as approved, else as drafted
    bills: tuple[tuple[str, Decimal], ...]  # what it asks for: order numbers and what is left of each
    approved_by: str | None = None
    sent_at: datetime | None = None
    trouble: str | None = None       # why it did not arrive


@dataclass(frozen=True)
class PaymentEvent:
    event_id: int
    at: datetime
    action: str  # one of NOTES or STANDS, or "settled", "received" or "receive_undone"
    by: str
    customer_id: str
    reason: str | None
    detail: dict


@dataclass(frozen=True)
class Account:
    """One customer's payments as they stand today."""
    customer: Customer
    shop_name: str
    today: date
    owed: Decimal
    bills: tuple[OpenBill, ...]     # not fully paid, oldest first
    paid_bills: tuple[PaidBill, ...]  # newest first
    notes: tuple[Note, ...]         # newest first
    reminder: Reminder | None       # the last one written
    last_sent: Reminder | None
    paid_since: Decimal             # since the last reminder was sent

    @property
    def late(self) -> tuple[OpenBill, ...]:
        return tuple(b for b in self.bills if b.due_date < self.today)

    @property
    def disputed(self) -> frozenset[str]:
        return frozenset(n.order_id for n in self.notes if n.kind == DISPUTED and n.status == OPEN)

    @property
    def to_ask(self) -> tuple[OpenBill, ...]:
        """What a reminder may ask for: late, and not in dispute."""
        return tuple(b for b in self.late if b.order_id not in self.disputed)

    @property
    def total(self) -> Decimal:
        return sum((b.left for b in self.to_ask), Decimal(0))

    @property
    def days_late(self) -> int:
        return (self.today - self.late[0].due_date).days if self.late else 0

    @property
    def usual_delay(self) -> int | None:
        """How many days after the due date they usually pay, if there are enough bills to tell."""
        last = self.paid_bills[:HABIT]
        return median_low(b.days_late for b in last) if len(last) >= FEWEST else None

    @property
    def hold(self) -> str | None:
        """Why this customer may not be reminded now."""
        def still(kind: str) -> Note | None:
            return next((n for n in self.notes if n.kind == kind and n.status == OPEN), None)
        if not self.late:
            return "Nothing is late."
        if still(SAYS_PAID):
            return "They say they have paid. Check that first."
        if not self.to_ask:
            return "They dispute every late bill. Settle that first."
        if promise := still(PROMISED):
            return f"They promised {rupees(promise.amount)} by {promise.until:%d %b}."
        if pause := still(PAUSED):
            return f"No reminder before {pause.until:%d %b}."
        if self.last_sent and (self.today - self.last_sent.sent_at.date()).days < REST:
            return f"Reminded on {self.last_sent.sent_at:%d %b}. Give them {REST} days."
        return None

    def fits(self, reminder: Reminder) -> bool:
        """Whether a reminder still asks for the right bills and amounts."""
        return reminder.bills == asked_for(self)


def asked_for(account: Account) -> tuple[tuple[str, Decimal], ...]:
    return tuple((b.order_id, b.left) for b in account.to_ask)


# Reading. Needs nothing but the shop's read-only records, so the agent's server uses it too.

def _events(shop: ShopRecords, customer_id: str | None = None) -> list[PaymentEvent]:
    return [PaymentEvent(id_, datetime.fromisoformat(at), action, by, customer, why, json.loads(detail))
            for id_, at, action, by, customer, why, detail in shop._rows(
                "SELECT payment_event_id, at, action, by, customer_id, reason, detail FROM payment_events "
                "WHERE shop_id = :shop AND :customer IN ('', customer_id) ORDER BY payment_event_id",
                customer=customer_id or "")]


def _notes(events: list[PaymentEvent], payments, today: date) -> tuple[Note, ...]:
    settled = {e.detail["note"] for e in events if e.action == SETTLED}
    said, notes = [e for e in events if e.action in NOTES], []
    promises = [e for e in said if e.action == PROMISED and e.event_id not in settled]
    for e in said:
        status, paid = SETTLED if e.event_id in settled else OPEN, None
        until = date.fromisoformat(e.detail["until"]) if "until" in e.detail else None
        amount = Decimal(e.detail["amount"]) if "amount" in e.detail else None
        if e.action == PROMISED:
            paid = sum((p.amount for p in payments if p.payment_id not in e.detail["known"]
                        and e.at.date() <= p.paid_on <= until), Decimal(0))
            if status == OPEN:
                newer = any(p.event_id > e.event_id and p.at.date() <= until for p in promises)
                status = KEPT if paid >= amount else REPLACED if newer else BROKEN if today > until else OPEN
        elif e.action == PAUSED and status == OPEN and today >= until:
            status = SETTLED
        notes.append(Note(f"N-{e.event_id}", e.at, e.action, e.by, e.reason or "", status, e.detail.get("order_id"),
                          amount, until, paid))
    return tuple(reversed(notes))


def _reminders(events: list[PaymentEvent]) -> list[Reminder]:
    """Every reminder, oldest first, as its events left it."""
    found: dict[int, dict] = {}
    for e in events:
        if e.action not in STANDS:
            continue
        if e.action == "drafted":
            p = e.detail["proposal"]
            wait = p["wait_until"] and date.fromisoformat(p["wait_until"])
            proposal = Proposal(**{**p, "wait_until": wait, "because": tuple(p["because"]),
                                   "lookups": tuple(p["lookups"])})
            found[e.event_id] = {"draft_id": e.event_id, "customer_id": e.customer_id, "at": e.at, "proposal": proposal, "text": proposal.text,
                                 "bills": tuple((id_, Decimal(left)) for id_, left in e.detail["bills"])}
        one = found[e.detail.get("draft", e.event_id)]
        one["state"] = STANDS[e.action]
        one["trouble"] = e.reason if e.action == "send_failed" else None
        if e.action == "approved":
            one |= {"text": e.detail["text"], "approved_by": e.by}
        one["sent_at"] = e.at if e.action == "sent" else None
    return [Reminder(**one) for one in found.values()]


def account(shop: ShopRecords, customer_id: str, today: date) -> Account:
    customer, history = shop.get_customer(customer_id), shop.payment_history(customer_id)
    [(name,)] = shop._rows("SELECT name FROM shops WHERE shop_id = :shop")
    # Money that belongs to no open bill, such as a payment on account, goes to the oldest bills first.
    known = {b.order_id for b in history.bills}
    spare = sum((p.amount for p in history.payments if p.order_id not in known), Decimal(0)) \
        + sum((max(b.paid - b.amount, Decimal(0)) for b in history.bills), Decimal(0))
    bills, paid_bills = [], []
    for b in sorted(reversed(history.bills), key=lambda b: b.due_date):
        left = max(b.amount - b.paid, Decimal(0))
        if left == 0:
            days = [p.paid_on for p in history.payments if p.order_id == b.order_id]
            if days:
                paid_bills.append(PaidBill(b.order_id, b.due_date, max(days)))
            continue
        used = min(left, spare)
        spare -= used
        if left > used:
            bills.append(OpenBill(b.order_id, b.order_date, b.due_date, b.amount, left - used))
    events = _events(shop, customer_id)
    reminders = _reminders(events)
    last_sent = next((r for r in reversed(reminders) if r.state == SENT), None)
    since = sum((p.amount for p in history.payments if last_sent and p.paid_on >= last_sent.sent_at.date()), Decimal(0))
    return Account(customer, re.sub(r"\s*\(.*\)$", "", name), today, shop.get_balance(customer_id).owed, tuple(bills),
                   tuple(reversed(paid_bills)), _notes(events, history.payments, today),
                   reminders[-1] if reminders else None, last_sent, since)


def newest_payment(shop: ShopRecords) -> date | None:
    """How far the records go. A customer who paid after this looks late and is not."""
    [(day,)] = shop._rows("SELECT max(paid_on) FROM payments WHERE shop_id = :shop")
    return day and date.fromisoformat(day)


class Payments:
    """The only part of Marlo that writes down promises, disputes and reminders. Rows are only ever added."""

    def __init__(self, book: "OrderBook"):
        self._book = book

    @property
    def today(self) -> date:
        return self._book.time().date()

    def account(self, customer_id: str) -> Account:
        return account(self._book.shop, customer_id, self.today)

    def accounts(self) -> list[Account]:
        """Everyone with a late bill, the most rupees first."""
        found = [self.account(c.customer_id) for c in self._book.shop.list_customers()]
        return sorted((a for a in found if a.late), key=lambda a: -sum(b.left for b in a.late))

    def history(self, customer_id: str | None = None) -> list[PaymentEvent]:
        return _events(self._book.shop, customer_id)

    def _event(self, customer_id: str, action: str, by: str, why: str | None = None, **detail) -> None:
        self._book._add("payment_events", at=self._book.time().isoformat(), action=action, by=by,
                        customer_id=customer_id, reason=why, detail=json.dumps(detail, ensure_ascii=False, default=str))

    # What the customer said

    def _note(self, customer_id: str, kind: str, words: str, by: str, **detail) -> Account:
        by = person(by)
        self._book.shop.get_customer(customer_id)
        with self._book._saving():
            self._event(customer_id, kind, by, (words or "").strip() or None, **detail)
        return self.account(customer_id)

    def _ahead(self, until: date | None, first: date, what: str) -> date:
        if until is None or not first <= until <= self.today + timedelta(LONGEST_PAUSE):
            raise ValueError(f"{what} must be a day from {first:%d %b} to "
                             f"{self.today + timedelta(LONGEST_PAUSE):%d %b %Y}")
        return until

    def promise(self, customer_id: str, amount: Decimal, until: date, words: str, by: str) -> Account:
        """They promised to pay this much by that day. Until then nobody reminds them."""
        if not amount or amount <= 0:
            raise ValueError("Write down how much they promised")
        self._ahead(until, self.today, "The promised day")
        known = [p.payment_id for p in self._book.shop.payment_history(customer_id).payments]
        return self._note(customer_id, PROMISED, words, by, amount=str(amount), until=until.isoformat(), known=known)

    def dispute(self, customer_id: str, order_id: str, words: str, by: str) -> Account:
        """They say this bill is wrong. No reminder asks for it until someone settles that."""
        now = self.account(customer_id)
        if order_id not in {b.order_id for b in now.bills}:
            raise ValueError("Choose the bill they dispute")
        if order_id in now.disputed:
            raise ValueError(f"{order_id} is in dispute already")
        return self._note(customer_id, DISPUTED, reason(words), by, order_id=order_id)

    def says_paid(self, customer_id: str, words: str, by: str) -> Account:
        """They say the money is there. Nobody reminds them until someone has looked."""
        return self._note(customer_id, SAYS_PAID, words, by)

    def note(self, customer_id: str, words: str, by: str) -> Account:
        return self._note(customer_id, NOTED, reason(words), by)

    def pause(self, customer_id: str, until: date, words: str, by: str) -> Account:
        """No reminder before this day."""
        self._ahead(until, self.today + timedelta(1), "The pause")
        return self._note(customer_id, PAUSED, words, by, until=until.isoformat())

    def settle(self, customer_id: str, note_id: str, by: str, words: str | None = None) -> Account:
        """This note is over: the dispute is cleared up, the payment was checked, or it was noted by mistake."""
        by = person(by)
        with self._book._saving():
            found = next((n for n in self.account(customer_id).notes if n.note_id == note_id), None)
            if found is None:
                raise ValueError("There is no such note")
            if found.status in (OPEN, BROKEN):  # a promise can also turn out to be noted by mistake
                self._event(customer_id, SETTLED, by, (words or "").strip() or None, note=int(note_id[2:]))
        return self.account(customer_id)

    # Payments that a person records

    def recorded(self, customer_id: str) -> list[Payment]:
        """Those recorded on the desk, newest first."""
        return [p for p in self._book.shop.payment_history(customer_id).payments if p.payment_id.startswith(DESK)]

    def receive(self, customer_id: str, amount: Decimal, paid_on: date, method: str, by: str,
                order_id: str | None = None) -> Account:
        """The customer has paid. Without an order number it goes to the oldest bills first."""
        by = person(by)
        if not amount or amount <= 0 or amount * 100 != int(amount * 100):
            raise ValueError("Write down how much they paid")
        if paid_on is None or not self.today - timedelta(365) <= paid_on <= self.today:
            raise ValueError("The day they paid must be today or earlier, and within a year")
        if method not in METHODS:
            raise ValueError("Choose how they paid")
        with self._book._saving():
            now = self.account(customer_id)
            if order_id is not None and order_id not in {b.order_id for b in now.bills}:
                raise ValueError("This bill is not open any more. Choose another, or none")
            if twin := next((p for p in self._book.shop.payment_history(customer_id).payments
                             if (p.paid_on, p.amount) == (paid_on, amount)), None):
                raise ValueError(f"{rupees(amount)} from {paid_on:%d %b} is in the records already, as {twin.payment_id}. "
                                 "Nothing was saved.")
            [(count,)] = self._book._rows("SELECT count(*) FROM payment_events WHERE shop_id = :shop AND action = 'received'")
            id_ = f"{DESK}{count + 1}"  # these events are never deleted, so no number comes twice
            self._book._add("payments", payment_id=id_, paid_on=paid_on.isoformat(), customer_id=customer_id,
                            order_id=order_id, amount_paise=int(amount * 100), method=method)
            self._event(customer_id, "received", by, payment=id_, amount=str(amount), paid_on=paid_on.isoformat(),
                        method=method, order_id=order_id)
            for note in now.notes:
                if note.kind == SAYS_PAID and note.status == OPEN:  # someone has looked, and it is there
                    self._event(customer_id, SETTLED, by, f"Payment {id_} was recorded", note=int(note.note_id[2:]))
        return self.account(customer_id)

    def undo_receive(self, customer_id: str, payment_id: str, by: str) -> Account:
        """It was recorded by mistake, or a cheque did not clear."""
        by = person(by)
        with self._book._saving():
            if payment_id not in {p.payment_id for p in self.recorded(customer_id)}:
                raise ValueError("Only a payment recorded on the desk can be taken back, and this one is not there")
            self._book._rows("DELETE FROM payments WHERE shop_id = :shop AND payment_id = :id", id=payment_id)
            self._event(customer_id, "receive_undone", by, payment=payment_id)
        return self.account(customer_id)

    # Reminders

    def keep_draft(self, seen: Account, proposal: Proposal, model: str | None = None,
                   cost_usd: Decimal | None = None) -> Reminder:
        """Keep what Marlo wrote for `seen`. It goes nowhere: a person has to approve it."""
        customer_id = seen.customer.customer_id
        with self._book._saving():
            now = self.account(customer_id)
            if now.hold:
                raise NotNow(now.hold)
            if now.reminder and now.reminder.state in (APPROVED, SENDING):
                raise NotNow("A reminder is already approved and not sent yet.")
            if asked_for(now) != asked_for(seen):
                raise NotNow("Their bills changed while Marlo was writing. Ask for a new reminder.")
            self._event(customer_id, "drafted", MARLO, proposal=asdict(proposal), bills=asked_for(now), model=model,
                        cost_usd=cost_usd)
        return self.account(customer_id).reminder

    def _find(self, draft_id: int) -> tuple[Account, Reminder]:
        rows = self._book._rows("SELECT customer_id FROM payment_events WHERE shop_id = :shop "
                                "AND payment_event_id = :id AND action = 'drafted'", id=draft_id)
        if not rows:
            raise NotNow("There is no such reminder.")
        now = self.account(rows[0][0])
        if now.reminder.draft_id != draft_id:
            raise NotNow("There is a newer reminder for this customer. Look at that one.")
        return now, now.reminder

    @staticmethod
    def _may_go(now: Account, reminder: Reminder) -> None:
        if now.hold:
            raise NotNow(f"Nothing was sent. {now.hold}")
        if not now.fits(reminder):
            raise NotNow("Nothing was sent, because their bills have changed since this was written. Ask for a new "
                         "reminder.")

    def approve(self, draft_id: int, text: str, by: str) -> Reminder:
        """A person has read these very words and wants the customer to get them."""
        by, text = person(by), (text or "").strip()
        if not text:
            raise ValueError("The reminder is empty")
        with self._book._saving():
            now, reminder = self._find(draft_id)
            if reminder.state != DRAFT:
                raise NotNow(f"This reminder is already {reminder.state}"
                             + (f", approved by {reminder.approved_by}." if reminder.approved_by else "."))
            self._may_go(now, reminder)
            self._event(now.customer.customer_id, "approved", by, draft=draft_id, text=text)
        return self._find(draft_id)[1]

    def start_sending(self, draft_id: int, by: str) -> Reminder:
        """Just before it goes to WhatsApp. Only one person gets through, so it cannot go out twice."""
        by = person(by)
        with self._book._saving():
            now, reminder = self._find(draft_id)
            if reminder.state != APPROVED:
                raise NotNow("Nothing was sent. " + (
                    "Nobody has approved this reminder." if reminder.state in (DRAFT, DROPPED)
                    else f"This reminder is already {reminder.state}."))
            self._may_go(now, reminder)
            self._event(now.customer.customer_id, "sending", by, draft=draft_id)
        return reminder

    def sent(self, draft_id: int, by: str, sent_as: str | None = None) -> Reminder:
        """It is with the customer. `sent_as` is WhatsApp's number for it, if Marlo sent it."""
        by = person(by)
        with self._book._saving():
            now, reminder = self._find(draft_id)
            if reminder.state not in (APPROVED, SENDING):
                raise NotNow("Nobody has approved this reminder." if reminder.state in (DRAFT, DROPPED)
                             else "It is already marked as sent.")
            self._event(now.customer.customer_id, "sent", by, draft=draft_id, sent_as=sent_as)
        return self._find(draft_id)[1]

    def not_sent(self, draft_id: int, why: str, by: str = MARLO) -> Reminder:
        """It did not go out, so it can be sent again."""
        with self._book._saving():
            now, reminder = self._find(draft_id)
            if reminder.state in (SENDING, SENT):
                self._event(now.customer.customer_id, "send_failed", by, why, draft=draft_id)
        return self._find(draft_id)[1]

    def failed_as(self, sent_as: str, why: str) -> bool:
        """WhatsApp says later that this message did not arrive. False if it was no reminder."""
        rows = self._book._rows("SELECT json_extract(detail, '$.draft') FROM payment_events WHERE shop_id = :shop "
                                "AND action = 'sent' AND json_extract(detail, '$.sent_as') = :sent", sent=sent_as)
        if rows:
            try:
                self.not_sent(int(rows[0][0]), why)
            except NotNow:  # a newer one has been written since
                pass
        return bool(rows)

    def drop(self, draft_id: int, by: str) -> Reminder:
        """Do not send it."""
        by = person(by)
        with self._book._saving():
            now, reminder = self._find(draft_id)
            if reminder.state not in (DRAFT, APPROVED):
                raise NotNow(f"This reminder is already {reminder.state}.")
            self._event(now.customer.customer_id, "dropped", by, draft=draft_id)
        return self._find(draft_id)[1]
