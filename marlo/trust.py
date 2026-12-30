"""Block 9, Trust: decides which orders Marlo may save without a person, from its track record.

    with OrderBook() as book:
        book.trust.record("mishra-tea")                       20 checked orders, 0 mistakes
        book.trust.raise_level("mishra-tea", by="Asha Agrawal")   the owner lets small orders pass
        book.trust.stop(by="Ravi Joshi")                      nothing passes any more, for anyone

Plain code only: the AI never judges itself. The track record is counted from the Order book's
history each time, so it cannot drift away from what happened. Only orders that a person looked at
count in Marlo's favour. A mistake counts wherever it is found.

Every order starts with a person. One passes only if everything in `judge` allows it, and it then
still waits (`OrderBook.choose`) and is judged again just before it is saved (`OrderBook.save_alone`).
"""

import json
import re
from collections.abc import Callable
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime
from decimal import ROUND_UP, Decimal
from typing import TYPE_CHECKING

from marlo.checker import rupees
from marlo.people import MARLO, person, reason
from marlo.records.lookups import _words

if TYPE_CHECKING:
    from marlo.orderbook import Entry, OrderBook

PRACTICE, ASK_ALWAYS, ASK_WHEN_RISKY = 0, 1, 2
LEVELS = {PRACTICE: "Practice", ASK_ALWAYS: "Ask always", ASK_WHEN_RISKY: "Ask when risky"}
HIGHEST = Decimal(50_000)  # the owner can lower the value that always needs a person, never raise it above this

# Words about prices and payments. Marlo cannot act on them, so a person reads the message.
MONEY = {word for text in (
    "rs rupee rupees rupay rupaye rupaiya inr price rate rates bhav bhaav daam discount sasta mehnga paid pay "
    "payment paise paisa upi gpay phonepe paytm neft cash udhar udhaar credit advance baki baaki hisab hisaab "
    "रुपये रुपए रुपया रुपे भाव दाम रेट छूट पैसे पैसा पेमेंट भुगतान उधार बाकी हिसाब").split() for word in _words(text)}


@dataclass(frozen=True)
class Settings:
    """The owner's numbers. All of them are starting guesses."""
    limit: Decimal = Decimal(50)              # most rupees at risk in an order nobody checks
    always_person: Decimal = Decimal(10_000)  # an order of this value or more always goes to a person
    streak: int = 20                          # checked orders in a row without a mistake before a customer may move up
    wait_minutes: int = 30                    # how long a passed order can still be stopped
    one_in: int = 10                          # one in this many goes to a person anyway, picked at random

    def __post_init__(self):
        for name in ("limit", "always_person"):
            object.__setattr__(self, name, Decimal(str(getattr(self, name))))
        for name, low, high, what in (
                ("limit", 0, 5_000, "The limit"), ("always_person", 0, HIGHEST, "The order value"),
                ("streak", 5, 1_000, "The number of orders in a row"), ("wait_minutes", 5, 1_440, "The wait"),
                ("one_in", 1, 50, "One in how many")):
            value = getattr(self, name)
            if not low <= value <= high:
                raise ValueError(f"{what} must be between {low} and {high}")
            if name in ("streak", "wait_minutes", "one_in") and value != int(value):
                raise ValueError(f"{what} must be a whole number")


@dataclass(frozen=True)
class Record:
    """How Marlo did on one customer's orders."""
    orders: int = 0    # orders a person checked, plus every order with a mistake
    mistakes: int = 0  # orders Marlo got wrong
    streak: int = 0    # checked orders since the last mistake

    def risk(self, total: Decimal) -> Decimal:
        """Rupees at risk: the chance of a mistake times the whole order value, rounded up to a paisa."""
        return (total * (self.mistakes + 1) / (self.orders + 2)).quantize(Decimal("0.01"), ROUND_UP)

    def largest(self, settings: Settings) -> Decimal:
        """The biggest order, in whole rupees, that stays within the owner's limits."""
        most = settings.limit * (self.orders + 2) / (self.mistakes + 1)
        return Decimal(int(min(most, max(settings.always_person - 1, Decimal(0)))))

    @property
    def chance(self) -> str:
        return f"{self.mistakes + 1} in {self.orders + 2}"


