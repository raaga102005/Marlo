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
import secrets
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal

from marlo.checker import check_draft, rupees
from marlo.forms import (ASK, DECIDE, NOTE, CheckedLine, CheckedOrder, Draft, DraftLine, Form, FormItem, Investigation,
                         Media, Message, Problem, Suggestion)
from marlo.media import UNHEARD, folder_for
from marlo.payments import Payments
from marlo.people import INDIA, MARLO
from marlo.people import person as _person, reason as _reason
from marlo.records import NotFound, RecordsUnavailable, ShopRecords
from marlo.records import store
from marlo.records.lookups import DATABASE, _rupees, _words
from marlo.trust import Trust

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
    held_until: datetime | None = None    # when Marlo saves it without a person, unless one steps in
    unchecked: bool = False               # Marlo saved it, and no person looked at it first
    heard: str | None = None              # what the AI wrote down from the voice note or photo
    source: str | None = None             # where it came from, such as "whatsapp:wamid.1"
    reply_media: Media | None = None      # the customer's answer, if that was a voice note or photo
    not_sent: str | None = None           # why the question to the customer did not arrive


@dataclass(frozen=True)
class Event:
    at: datetime
    action: str  # received, read, read_failed, checked, investigated, investigation_failed, held, sent_to_person,
                 # hold_ended, asked, replied, corrected, changed, approved, rejected, delivered, delivery_undone,
                 # cancelled, mistake_reported, heard, ask_failed, tally_sent, tally_refused or tally_again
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


def _load_media(value: str | dict | None) -> Media | None:
    value = json.loads(value) if isinstance(value, str) else value
    return Media(**value) if value else None


def _scaled(value: Decimal, scale: int) -> int:
    whole = value * scale
    if whole != whole.to_integral_value():
        raise ValueError(f"{value} is too exact to save")
    return int(whole)


