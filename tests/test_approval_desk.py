"""The Approval desk, used the way a person would: open an order, press a button, read what it says."""

import re
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from marlo import desk, reader, settings, whatsapp
from marlo.bench.cases import load_open
from marlo.forms import Draft, DraftLine, Form, FormItem, Message, NotSetUp, Reply
from marlo.orderbook import INDIA, OrderBook
from marlo.practice import practise
from marlo.reader import ReaderFailed
from marlo.records.build import build
from marlo.flow import OrderFlow, take
from marlo.listener import Heard
from marlo.media import keep

APP = str(Path(__file__).parents[1] / "approval_desk.py")
SHARMA, STRANGER = "+91 00000 00001", "+91 00000 00099"
ASHA, RAVI = "Asha Agrawal", "Ravi Joshi"


@pytest.fixture
def database(folder, tmp_path, monkeypatch):
    path = build(folder, tmp_path / "shop.db")
    monkeypatch.setenv("MARLO_DATABASE", str(path))
    return path


@pytest.fixture
def book(database):
    with OrderBook(database=database) as b:
        yield b


def new(book, *items, sender=SHARMA, text=None, is_order=True):
    form = Form(is_order, tuple(FormItem(*i) for i in items))
    return take(Message(text or str(items), sender), book, lambda m: Reply(form, Decimal("0.0006"))).order_id


def start(you=ASHA, order=None, view="decide"):
    at = AppTest.from_file(APP, default_timeout=20)
    at.session_state["you"], at.session_state["view"], at.session_state["order"] = you, view, order
    return ok(at.run())


def ok(at):
    assert not at.exception, at.exception
    return at


def press(at, key):
    button = at.button(key=key)
    assert not button.disabled, key
    return ok(button.click().run())


def said(at):
    return " ".join(re.sub(r"\\(.)", r"\1", box.value) for kind in (at.success, at.warning, at.error, at.info)
                    for box in kind)


def keys(at):
    return [b.key for b in at.button]


def test_approve_then_deliver(book):
    id_ = new(book, ("cheeni", 2, "bori"))
    at = press(press(start(), f"open {id_}"), f"approve {id_}")
    assert "ORD-1 approved. Draft invoice ₹4,300" in said(at) and at.session_state["order"] is None
    assert (book.get(id_).status, book.history(id_)[-1].by) == ("approved", ASHA)
    at = press(start(RAVI, id_, "deliver"), f"deliver {id_}")
    assert "₹4,300 is now owed" in said(at)
    assert (book.get(id_).status, book.history(id_)[-1].by) == ("delivered", RAVI)


def test_without_a_name_nothing_can_be_decided(book):
    ids = [new(book, ("cheeni", 2, "bori")), new(book, ("dal", 2, "kg")), new(book, text="Namaste", is_order=False)]
    for id_ in ids:
        at = start(None, id_)
        assert "Choose your name" in said(at)
        assert all(b.disabled for b in at.button
                   if b.key and b.key.startswith(("approve", "reject", "close")) or (b.key or "").endswith("save"))


def test_an_unclear_order_has_no_approve_button_until_it_is_filled_in(book):
    id_ = new(book, ("dal", 5, "kg"))
    at = start(order=id_)
    assert f"approve {id_}" not in keys(at) and "could be" in said(at)
    form = f"change {id_} 1"
    box = at.selectbox(key=f"{form} product 0")
    assert box.value is None and box.options[:5] == [o for o in box.options if "Dal ·" in o]  # likely ones first
    ok(box.set_value("dal-toor").run())
    ok(at.selectbox(key=f"{form} unit 0 dal-toor").set_value("kg").run())
    at = press(at, f"{form} save")
    assert "ready to approve" in said(at)
    event = book.history(id_)[-1]
    assert (event.by, event.reason, event.detail["marlos_mistake"]) == (ASHA, desk.FOUND_OUT, False)
    press(at, f"approve {id_}")
    assert book.get(id_).status == "approved"


