"""Block 5, the Order book: the only part of Marlo that writes orders, invoices and history.

    with OrderBook() as book:
        entry = book.receive(Message("2 bori cheeni", "+91 00000 00001"))   gives it an order number
        entry = book.record_check(entry.order_id, checked)                  now a person can decide
        book.approve(entry.order_id, entry.check_number, by="Asha")         one order, one draft invoice
        book.deliver(entry.order_id, by="Asha")                             the goods have left the shop

Plain code only. Each call is saved whole or not at all, together with its line in the history.
Approving checks stock, price and credit again inside the same save, while no other order can be
saved, so two orders can never both be promised the last bag without a person seeing it.
"""

import json
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from datetime import date, datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from marlo.checker import check_draft, rupees
from marlo.forms import (ASK, DECIDE, NOTE, CheckedLine, CheckedOrder, Draft, DraftLine, Form, FormItem, Investigation,
                         Message, Problem, Suggestion)
from marlo.records import NotFound, RecordsUnavailable, ShopRecords
from marlo.records.lookups import DATABASE, _rupees, _words

INDIA = timezone(timedelta(hours=5, minutes=30))
MARLO = "Marlo"  # how the history names steps no person took
SAME_MESSAGE = timedelta(hours=24)


class CannotApprove(Exception):
    """The order is not ready: something in it is unknown, or nothing has been checked yet."""


class WrongStep(Exception):
    """This cannot be done to an order that stands where this one does. `entry` shows where that is."""

    def __init__(self, text: str, entry: "Entry"):
        super().__init__(text)
        self.entry = entry


class AlreadyDecided(Exception):
    """Someone approved or rejected this order before. `entry` shows how it stands."""

    def __init__(self, text: str, entry: "Entry"):
        super().__init__(text)
        self.entry = entry


class Changed(Exception):
    """The order is not what the person saw, so it was not saved. `entry` has it as it is now."""

    def __init__(self, text: str, entry: "Entry"):
        super().__init__(text)
        self.entry = entry


@dataclass(frozen=True)
class Entry:
    """One message and where its order stands."""
    order_id: str
    received_at: datetime
    message: Message
    status: str                    # "waiting", "approved", "rejected", "delivered" or "cancelled"
    duplicate_of: str | None       # an earlier order number with the same message
    form: Form | None              # what the AI read
    checked: CheckedOrder | None   # the latest check, with any correction
    check_number: int              # which check that is; approve() asks for it
    question: str | None = None    # what the customer was asked, while nobody has the answer
    reply: str | None = None       # what the customer answered, until the order is corrected
    suggestion: Suggestion | None = None  # what the Investigator made of this very check


@dataclass(frozen=True)
class Event:
    at: datetime
    action: str  # received, read, read_failed, checked, investigated, investigation_failed, asked, replied, corrected, changed, approved, rejected,
                 # delivered, delivery_undone, cancelled or mistake_reported
    by: str
    reason: str | None
    model: str | None
    cost_usd: Decimal | None
    detail: dict | None


@dataclass(frozen=True)
class Invoice:
    """A draft bill. Its lines are the approved order's lines."""
    order_id: str
    created_at: datetime
    due_date: date
    total: Decimal
    status: str  # "draft", or "cancelled" with its order


@dataclass(frozen=True)
class Decision:
    entry: Entry
    by: str              # who decided it first
    at: datetime
    already_done: bool   # True when this call changed nothing
    invoice: Invoice | None = None


def _dump(value) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def _load_form(text: str | None) -> Form | None:
    if text is None:
        return None
    form = json.loads(text)
    return Form(form["is_order"], tuple(FormItem(**i) for i in form["items"]), form["customer"])


def _load_checked(text: str | None) -> CheckedOrder | None:
    if text is None:
        return None
    order = json.loads(text)
    lines = [{k: Decimal(v) if v is not None and k in ("quantity", "price", "total") else v
              for k, v in line.items()} for line in order["lines"]]
    problems = [{**p, "choices": tuple(p["choices"])} for p in order["problems"]]
    return CheckedOrder(order["is_order"], tuple(CheckedLine(**l) for l in lines), order["customer_id"],
                        Decimal(order["total"]), tuple(Problem(**p) for p in problems))


