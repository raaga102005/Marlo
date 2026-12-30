"""Block 6, the Approval desk: the screen where a person approves, changes or rejects each order.

    streamlit run approval_desk.py      the one shop on this computer, without logins
    streamlit run online.py             with a sign-in page, for one shop or many (block 12)

Every button only asks the Order flow (block 7) or the Order book (block 5), which checks again and
does the saving.
A button carries the check number that was on the screen when it was drawn, never a newer one, so
nobody can approve something they have not seen.

Which shop it is comes from whoever is signed in, and `open_book` looks that up again before every single step.
"""

import os
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from threading import Lock

import streamlit as st

from marlo import desk, online, practice, reader, settings, whatsapp
from marlo.bench.cases import BadCases
from marlo.bench.scoring import CAUGHT, CORRECT, MISSED
from marlo.checker import rupees
from marlo.desk import plain
from marlo.flow import Busy, OrderFlow
from marlo.followup import FIRM, GENTLE, WAIT, make_follow_up, write_reminder
from marlo.investigator import make_investigator
from marlo.forms import ASK, DECIDE, NOTE, PHOTO, Draft, DraftLine, Media, Message, NotSetUp
from marlo.logins import SHORTEST, Login, Logins, WrongLogin
from marlo.media import ENDINGS, LARGEST, keep, type_of
from marlo.orderbook import AlreadyDecided, CannotApprove, Changed, Decision, Entry, OrderBook, WrongStep
from marlo.payments import (APPROVED, BROKEN, DISPUTED, DRAFT, LONGEST_PAUSE, METHODS, NOTED, OPEN, PAUSED, PROMISED, SAYS_PAID,
                            SENDING, Account, newest_payment)
from marlo.records import NotFound, RecordsUnavailable, store
from marlo.records.build import BadData, ensure
from marlo.trust import ASK_WHEN_RISKY, HIGHEST, LEVELS, Settings

state = st.session_state
VIEWS = {"decide": "To decide", "deliver": "To deliver", "closed": "Closed", "add": "Add a message",
         "payments": "Payments", "trust": "Trust"}
MOST_SHOWN = 100


class SignedOut(RecordsUnavailable):
    """Whoever pressed the button is not signed in any more, or someone else is now."""

    def __init__(self):
        super().__init__("You are no longer signed in, so nothing was done.")


@dataclass(frozen=True)
class Here:
    """Whose desk this is."""
    shop_id: str
    login: Login | None  # None: the one shop on this computer, and people pick their name from a list

    @property
    def key(self) -> str:
        return f"{self.shop_id} {self.login.username if self.login else ''}"


def who_is_here() -> Here | None:
    with Logins(settings.database()) as door:
        if door.needed():
            login = door.who(online.session_token())
            return login and Here(login.shop_id, login)
    return Here(settings.shop(), None)


def open_book() -> OrderBook:
    """The Order book of the shop on the screen, if the person who opened the page is still signed in to it."""
    here = who_is_here()
    if here is None or here.key != state.get("here"):
        raise SignedOut()
    return OrderBook(here.shop_id, settings.database())


@st.cache_resource
def one_at_a_time() -> Lock:
    return Lock()


def make_ready(path: store.Where) -> None:
    """Build the shop on first use, and bring an older one up to date."""
    with one_at_a_time():
        ensure(path)


@st.cache_resource(show_spinner="Finishing what Marlo was doing when it stopped")
def catch_up(shop_id: str, path: store.Where) -> None:
    """Once for every shop after every start."""
    with OrderBook(shop_id, path) as book, a_flow(book) as flow:
        flow.catch_up()


def model_name() -> str:
    return os.environ.get("MARLO_MODEL") or reader.DEFAULT_MODEL


def a_flow(book: OrderBook) -> OrderFlow:
    return OrderFlow(book, reader.read, model_name(), make_investigator(database=book.database, shop_id=book.shop_id))


# Buttons. Streamlit runs these before it draws the page again.

def say(kind: str, text: str) -> None:
    state.setdefault("said", []).append((kind, text))


def release(book: OrderBook) -> bool:
    """Save the orders whose wait is over, and say so."""
    if not any(e.held_until and e.held_until <= book.time() for e in book.entries("waiting")):
        return False
    with a_flow(book) as flow:
        done = flow.release()
    for entry in done:
        if entry.unchecked:
            say("info", f"Marlo saved {entry.order_id}, {rupees(entry.checked.total)}. It is under "
                        f"“{VIEWS['deliver']}”, and can still be cancelled there.")
        else:
            say("warning", f"Marlo did not save {entry.order_id} by itself. It needs your decision.")
    return bool(done)


@st.fragment(run_every=60)
def watch_the_clock() -> None:
    """Looks once a minute while the page is open. The rest of the page is redrawn only if something was saved."""
    try:
        with open_book() as book:
            changed = release(book) or not state.get("order") and state.get("orders_seen") != book.count()
    except SignedOut:
        changed = True
    if changed:
        st.rerun()  # `count`: a message came in by WhatsApp while the list was on the screen


def open_order(order_id: str | None) -> None:
    state.order = order_id


def show_view() -> None:
    state.order = state.payer = None


def open_payer(customer_id: str | None) -> None:
    state.payer = customer_id


def ask_book(do, done) -> None:
    """Ask the Order book for something, and tell the person what came of it. `done` makes the message."""
    try:
        with open_book() as book:
            answer = do(book)
    except Changed as e:
        say("warning", f"{e} Look at it again before you decide.")
    except (AlreadyDecided, Busy, CannotApprove, WrongStep, NotFound, RecordsUnavailable, ValueError,
            whatsapp.WhatsAppFailed) as e:
        say("error", str(e))
    else:
        if isinstance(answer, Decision) and answer.already_done:
            say("info", f"{answer.entry.order_id} was already done by {answer.by} at {answer.at:%H:%M}. "
                        "Nothing changed.")
        else:
            say("success", done(answer))
        if isinstance(answer, Decision):
            open_order(None)


def send_question(order_id: str, check_number: int, by: str) -> None:
    """The person pressed "Send it on WhatsApp"."""
    question = state.get(f"ask {order_id}")

    def send(book: OrderBook) -> Entry:
        entry = book.get(order_id)
        if entry.status != "waiting" or entry.check_number != check_number or entry.question:
            raise Changed(f"Someone has changed {order_id} since you opened it. Nothing was sent.", entry)
        with whatsapp.Inbox(book.database, book.shop_id) as inbox:
            sent_as = whatsapp.send_question(whatsapp.from_settings(book.shop_id), inbox, entry.message.sender, question)
        with a_flow(book) as flow:
            return flow.ask_customer(order_id, question, by, check_number, sent_as)
    ask_book(send, lambda entry: f"Sent on WhatsApp. {order_id} now waits for the customer.")


def new_order_from_reply(order_id: str) -> None:
    """The customer's message was no answer but an order of its own."""
    try:
        with open_book() as book:
            entry = book.get(order_id)
            hand_over(book, lambda flow: flow.take(Message(
                "" if entry.reply_media else entry.reply or "", entry.message.sender, entry.reply_media),
                f"reply to {order_id}, {entry.check_number}, {entry.reply}"))
    except (NotFound, RecordsUnavailable) as e:
        say("error", str(e))