def test_a_change_needs_a_reason_and_marlos_mistakes_are_marked(book):
    id_ = new(book, ("cheeni", 2, "bori"), ("jeera", 1, "kg"))
    form = f"change {id_} 1"
    at = press(start(order=id_), f"{form} remove 1")
    ok(at.number_input(key=f"{form} quantity 0").set_value(2.5).run())
    at = press(at, f"{form} save")
    assert "Choose why" in said(at) and book.get(id_).check_number == 1
    assert at.number_input(key=f"{form} quantity 0").value == 2.5  # nothing typed is lost
    ok(at.selectbox(key=f"{form} why").set_value("Marlo got it wrong").run())
    press(at, f"{form} save")
    entry = book.get(id_)
    assert [(l.product_id, l.quantity) for l in entry.checked.lines] == [("sugar", Decimal("2.5"))]
    assert book.history(id_)[-1].detail["marlos_mistake"] is True


def test_a_stopped_order_shows_why_and_keeps_the_note(book):
    id_ = new(book, ("cheeni", 40, "bori"))
    at = start(order=id_)
    assert "over the credit limit" in said(at) and "Approve anyway" in at.button(key=f"approve {id_}").label
    at.text_input(key=f"note {id_}").set_value("Paid by UPI")
    press(at, f"approve {id_}")
    assert book.history(id_)[-1].reason == "Paid by UPI"


def test_nobody_approves_what_they_have_not_seen(book):
    id_ = new(book, ("cheeni", 2, "bori"))
    at = start(order=id_)
    book.correct(id_, Draft(True, (DraftLine("sugar", 9, "bori"),), "sharma-kirana"), RAVI, "He called", False)
    at = press(at, f"approve {id_}")  # the screen still showed 2 bori
    assert "Someone has changed" in said(at) and book.get(id_).status == "waiting"
    assert "19\\,350" in at.button(key=f"approve {id_}").label
    press(at, f"approve {id_}")
    assert book.invoice(id_).total == 19350


def test_the_second_person_is_told_who_was_first(book):
    id_ = new(book, ("cheeni", 2, "bori"))
    at = start(order=id_)
    book.approve(id_, 1, RAVI)
    assert f"already done by {RAVI}" in said(press(at, f"approve {id_}"))
    id_ = new(book, ("cheeni", 1, "bori"))
    at = start(order=id_)
    book.reject(id_, RAVI, "Called off")
    assert "already rejected" in said(press(at, f"approve {id_}"))


def test_rejecting_and_cancelling_need_a_reason(book):
    id_ = new(book, ("cheeni", 2, "bori"))
    at = press(start(order=id_), f"reject button {id_}")
    assert "Give a reason" in said(at)
    ok(at.selectbox(key=f"reject {id_}").set_value("Another reason").run())
    assert "Give a reason" in said(press(at, f"reject button {id_}"))
    at.text_input(key=f"reject {id_} note").set_value("Moved away")
    press(at, f"reject button {id_}")
    assert (book.get(id_).status, book.history(id_)[-1].reason) == ("rejected", "Moved away")

    id_ = new(book, ("cheeni", 3, "bori"))
    book.approve(id_, 1, ASHA)
    at = start(order=id_, view="deliver")
    at.selectbox(key=f"cancel {id_}").set_value("The customer called it off")
    assert "credit are free again" in said(press(at, f"cancel button {id_}"))
    assert book.get(id_).status == "cancelled"


def test_a_delivery_can_be_undone_and_a_mistake_reported(book):
    id_ = new(book, ("cheeni", 2, "bori"))
    book.approve(id_, 1, ASHA)
    book.deliver(id_, ASHA)
    at = start(order=id_, view="closed")
    at.radio(key=f"mistake {id_}").set_value("Marlo got it wrong")
    at.text_input(key=f"mistake {id_} note").set_value("Wanted atta")
    at = press(at, f"mistake button {id_}")
    assert book.history(id_)[-1].detail == {"marlos_mistake": True}
    at.text_input(key=f"undo {id_}").set_value("Van came back")
    press(at, f"undo button {id_}")
    assert book.get(id_).status == "approved"


def test_a_greeting_is_closed_in_one_press(book):
    id_ = new(book, text="Namaste", is_order=False)
    press(start(order=id_), f"close {id_}")
    assert (book.get(id_).status, book.history(id_)[-1].reason) == ("rejected", desk.NOT_AN_ORDER)


def test_an_unknown_number_needs_a_customer_first(book):
    id_ = new(book, ("cheeni", 2, "bori"), sender=STRANGER)
    at = start(order=id_)
    assert at.button(key=f"approve {id_}").disabled and "no customer yet" in said(at)