def _load_suggestion(text: str | None, check_number: int) -> Suggestion | None:
    """The suggestion, unless the order has been changed since it was made."""
    if text is None:
        return None
    detail = json.loads(text)
    if detail["check_number"] != check_number:
        return None
    found, draft = detail["suggestion"], detail["suggestion"]["draft"]
    return Suggestion(draft and Draft(draft["is_order"], tuple(DraftLine(**l) for l in draft["lines"]),
                                      draft["customer_id"]),
                      tuple(found["evidence"]), found["question"], tuple(found["lookups"]))


def _scaled(value: Decimal, scale: int) -> int:
    whole = value * scale
    if whole != whole.to_integral_value():
        raise ValueError(f"{value} is too exact to save")
    return int(whole)


def _person(name: str) -> str:
    name = (name or "").strip()
    if not name or name.casefold() == MARLO.casefold():
        raise ValueError("A decision needs the name of the person who made it")
    return name


def _reason(text: str) -> str:
    if not (text or "").strip():
        raise ValueError("Give a reason")
    return text.strip()


def _with_warnings(entry: Entry, order: CheckedOrder) -> CheckedOrder:
    """Add what only the message can tell: that it came twice, or that it names another customer."""
    if not order.is_order:
        return order
    problems, before = list(order.problems), entry.checked
    if before and before.customer_id == order.customer_id:  # else a person has picked the customer
        problems += [p for p in before.problems if p.kind == "other_customer"]
    if entry.duplicate_of:
        problems.append(Problem(DECIDE, "possible_duplicate", f"The same message came in as {entry.duplicate_of}, "
                                "less than a day earlier."))
    return replace(order, problems=tuple(problems))


def _check_again(entry: Entry, shop: ShopRecords) -> CheckedOrder:
    """The same order at this moment's price, stock and credit."""
    seen = entry.checked
    fresh = _with_warnings(entry, check_draft(seen.draft, shop))
    lines = tuple(replace(new, written=old.written) for old, new in zip(seen.lines, fresh.lines))
    return replace(fresh, lines=lines, problems=(
        *(p for p in seen.problems if p.kind == "spelling"), *fresh.problems))


def _differences(seen: CheckedOrder, now: CheckedOrder) -> list[str]:
    """What a person must see before their approval of `seen` can count for `now`."""
    found = [f"{new.name} is now {rupees(new.price)} for one {new.unit}. It was {rupees(old.price)}."
             for old, new in zip(seen.lines, now.lines) if old.price != new.price]
    known = {p.text for p in seen.problems if p.level == DECIDE}
    return found + [p.text for p in now.problems if p.level != NOTE and p.text not in known]