def _with_caption(caption: str, heard: str | None) -> str:
    return "\n".join(part for part in (caption, heard) if part)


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
    def __init__(self, shop_id: str = "kirana", database: store.Where = DATABASE,
                 now: Callable[[], datetime] = lambda: datetime.now(INDIA),
                 pick: Callable[[int], bool] = lambda one_in: secrets.randbelow(one_in) == 0):
        """`pick` draws the one order in so many that a person checks at random."""
        self.shop_id = shop_id
        self.trust = Trust(self)
        self.payments = Payments(self)
        self._pick = pick
        self.database = store.place(database)
        self.media = folder_for(self.database, shop_id)
        self._now = now
        self.shop = ShopRecords(shop_id, database)  # its own read-only connection
        try:
            self._db = store.connect(self.database, shop_id, write=True)
        except store.Errors as e:
            self.shop.close()
            raise RecordsUnavailable(str(e)) from e
        try:
            if not store.is_postgres(self.database):
                self._db.execute("PRAGMA foreign_keys = ON")
            if store.version(self._db) != store.VERSION:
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
        except store.Errors as e:
            raise RecordsUnavailable(f"Nothing was saved: {e}") from e
        finally:
            if self._db.in_transaction:
                self._db.execute("ROLLBACK")

    def _rows(self, sql: str, **values) -> list[tuple]:
        try:
            return self._db.execute(sql, {"shop": self.shop_id, **values}).fetchall()
        except store.Errors as e:
            raise RecordsUnavailable(str(e)) from e

    def _add(self, table: str, **values) -> None:
        values = {"shop_id": self.shop_id, **values}
        self._db.execute(f"INSERT INTO {table} ({', '.join(values)}) VALUES ({', '.join('?' * len(values))})",
                         list(values.values()))

    def time(self) -> datetime:
        return self._now().astimezone(INDIA)

    def _event(self, order_id: str, action: str, by: str = MARLO, reason: str | None = None,
               detail: dict | None = None, model: str | None = None, cost_usd: Decimal | None = None) -> datetime:
        at = self.time()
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

    def _same_words(self, message: Message, at: datetime, order_id: str | None = None) -> str | None:
        """The last order with these words from this sender within a day, before `order_id`."""
        return next((id_ for id_, text, when in self._rows(
            "SELECT order_id, message || ' ' || coalesce(heard, ''), received_at FROM requests WHERE shop_id = :shop "
            "AND coalesce(sender, '') = coalesce(:sender, '') AND (:id IS NULL OR rowid < (SELECT rowid FROM requests WHERE shop_id = :shop "
            "AND order_id = :id)) ORDER BY rowid DESC", sender=message.sender, id=order_id)
            if at - datetime.fromisoformat(when) <= SAME_MESSAGE and _words(text) == _words(message.text)), None)

    def from_source(self, source: str) -> str | None:
        """The order that this message became, or that it answered a question about."""
        rows = self._rows("SELECT order_id FROM requests WHERE shop_id = :shop AND source = :source UNION ALL "
                          "SELECT order_id FROM events WHERE shop_id = :shop AND action = 'replied' "
                          "AND json_extract(detail, '$.source') = :source", source=source)
        return rows[0][0] if rows else None

    def receive(self, message: Message, source: str | None = None) -> Entry:
        """Give a message its order number. The same words from the same sender within a day are marked.

        `source` names the message where it came from. One that came before gets no second number.
        """
        with self._saving():
            known = source and self.from_source(source)
            if known:
                return self.get(known)
            at = self.time()
            twin = None if message.media else self._same_words(message, at)  # a voice note: once it is written down
            [(count,)] = self._rows("SELECT count(*) FROM requests WHERE shop_id = :shop")
            order_id = f"ORD-{count + 1}"  # requests are never deleted
            self._add("requests", order_id=order_id, received_at=at.isoformat(), sender=message.sender,
                      message=message.text, status="waiting", duplicate_of=twin, source=source,
                      media=_dump(asdict(message.media)) if message.media else None)
            self._event(order_id, "received")
        return self.get(order_id)

    def record_heard(self, order_id: str, text: str, model: str | None = None, cost_usd: Decimal | None = None) -> Entry:
        """Keep what the AI wrote down from a voice note or photo. From here on it is read like any message."""
        with self._saving():
            entry = self._waiting(order_id)
            words = replace(entry.message, text=_with_caption(entry.message.text, text))
            self._rows("UPDATE requests SET heard = :heard, duplicate_of = :twin WHERE shop_id = :shop AND order_id = :id",
                       heard=text, twin=self._same_words(words, entry.received_at, order_id), id=order_id)
            self._event(order_id, "heard", detail={"text": text}, model=model, cost_usd=cost_usd)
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
            if checked.is_order and UNHEARD in (entry.heard or ""):  # it may hide a whole line
                checked = replace(checked, problems=(*checked.problems, Problem(
                    ASK, "not_heard", f"Marlo could not make out a part of the {entry.message.media.kind}. Check it "
                    "yourself, then fill in or save the order.")))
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

    # Orders that may be saved without a person (block 9)

    def choose(self, order_id: str) -> Entry:
        """After the first check: start the wait of an order that may pass, or note why a person must look."""
        with self._saving():
            entry = self._waiting(order_id)
            if any(e.action in ("held", "sent_to_person") for e in self.history(order_id)):
                return entry  # chosen before a crash, and the draw is not repeated
            verdict = self.trust.judge(entry, self._pick)
            if verdict.alone:
                until = self.time() + timedelta(minutes=self.trust.state().settings.wait_minutes)
                self._event(order_id, "held", reason=verdict.why,
                            detail={"check_number": entry.check_number, "until": until.isoformat()})
            elif verdict.trusted:
                self._event(order_id, "sent_to_person", reason=verdict.why)
        return self.get(order_id)

    def save_alone(self, order_id: str) -> "Decision | Entry":
        """Save an order whose wait is over. Judged and checked again first, and any doubt sends it to a person."""
        with self._saving():
            entry = self._waiting(order_id)
            if entry.held_until is None or self.time() < entry.held_until:
                return entry
            verdict = self.trust.judge(entry)
            try:
                fresh = _check_again(entry, self.shop)
            except NotFound as e:  # a product or unit was taken out of the records meanwhile
                verdict = replace(verdict, alone=False, why=str(e))
            if not verdict.alone:
                self._event(order_id, "hold_ended", reason=verdict.why)
            elif changed := _differences(entry.checked, fresh):
                self._save_check(entry, fresh, "changed", reason=" ".join(changed))
            else:
                self._save_order(entry, fresh, MARLO, verdict.why)
        entry = self.get(order_id)
        return entry if entry.status == "waiting" else self._decision(entry, already_done=False)

    def stop_hold(self, order_id: str, by: str) -> Entry:
        """A person wants to decide this one. It waits for them, however long that takes."""
        by = _person(by)
        with self._saving():
            if self._waiting(order_id).held_until:
                self._event(order_id, "hold_ended", by, "A person will decide.")
        return self.get(order_id)

    def _end_holds(self, customer_id: str | None, why: str) -> None:
        """Send every order in its wait to a person, or only one customer's."""
        for entry in self.entries("waiting"):
            if entry.held_until and customer_id in (None, entry.checked.customer_id):
                self._event(entry.order_id, "hold_ended", reason=why)

    @staticmethod
    def _as_seen(entry: Entry, check_number: int | None) -> None:
        if check_number not in (None, entry.check_number):
            raise Changed(f"Someone has changed {entry.order_id} since you opened it. Nothing was saved.", entry)

    def ask_customer(self, order_id: str, question: str, by: str, check_number: int | None = None,
                     sent_as: str | None = None) -> Entry:
        """Note what a person asked the customer. The order can still be decided meanwhile.

        Nothing is sent from here. `sent_as` is the message's number if it went out by WhatsApp before.
        """
        by = _person(by)
        if not (question or "").strip():
            raise ValueError("Write down what you asked")
        with self._saving():
            entry = self._waiting(order_id)
            self._as_seen(entry, check_number)
            if entry.question != question.strip():  # the same one again is a repeated request
                self._event(order_id, "asked", by, question.strip(), {"sent_as": sent_as} if sent_as else None)
        return self.get(order_id)

    def asked_as(self, sent_as: str) -> str | None:
        """The waiting order whose open question went out as this message."""
        return next((e.order_id for e in self.entries("waiting") if e.question and any(
            h.action == "asked" and (h.detail or {}).get("sent_as") == sent_as for h in self.history(e.order_id))), None)

    def question_failed(self, order_id: str, why: str) -> Entry:
        """WhatsApp could not deliver the question, so nobody is waiting for an answer."""
        with self._saving():
            if self._waiting(order_id).question:
                self._event(order_id, "ask_failed", reason=why)
        return self.get(order_id)

    def customer_replied(self, order_id: str, reply: str, by: str, source: str | None = None,
                         media: dict | None = None) -> Entry:
        """Keep the customer's answer with the order. A person still puts it into the order with correct()."""
        by = _person(by)
        if not (reply or "").strip():
            raise ValueError("Write down what the customer answered")
        with self._saving():
            entry = self._waiting(order_id)
            if entry.question is None:
                raise WrongStep(f"No question to the customer is open for {order_id}. Nothing was saved.", entry)
            self._event(order_id, "replied", by, reply.strip(), {"source": source, "media": media} if source else None)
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
            if marlos_mistake:
                self.trust._mistake(order_id)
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

    def reject(self, order_id: str, by: str, reason: str, check_number: int | None = None,
               marlos_mistake: bool = False) -> Decision:
        """Close it without an order. Also for greetings, payments and other messages that are not orders.

        `marlos_mistake` is for a message that Marlo took for an order and that was none.
        """
        by, reason = _person(by), _reason(reason)
        with self._saving():
            entry = self.get(order_id)
            if entry.status == "rejected":
                return self._decision(entry, already_done=True)
            self._as_seen(self._waiting(order_id), check_number)
            self._rows("UPDATE requests SET status = 'rejected' WHERE shop_id = :shop AND order_id = :id",
                       id=order_id)
            self._event(order_id, "rejected", by, reason, {"marlos_mistake": True} if marlos_mistake else None)
            if marlos_mistake:
                self.trust._mistake(order_id)
        return self._decision(self.get(order_id), already_done=False)

    def _decision(self, entry: Entry, already_done: bool, action: str | None = None) -> Decision:
        event = [e for e in self.history(entry.order_id) if e.action == (action or entry.status)][-1]
        invoice = None if entry.status in ("waiting", "rejected") else self.invoice(entry.order_id)
        return Decision(entry, event.by, event.at, already_done, invoice)

    # After approval

    def _move(self, entry: Entry, now: str, to: str, action: str, by: str, reason: str | None = None,
              detail: dict | None = None) -> None:
        if entry.status != now:
            raise WrongStep(f"{entry.order_id} is {entry.status}, not {now}. Nothing was saved.", entry)
        self._rows("UPDATE orders SET status = :to WHERE shop_id = :shop AND order_id = :id",
                   to=to, id=entry.order_id)
        self._event(entry.order_id, action, by, reason, detail)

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

    def cancel(self, order_id: str, by: str, reason: str, marlos_mistake: bool = False) -> Decision:
        """Call off an approved order. Its stock and credit are free again, and its invoice is cancelled."""
        by, reason = _person(by), _reason(reason)
        with self._saving():
            entry = self.get(order_id)
            if entry.status == "cancelled":
                return self._decision(entry, already_done=True)
            self._move(entry, "approved", "cancelled", "cancelled", by, reason,
                       {"marlos_mistake": True} if marlos_mistake else None)
            if marlos_mistake:
                self.trust._mistake(order_id)
            self._rows("UPDATE invoices SET status = 'cancelled' WHERE shop_id = :shop AND order_id = :id",
                       id=order_id)
        return self._decision(self.get(order_id), already_done=False)

    def report_mistake(self, order_id: str, by: str, reason: str, marlos_mistake: bool) -> Entry:
        """Something in an approved order turned out wrong. Marlo's own mistake sends the customer back to level 1."""
        by, reason = _person(by), _reason(reason)
        with self._saving():
            entry = self.get(order_id)
            if entry.status in ("waiting", "rejected"):
                raise WrongStep(f"{order_id} is {entry.status}, so there is no saved order to report.", entry)
            self._event(order_id, "mistake_reported", by, reason, {"marlos_mistake": bool(marlos_mistake)})
            if marlos_mistake:
                self.trust._mistake(order_id)
        return self.get(order_id)

    # Draft invoices in Tally (block 10)

    def tally(self, order_id: str) -> Event | None:
        """The last thing that happened between this order's invoice and Tally."""
        return next((e for e in reversed(self.history(order_id)) if e.action.startswith("tally_")), None)

    def for_tally(self) -> list[Entry]:
        """Approved orders whose invoice still has to go to Tally. One that Tally refused waits for a person."""
        return [self.get(id_) for (id_,) in self._rows(
            "SELECT order_id FROM invoices i WHERE shop_id = :shop AND status = 'draft' AND coalesce((SELECT action "
            "FROM events e WHERE e.shop_id = :shop AND e.order_id = i.order_id AND action LIKE 'tally_%' "
            "ORDER BY event_id DESC LIMIT 1), 'tally_again') = 'tally_again' ORDER BY rowid")]

    def tally_sent(self, order_id: str, note: str) -> None:
        with self._saving():
            self._event(order_id, "tally_sent", reason=note)

    def tally_refused(self, order_id: str, why: str) -> None:
        with self._saving():
            self._event(order_id, "tally_refused", reason=why)

    def tally_again(self, order_id: str, by: str) -> Entry:
        """A person has put right what Tally refused."""
        by = _person(by)
        with self._saving():
            entry = self.get(order_id)
            if entry.status not in ("approved", "delivered"):
                raise WrongStep(f"{order_id} is {entry.status}, so there is no invoice to send.", entry)
            last = self.tally(order_id)
            if last and last.action == "tally_refused":
                self._event(order_id, "tally_again", by)
        return entry

    # Looking things up

    _ENTRY = ("SELECT * FROM (SELECT r.order_id, received_at, message, sender, coalesce(o.status, r.status) AS status, "
              "duplicate_of, form, checked, check_number, talk.action, talk.reason, talk.detail, found.detail, "
              "hold.action, hold.detail, alone.order_id IS NOT NULL, r.media, heard, source "
              "FROM requests r LEFT JOIN orders o USING (shop_id, order_id) "
              # the latest of these for each order
              "LEFT JOIN (SELECT order_id, action, reason, detail FROM events WHERE shop_id = :shop AND event_id IN ("
              "SELECT max(event_id) FROM events WHERE shop_id = :shop AND action IN ('asked', 'ask_failed', 'replied', "
              "'corrected') GROUP BY order_id)) talk USING (order_id) "
              "LEFT JOIN (SELECT order_id, detail FROM events WHERE shop_id = :shop AND event_id IN ("
              "SELECT max(event_id) FROM events WHERE shop_id = :shop AND action = 'investigated' GROUP BY order_id)) "
              "found USING (order_id) "
              "LEFT JOIN (SELECT order_id, action, detail FROM events WHERE shop_id = :shop AND event_id IN ("
              "SELECT max(event_id) FROM events WHERE shop_id = :shop AND action IN ('held', 'hold_ended', 'asked', "
              "'corrected', 'changed') GROUP BY order_id)) hold USING (order_id) "
              "LEFT JOIN (SELECT DISTINCT order_id FROM events WHERE shop_id = :shop "
              f"AND action = 'approved' AND by = '{MARLO}') alone USING (order_id) "
              "WHERE r.shop_id = :shop ORDER BY r.rowid) entry ")

    @staticmethod
    def _entry(row: tuple) -> Entry:
        (order_id, received_at, text, sender, status, duplicate_of, form, checked, number, talk, words, talked, found,
         hold, held, alone, media, heard, source) = row
        until = json.loads(held)["until"] if status == "waiting" and hold == "held" else None
        message = Message(_with_caption(text, heard), sender, _load_media(media))
        answer = json.loads(talked or "{}").get("media") if talk == "replied" else None
        return Entry(order_id, datetime.fromisoformat(received_at), message, status, duplicate_of,
                     _load_form(form), _load_checked(checked), number,
                     words if talk == "asked" else None, words if talk == "replied" else None,
                     _load_suggestion(found, number), until and datetime.fromisoformat(until), bool(alone),
                     heard, source, _load_media(answer), words if talk == "ask_failed" else None)

    def get(self, order_id: str) -> Entry:
        rows = self._rows(self._ENTRY + "WHERE order_id = :id", id=order_id)
        if not rows:
            raise NotFound(f"No order {order_id!r} in the order book")
        return self._entry(rows[0])

    def entries(self, status: str | None = None) -> list[Entry]:
        """All of them, or only those with one status. Oldest first."""
        return [self._entry(row) for row in self._rows(
            self._ENTRY + "WHERE :status IS NULL OR status = :status", status=status)]

    def count(self) -> int:
        """How many messages there are."""
        return self._rows("SELECT count(*) FROM requests WHERE shop_id = :shop")[0][0]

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