def test_an_order_can_wait_for_the_customers_answer(book):
    id_ = new(book, ("dal", 5, "kg"))
    at = start(order=id_)
    assert "Write down what you asked" in said(press(at, f"ask button {id_}"))
    at.text_area(key=f"ask {id_}").set_value("Toor **or** chana?")
    at = press(at, f"ask button {id_}")
    assert "send the question yourself" in said(at) and desk.standing(book.get(id_)) == "asked"
    assert "Toor \\*\\*or" in " ".join(m.value for m in at.markdown)
    at.text_area(key=f"reply {id_}").set_value("toor")
    at = press(at, f"reply button {id_}")
    assert "The customer answered" in said(at) and "toor" in said(at)
    assert desk.standing(book.get(id_)) == "unclear" and "toor" in desk.headline(book.get(id_))
    assert f"ask button {id_}" in keys(at)


def test_the_desk_finishes_a_message_that_was_cut_off(book, monkeypatch):
    monkeypatch.setattr(reader, "read", lambda m: Reply(SUGAR))
    id_ = book.receive(Message("2 bori cheeni", SHARMA)).order_id
    assert f"approve {id_}" in keys(start(order=id_))


# Adding messages

def send(monkeypatch, answer, text="2 bori cheeni", sender=f"Sharma Kirana Store, {SHARMA}"):
    def read(message):
        if isinstance(answer, Exception):
            raise answer
        return Reply(answer)
    monkeypatch.setattr(reader, "read", read)
    at = start(view="add")
    at.text_area[0].set_value(text)
    if sender:
        at.selectbox(key="sender").set_value(sender)
    return ok(next(b for b in at.button if b.label == "Read this message").click().run())


SUGAR = Form(True, (FormItem("cheeni", 2, "bori"),))


def test_a_new_message_opens_as_an_order(book, monkeypatch):
    at = send(monkeypatch, SUGAR)
    assert at.session_state["order"] == "ORD-1" and "approve ORD-1" in keys(at)
    assert book.get("ORD-1").message == Message("2 bori cheeni", SHARMA)


def test_when_the_ai_is_down_the_message_is_typed_in(book, monkeypatch):
    at = send(monkeypatch, ReaderFailed("no answer"))
    assert "has not read this message" in said(at)
    form = "change ORD-1 0"
    assert at.selectbox(key=f"{form} customer").value == "sharma-kirana"
    ok(at.selectbox(key=f"{form} product 0").set_value("sugar").run())
    at.number_input(key=f"{form} quantity 0").set_value(2.0)
    ok(at.selectbox(key=f"{form} unit 0 sugar").set_value("bori").run())
    press(press(at, f"{form} save"), "approve ORD-1")
    assert book.invoice("ORD-1").total == 4300


def test_marlo_can_try_an_unread_message_again(book, monkeypatch):
    at = send(monkeypatch, ReaderFailed("no answer"))
    monkeypatch.setattr(reader, "read", lambda m: Reply(SUGAR))
    assert "approve ORD-1" in keys(press(at, "again ORD-1"))
    assert len(book.entries()) == 1


def test_without_a_key_the_message_is_kept_and_the_reason_shown(book, monkeypatch):
    at = send(monkeypatch, NotSetUp("Set GEMINI_API_KEY first."))
    assert "GEMINI_API_KEY" in said(at) and "is saved" in said(at)
    assert book.get("ORD-1").status == "waiting" and book.history("ORD-1")[-1].action == "read_failed"


def test_an_empty_message_is_not_saved(book, monkeypatch):
    assert "type the message" in said(send(monkeypatch, SUGAR, "  ", None)) and book.entries() == []


def test_what_counts_as_a_phone_number():
    assert all(desk.is_phone(t) for t in ("+91 00000 00001", "0000000001", "+91-00000-00001"))
    assert not any(desk.is_phone(t) for t in ("Raju", "12345", "+++--- ()()", "Raju 0000000001"))


# Starting up, and trouble


@pytest.mark.sqlite_file
def test_the_first_start_builds_the_shop_and_offers_examples(tmp_path, monkeypatch):
    monkeypatch.setenv("MARLO_DATABASE", str(tmp_path / "new.db"))
    at = start(None)
    ok(next(b for b in at.button if b.label == "Load the examples").click().run())
    with OrderBook(database=tmp_path / "new.db") as book:
        standing = {desk.standing(e) for e in book.entries()}
        assert standing == {"clear", "unclear", "stopped", "not an order", "not read"}
        for entry in book.entries():
            start(order=entry.order_id)