@dataclass(frozen=True)
class TrustEvent:
    at: datetime
    action: str  # settings_changed, stopped, allowed, report_accepted, raised or lowered
    by: str
    customer_id: str | None
    reason: str | None
    detail: dict | None


@dataclass(frozen=True)
class State:
    """Where trust stands now, worked out from its history."""
    settings: Settings = Settings()
    stopped: bool = False
    accepted: int | None = None  # the practice report the owner accepted last
    trusted: frozenset[str] = field(default=frozenset())

    def level(self, customer_id: str) -> int:
        if self.accepted is None:
            return PRACTICE
        return ASK_WHEN_RISKY if customer_id in self.trusted else ASK_ALWAYS


@dataclass(frozen=True)
class Verdict:
    alone: bool
    why: str
    trusted: bool = True  # False when this customer's orders all go to a person anyway


@dataclass(frozen=True)
class PracticeReport:
    report_id: int
    at: datetime
    read_by: str                # the AI model, or that the answers were prepared
    rows: tuple[dict, ...]      # one for each past message; every figure is counted from these

    def having(self, verdict: str) -> list[dict]:
        return [r for r in self.rows if r["verdict"] == verdict]


def _digits(phone: str | None) -> str | None:
    return re.sub(r"\D", "", phone)[-10:] if phone else None