def tally_again(order_id: str, by: str) -> None:
    ask_book(lambda book: book.tally_again(order_id, by), lambda _: "Marlo tries Tally again within a minute.")


def ask_flow(do, done) -> None:
    """The same, for an order that is still waiting: the flow moves it to its next step."""
    def through(book: OrderBook):
        with a_flow(book) as flow:
            return do(flow)
    ask_book(through, done)


def approve(order_id: str, check_number: int, by: str) -> None:
    ask_flow(lambda flow: flow.approve(order_id, check_number, by, state.get(f"note {order_id}")),
             lambda d: f"{order_id} approved. Draft invoice {rupees(d.invoice.total)}, "
                       f"due {d.invoice.due_date:%d %b %Y}.")


def reason_from(key: str) -> str:
    """The reason picked under `key` and the note beside it. "Another reason" needs the note."""
    picked, note = state.get(key), (state.get(f"{key} note") or "").strip()
    if not picked or picked == "Another reason":
        return note
    return f"{picked}. {note}" if note else picked


def reject(order_id: str, check_number: int, by: str, sure: bool) -> None:
    """`sure`: Marlo took the message for a complete order, so "Not an order" is its mistake."""
    ask_flow(lambda flow: flow.reject(order_id, by, reason_from(f"reject {order_id}"), check_number,
                                      sure and state.get(f"reject {order_id}") == desk.NOT_AN_ORDER),
             lambda d: f"{order_id} closed without an order.")


def stop_hold(order_id: str, by: str) -> None:
    ask_flow(lambda flow: flow.stop_hold(order_id, by), lambda entry: f"{order_id} now waits for your decision.")


def close_not_an_order(order_id: str, check_number: int, by: str) -> None:
    """Marlo was right that this is no order."""
    ask_flow(lambda flow: flow.reject(order_id, by, desk.NOT_AN_ORDER, check_number),
             lambda d: f"{order_id} closed without an order.")


def close_about_payment(order_id: str, check_number: int, by: str, customer_id: str, words: str) -> None:
    """No order, but something to know about a payment: keep the customer's words where payments are followed up."""
    close_not_an_order(order_id, check_number, by)
    state.view, state.order = "payments", None
    open_payer(customer_id)
    state[f"words from {customer_id}"] = words


# Payments. The same: every button only asks, and marlo/payments.py checks again.

def suggest_reminder(book: OrderBook, customer_id: str, with_ai: bool) -> None:
    try:
        write_reminder(book, customer_id, make_follow_up(database=book.database, shop_id=book.shop_id) if with_ai else None,
                       model_name())
    except (RecordsUnavailable, ValueError) as e:
        say("error", str(e))


def approve_reminder(draft_id: int, by: str) -> None:
    ask_book(lambda book: book.payments.approve(draft_id, state.get(f"reminder {draft_id}"), by),
             lambda _: "Approved. It has not been sent yet.")


def drop_reminder(draft_id: int, by: str) -> None:
    ask_book(lambda book: book.payments.drop(draft_id, by), lambda _: "This reminder will not be sent.")


def reminder_sent(draft_id: int, by: str) -> None:
    ask_book(lambda book: book.payments.sent(draft_id, by), lambda _: "Noted as sent.")


def reminder_not_sent(draft_id: int, by: str) -> None:
    ask_book(lambda book: book.payments.not_sent(draft_id, f"{by} looked, and it did not go out.", by),
             lambda _: "Then it can be sent again.")


def send_reminder(draft_id: int, by: str) -> None:
    def send(book: OrderBook):
        with whatsapp.Inbox(book.database, book.shop_id) as inbox:
            return whatsapp.send_reminder(whatsapp.from_settings(book.shop_id), inbox, book, draft_id, by)
    ask_book(send, lambda _: "Sent on WhatsApp.")


def wait_for(draft_id: int, a: Account, by: str) -> None:
    def do(book: OrderBook):
        book.payments.drop(draft_id, by)
        return book.payments.pause(a.customer.customer_id, a.reminder.proposal.wait_until,
                                   " ".join(a.reminder.proposal.because), by)
    ask_book(do, lambda now: f"{now.hold}")


def keep_note(customer_id: str, form: str, by: str) -> None:
    kind, words = state.get(f"{form} kind"), state.get(f"{form} words")
    amount, until = state.get(f"{form} amount"), state.get(f"{form} until")

    def keep(book: OrderBook) -> Account:
        p = book.payments
        return {PROMISED: lambda: p.promise(customer_id, amount and Decimal(str(round(amount, 2))), until, words, by),
                DISPUTED: lambda: p.dispute(customer_id, state.get(f"{form} bill"), words, by),
                SAYS_PAID: lambda: p.says_paid(customer_id, words, by),
                PAUSED: lambda: p.pause(customer_id, until, words, by),
                NOTED: lambda: p.note(customer_id, words, by)}[kind]()

    def done(_) -> str:
        state.pop(f"words from {customer_id}", None)
        return "Written down."
    ask_book(keep, done)


def record_payment(customer_id: str, form: str, by: str) -> None:
    amount = state.get(f"{form} amount")
    ask_book(lambda book: book.payments.receive(
        customer_id, amount and Decimal(str(round(amount, 2))), state.get(f"{form} day"), state.get(f"{form} method"), by,
        state.get(f"{form} bill")),
        lambda a: f"Payment recorded. {a.customer.name} still owes {rupees(a.owed)}"
                  + (f", {rupees(sum(b.left for b in a.late))} of it late." if a.late else ", and nothing is late."))


def undo_payment(customer_id: str, payment_id: str, by: str) -> None:
    ask_book(lambda book: book.payments.undo_receive(customer_id, payment_id, by),
             lambda a: f"{payment_id} is taken back. {a.customer.name} owes {rupees(a.owed)}.")


def settle_note(customer_id: str, note_id: str, by: str) -> None:
    ask_book(lambda book: book.payments.settle(customer_id, note_id, by), lambda _: "This note is over.")


def ask_trust(do, done: str) -> None:
    ask_book(lambda book: do(book.trust), lambda _: done)


def change_settings(by: str) -> None:
    def change(trust):
        trust.change_settings(Settings(**{name: state[f"set {name}"] for name in (
            "limit", "always_person", "streak", "wait_minutes", "one_in")}), by)
    ask_trust(change, "The new limits count from now on.")


def show_example_report() -> None:
    try:
        with open_book() as book:
            practice.practise(book, None, practice.PREPARED)
    except (BadCases, RecordsUnavailable) as e:
        say("error", str(e))


def deliver(order_id: str, by: str) -> None:
    ask_book(lambda book: book.deliver(order_id, by),
             lambda d: f"{order_id} marked delivered. {rupees(d.invoice.total)} is now owed.")