def test_unreadable_records_stop_everything(tmp_path, monkeypatch):
    broken = tmp_path / "broken.db"
    broken.write_bytes(b"this is not a database at all")
    monkeypatch.setenv("MARLO_DATABASE", str(broken))
    at = start()
    assert "nothing can be decided" in said(at) and not at.button
    assert broken.read_bytes() == b"this is not a database at all"


def test_the_biggest_order_comes_first_and_greetings_last(book):
    hello = new(book, text="Namaste", is_order=False)
    small, big = new(book, ("cheeni", 1, "bori")), new(book, ("cheeni", 5, "bori"))
    unknown = new(book, ("dal", 5, "kg"))
    assert [e.order_id for e in desk.queue(book.entries())] == [unknown, big, small, hello]
    book.ask_customer(unknown, "Which dal?", ASHA)
    assert [e.order_id for e in desk.queue(book.entries())] == [big, small, unknown, hello]


def test_nothing_in_a_message_becomes_formatting():
    text = "**b** <i> :red[x] $a$ [l](http://e.com) www.e.com a@e.com `c`"
    shown = desk.plain(text)
    assert not re.search(r"(?<!\\)[*<>:\[\]$()`@./]", shown)
    assert "www\u2060\\." in shown and "http\u2060\\:" in shown
    assert re.sub(r"\\(.)|\u2060", r"\1", shown) == text


def test_every_open_message_can_be_shown(book):
    """All 70, as orders waiting for a person. A sample of pages is drawn; every label is made."""
    for case in load_open(book.shop):
        form = Form(case.is_order, tuple(FormItem(l.item, l.quantity, l.unit) for l in case.lines), case.customer)
        entry = take(case.message, book, lambda m: Reply(form))
        assert desk.customer_name(entry, book.shop) and desk.standing(entry) in desk.BADGES
        assert all(desk.step(e) for e in book.history(entry.order_id))
    start()
    for entry in book.entries()[::7]:
        start(order=entry.order_id)


def suggested(book, items, products, question=None):
    from marlo.investigator import make_investigator
    from marlo.records.server import sqlite_server
    form = Form(True, tuple(FormItem(*i) for i in items))
    ask = desk._prepared("habit", None, products, question)
    helping = make_investigator(ask=ask, server=sqlite_server(database=book.database))
    return take(Message(str(items), SHARMA), book, lambda m: Reply(form), investigator=helping).order_id


def test_a_suggestion_is_used_with_one_press_and_still_has_to_be_approved(book):
    id_ = suggested(book, [("dal", 5, "kg")], ["dal-toor"])
    assert "Marlo has a suggestion" in " ".join(c.value for c in start().caption)
    assert start(None, id_).button(key=f"suggest {id_}").disabled
    at = start(order=id_)
    assert any("Toor Dal is in 9 of their last 11 orders" in re.sub(r"\\", "", c.value) for c in at.caption)
    assert f"approve {id_}" not in keys(at)
    at = press(at, f"suggest {id_}")
    assert "ready to approve" in said(at) and f"suggest {id_}" not in keys(at)
    assert (book.get(id_).status, book.history(id_)[-1].by) == ("waiting", ASHA)
    press(at, f"approve {id_}")
    assert book.get(id_).status == "approved"


def test_a_drafted_question_is_ready_to_send_and_stays_after_a_part_is_filled_in(book):
    id_ = suggested(book, [("dal", 5, "kg"), ("chana", 2, "kg")], ["dal-toor"], "Kaunsa chana?")
    at = start(order=id_)
    assert at.text_area(key=f"ask {id_}").value == "Kaunsa chana?"
    at = press(at, f"suggest {id_}")
    assert book.get(id_).checked.lines[0].product_id == "dal-toor"
    assert at.text_area(key=f"ask {id_}").value == "Kaunsa chana?"
    press(at, f"ask button {id_}")
    assert book.get(id_).question == "Kaunsa chana?"


# Trust (block 9)