class Trust:
    def __init__(self, book: "OrderBook"):
        self._book = book

    # Looking

    def history(self) -> list[TrustEvent]:
        return [TrustEvent(datetime.fromisoformat(at), action, by, customer, why, detail and json.loads(detail))
                for at, action, by, customer, why, detail in self._book._rows(
                    "SELECT at, action, by, customer_id, reason, detail FROM trust_events "
                    "WHERE shop_id = :shop ORDER BY trust_event_id")]

    def state(self) -> State:
        state, trusted = State(), set()
        for e in self.history():
            if e.action == "settings_changed":
                state = replace(state, settings=Settings(**e.detail))
            elif e.action in ("stopped", "allowed"):
                state = replace(state, stopped=e.action == "stopped")
            elif e.action == "report_accepted":
                state = replace(state, accepted=e.detail["report_id"])
            elif e.action == "raised":
                trusted.add(e.customer_id)
            elif e.action == "lowered":
                trusted.discard(e.customer_id)
        return replace(state, trusted=frozenset(trusted))

    def records(self) -> dict[str, Record]:
        """The track record with every customer who has one, counted from the Order book's history."""
        orders: dict[str, dict] = {}
        for id_, event, action, by, customer, mistake in self._book._rows(
                "SELECT order_id, event_id, action, by, json_extract(detail, '$.order.customer_id'), "
                "json_extract(detail, '$.marlos_mistake') FROM events WHERE shop_id = :shop AND action IN "
                "('checked', 'corrected', 'approved', 'rejected', 'cancelled', 'mistake_reported') ORDER BY event_id"):
            order = orders.setdefault(id_, {"customers": set(), "changed": False, "mistake": 0, "checked": 0})
            if customer:
                order["customers"].add(customer)
            if action == "corrected":
                order["changed"] = True
            if action == "approved" and by != MARLO:
                order["checked"], order["customer"] = event, customer
            if mistake in (1, "true"):  # SQLite's answer, and PostgreSQL's
                order["mistake"] = event
        clean, wrong = {}, {}
        for order in orders.values():
            if order["mistake"]:  # counts for the customer Marlo took it for, and for the right one
                for customer in order["customers"]:
                    wrong.setdefault(customer, []).append(order["mistake"])
            elif order["checked"] and not order["changed"]:
                clean.setdefault(order["customer"], []).append(order["checked"])
        return {c: Record(len(clean.get(c, ())) + len(wrong.get(c, ())), len(wrong.get(c, ())),
                          sum(event > max(wrong.get(c, [0])) for event in clean.get(c, ())))
                for c in {*clean, *wrong}}

    def record(self, customer_id: str) -> Record:
        return self.records().get(customer_id, Record())

    def why_not_raise(self, customer_id: str) -> str | None:
        """What still keeps this customer from level 2; None when the owner may move them up."""
        state, record = self.state(), self.record(customer_id)
        if state.accepted is None:
            return "Accept a practice report first."
        if customer_id in state.trusted:
            return "This customer is at level 2 already."
        if record.streak < state.settings.streak:
            return f"{record.streak} of {state.settings.streak} checked orders in a row without a mistake."
        return None

    # The decision

    def judge(self, entry: "Entry", pick: Callable[[int], bool] = lambda one_in: False) -> Verdict:
        """May this order be saved without a person? `pick` draws the ones that are checked at random."""
        order, state = entry.checked, self.state()
        if order is None or order.status != "clear" or order.customer_id is None:
            return Verdict(False, "Something in it needs a person.", False)
        if state.level(order.customer_id) != ASK_WHEN_RISKY:
            return Verdict(False, "Every order of this customer goes to a person.", False)
        if state.stopped:
            return Verdict(False, "Saving without a person is switched off.", False)
        settings, record = state.settings, self.record(order.customer_id)
        risk = record.risk(order.total)
        sums = (f"{rupees(order.total)} with a {record.chance} chance of a mistake is {rupees(risk)} at risk, and "
                f"your limit is {rupees(settings.limit)}. That chance comes from {record.orders} checked orders "
                f"with {record.mistakes or 'no'} mistake{'' if record.mistakes == 1 else 's'}.")
        others = self._other_messages(entry)
        if others:
            return Verdict(False, f"Another message from this customer, {others[0]}, may change this order.")
        if MONEY & set(_words(entry.message.text)):
            return Verdict(False, "The message says something about a price or a payment.")
        if entry.message.media:  # the rest of the checks compare with what the AI heard, not with what was said
            return Verdict(False, f"It came as a {entry.message.media.kind}, and only a person can tell whether Marlo "
                                  "got the words right.")
        moved = self._new_price(entry)
        if moved:
            return Verdict(False, moved)
        if order.total >= settings.always_person:
            return Verdict(False, f"Orders of {rupees(settings.always_person)} or more always need a person.")
        if risk > settings.limit:
            return Verdict(False, sums)
        if pick(settings.one_in):
            return Verdict(False, f"Picked at random: one in {settings.one_in} is checked by a person, so that "
                                  "mistakes are found.")
        return Verdict(True, sums)

    def _other_messages(self, entry: "Entry") -> list[str]:
        """Messages from the same customer that are still open, or came after this one."""
        phone = _digits(entry.message.sender)
        return [id_ for id_, sender, customer in self._book._rows(
            "SELECT order_id, sender, json_extract(checked, '$.customer_id') FROM requests "
            "WHERE shop_id = :shop AND order_id <> :id AND (status = 'waiting' OR rowid > "
            "(SELECT rowid FROM requests WHERE shop_id = :shop AND order_id = :id)) ORDER BY rowid",
            id=entry.order_id) if phone and _digits(sender) == phone or customer == entry.checked.customer_id]

    def _new_price(self, entry: "Entry") -> str | None:
        shop, customer = self._book.shop, entry.checked.customer_id
        for line in entry.checked.lines:
            last = next((i for o in shop.recent_orders(customer, line.product_id, 1000) for i in o.items
                         if (i.product_id, i.unit) == (line.product_id, line.unit)), None)
            if last and last.unit_price != line.price:
                return (f"{line.name} costs {rupees(line.price)} for one {line.unit} now. This customer last paid "
                        f"{rupees(last.unit_price)}.")
        return None

    # Changing it

    def _event(self, action: str, by: str, customer_id: str | None = None, why: str | None = None,
               detail: dict | None = None) -> None:
        self._book._add("trust_events", at=self._book.time().isoformat(), action=action, by=by,
                        customer_id=customer_id, reason=why,
                        detail=None if detail is None else json.dumps(detail, ensure_ascii=False, default=str))

    def _owner(self, name: str) -> str:
        name = person(name)
        if not any(p.name == name and p.role.casefold() == "owner" for p in self._book.shop.list_staff()):
            raise ValueError(f"Only the owner can do this, and {name} is not listed as the owner")
        return name

    def change_settings(self, settings: Settings, by: str) -> None:
        """New numbers count at once, also for orders that are waiting to be saved."""
        by = self._owner(by)
        with self._book._saving():
            if settings != self.state().settings:
                self._event("settings_changed", by, detail=asdict(settings))

    def stop(self, by: str) -> None:
        """Anyone in the shop can switch it off. Orders still in their wait go to a person."""
        by = person(by)
        with self._book._saving():
            if not self.state().stopped:
                self._event("stopped", by)
                self._book._end_holds(None, f"{by} switched off saving without a person.")

    def allow(self, by: str) -> None:
        """Switch it on again. Every customer keeps the level they had."""
        by = self._owner(by)
        with self._book._saving():
            if self.state().stopped:
                self._event("allowed", by)

    def raise_level(self, customer_id: str, by: str) -> None:
        by = self._owner(by)
        self._book.shop.get_customer(customer_id)
        with self._book._saving():
            why_not = self.why_not_raise(customer_id)
            if why_not:
                raise ValueError(why_not)
            self._event("raised", by, customer_id, detail=asdict(self.record(customer_id)))

    def lower_level(self, customer_id: str, by: str, why: str) -> None:
        """Back to level 1. Anyone may, because it only makes Marlo ask more."""
        by, why = person(by), reason(why)
        with self._book._saving():
            self._lower(customer_id, by, why)

    def _lower(self, customer_id: str, by: str, why: str) -> None:
        if customer_id in self.state().trusted:
            self._event("lowered", by, customer_id, why)
            self._book._end_holds(customer_id, f"This customer is back at level 1. {why}")

    def _mistake(self, order_id: str) -> None:
        """Marlo got this order wrong. Called by the Order book, inside the save that notes the mistake."""
        for (customer,) in self._book._rows(
                "SELECT DISTINCT json_extract(detail, '$.order.customer_id') FROM events WHERE shop_id = :shop "
                "AND order_id = :id AND action IN ('checked', 'corrected', 'approved')", id=order_id):
            if customer:
                self._lower(customer, MARLO, f"Marlo made a mistake in {order_id}.")

    # Practice reports, made by marlo/practice.py

    def save_report(self, read_by: str, rows: list[dict]) -> PracticeReport:
        with self._book._saving():
            [(last,)] = self._book._rows("SELECT coalesce(max(report_id), 0) FROM practice_reports WHERE shop_id = :shop")
            self._book._add("practice_reports", report_id=last + 1, at=self._book.time().isoformat(), read_by=read_by,
                            results=json.dumps(rows, ensure_ascii=False, default=str))
        return self.latest_report()

    def latest_report(self) -> PracticeReport | None:
        rows = self._book._rows("SELECT report_id, at, read_by, results FROM practice_reports WHERE shop_id = :shop "
                                "ORDER BY report_id DESC LIMIT 1")
        if not rows:
            return None
        id_, at, read_by, results = rows[0]
        return PracticeReport(id_, datetime.fromisoformat(at), read_by, tuple(json.loads(results)))

    def accept_report(self, report_id: int, by: str) -> None:
        """The owner has read it. Every customer moves from level 0 to level 1, where a person still approves all."""
        by = self._owner(by)
        with self._book._saving():
            report = self.latest_report()
            if report is None or report.report_id != report_id:
                raise ValueError("There is a newer practice report. Read that one first.")
            if self.state().accepted != report_id:
                self._event("report_accepted", by, detail={"report_id": report_id})