def undo_delivery(order_id: str, by: str) -> None:
    ask_book(lambda book: book.undo_delivery(order_id, by, state.get(f"undo {order_id}")),
             lambda d: f"{order_id} is back under “{VIEWS['deliver']}”.")


def cancel(order_id: str, by: str) -> None:
    ask_book(lambda book: book.cancel(order_id, by, reason_from(f"cancel {order_id}"),
                                      state.get(f"cancel {order_id}") == desk.MARLO_WRONG),
             lambda d: f"{order_id} cancelled. Its stock and credit are free again.")


def report(order_id: str, by: str) -> None:
    whose = state.get(f"mistake {order_id}")
    if whose is None:
        return say("error", "Choose who made the mistake.")
    ask_book(lambda book: book.report_mistake(order_id, by, state.get(f"mistake {order_id} note"),
                                              desk.MISTAKES[whose]),
             lambda entry: f"The mistake is noted in the history of {order_id}.")


def asked(order_id: str, check_number: int, by: str) -> None:
    ask_flow(lambda flow: flow.ask_customer(order_id, state.get(f"ask {order_id}"), by, check_number),
             lambda entry: f"{order_id} now waits for the customer. Marlo sends nothing, so send the question yourself.")


def replied(order_id: str, by: str) -> None:
    ask_flow(lambda flow: flow.customer_replied(order_id, state.get(f"reply {order_id}"), by),
             lambda entry: "The answer is kept with the order. Now put it into the order below.")


def save_change(order_id: str, check_number: int, by: str, form: str) -> None:
    why = state.get(f"{form} why")
    if not why:
        return say("error", "Choose why you are changing the order.")
    lines = []
    for n in state[form]:
        product, quantity = state.get(f"{form} product {n}"), state.get(f"{form} quantity {n}")
        unit = state.get(f"{form} unit {n} {product}")
        lines.append(DraftLine(product, None if quantity is None else Decimal(str(round(quantity, 3))), unit))
    draft = Draft(True, tuple(lines), state.get(f"{form} customer"))

    def done(entry: Entry) -> str:
        ready = entry.checked.status == "clear"
        return "Saved and checked again. " + (
            f"{order_id} is ready to approve." if ready else "Look at the points below.")
    ask_flow(lambda flow: flow.correct(order_id, draft, by, reason_from(f"{form} why"), desk.CORRECTIONS[why],
                                       check_number), done)


def use_suggestion(order_id: str, check_number: int, by: str, draft: Draft, question: str | None) -> None:
    if question:  # the rest still has to be asked, so keep the question on the screen
        state[f"ask {order_id}"] = state.get(f"ask {order_id}") or question
    ask_flow(lambda flow: flow.correct(order_id, draft, by, desk.TOOK_SUGGESTION, False, check_number),
             lambda entry: "The suggestion is filled in and checked. " + (
                 f"{order_id} is ready to approve." if entry.checked.status == "clear" else "Look at the points below."))


# Parts of the page

def order_table(entry: Entry) -> None:
    lines = entry.checked.lines
    rows = {"Customer wrote": [plain(l.written) if l.written else "" for l in lines],
            "Product": [plain(l.name) if l.name else "**?**" for l in lines],
            "Quantity": [f"{desk.number(l.quantity) if l.quantity is not None else '**?**'} {l.unit or '**?**'}"
                         for l in lines],
            "Price": [plain(rupees(l.price)) if l.price is not None else "" for l in lines],
            "Total": [plain(rupees(l.total)) if l.total is not None else "**?**" for l in lines]}
    if not any(rows["Customer wrote"]):
        del rows["Customer wrote"]
    st.table(rows, hide_index=True)
    unpriced = any(l.total is None for l in lines)
    st.markdown(f"**{'Total so far' if unpriced else 'Total'}: {plain(rupees(entry.checked.total))}**")


def credit(entry: Entry, book: OrderBook) -> None:
    if not entry.checked or not entry.checked.customer_id:
        return
    balance = book.shop.get_balance(entry.checked.customer_id)
    parts = [f"Credit limit {rupees(balance.credit_limit)}", f"owes {rupees(balance.owed)}",
             f"in orders to deliver {rupees(balance.promised)}"]
    if entry.status == "waiting" and entry.checked.is_order:
        parts.append(f"left after this order {rupees(balance.available - entry.checked.total)}")
    else:
        parts.append(f"left {rupees(balance.available)}")
    st.caption(plain(" · ".join(parts)))


def problems(entry: Entry) -> None:
    for level, box in ((ASK, st.error), (DECIDE, st.warning), (NOTE, st.info)):
        texts = [p.text for p in entry.checked.problems if p.level == level]
        if texts:
            title = {ASK: "Find out before this can be approved", DECIDE: "Your decision", NOTE: "Good to know"}[level]
            box(f"**{title}**\n\n" + "\n".join(f"- {plain(t)}" for t in texts))
    if entry.duplicate_of:
        st.button(f"Open {entry.duplicate_of}", key=f"open twin {entry.order_id}", on_click=open_order,
                  args=(entry.duplicate_of,))


def add_line(form: str) -> None:
    state[form] = [*state[form], max(state[form], default=-1) + 1]


def drop_line(form: str, n: int) -> None:
    state[form] = [other for other in state[form] if other != n]


def change_form(entry: Entry, book: OrderBook, by: str | None) -> None:
    """The order as boxes to fill in. Whatever Marlo is not sure of starts empty."""
    checked = entry.checked
    lines = checked.lines if checked else ()
    form = f"change {entry.order_id} {entry.check_number}"  # a new check starts a new form
    if form not in state:
        state[form] = list(range(max(len(lines), 1)))
    products = {p.product_id: p for p in book.shop.list_products()}
    customers = {c.customer_id: c for c in book.shop.list_customers()}

    picked = checked.customer_id if checked else None
    if not picked and entry.message.sender:
        found = book.shop.find_customer(entry.message.sender)
        picked = found[0].customer_id if len(found) == 1 else None
    first = [c for p in (checked.problems if checked else ()) if "customer" in p.kind for c in p.choices]
    options = list(dict.fromkeys([*first, *customers]))
    st.selectbox("Customer", options, index=options.index(picked) if picked else None, key=f"{form} customer",
                 format_func=lambda id_: f"{customers[id_].name}, {customers[id_].area}",
                 placeholder="Choose the customer")
    for n in state[form]:
        line = lines[n] if n < len(lines) else None
        first = [c for p in (checked.problems if checked else ()) if p.line == n and "customer" not in p.kind
                 for c in p.choices]
        options = list(dict.fromkeys([*first, *products]))
        with st.container(horizontal=True, vertical_alignment="bottom"):
            product = st.selectbox(
                f"Product for “{plain(line.written)}”" if line and line.written else "Product", options,
                index=options.index(line.product_id) if line and line.product_id else None,
                format_func=lambda id_: f"{products[id_].name} · {products[id_].name_hi}",
                key=f"{form} product {n}", placeholder="Choose the product", width=250)
            st.number_input("Quantity", min_value=0.0, step=1.0, format="%g", key=f"{form} quantity {n}", width=130,
                            value=float(line.quantity) if line and line.quantity is not None else None)
            units = [u.unit for u in products[product].units] if product else []
            unit = line.unit if line and line.unit in units else units[0] if len(units) == 1 else None
            st.selectbox("Unit", units, index=units.index(unit) if unit else None, placeholder="Unit", width=110,
                         key=f"{form} unit {n} {product}", disabled=not units)
            st.button("Remove", key=f"{form} remove {n}", on_click=drop_line, args=(form, n))
    st.button("Add a line", key=f"{form} add", on_click=add_line, args=(form,))

    whys = list(desk.CORRECTIONS) if checked else [desk.NOT_READ]
    if checked:
        whys.remove(desk.NOT_READ)
    usual = desk.FOUND_OUT if checked and checked.status == "unclear" else None if checked else desk.NOT_READ
    st.selectbox("Why are you changing it?", whys, index=whys.index(usual) if usual else None, key=f"{form} why",
                 placeholder="Choose a reason")
    st.text_input("Note (optional)", key=f"{form} why note")
    st.button("Save and check again", type="primary", key=f"{form} save", disabled=not by, on_click=save_change,
              args=(entry.order_id, entry.check_number, by, form))