@pytest.fixture
def trusted(book):
    """Sharma Kirana Store has 20 clean orders, and a practice report is there to read."""
    book._pick = lambda one_in: False  # the random check would stop one in ten of these runs
    for n in range(20):
        id_ = new(book, ("cheeni", 1, "kg"), text=f"number {n}")
        book.approve(id_, 1, RAVI)
    return book


def test_the_owner_moves_a_customer_up_and_anyone_can_switch_it_off(trusted):
    at = press(start(RAVI, view="trust"), "example report")
    assert "prepared beforehand" in said(at) and "raise sharma-kirana" not in keys(at)
    assert "Only the owner" in said(press(at, "accept report"))
    at = press(start(view="trust"), "accept report")
    at = press(at, "raise sharma-kirana")
    assert "may save small orders of Sharma Kirana Store" in said(at)

    id_ = new(trusted, ("cheeni", 5, "kg"))
    at = press(start(RAVI), f"open {id_}")
    assert any("Marlo saves this order at" in m.value for m in at.markdown)
    assert "now waits for your decision" in said(press(at, f"stop {id_}"))

    trusted.reject(id_, RAVI, "test")
    second = new(trusted, ("cheeni", 5, "kg"), text="another")
    assert trusted.get(second).held_until
    at = press(start(RAVI, view="trust"), "stop all")
    assert "Every order goes to a person now" in said(at) and trusted.get(second).held_until is None
    assert "Only the owner" in said(press(at, "allow"))


def test_an_order_saved_by_marlo_is_shown_and_a_mistake_in_it_ends_the_trust(trusted, database, monkeypatch):
    practise(trusted, None, "")
    trusted.trust.accept_report(1, ASHA)
    trusted.trust.raise_level("sharma-kirana", ASHA)
    early = datetime.now(INDIA) - timedelta(hours=1)
    with OrderBook(database=database, now=lambda: early, pick=lambda one_in: False) as past:
        id_ = new(past, ("cheeni", 5, "kg"))
    at = start(view="deliver")
    assert f"Marlo saved {id_}" in said(at) and trusted.get(id_).unchecked
    assert any("nobody checked it" in c.value for c in at.caption)
    at = press(at, f"open {id_}")
    at.radio(key=f"mistake {id_}").set_value("Marlo got it wrong")
    at.text_input(key=f"mistake {id_} note").set_value("It was 50 kg")
    press(ok(at.run()), f"mistake button {id_}")
    assert trusted.trust.state().level("sharma-kirana") == 1


def test_the_limits_can_be_changed_by_the_owner_only(trusted):
    for who, limit in ((RAVI, 50), (ASHA, 200)):
        at = start(who, view="trust")
        at.number_input(key="set limit").set_value(200)
        press(ok(at.run()), "save limits")
        assert trusted.trust.state().settings.limit == limit


def test_calling_a_clear_order_no_order_counts_as_marlos_mistake(book):
    for items, mistakes in ((("cheeni", 1, "bori"), 1), (("dal", 5, "kg"), 1)):  # Marlo had asked about the dal
        id_ = new(book, items)
        at = press(start(), f"open {id_}")
        at.selectbox(key=f"reject {id_}").set_value(desk.NOT_AN_ORDER)
        press(ok(at.run()), f"reject button {id_}")
        assert book.get(id_).status == "rejected" and book.trust.record("sharma-kirana").mistakes == mistakes


# Voice notes, WhatsApp and Tally (block 10)

def spoken(book, text="cheeni do bori", items=(("cheeni", 2, "bori"),), source=None):
    media = keep(book.media, b"OggS", "audio/ogg")
    form = Form(True, tuple(FormItem(*i) for i in items))
    with OrderFlow(book, lambda m: Reply(form), listener=lambda *_: Heard(text)) as flow:
        return flow.take(Message("", SHARMA, media), source).order_id


def test_a_voice_note_can_be_heard_beside_what_the_ai_wrote_down(book):
    id_ = spoken(book)
    at = start()
    assert any("[voice note] cheeni do bori" in re.sub(r"\\(.)", r"\1", m.value) for m in at.markdown)
    at = press(at, f"open {id_}")
    assert "cheeni do bori" in [t.value for t in at.text] and at.get("audio")
    assert any("Listen to it before you approve" in c.value for c in at.caption)