class OrderBook:
    def __init__(self, shop_id: str = "kirana", database: Path = DATABASE,
                 now: Callable[[], datetime] = lambda: datetime.now(INDIA)):
        self.shop_id = shop_id
        self.database = Path(database)
        self._now = now
        self.shop = ShopRecords(shop_id, database)  # its own read-only connection
        try:
            self._db = sqlite3.connect(f"{Path(database).resolve().as_uri()}?mode=rw", uri=True,
                                       isolation_level=None)
        except sqlite3.Error as e:
            self.shop.close()
            raise RecordsUnavailable(str(e)) from e
        try:
            self._db.execute("PRAGMA foreign_keys = ON")
            if self._rows("PRAGMA user_version") != [(2,)]:
                raise RecordsUnavailable("This database is from an older Marlo. Your orders are safe. Run: python -m marlo.records.build")
        except Exception:
            self.close()
            raise

    def close(self) -> None:
        self._db.close()
        self.shop.close()

    def __enter__(self) -> "OrderBook":
        return self

    def __exit__(self, *_) -> None:
        self.close()

    # Saving

    @contextmanager
    def _saving(self) -> Iterator[None]:
        """Everything inside is saved together or not at all, and only one save runs at a time."""
        try:
            self._db.execute("BEGIN IMMEDIATE")
            yield
            self._db.execute("COMMIT")
        except sqlite3.Error as e:
            raise RecordsUnavailable(f"Nothing was saved: {e}") from e
        finally:
            if self._db.in_transaction:
                self._db.execute("ROLLBACK")

    def _rows(self, sql: str, **values) -> list[tuple]:
        try:
            return self._db.execute(sql, {"shop": self.shop_id, **values}).fetchall()
        except sqlite3.Error as e:
            raise RecordsUnavailable(str(e)) from e

    def _add(self, table: str, **values) -> None:
        values = {"shop_id": self.shop_id, **values}
        self._db.execute(f"INSERT INTO {table} ({', '.join(values)}) VALUES ({', '.join('?' * len(values))})",
                         list(values.values()))

    def _event(self, order_id: str, action: str, by: str = MARLO, reason: str | None = None,
               detail: dict | None = None, model: str | None = None, cost_usd: Decimal | None = None) -> datetime:
        at = self._now().astimezone(INDIA)
        self._add("events", order_id=order_id, at=at.isoformat(), action=action, by=by, reason=reason, model=model,
                  cost_usd=None if cost_usd is None else str(cost_usd),
                  detail=None if detail is None else _dump(detail))
        return at

    def _save_check(self, entry: Entry, checked: CheckedOrder, action: str, by: str = MARLO,
                    reason: str | None = None, **detail) -> None:
        number = entry.check_number + 1
        self._rows("UPDATE requests SET checked = :checked, check_number = :number "
                   "WHERE shop_id = :shop AND order_id = :id",
                   checked=_dump(asdict(checked)), number=number, id=entry.order_id)
        self._event(entry.order_id, action, by, reason,
                    {"check_number": number, "status": checked.status, **detail, "order": asdict(checked)})

    def _waiting(self, order_id: str) -> Entry:
        entry = self.get(order_id)
        if entry.status != "waiting":
            raise AlreadyDecided(f"{order_id} is already {entry.status}", entry)
        return entry

    # Steps before a decision

    def receive(self, message: Message) -> Entry:
        """Give a message its order number. The same words from the same sender within a day are marked."""
        with self._saving():
            at = self._now().astimezone(INDIA)
            earlier = [id_ for id_, text, when in self._rows(
                "SELECT order_id, message, received_at FROM requests WHERE shop_id = :shop "
                "AND sender IS :sender ORDER BY rowid DESC", sender=message.sender)
                if at - datetime.fromisoformat(when) <= SAME_MESSAGE and _words(text) == _words(message.text)]
            [(count,)] = self._rows("SELECT count(*) FROM requests WHERE shop_id = :shop")
            order_id = f"ORD-{count + 1}"  # requests are never deleted
            self._add("requests", order_id=order_id, received_at=at.isoformat(), sender=message.sender,
                      message=message.text, status="waiting", duplicate_of=earlier[0] if earlier else None)
            self._event(order_id, "received")
        return self.get(order_id)

    def record_reading(self, order_id: str, form: Form, model: str | None = None,
                       cost_usd: Decimal | None = None) -> Entry:
        """Keep what the Reader made of the message."""
        with self._saving():
            self._waiting(order_id)
            self._rows("UPDATE requests SET form = :form WHERE shop_id = :shop AND order_id = :id",
                       form=_dump(asdict(form)), id=order_id)
            self._event(order_id, "read", detail=asdict(form), model=model, cost_usd=cost_usd)
        return self.get(order_id)

    def record_failure(self, order_id: str, why: str, model: str | None = None) -> Entry:
        """The AI gave no usable answer. The order stays, for a person to type in with correct()."""
        with self._saving():
            self._waiting(order_id)
            self._event(order_id, "read_failed", reason=why, model=model)
        return self.get(order_id)

    def record_check(self, order_id: str, checked: CheckedOrder) -> Entry:
        """Keep what the Checker found. From here a person can approve, correct or reject."""
        with self._saving():
            entry = self._waiting(order_id)
            self._save_check(entry, _with_warnings(replace(entry, checked=None), checked), "checked")
        return self.get(order_id)

    def record_investigation(self, order_id: str, found: Investigation, model: str | None = None) -> Entry:
        """Keep what the Investigator suggests. The order itself stays as it is until a person changes it."""
        with self._saving():
            entry = self._waiting(order_id)
            self._event(order_id, "investigated", model=model, cost_usd=found.cost_usd,
                        detail={"check_number": entry.check_number, "suggestion": asdict(found.suggestion)})
        return self.get(order_id)

    def record_no_suggestion(self, order_id: str, why: str, model: str | None = None) -> Entry:
        """The Investigator failed. A person works the order out, as without it."""
        with self._saving():
            self._waiting(order_id)
            self._event(order_id, "investigation_failed", reason=why, model=model)
        return self.get(order_id)

    @staticmethod
    def _as_seen(entry: Entry, check_number: int | None) -> None:
        if check_number not in (None, entry.check_number):
            raise Changed(f"Someone has changed {entry.order_id} since you opened it. Nothing was saved.", entry)

    def ask_customer(self, order_id: str, question: str, by: str, check_number: int | None = None) -> Entry:
        """Note what a person asked the customer. Marlo sends nothing. The order can still be decided meanwhile."""
        by = _person(by)
        if not (question or "").strip():
            raise ValueError("Write down what you asked")
        with self._saving():
            entry = self._waiting(order_id)
            self._as_seen(entry, check_number)
            if entry.question != question.strip():  # the same one again is a repeated request
                self._event(order_id, "asked", by, question.strip())
        return self.get(order_id)

    def customer_replied(self, order_id: str, reply: str, by: str) -> Entry:
        """Keep the customer's answer with the order. A person still puts it into the order with correct()."""
        by = _person(by)
        if not (reply or "").strip():
            raise ValueError("Write down what the customer answered")
        with self._saving():
            entry = self._waiting(order_id)
            if entry.question is None:
                raise WrongStep(f"No question to the customer is open for {order_id}. Nothing was saved.", entry)
            self._event(order_id, "replied", by, reply.strip())
        return self.get(order_id)

    # Decisions

    def correct(self, order_id: str, draft: Draft, by: str, reason: str, marlos_mistake: bool,
                check_number: int | None = None) -> Entry:
        """Replace the order with a person's version and check it. It still has to be approved.

        `marlos_mistake` is False when the customer changed their mind, so that later it does not
        count against Marlo. With `check_number`, the check the person was looking at, nobody can
        overwrite a colleague's change they have not seen.
        """
        by, reason = _person(by), _reason(reason)
        with self._saving():
            entry = self._waiting(order_id)
            self._as_seen(entry, check_number)
            checked = _with_warnings(entry, check_draft(draft, self.shop))
            self._save_check(entry, checked, "corrected", by, reason, marlos_mistake=bool(marlos_mistake))
        return self.get(order_id)

    def approve(self, order_id: str, check_number: int, by: str, reason: str | None = None) -> Decision:
        """Save the order and its draft invoice, once.

        `check_number` is the check the person was looking at. If anything they should see has changed
        since, nothing is approved and Changed is raised with the new check. Approving twice changes
        nothing and returns the first decision.
        """
        by, changed = _person(by), None
        with self._saving():
            entry = self.get(order_id)
            if entry.status in ("approved", "delivered"):
                return self._decision(entry, already_done=True, action="approved")
            self._waiting(order_id)
            seen = entry.checked
            if seen is None:
                raise CannotApprove(f"{order_id} has not been checked yet")
            if check_number != entry.check_number:
                changed = ["Someone has changed this order since you opened it."]
            elif seen.status in ("not an order", "unclear"):
                raise CannotApprove(f"{order_id} is {seen.status}. " + " ".join(
                    p.text for p in seen.problems if p.level == ASK))
            elif seen.customer_id is None:
                raise CannotApprove(f"{order_id} has no customer yet. Choose one first.")
            else:
                fresh = _check_again(entry, self.shop)
                changed = _differences(seen, fresh)
                if changed:
                    self._save_check(entry, fresh, "changed", reason=" ".join(changed))
                else:
                    self._save_order(entry, fresh, by, reason)
        if changed:
            raise Changed(f"{order_id} was not approved. " + " ".join(changed), self.get(order_id))
        return self._decision(self.get(order_id), already_done=False)

    def _save_order(self, entry: Entry, order: CheckedOrder, by: str, reason: str | None) -> None:
        order_id = entry.order_id
        accepted = [p.text for p in order.problems if p.level == DECIDE]
        at = self._event(order_id, "approved", by, (reason or "").strip() or None,
                         {"check_number": entry.check_number, "accepted": accepted, "order": asdict(order)})
        self._add("orders", order_id=order_id, customer_id=order.customer_id, order_date=at.date().isoformat(),
                  status="approved")
        for number, line in enumerate(order.lines, start=1):
            self._add("order_items", order_id=order_id, line=number, product_id=line.product_id, unit=line.unit,
                      quantity_milli=_scaled(line.quantity, 1000), unit_price_paise=_scaled(line.price, 100))
        due = at.date() + timedelta(self.shop.get_customer(order.customer_id).credit_days)
        self._add("invoices", order_id=order_id, created_at=at.isoformat(), due_date=due.isoformat(),
                  total_paise=_scaled(order.total, 100), status="draft")
        self._rows("UPDATE requests SET status = 'approved', checked = :checked "
                   "WHERE shop_id = :shop AND order_id = :id", checked=_dump(asdict(order)), id=order_id)

    def reject(self, order_id: str, by: str, reason: str, check_number: int | None = None) -> Decision:
        """Close it without an order. Also for greetings, payments and other messages that are not orders."""
        by, reason = _person(by), _reason(reason)
        with self._saving():
            entry = self.get(order_id)
            if entry.status == "rejected":
                return self._decision(entry, already_done=True)
            self._as_seen(self._waiting(order_id), check_number)
            self._rows("UPDATE requests SET status = 'rejected' WHERE shop_id = :shop AND order_id = :id",
                       id=order_id)
            self._event(order_id, "rejected", by, reason)
        return self._decision(self.get(order_id), already_done=False)

    def _decision(self, entry: Entry, already_done: bool, action: str | None = None) -> Decision:
        event = [e for e in self.history(entry.order_id) if e.action == (action or entry.status)][-1]
        invoice = None if entry.status in ("waiting", "rejected") else self.invoice(entry.order_id)
        return Decision(entry, event.by, event.at, already_done, invoice)

    # After approval

    def _move(self, entry: Entry, now: str, to: str, action: str, by: str, reason: str | None = None) -> None:
        if entry.status != now:
            raise WrongStep(f"{entry.order_id} is {entry.status}, not {now}. Nothing was saved.", entry)
        self._rows("UPDATE orders SET status = :to WHERE shop_id = :shop AND order_id = :id",
                   to=to, id=entry.order_id)
        self._event(entry.order_id, action, by, reason)

    def deliver(self, order_id: str, by: str) -> Decision:
        """The goods have left: they come off the stock, and the customer owes for them."""
        by = _person(by)
        with self._saving():
            entry = self.get(order_id)
            if entry.status == "delivered":
                return self._decision(entry, already_done=True)
            self._move(entry, "approved", "delivered", "delivered", by)
            gone: dict[str, Decimal] = {}
            for line in entry.checked.lines:
                size = next(u.size for u in self.shop.get_product(line.product_id).units if u.unit == line.unit)
                gone[line.product_id] = gone.get(line.product_id, Decimal(0)) + line.quantity * size
            for product_id, amount in gone.items():
                self._add("deliveries", order_id=order_id, product_id=product_id,
                          quantity_milli=int((amount * 1000).to_integral_value(ROUND_HALF_UP)))
        return self._decision(self.get(order_id), already_done=False)

    def undo_delivery(self, order_id: str, by: str, reason: str) -> Decision:
        """It was marked delivered by mistake, or came back. It holds stock and credit again."""
        by, reason = _person(by), _reason(reason)
        with self._saving():
            self._move(self.get(order_id), "delivered", "approved", "delivery_undone", by, reason)
            self._rows("DELETE FROM deliveries WHERE shop_id = :shop AND order_id = :id", id=order_id)
        return self._decision(self.get(order_id), already_done=False, action="delivery_undone")

    def cancel(self, order_id: str, by: str, reason: str) -> Decision:
        """Call off an approved order. Its stock and credit are free again, and its invoice is cancelled."""
        by, reason = _person(by), _reason(reason)
        with self._saving():
            entry = self.get(order_id)
            if entry.status == "cancelled":
                return self._decision(entry, already_done=True)
            self._move(entry, "approved", "cancelled", "cancelled", by, reason)
            self._rows("UPDATE invoices SET status = 'cancelled' WHERE shop_id = :shop AND order_id = :id",
                       id=order_id)
        return self._decision(self.get(order_id), already_done=False)

    def report_mistake(self, order_id: str, by: str, reason: str, marlos_mistake: bool) -> Entry:
        """Something in an approved order turned out wrong. It only goes in the history, for block 9."""
        by, reason = _person(by), _reason(reason)
        with self._saving():
            entry = self.get(order_id)
            if entry.status in ("waiting", "rejected"):
                raise WrongStep(f"{order_id} is {entry.status}, so there is no saved order to report.", entry)
            self._event(order_id, "mistake_reported", by, reason, {"marlos_mistake": bool(marlos_mistake)})
        return self.get(order_id)

    # Looking things up

    _ENTRY = ("SELECT * FROM (SELECT r.order_id, received_at, message, sender, coalesce(o.status, r.status) AS status, "
              "duplicate_of, form, checked, check_number, talk.action, talk.reason, found.detail "
              "FROM requests r LEFT JOIN orders o USING (shop_id, order_id) "
              # the latest of these for each order: SQLite takes the other columns from the row with the max
              "LEFT JOIN (SELECT order_id, action, reason, max(event_id) FROM events WHERE shop_id = :shop "
              "AND action IN ('asked', 'replied', 'corrected') GROUP BY order_id) talk USING (order_id) "
              "LEFT JOIN (SELECT order_id, detail, max(event_id) FROM events WHERE shop_id = :shop "
              "AND action = 'investigated' GROUP BY order_id) found USING (order_id) "
              "WHERE r.shop_id = :shop ORDER BY r.rowid) ")

    @staticmethod
    def _entry(row: tuple) -> Entry:
        order_id, received_at, text, sender, status, duplicate_of, form, checked, number, talk, words, found = row
        return Entry(order_id, datetime.fromisoformat(received_at), Message(text, sender), status, duplicate_of,
                     _load_form(form), _load_checked(checked), number,
                     words if talk == "asked" else None, words if talk == "replied" else None,
                     _load_suggestion(found, number))

    def get(self, order_id: str) -> Entry:
        rows = self._rows(self._ENTRY + "WHERE order_id = :id", id=order_id)
        if not rows:
            raise NotFound(f"No order {order_id!r} in the order book")
        return self._entry(rows[0])

    def entries(self, status: str | None = None) -> list[Entry]:
        """All of them, or only those with one status. Oldest first."""
        return [self._entry(row) for row in self._rows(
            self._ENTRY + "WHERE :status IS NULL OR status = :status", status=status)]

    def history(self, order_id: str) -> list[Event]:
        """Every step of one order, oldest first."""
        self.get(order_id)
        return [Event(datetime.fromisoformat(at), action, by, reason, model,
                      None if cost is None else Decimal(cost), None if detail is None else json.loads(detail))
                for at, action, by, reason, model, cost, detail in self._rows(
                    "SELECT at, action, by, reason, model, cost_usd, detail FROM events "
                    "WHERE shop_id = :shop AND order_id = :id ORDER BY event_id", id=order_id)]

    def invoice(self, order_id: str) -> Invoice:
        rows = self._rows("SELECT order_id, created_at, due_date, total_paise, status FROM invoices "
                          "WHERE shop_id = :shop AND order_id = :id", id=order_id)
        if not rows:
            raise NotFound(f"No invoice for {order_id!r}")
        id_, created, due, total, status = rows[0]
        return Invoice(id_, datetime.fromisoformat(created), date.fromisoformat(due), _rupees(total), status)