def reason_boxes(key: str, reasons: tuple[str, ...]) -> None:
    st.selectbox("Reason", reasons, index=None, key=key, placeholder="Choose a reason")
    st.text_input("Note", key=f"{key} note", placeholder="Needed for “Another reason”")


def suggestion(entry: Entry, book: OrderBook, by: str | None) -> None:
    """What the Investigator made of an unclear order, and the records behind it."""
    found = entry.suggestion
    if not found or not found.draft:
        return
    with st.container(border=True, key=f"suggestion {entry.order_id}"):
        st.markdown("**Marlo thinks they mean**" if found.complete else "**Marlo found a part of it**")
        lines = desk.order_words(found.draft, book.shop)
        if not entry.checked.customer_id and found.draft.customer_id:
            lines.insert(0, f"For {book.shop.get_customer(found.draft.customer_id).name}")
        st.markdown("\n".join(f"- {plain(line)}" for line in lines))
        st.caption(plain("Because: " + " ".join(found.evidence)))
        st.button("Use this suggestion" if found.complete else "Fill in this part", type="primary",
                  key=f"suggest {entry.order_id}", on_click=use_suggestion, disabled=not by,
                  args=(entry.order_id, entry.check_number, by, found.draft, found.question))


def path(entry: Entry, book: OrderBook, by: str | None) -> None:
    """Why this order waits for a person, or when Marlo saves it without one."""
    if entry.held_until:
        with st.container(border=True):
            st.markdown(f"**Marlo saves this order at {entry.held_until:%H:%M} unless someone steps in**")
            why = [e.reason for e in book.history(entry.order_id) if e.action == "held"][-1]
            st.caption(plain(why))
            st.button("Stop, I will decide", key=f"stop {entry.order_id}", on_click=stop_hold, disabled=not by,
                      args=(entry.order_id, by))
        return
    why = [e.reason for e in book.history(entry.order_id)
           if e.action in ("sent_to_person", "changed") or e.action == "hold_ended" and e.by == "Marlo"]
    if why:
        st.info(plain(f"Why Marlo asks you: {why[-1]}"))
    if entry.checked and entry.checked.customer_id and entry.checked.total:
        record = book.trust.record(entry.checked.customer_id)
        st.caption(plain(f"Rupees at risk: {rupees(record.risk(entry.checked.total))}, a {record.chance} chance of a "
                         f"mistake, from {record.orders} checked orders"))


def player(media: Media | None, folder: Path) -> None:
    """Hear or see what the customer sent."""
    if not media:
        return
    file = folder / media.file if media.file else None
    if file is None or not file.exists():
        st.caption("Marlo has no copy of this file. Look at it where the customer sent it.")
    elif media.kind == PHOTO:
        st.image(str(file))
    else:
        st.audio(str(file), format=media.mime)


def talk(entry: Entry, by: str | None, folder: Path) -> None:
    """The question the customer still has to answer, or the answer."""
    if entry.not_sent:
        st.warning(plain(f"Your question did not reach the customer. {entry.not_sent}"))
    if entry.reply:
        st.info(f"**The customer answered**\n\n{plain(entry.reply)}")
        player(entry.reply_media, folder)
        if entry.message.sender:
            st.button("This is a new order, not an answer", key=f"reply is new {entry.order_id}", disabled=not by,
                      on_click=new_order_from_reply, args=(entry.order_id,))
    if entry.question:
        with st.container(border=True):
            st.markdown(f"**Waiting for the customer.** Asked: {plain(entry.question)}")
            st.text_area("What did they answer?", key=f"reply {entry.order_id}")
            st.button("Keep the answer", key=f"reply button {entry.order_id}", on_click=replied, disabled=not by,
                      args=(entry.order_id, by))


def decide(entry: Entry, book: OrderBook, by: str | None) -> None:
    id_, checked = entry.order_id, entry.checked
    status = desk.needs(entry)
    path(entry, book, by)
    talk(entry, by, book.media)
    suggestion(entry, book, by)
    if status in ("clear", "stopped"):
        if checked.customer_id is None:
            st.info("This number belongs to no customer yet. If it is one of your customers, choose them under "
                    "“Change this order”. A new customer has to be added to customers.csv first.")
        elif status == "stopped":
            st.text_input("Note for the history (optional)", key=f"note {id_}",
                          placeholder="For example: paid by UPI just now")
        label = "Approve" if status == "clear" else "Approve anyway"
        st.button(f"{label}, {plain(rupees(checked.total))}", type="primary", key=f"approve {id_}",
                  on_click=approve, args=(id_, entry.check_number, by),
                  disabled=not by or checked.customer_id is None)
    elif status == "not an order":
        st.button("Close, it is not an order", type="primary", key=f"close {id_}", on_click=close_not_an_order,
                  disabled=not by, args=(id_, entry.check_number, by))
        found = book.shop.find_customer(entry.message.sender) if entry.message.sender else []
        if len(found) == 1:
            st.button("Close it, and note it under Payments", key=f"payment {id_}", disabled=not by,
                      on_click=close_about_payment,
                      args=(id_, entry.check_number, by, found[0].customer_id, desk.words(entry)))
    elif status == "not read":
        st.warning("Marlo has not read this message. Type the order in, or let Marlo try again.")
        if st.button("Let Marlo try again", key=f"again {id_}"):
            with st.spinner("Reading the message"):
                hand_over(book, lambda flow: flow.read_again(id_))
            st.rerun()

    title = {"not an order": "It is an order: type it in", "not read": "Type the order in",
             "unclear": "Fill in what is missing"}.get(status, "Change this order")
    with st.expander(title, expanded=status in ("unclear", "not read")):
        change_form(entry, book, by)
    if status != "not an order" and not entry.question:
        drafted = entry.suggestion.question if entry.suggestion else None
        with st.expander("Ask the customer", expanded=bool(drafted or state.get(f"ask {id_}"))):
            st.text_area("What do you ask? Marlo wrote this for you" if drafted else "What do you ask?",
                         key=f"ask {id_}", value=drafted or "", placeholder="Which dal do you want, toor or chana?")
            with st.container(horizontal=True):
                if (entry.source or "").startswith(whatsapp.SOURCE) and settings.ready(settings.WHATSAPP, book.shop_id):
                    st.button("Send it on WhatsApp", type="primary", key=f"send {id_}", on_click=send_question,
                              disabled=not by, args=(id_, entry.check_number, by))
                st.button("I asked, wait for the answer", key=f"ask button {id_}", on_click=asked, disabled=not by,
                          args=(id_, entry.check_number, by))
    if status != "not an order":
        with st.expander("Reject this order"):
            reason_boxes(f"reject {id_}", desk.REJECTIONS)
            st.button("Reject", key=f"reject button {id_}", on_click=reject, disabled=not by,
                      args=(id_, entry.check_number, by, status in ("clear", "stopped")))