def test_a_question_goes_out_on_whatsapp_only_when_someone_presses(book, monkeypatch):
    id_, sent = spoken(book, "dal paanch kilo", (("dal", 5, "kg"),), "whatsapp:w1"), []
    assert f"send {id_}" not in keys(start(order=id_))  # not set up
    for name in settings.WHATSAPP:
        monkeypatch.setenv(name, "x")
    monkeypatch.setattr(whatsapp, "send_question", lambda service, inbox, to, text: sent.append((to, text)) or "wamid.1")
    at = start(order=id_)
    at.text_area(key=f"ask {id_}").input("Toor ya chana?").run()
    assert sent == []
    at = press(at, f"send {id_}")
    assert sent == [(SHARMA, "Toor ya chana?")] and "Sent on WhatsApp" in said(at)
    assert book.get(id_).question == "Toor ya chana?" and book.asked_as("wamid.1") == id_
    book.question_failed(id_, "Too late")
    assert "did not reach the customer. Too late" in said(start(order=id_))


def test_a_question_that_whatsapp_refuses_is_not_noted_as_asked(book, monkeypatch):
    id_ = spoken(book, "dal", (("dal", 5, "kg"),), "whatsapp:w1")
    for name in settings.WHATSAPP:
        monkeypatch.setenv(name, "x")
    at = start(order=id_)
    at.text_area(key=f"ask {id_}").input("Which?").run()
    assert "24 hours" in said(press(at, f"send {id_}"))  # nothing from this customer is in the inbox
    assert book.get(id_).question is None


def test_an_answer_that_is_a_new_order_becomes_one(book, monkeypatch):
    id_ = new(book, ("dal", 5, "kg"))
    with OrderFlow(book) as flow:
        flow.ask_customer(id_, "Which dal?", ASHA)
        flow.customer_replied(id_, "2 bori cheeni", "WhatsApp", "whatsapp:w2")
    monkeypatch.setattr(reader, "read", lambda m: Reply(Form(True, (FormItem("cheeni", 2, "bori"),))))
    at = press(start(order=id_), f"reply is new {id_}")
    assert at.session_state["order"] == "ORD-2" and book.get("ORD-2").checked.status == "clear"
    press(start(order=id_), f"reply is new {id_}")
    assert book.count() == 2


def test_where_an_invoice_stands_with_tally(book, monkeypatch):
    id_ = new(book, ("cheeni", 2, "bori"))
    book.approve(id_, 1, ASHA)
    assert not any("Tally" in c.value for c in start(order=id_, view="deliver").caption)
    monkeypatch.setenv("MARLO_TALLY_COMPANY", "Test")
    assert any("Not in Tally yet" in c.value for c in start(order=id_, view="deliver").caption)
    book.tally_refused(id_, "No such ledger")
    at = press(start(order=id_, view="deliver"), f"tally {id_}")
    assert "tries Tally again" in said(at) and [e.order_id for e in book.for_tally()] == [id_]
    book.tally_sent(id_, "Draft in Test")
    book.cancel(id_, ASHA, "no")
    assert "still in Tally" in said(start(order=id_, view="closed"))


def test_the_desk_says_when_whatsapp_messages_are_stuck(book):
    with whatsapp.Inbox(book.database, "kirana", now=lambda: datetime.now(INDIA) - timedelta(minutes=9)) as inbox:
        inbox._keep("whatsapp:w1", {"type": "text"}, SHARMA)
    assert "1 WhatsApp message has arrived" in said(start())


# Payments (block 11). The desk uses today's real date, so these only rely on bills that stay late.

BALAJI = "balaji-mart"


def payer(you=ASHA, customer=BALAJI):
    at = AppTest.from_file(APP, default_timeout=20)
    at.session_state["you"], at.session_state["view"], at.session_state["payer"] = you, "payments", customer
    return ok(at.run())


def test_a_reminder_is_written_approved_and_noted_as_sent(book):
    at = press(start(view="payments"), f"open payer {BALAJI}")
    at = press(at, "standard reminder")
    r = book.payments.account(BALAJI).reminder
    assert r.state == "draft" and "i sent it" not in keys(at)
    at.text_area(key=f"reminder {r.draft_id}").set_value(r.text + "\nShukriya")
    at = press(at, "approve reminder")
    r = book.payments.account(BALAJI).reminder
    assert (r.state, r.approved_by, r.text[-8:]) == ("approved", ASHA, "Shukriya")
    assert "send reminder" not in keys(at)  # WhatsApp is not connected
    at = press(at, "i sent it")
    assert "Reminded on" in said(at) and "standard reminder" not in keys(at)
    assert "approved the reminder" in " ".join(m.value for m in at.markdown)