def after_approval(entry: Entry, by: str | None) -> None:
    id_ = entry.order_id
    if entry.status == "approved":
        st.button("Mark as delivered", type="primary", key=f"deliver {id_}", on_click=deliver, args=(id_, by),
                  disabled=not by)
        with st.expander("Cancel this order"):
            reason_boxes(f"cancel {id_}", desk.CANCELLATIONS)
            st.button("Cancel the order", key=f"cancel button {id_}", on_click=cancel, args=(id_, by),
                      disabled=not by)
    if entry.status == "delivered":
        with st.expander("It was not delivered, or it came back"):
            st.text_input("Reason", key=f"undo {id_}")
            st.button("Undo the delivery", key=f"undo button {id_}", on_click=undo_delivery, args=(id_, by),
                      disabled=not by)
    if entry.status != "rejected":
        with st.expander("Report a mistake in this order"):
            st.radio("Who made it?", list(desk.MISTAKES), index=None, key=f"mistake {id_}")
            st.text_input("What was wrong?", key=f"mistake {id_} note")
            st.button("Report it", key=f"mistake button {id_}", on_click=report, args=(id_, by), disabled=not by)


def order_page(entry: Entry, book: OrderBook, by: str | None) -> None:
    st.button("Back to the list", icon=":material/arrow_back:", on_click=open_order, args=(None,))
    label, color = desk.BADGES[desk.standing(entry)]
    with st.container(horizontal=True, vertical_alignment="center"):
        st.subheader(plain(desk.customer_name(entry, book.shop)), anchor=False, width="content")
        st.badge(label, color=color)
    with st.container(border=True):
        st.text(desk.words(entry))
        if entry.message.media:
            player(entry.message.media, book.media)
            if entry.heard:
                look = "Compare it with the photo" if entry.message.media.kind == PHOTO else "Listen to it"
                st.caption(f"The AI wrote this down from the {entry.message.media.kind}."
                           + (f" {look} before you approve." if entry.status == "waiting" else ""))
        st.caption(plain(f"{entry.order_id} · {entry.received_at:%d %b, %H:%M} · "
                         f"{entry.message.sender or 'typed in by a clerk'}"))
    if entry.checked and entry.checked.is_order:
        if entry.checked.lines:
            order_table(entry)
        credit(entry, book)
        if entry.status == "waiting":
            problems(entry)
    if entry.unchecked:
        st.info("Marlo saved this order, and nobody checked it. If something is wrong, report it below, so that Marlo "
                "asks about every order of this customer again.")
    if entry.status not in ("waiting", "rejected"):
        st.markdown(plain(desk.invoice_line(entry, book)))
        tally = book.tally(entry.order_id)
        if entry.status == "cancelled":
            if tally and tally.action == "tally_sent":
                st.warning("Its draft invoice is still in Tally. Delete it there.")
        elif tally or settings.ready(settings.TALLY, book.shop_id):
            st.caption(plain(desk.tally_line(tally)))
            if tally and tally.action == "tally_refused":
                st.button("Try Tally again", key=f"tally {entry.order_id}", disabled=not by, on_click=tally_again,
                          args=(entry.order_id, by))
    if not by:
        st.info("Choose your name at the top to decide.")
    if entry.status == "waiting":
        decide(entry, book, by)
    else:
        after_approval(entry, by)
    with st.expander("History"):
        st.markdown("\n".join(f"- {plain(f'{e.at:%d %b, %H:%M}')} · {plain(desk.step(e))}"
                              for e in book.history(entry.order_id)))


def order_list(entries: list[Entry], book: OrderBook) -> None:
    for entry in entries[:MOST_SHOWN]:
        label, color = desk.BADGES[desk.standing(entry)]
        total = entry.checked.total if entry.checked else 0
        with st.container(border=True, key=f"row {entry.order_id}"):
            with st.container(horizontal=True, vertical_alignment="center"):
                st.markdown(f"**{plain(desk.customer_name(entry, book.shop))}**", width="content")
                st.badge(label, color=color)
                st.space("stretch")
                if total:
                    st.markdown(f"**{plain(rupees(total))}**", width="content")
                st.button("Open", key=f"open {entry.order_id}", on_click=open_order, args=(entry.order_id,))
            kind = f"[{entry.message.media.kind}] " if entry.message.media and entry.message.text else ""
            st.markdown(plain(kind + desk.one_line(desk.words(entry))))
            note = desk.headline(entry)
            st.caption(plain(f"{entry.order_id} · {entry.received_at:%d %b, %H:%M}" + (f" · {note}" if note else "")))
    if len(entries) > MOST_SHOWN:
        st.caption(f"Showing {MOST_SHOWN} of {len(entries)}.")


def hand_over(book: OrderBook, read) -> None:
    """Let Marlo read a message and open it, whatever came of it: the message itself is always kept."""
    try:
        with a_flow(book) as flow:
            open_order(read(flow).order_id)
    except NotSetUp as e:
        say("error", f"The message is saved under “{VIEWS['decide']}”, but Marlo cannot read it now. {e}")
    except (AlreadyDecided, Busy, RecordsUnavailable) as e:
        say("error", str(e))


def add_page(book: OrderBook) -> None:
    senders = {f"{c.name}, {c.phone}": c.phone for c in book.shop.list_customers()}
    with st.form("new message", clear_on_submit=False):
        text = st.text_area("Message", placeholder="2 bori cheeni aur 5 kilo besan")
        sender = st.selectbox("Who sent it?", list(senders), index=None, accept_new_options=True, key="sender",
                              placeholder="Choose a customer or type a phone number",
                              help="Leave it empty if you wrote the message down yourself and it says whose order it is.")
        file = st.file_uploader("Or a voice note or photo", type=ENDINGS)
        spoken = st.audio_input("Or say it")
        sent = st.form_submit_button("Read this message", type="primary")
    if not sent:
        return
    phone = senders.get(sender, sender)
    file = file or spoken
    if not text.strip() and not file:
        st.error("Paste or type the message first, or add a voice note or photo.")
    elif file and not phone:
        st.error("Choose who sent the voice note or photo.")
    elif file and file.size > LARGEST:
        st.error(f"This file is too large. Marlo takes up to {LARGEST // 1_000_000} MB.")
    elif phone and not desk.is_phone(phone):
        st.error("Choose a customer from the list, or type a full phone number.")
    else:
        with st.spinner("Reading the message"):
            media = keep(book.media, file.getvalue(), type_of(file.name, file.type)) if file else None
            hand_over(book, lambda flow: flow.take(Message(text.strip(), phone, media)))
        st.rerun()


def practice_report(book: OrderBook, by: str | None, accepted: int | None) -> None:
    report = book.trust.latest_report()
    st.subheader("Practice report", anchor=False)
    if report is None:
        st.markdown("Marlo reads the shop's past messages, and its answers are compared with the orders the shop "
                    "recorded. Nothing is ordered or sent.")
        st.caption("To make one with the AI, run: python -m marlo.practice")
        if book.shop_id == settings.SHOP:  # the example is about the made-up shop
            st.button("Show an example, without AI", key="example report", on_click=show_example_report)
        return
    st.caption(plain(f"Report {report.report_id}, {report.at:%d %b %Y, %H:%M}. {len(report.rows)} past messages, read "
                     f"by: {report.read_by}"))
    if report.read_by == practice.PREPARED:
        st.warning("This is an example. The answers were prepared beforehand, so it says nothing about how good the "
                   "AI is. For a real one, run: python -m marlo.practice")
    for verdict, title in ((CORRECT, "right"), (CAUGHT, "wrong or unsure, and Marlo would have asked"),
                           (MISSED, "wrong, and nobody would have been warned")):
        rows = report.having(verdict)
        with st.expander(f"**{len(rows)}** {title}"):
            for row in rows:
                st.markdown(f"**{plain(row['message_id'])}** {plain(desk.one_line(row['text'], 300))}")
                worth = f"{row['order_id']}, {rupees(Decimal(row['total']))}: " if row["order_id"] else ""
                words = f"The shop recorded {worth}{'; '.join(row['recorded']) or 'no order'}."
                if row["problems"]:
                    words += f" Marlo read: {'; '.join(row['marlo']) or 'no order'}."
                st.caption(plain(words))
    if accepted == report.report_id:
        st.success("Accepted. A person still approves every order, until you move a customer up below.")
    else:
        st.button("Accept this report", type="primary", key="accept report", disabled=not by,
                  on_click=ask_trust, args=(lambda trust: trust.accept_report(report.report_id, by),
                                            "Report accepted. Every customer is now at level 1, ask always."))


def trust_page(book: OrderBook, by: str | None) -> None:
    now, records = book.trust.state(), book.trust.records()
    customers = {c.customer_id: c.name for c in book.shop.list_customers()}
    trusted = [name for id_, name in customers.items() if now.level(id_) == ASK_WHEN_RISKY]
    s = now.settings
    if now.stopped:
        st.warning("**Switched off.** Marlo saves nothing without a person.")
        st.button("Switch it on again", key="allow", disabled=not by, on_click=ask_trust,
                  args=(lambda trust: trust.allow(by), "Switched on. Every customer has the level they had before."))
    elif trusted:
        st.info(plain(f"Marlo may save small orders of {', '.join(trusted)} without a person."))
        st.button("Switch it off for everyone", type="primary", key="stop all", disabled=not by, on_click=ask_trust,
                  args=(lambda trust: trust.stop(by), "Switched off. Every order goes to a person now."))
    else:
        st.info("Marlo saves nothing without a person. That changes only when the owner moves a customer up below.")
    if not by:
        st.caption("Choose your name at the top to change anything here.")

    practice_report(book, by, now.accepted)

    st.subheader("Customers", anchor=False)
    known = [id_ for id_ in customers if id_ in records]
    for id_ in sorted(known, key=lambda id_: (-now.level(id_), -records[id_].streak)):
        record, level = records[id_], now.level(id_)
        with st.container(border=True, key=f"trust {id_}"):
            with st.container(horizontal=True, vertical_alignment="center"):
                st.markdown(f"**{plain(customers[id_])}**", width="content")
                st.badge(f"{level}. {LEVELS[level]}", color="green" if level == ASK_WHEN_RISKY else "gray")
                st.space("stretch")
                if level == ASK_WHEN_RISKY:
                    st.button("Ask me about every order", key=f"lower {id_}", disabled=not by, on_click=ask_trust,
                              args=(lambda trust, id_=id_: trust.lower_level(id_, by, "Lowered by hand."),
                                    f"{customers[id_]} is back at level 1."))
                elif book.trust.why_not_raise(id_) is None:
                    st.button("Let small orders pass", type="primary", key=f"raise {id_}", disabled=not by,
                              on_click=ask_trust, args=(lambda trust, id_=id_: trust.raise_level(id_, by),
                                                        f"Small orders of {customers[id_]} can now pass."))
            st.caption(plain(desk.trust_line(id_, record, now)))
    rest = [name for id_, name in customers.items() if id_ not in records]
    if rest:
        st.caption(plain(f"No checked orders in Marlo yet: {', '.join(rest)}"))

    with st.expander("The limits"):
        st.caption("Only the owner can change these. All five are starting guesses.")
        st.number_input("Most rupees at risk in an order nobody checks", 0, 5_000, int(s.limit), key="set limit")
        st.number_input("Orders of this value or more always go to a person (₹)", 0, int(HIGHEST), int(s.always_person),
                        step=1000, key="set always_person")
        st.number_input("Checked orders in a row without a mistake, before a customer can move up", 5, 1_000, s.streak,
                        key="set streak")
        st.number_input("Minutes before Marlo saves a passed order", 5, 1_440, s.wait_minutes, key="set wait_minutes")
        st.number_input("One in how many passed orders a person checks anyway", 1, 50, s.one_in, key="set one_in")
        st.button("Save the limits", key="save limits", disabled=not by, on_click=change_settings, args=(by,))
    steps = book.trust.history()
    if steps:
        with st.expander("History"):
            st.markdown("\n".join(f"- {plain(f'{e.at:%d %b, %H:%M}')} · {plain(desk.trust_step(e, customers))}"
                                  for e in steps))