def test_nobody_reminds_without_a_name(book):
    at = payer(None)
    assert at.button(key="suggest reminder").disabled and "Choose your name" in said(at)
    book.payments.approve(draft(book), "words", ASHA)
    at = payer(None)
    assert at.button(key="i sent it").disabled


def draft(book):
    from marlo.followup import write_reminder
    return write_reminder(book, BALAJI).draft_id


def test_without_a_key_the_suggestion_is_the_standard_text(book, monkeypatch):
    monkeypatch.delenv(reader.KEY, raising=False)
    at = press(payer(), "suggest reminder")
    assert book.payments.account(BALAJI).reminder.proposal.standard
    assert "nobody looked at their history" in " ".join(c.value for c in at.caption)


def test_a_promise_is_written_down_and_then_over(book):
    at, form = payer(), f"said {BALAJI} 0"
    at = ok(at.selectbox(key=f"{form} kind").set_value("promised").run())
    at.number_input(key=f"{form} amount").set_value(5000)
    at.date_input(key=f"{form} until").set_value(book.payments.today + timedelta(days=2))
    at = press(at, "keep note")
    assert "They promised ₹5,000" in said(at) and "suggest reminder" not in keys(at)
    note = book.payments.account(BALAJI).notes[0]
    at = press(at, f"settle {note.note_id}")
    assert "suggest reminder" in keys(at)


def test_a_reminder_that_no_longer_fits_can_only_be_put_away(book):
    id_ = draft(book)
    book.payments.approve(id_, "words", ASHA)
    book.payments.says_paid(BALAJI, "ho gaya", RAVI)
    at = payer()
    assert "Do not send the reminder" in said(at) and "i sent it" not in keys(at)
    press(at, "drop")
    assert book.payments.account(BALAJI).reminder.state == "dropped"


def test_sending_through_whatsapp_from_the_desk(book, monkeypatch):
    sent = []
    for name in settings.WHATSAPP:
        monkeypatch.setenv(name, "x")
    monkeypatch.setattr(whatsapp.WhatsApp, "send", lambda self, to, text: sent.append((to, text)) or "wamid.9")
    book.payments.approve(draft(book), "exactly this", ASHA)
    assert "send reminder" not in keys(payer())  # they have not written in the last 24 hours
    with whatsapp.Inbox(book.database, "kirana") as inbox:
        inbox._keep("whatsapp:w9", {"type": "text"}, "+910000000010", datetime.now(INDIA))
    at = press(payer(RAVI), "send reminder")
    assert sent == [("+910000000010", "exactly this")] and "Sent on WhatsApp" in said(at)


def test_a_message_about_a_payment_can_be_noted(book):
    id_ = new(book, sender="+91 00000 00010", text="Kal payment kar dunga", is_order=False)
    at = press(start(order=id_), f"payment {id_}")
    assert book.get(id_).status == "rejected"
    assert at.text_area(key=f"said {BALAJI} 0 words").value == "Kal payment kar dunga"
    at = ok(at.selectbox(key=f"said {BALAJI} 0 kind").set_value("noted").run())
    press(at, "keep note")
    assert book.payments.account(BALAJI).notes[0].words == "Kal payment kar dunga"


def test_a_payment_is_recorded_on_the_desk_and_taken_back(book):
    at, form = payer(), f"paid {BALAJI} 0"
    at.number_input(key=f"{form} amount").set_value(38660)
    at.selectbox(key=f"{form} method").set_value("UPI")
    at = press(at, "record payment")
    assert "still owes ₹0, and nothing is late" in said(at) and not book.payments.account(BALAJI).late
    at = press(at, "undo DESK-1")
    assert book.payments.account(BALAJI).owed == 38660
    assert "recorded a payment" in " ".join(m.value for m in at.markdown)


def test_someone_who_is_not_late_can_be_opened_to_record_a_payment(book):
    at = start(view="payments")
    at = ok(at.selectbox(key="other payer").set_value("sharma-kirana").run())
    assert "record payment" in keys(at)