def reminder_box(a: Account, book: OrderBook, by: str | None) -> None:
    """The reminder: nothing yet, to read and approve, or approved and on its way."""
    r, state_now, id_ = a.reminder, a.reminder.state if a.reminder else None, a.customer.customer_id
    if state_now == SENDING:
        st.warning("Marlo does not know whether this reminder went out. Look in WhatsApp.")
        st.text(r.text)
        with st.container(horizontal=True):
            st.button("It was sent", key="was sent", disabled=not by, on_click=reminder_sent, args=(r.draft_id, by))
            st.button("It was not sent", key="was not sent", disabled=not by, on_click=reminder_not_sent,
                      args=(r.draft_id, by))
        return
    if state_now in (DRAFT, APPROVED) and (a.hold or not a.fits(r)):
        st.warning(plain(f"Do not send the reminder from {r.at:%d %b}. {a.hold or 'Their bills have changed since.'}"))
        st.button("Put it away", key="drop", disabled=not by, on_click=drop_reminder, args=(r.draft_id, by))
        return
    if state_now == DRAFT:
        p = r.proposal
        with st.container(border=True, key="draft"):
            st.markdown(f"**{plain(desk.approach_line(p))}**")
            if p.because:
                st.markdown("\n".join(f"- {plain(b)}" for b in p.because))
            elif p.lookups:
                st.caption("Nothing in their account calls for anything else.")
            if p.why_standard:
                st.caption(plain(p.why_standard + " So this is Marlo's standard text, and nobody looked at their history."))
            elif p.lookups and p.standard and p.approach in (GENTLE, FIRM):
                st.caption("The words are Marlo's standard text, because the AI's could not be used.")
            if p.approach == WAIT:
                st.button(f"Wait until {p.wait_until:%d %b}", type="primary", key="wait", disabled=not by, on_click=wait_for,
                          args=(r.draft_id, a, by))
            st.text_area("The reminder. You can change it" if p.approach in (GENTLE, FIRM) else "If you want to write anyway",
                         p.text, key=f"reminder {r.draft_id}", height=260)
            with st.container(horizontal=True):
                st.button("Approve this reminder", type="primary" if p.approach in (GENTLE, FIRM) else "secondary",
                          key="approve reminder", disabled=not by, on_click=approve_reminder, args=(r.draft_id, by))
                st.button("Do not send", key="drop", disabled=not by, on_click=drop_reminder, args=(r.draft_id, by))
        return
    if state_now == APPROVED:
        with st.container(border=True, key="approved"):
            st.markdown(plain(f"Approved by {r.approved_by}. Not sent yet."))
            if r.trouble:
                st.warning(plain(f"It did not reach the customer. {r.trouble}"))
            st.text(r.text)
            with st.container(horizontal=True):
                with whatsapp.Inbox(book.database, book.shop_id) as inbox:
                    by_marlo = settings.ready(settings.WHATSAPP, book.shop_id) and inbox.may_write(whatsapp.number(a.customer.phone))
                if by_marlo:
                    st.button("Send it on WhatsApp", type="primary", key="send reminder", disabled=not by,
                              on_click=send_reminder, args=(r.draft_id, by))
                if link := whatsapp.link(a.customer.phone, r.text):
                    st.link_button("Open it in my WhatsApp", link, disabled=not by)
                st.button("I sent it", key="i sent it", disabled=not by, on_click=reminder_sent, args=(r.draft_id, by))
                st.button("Do not send", key="drop", disabled=not by, on_click=drop_reminder, args=(r.draft_id, by))
            st.caption("“Open it in my WhatsApp” fills in the words, and you press send there. Then press “I sent it” here.")
        return
    if a.hold:
        st.info(plain(a.hold))
        return
    with st.container(horizontal=True):
        asked = st.button("Suggest a reminder", type="primary", key="suggest reminder", disabled=not by)
        plain_one = st.button("Use the standard text, without AI", key="standard reminder", disabled=not by)
    if asked or plain_one:
        with st.spinner("Looking at their account"):
            suggest_reminder(book, id_, asked)
        st.rerun()


def note_form(a: Account, by: str | None) -> None:
    id_ = a.customer.customer_id
    form, waiting = f"said {id_} {len(a.notes)}", state.get(f"words from {id_}")  # a new note starts a new form
    with st.expander("Write down what they said", expanded=bool(waiting)):
        kind = st.selectbox("What is it?", list(desk.SAID), index=None, format_func=desk.SAID.get, key=f"{form} kind",
                            placeholder="Choose")
        if kind == PROMISED:
            st.number_input("How much? (₹)", min_value=0.0, value=float(a.total) or None, step=100.0, format="%g",
                            key=f"{form} amount")
        if kind == DISPUTED:
            st.selectbox("Which bill?", [b.order_id for b in a.bills], index=None, key=f"{form} bill",
                         placeholder="Choose the bill",
                         format_func={b.order_id: f"{b.order_id}, {b.order_date:%d %b}, {rupees(b.left)}"
                                      for b in a.bills}.get)
        if kind in (PROMISED, PAUSED):
            st.date_input("By which day?" if kind == PROMISED else "Until which day?", None, a.today,
                          a.today + timedelta(LONGEST_PAUSE), key=f"{form} until", format="DD/MM/YYYY")
        st.text_area("Their words, or yours", value=waiting or "", key=f"{form} words")
        st.button("Keep this", key="keep note", disabled=not by or not kind, on_click=keep_note, args=(id_, form, by))


def payment_form(a: Account, book: OrderBook, by: str | None) -> None:
    id_, steps = a.customer.customer_id, book.payments.history(a.customer.customer_id)
    form = f"paid {id_} {sum(e.action == 'received' for e in steps)}"  # a recorded payment starts a new form
    with st.expander("They paid"):
        st.number_input("How much? (₹)", min_value=0.0, value=None, step=100.0, format="%g", key=f"{form} amount")
        st.date_input("On which day?", a.today, a.today - timedelta(365), a.today, key=f"{form} day", format="DD/MM/YYYY")
        st.selectbox("How?", METHODS, index=None, key=f"{form} method", placeholder="Choose")
        bills = {b.order_id: f"{b.order_id}, {b.order_date:%d %b}, {rupees(b.left)}" for b in a.bills}
        st.selectbox("For which bill?", list(bills), index=None, format_func=bills.get, key=f"{form} bill",
                     placeholder="Not said: the oldest bills first")
        st.button("Record the payment", key="record payment", disabled=not by, on_click=record_payment, args=(id_, form, by))
        for p in book.payments.recorded(id_)[:5]:
            with st.container(horizontal=True, vertical_alignment="center"):
                st.markdown(plain(f"{p.paid_on:%d %b}: {rupees(p.amount)} by {p.method}, {p.payment_id}"), width="stretch")
                st.button("Take it back", key=f"undo {p.payment_id}", disabled=not by, on_click=undo_payment,
                          args=(id_, p.payment_id, by))


def payer_page(a: Account, book: OrderBook, by: str | None) -> None:
    id_ = a.customer.customer_id
    st.button("Back to the list", icon=":material/arrow_back:", on_click=open_payer, args=(None,))
    label, color = desk.payment_badge(a)
    with st.container(horizontal=True, vertical_alignment="center"):
        st.subheader(plain(a.customer.name), anchor=False, width="content")
        st.badge(label, color=color)
    if a.late:
        disputes = {" ": ["In dispute" if b.order_id in a.disputed else "" for b in a.late]} if a.disputed else {}
        st.table({"Bill": [b.order_id for b in a.late], "Due": [f"{b.due_date:%d %b}" for b in a.late],
                  "Late by": [desk.days((a.today - b.due_date).days) for b in a.late],
                  "Still to pay": [plain(rupees(b.left)) for b in a.late],
                  **disputes}, hide_index=True)
        st.markdown(plain(desk.late_line(a)))
    newest = newest_payment(book.shop)
    st.caption(plain(f"Owes {rupees(a.owed)} in all, with bills that are not due yet. {a.customer.contact}, "
                     f"{a.customer.phone}." + (f" The newest payment in the records is from {newest:%d %b}." if newest else "")))
    if not by:
        st.info("Choose your name at the top to decide.")
    payment_form(a, book, by)
    reminder_box(a, book, by)
    if a.notes:
        st.markdown("**What they said**")
        for n in a.notes:
            with st.container(horizontal=True, vertical_alignment="center"):
                st.markdown(plain(desk.note_line(n)), width="stretch")
                if n.status in (OPEN, BROKEN) and n.kind != NOTED:
                    st.button("This is over", key=f"settle {n.note_id}", disabled=not by, on_click=settle_note,
                              args=(id_, n.note_id, by))
    note_form(a, by)
    if steps := book.payments.history(id_):
        with st.expander("History"):
            st.markdown("\n".join(f"- {plain(f'{e.at:%d %b, %H:%M}')} · {plain(desk.payment_step(e))}" for e in steps))


def payments_page(accounts: list[Account], book: OrderBook) -> None:
    newest = newest_payment(book.shop)
    if newest:
        st.caption(f"The newest payment in the records is from {newest:%d %b %Y}. Record later ones before you "
                   "remind anyone: open the customer, then “They paid”.")
    if not accounts:
        st.info("Nobody is late with a payment.")
    for a in accounts:
        label, color = desk.payment_badge(a)
        with st.container(border=True, key=f"payer {a.customer.customer_id}"):
            with st.container(horizontal=True, vertical_alignment="center"):
                st.markdown(f"**{plain(a.customer.name)}**", width="content")
                st.badge(label, color=color)
                st.space("stretch")
                st.markdown(f"**{plain(rupees(sum(b.left for b in a.late)))}**", width="content")
                st.button("Open", key=f"open payer {a.customer.customer_id}", on_click=open_payer,
                          args=(a.customer.customer_id,))
            st.markdown(plain(desk.late_line(a)))
            if a.hold:
                st.caption(plain(a.hold))
    others = {c.customer_id: c.name for c in book.shop.list_customers()}
    for a in accounts:
        others.pop(a.customer.customer_id)
    picked = st.selectbox("Someone who is not late", list(others), index=None, format_func=others.get, key="other payer",
                          placeholder="Choose the customer, for example to record a payment")
    if picked:
        open_payer(picked)
        st.rerun()


def sign_out() -> None:
    with Logins(settings.database()) as door:
        door.sign_out(online.session_token() or "")


def change_password(username: str) -> None:
    old, new, again = (state.get(f"password {n}") or "" for n in ("old", "new", "again"))
    if new != again:
        return say("error", "The two new passwords are not the same.")
    try:
        with Logins(settings.database()) as door:
            login = door.who(online.session_token())
            if login is None or login.username != username:
                raise SignedOut()
            door.change_password(username, old, new)
    except (WrongLogin, ValueError, RecordsUnavailable) as e:
        say("error", str(e))


def me(login: Login) -> None:
    with st.popover(login.name, icon=":material/person:"):
        st.markdown(plain(f"{login.name}, {login.role}"))
        st.caption(plain(login.shop_name))
        st.button("Sign out", key="sign out", on_click=sign_out)
        with st.form("password", border=False):
            st.markdown("**Change your password**")
            st.text_input("The one you have now", type="password", key="password old")
            st.text_input(f"The new one, at least {SHORTEST} characters", type="password", key="password new")
            st.text_input("The new one again", type="password", key="password again")
            st.form_submit_button("Change it and sign in again", on_click=change_password, args=(login.username,))


def signed_out_page() -> None:
    st.title("Approval desk", anchor=False)
    st.info("You are signed out.")
    st.html(f'<a href="{online.SIGN_IN}" target="_self">Sign in</a>')
    st.caption("If that page is not there, Marlo was started without it. Start it with: streamlit run online.py")


def page(book: OrderBook, login: Login | None) -> None:
    left, right = st.columns([3, 2], vertical_alignment="bottom")
    left.title("Approval desk", anchor=False)
    if login:
        left.caption(plain(login.shop_name))
        by = login.name
        with right:
            me(login)
    else:
        staff = {p.name: f"{p.name} ({p.role})" for p in book.shop.list_staff()}
        by = right.selectbox("You are", list(staff), index=None, format_func=staff.get, key="you",
                             bind="query-params", placeholder="Choose your name")

    release(book)
    everything = book.entries()
    state.orders_seen = len(everything)
    with whatsapp.Inbox(book.database, book.shop_id) as inbox:
        if stuck := inbox.stuck():
            st.warning(f"{stuck} WhatsApp message{'s have' if stuck > 1 else ' has'} arrived but could not be handled "
                       "yet. The window with “python connect.py run” says why.")
    groups = {"decide": desk.queue([e for e in everything if e.status == "waiting"],
                                        book.trust.records()),
              "deliver": [e for e in everything if e.status == "approved"],
              "closed": [e for e in reversed(everything) if e.status in ("delivered", "cancelled", "rejected")]}
    accounts = book.payments.accounts()
    groups["payments"] = [a for a in accounts if not a.hold or a.reminder and a.reminder.state in (APPROVED, SENDING)]
    view = st.segmented_control(
        "Show", list(VIEWS), default="decide", required=True, key="view", label_visibility="collapsed",
        format_func=lambda v: f"{VIEWS[v]} ({len(groups[v])})" if v in groups else VIEWS[v], on_change=show_view)
    for kind, text in state.pop("said", []):
        getattr(st, kind)(plain(text))

    if state.get("order"):
        order_page(book.get(state.order), book, by)
    elif view == "add":
        add_page(book)
    elif view == "payments" and state.get("payer"):
        payer_page(book.payments.account(state.payer), book, by)
    elif view == "payments":
        payments_page(accounts, book)
    elif view == "trust":
        trust_page(book, by)
    elif groups[view]:
        order_list(groups[view], book)
    elif everything:
        st.info({"decide": "Nothing is waiting for a decision.", "deliver": "Nothing is waiting to be delivered.",
                 "closed": "No order has been closed yet."}[view])
    elif book.shop_id != settings.SHOP:
        st.info("No messages yet. Add the first one.")
    else:
        st.info("No messages yet. Add one, or try the desk with made-up examples. The examples need no AI.")
        if st.button("Load the examples", type="primary"):
            desk.add_examples(book)
            st.rerun()


def main() -> None:
    make_ready(settings.database())
    here = who_is_here()
    if here is None:
        state.clear()
        return signed_out_page()
    if state.get("here", here.key) != here.key:
        state.clear()  # someone else signed in: nothing of the person before may stay on the screen
    state.here = here.key
    catch_up(here.shop_id, settings.database())
    with open_book() as book:
        page(book, here.login)
    watch_the_clock()


settings.load()
st.set_page_config("Marlo", page_icon=":material/inventory_2:", layout="centered")
try:
    main()
except (RecordsUnavailable, BadData, *store.Errors) as error:
    st.error(plain(f"The shop's records cannot be read, so nothing can be decided now. {error}"))
