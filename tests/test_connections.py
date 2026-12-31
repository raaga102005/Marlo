"""Block 10 against stand-ins: a pretend WhatsApp, a pretend Tally and prepared AI answers. Nothing leaves the computer."""

import hashlib
import hmac
import json
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from decimal import Decimal

import httpx
import pytest
from starlette.testclient import TestClient

import connect
from marlo import settings
from marlo.connector import Connector, make_app
from marlo.flow import OrderFlow
from marlo.forms import OTHER, PHOTO, VOICE, Draft, DraftLine, Form, FormItem, Media, Message, NotSetUp, Reply
from marlo.listener import Heard, make_listener
from marlo.media import LARGEST, keep, type_of
from marlo.orderbook import INDIA, CannotApprove, OrderBook
from marlo.reader import Answer, ReaderFailed, _TryAgain
from marlo.records.build import build
from marlo.tally import Tally, TallyClosed, TallyRefused, _parse, load_names, send_invoices
from marlo.whatsapp import Inbox, WhatsApp, WhatsAppFailed, send_question, signed

SHARMA, PHONE, SECRET = "910000000001", "555", "app secret"
WORDS = {"do bori cheeni": [("cheeni", 2, "bori")], "2 bori cheeni": [("cheeni", 2, "bori")],
         "paanch kilo dal": [("dal", 5, "kilo")], "do bori cheeni aur [?]": [("cheeni", 2, "bori")]}


class Clock:
    def __init__(self):
        self.time = datetime(2026, 12, 30, 11, 0, tzinfo=INDIA)

    def __call__(self):
        return self.time


def reader(message):
    items = WORDS.get(message.text)
    return Reply(Form(bool(items), tuple(FormItem(*i) for i in items or ())), Decimal("0.0006"))


class Meta:
    """A pretend graph.facebook.com."""

    def __init__(self):
        self.files, self.sent, self.down, self.error = {"m1": (b"OggS voice", "audio/ogg; codecs=opus")}, [], False, None

    def __call__(self, request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == "Bearer token" and request.url.scheme == "https"
        if self.down:
            raise httpx.ConnectError("no network")
        if self.error:
            return httpx.Response(400, json={"error": {"code": self.error, "message": "x"}})
        id_ = request.url.path.split("/")[-1]
        if request.url.host == "files.example":
            return httpx.Response(200, content=self.files[id_][0])
        if request.method == "POST":
            self.sent.append(json.loads(request.content))
            return httpx.Response(200, json={"messages": [{"id": f"wamid.out{len(self.sent)}"}]})
        if id_ == PHONE:
            return httpx.Response(200, json={"display_phone_number": "+1 555", "verified_name": "Test"})
        return httpx.Response(200, json={"url": f"https://files.example/{id_}", "mime_type": self.files[id_][1]})


class PretendTally:
    """Keeps what is imported, and answers the four lists Marlo asks for. Refuses what the real one is known to refuse."""

    def __init__(self, company="Marlo Test"):
        self.company, self.closed, self.lose_answer, self.requests = company, False, False, []
        self.names = {"UNIT": {}, "LEDGER": {}, "STOCKITEM": {}}
        self.vouchers = {}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if self.closed:
            raise httpx.ConnectError("refused")
        root = ET.fromstring(request.content)
        self.requests.append(root)
        company = root.findtext(".//SVCURRENTCOMPANY")
        if root.findtext("HEADER/TALLYREQUEST") == "Export":
            type_ = root.findtext(".//COLLECTION/TYPE")
            assert type_ == "Company" or company == self.company
            rows = {"Company": lambda: [ET.Element("COMPANY", NAME=self.company)], "Voucher": lambda: self._found(root)}.get(
                type_, lambda: self._masters(type_.upper()))()
            body = b"".join(ET.tostring(r) for r in rows)
            return httpx.Response(200, content=b"<ENVELOPE><BODY><DATA><COLLECTION>" + body +
                                  b"<NOTE>&#4; Not Applicable</NOTE></COLLECTION></DATA></BODY></ENVELOPE>")
        assert company == self.company
        created, altered, errors = 0, 0, []
        for row in (r for m in root.iter("TALLYMESSAGE") for r in m):
            if row.tag != "VOUCHER":
                self.names[row.tag][row.get("NAME")] = Decimal(0)
                created += 1
                continue
            errors += self._wrong(row)
            if not errors:
                altered, created = (altered + 1, created) if row.get("REMOTEID") in self.vouchers else (altered, created + 1)
                self.vouchers[row.get("REMOTEID")] = row
        if self.lose_answer:
            raise httpx.ReadTimeout("no answer")
        lines = "".join(f"<LINEERROR>{e}</LINEERROR>" for e in errors)
        return httpx.Response(200, text=f"<RESPONSE>{lines}<CREATED>{created}</CREATED><ALTERED>{altered}</ALTERED>"
                                        f"<ERRORS>{len(errors)}</ERRORS></RESPONSE>")

    def _masters(self, type_):
        rows = []
        for name, balance in self.names[type_].items():
            row = ET.Element(type_, NAME=name)
            ET.SubElement(row, "CLOSINGBALANCE").text = f"{balance:,} kg" if type_ == "STOCKITEM" else f"{balance:.2f}"
            rows.append(row)
        return rows

    def _found(self, root):
        reference = re.fullmatch(r'\$Reference = "(.+)"', root.findtext(".//SYSTEM"))[1]
        rows = []
        for v in self.vouchers.values():
            if v.findtext("REFERENCE") == reference:
                row = ET.Element("VOUCHER")
                for tag in ("DATE", "REFERENCE", "PARTYLEDGERNAME"):
                    ET.SubElement(row, tag).text = v.findtext(tag)
                ET.SubElement(row, "AMOUNT").text = v.findtext("LEDGERENTRIES.LIST/AMOUNT")
                rows.append(row)
        return rows

    def _wrong(self, row):
        names = [("LEDGER", e.text) for e in row.iter("LEDGERNAME")] + [("STOCKITEM", e.text) for e in row.iter("STOCKITEMNAME")]
        found = [f"{kind.title()} '{name}' does not exist!" for kind, name in names if name not in self.names[kind]]
        lines = row.findall("LEDGERENTRIES.LIST") + row.findall("ALLINVENTORYENTRIES.LIST")
        if sum(Decimal(line.findtext("AMOUNT")) for line in lines):
            found.append("Voucher totals do not match!")
        return found


class Shop:
    def __init__(self, folder, tmp_path):
        self.database = build(folder, tmp_path / "shop.db")
        self.clock, self.meta, self.books, self.said = Clock(), Meta(), PretendTally(), []
        self.hears, self.failing = "do bori cheeni", None
        self.whatsapp = WhatsApp("token", PHONE, httpx.MockTransport(self.meta))
        self.tally = Tally("Marlo Test", transport=httpx.MockTransport(self.books))
        self.connector = Connector(self.database, self.whatsapp, self.tally, reader, self.listen,
                                   say=self.said.append, now=self.clock)
        self.book = OrderBook(database=self.database, now=self.clock)
        self.tally.fill(self.book.shop)
        self.web = TestClient(make_app(self.connector, PHONE, SECRET, "my words"))  # not entered, so no thread runs

    def listen(self, folder, media, products=()):
        self.products = products
        if self.failing:
            raise self.failing
        return make_listener(ask=lambda *_: Answer(json.dumps({"text": self.hears}), 100, 10))(folder, media)

    def call(self, value, phone=PHONE, secret=SECRET):
        body = json.dumps({"object": "whatsapp_business_account", "entry": [{"id": "1", "changes": [
            {"field": "messages", "value": {"metadata": {"phone_number_id": phone}, **value}}]}]}).encode()
        mark = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
        return self.web.post("/whatsapp", content=body, headers={"X-Hub-Signature-256": mark}).status_code

    def arrive(self, id_, type_="text", sender=SHARMA, context=None, **part):
        message = {"id": id_, "type": type_, "timestamp": str(int(self.clock.time.timestamp())), type_: part}
        if sender:
            message["from"] = sender
        if context:
            message["context"] = {"id": context}
        assert self.call({"messages": [message]}) == 200

    def last(self):
        return self.book.entries()[-1]


@pytest.fixture
def shop(folder, tmp_path):
    s = Shop(folder, tmp_path)
    yield s
    s.book.close()


def actions(shop, order_id):
    return [e.action for e in shop.book.history(order_id)]


# The whole way

def test_a_voice_note_becomes_a_draft_invoice(shop):
    shop.arrive("w1", "audio", id="m1", mime_type="audio/ogg; codecs=opus", voice=True)
    shop.connector.work()
    entry = shop.last()
    assert (entry.status, entry.checked.status, entry.checked.customer_id) == ("waiting", "clear", "sharma-kirana")
    assert (entry.heard, entry.message.text) == ("do bori cheeni", "do bori cheeni")
    assert (shop.book.media / entry.message.media.file).read_bytes() == b"OggS voice"
    assert not shop.books.vouchers  # nothing goes to Tally before a person approves
    with OrderFlow(shop.book, reader) as flow:
        assert flow.approve(entry.order_id, entry.check_number, "Asha").invoice.total == 4300
    shop.connector.work()
    [voucher] = shop.books.vouchers.values()
    assert voucher.findtext("ISOPTIONAL") == "Yes" and voucher.findtext("PARTYLEDGERNAME") == "Sharma Kirana Store"
    assert voucher.findtext("REFERENCE") == "ORD-1" and voucher.findtext("LEDGERENTRIES.LIST/AMOUNT") == "-4300.00"
    item = voucher.find("ALLINVENTORYENTRIES.LIST")
    assert [item.findtext(t) for t in ("STOCKITEMNAME", "BILLEDQTY", "RATE", "AMOUNT")] == [
        "Sugar", "100 kg", "43/kg", "4300.00"]
    assert actions(shop, "ORD-1") == ["received", "heard", "read", "checked", "approved", "tally_sent"]


# Voice notes and photos

def test_a_photo_with_a_caption(shop, tmp_path):
    media = keep(shop.book.media, b"picture", "image/jpeg")
    assert (media.kind, media.mime) == (PHOTO, "image/jpeg")
    shop.hears = "bori cheeni"
    with OrderFlow(shop.book, reader, listener=shop.listen) as flow:
        assert flow.take(Message("2", "+" + SHARMA, media)).message.text == "2\nbori cheeni"


def test_what_the_ai_could_not_make_out_blocks_the_order_until_a_person_looked(shop):
    shop.hears = "do bori cheeni aur [?]"
    shop.arrive("w1", "audio", id="m1")
    shop.connector.work()
    entry = shop.last()
    assert entry.checked.status == "unclear" and "make out" in entry.checked.problems[-1].text
    with OrderFlow(shop.book, reader) as flow:
        with pytest.raises(CannotApprove):
            flow.approve(entry.order_id, 1, "Asha")
        entry = flow.correct(entry.order_id, Draft(True, (DraftLine("sugar", 2, "bori"),), "sharma-kirana"), "Asha",
                             "Listened", False)
        assert entry.checked.status == "clear" and flow.approve(entry.order_id, 2, "Asha").invoice


def test_a_voice_note_never_passes_without_a_person(shop):
    from marlo.trust import Verdict
    media = keep(shop.book.media, b"x", "audio/ogg")
    with OrderFlow(shop.book, reader, listener=shop.listen) as flow:
        entry = flow.take(Message("", "+" + SHARMA, media))
        typed = flow.take(Message("2 bori cheeni", "+910000000003"))
    state = shop.book.trust.state

    class Trusted:
        settings, stopped = state().settings, False
        level = staticmethod(lambda _: 2)
    shop.book.trust.state = lambda: Trusted
    assert "voice note" in shop.book.trust.judge(entry).why and not shop.book.trust.judge(entry).alone
    assert isinstance(shop.book.trust.judge(typed), Verdict) and "voice" not in shop.book.trust.judge(typed).why


@pytest.mark.parametrize("media, why", [
    (Media(OTHER), "could not open"), (Media(VOICE, "gone.ogg", "audio/ogg"), "no longer")])
def test_what_cannot_be_opened_goes_to_a_person(shop, media, why):
    with OrderFlow(shop.book, reader) as flow:
        entry = flow.take(Message("", "+" + SHARMA, media))
    last = shop.book.history(entry.order_id)[-1]
    assert (entry.checked, last.action) == (None, "read_failed") and why in last.reason


def test_the_listener_tries_three_times_and_silence_is_a_failure(tmp_path):
    media, calls = keep(tmp_path, b"x", "audio/ogg"), []

    def nonsense(*_):
        calls.append(1)
        return Answer("{}")
    for answer, tries in ((nonsense, 3), (lambda *_: Answer('{"text": "  "}'), 0)):
        with pytest.raises(ReaderFailed):
            make_listener(ask=answer, sleep=lambda _: None)(tmp_path, media)
        assert len(calls) == 3
    answers = iter([_TryAgain("busy"), Answer('{"text": " ok "}', 1000, 100)])

    def second(*_):
        answer = next(answers)
        if isinstance(answer, Exception):
            raise answer
        return answer
    assert make_listener("gemini-3.5-flash-lite", second, lambda _: None)(tmp_path, media) == Heard("ok", Decimal("0.00055"))


def test_the_listener_sends_the_sound_to_gemini(tmp_path, monkeypatch):
    asked = {}

    class Done:
        status, output_text, usage = "completed", '{"text": "do bori cheeni"}', None
    monkeypatch.setattr("marlo.listener.call_gemini", lambda **request: asked.update(request) or Done)
    assert make_listener()(tmp_path, keep(tmp_path, b"abc", "audio/ogg; codecs=opus")).text == "do bori cheeni"
    assert asked["input"][0]["content"][1] == {"type": "audio", "mime_type": "audio/ogg", "data": "YWJj"}
    assert "Parmal" not in asked["system_instruction"]
    make_listener()(tmp_path, keep(tmp_path, b"abc", "audio/ogg"), ["Parmal Rice / परमल चावल"])
    assert "never swap" in asked["system_instruction"] and "Parmal Rice" in asked["system_instruction"]


def test_the_listener_gets_the_shops_product_names(shop):
    shop.hears = "do bori cheeni"
    shop.arrive("w1", "audio", id="m1")
    shop.connector.work()
    assert "Parmal Rice / परमल चावल" in shop.products and len(shop.products) == len(shop.book.shop.list_products())


def test_a_reading_that_was_cut_off_does_not_listen_twice(shop):
    media = keep(shop.book.media, b"x", "audio/ogg")

    def crash(_):
        raise KeyboardInterrupt
    with OrderFlow(shop.book, crash, listener=shop.listen) as flow, pytest.raises(KeyboardInterrupt):
        flow.take(Message("", "+" + SHARMA, media))
    shop.failing = AssertionError("listened again")
    with OrderFlow(shop.book, reader, listener=shop.listen) as flow:
        assert flow.catch_up() == ["ORD-1"]
    assert shop.last().checked.status == "clear"


def test_kinds_of_files(tmp_path):
    assert keep(tmp_path, b"x", "video/mp4") == keep(tmp_path, b"", "audio/ogg") == Media(OTHER)
    assert keep(tmp_path, b"x" * (LARGEST + 1), "audio/ogg") == Media(OTHER)
    assert type_of("a.opus", "") == type_of("a.ogg", "application/octet-stream") == "audio/ogg"
    assert type_of("a.JPEG", None) == "image/jpeg" and type_of("a.exe", None) is None


def test_the_same_voice_note_words_twice_are_a_possible_duplicate(shop):
    shop.arrive("w1", text=None, body="do bori cheeni")
    shop.arrive("w2", "audio", id="m1")
    shop.connector.work()
    assert shop.last().duplicate_of == "ORD-1"


# WhatsApp

def test_only_meta_is_believed(shop):
    message = {"messages": [{"id": "w1", "from": SHARMA, "type": "text", "text": {"body": "2 bori cheeni"}}]}
    assert shop.call(message, secret="guess") == 403
    assert shop.web.post("/whatsapp", content=b"{}").status_code == 403
    assert not signed(b"x", "sha256=" + hmac.new(b"", b"x", hashlib.sha256).hexdigest(), "")
    assert shop.call(message, phone="another shop's number") == 200
    shop.connector.work()
    assert shop.book.entries() == []
    ask = {"hub.mode": "subscribe", "hub.challenge": "42"}
    assert shop.web.get("/whatsapp", params={**ask, "hub.verify_token": "my words"}).text == "42"
    assert shop.web.get("/whatsapp", params={**ask, "hub.verify_token": "no"}).status_code == 403


def test_a_message_delivered_twice_is_one_order(shop):
    for _ in range(2):
        shop.arrive("w1", body="2 bori cheeni")
        shop.connector.work()
    with shop.connector.inbox() as inbox:  # as after a crash between saving the order and noting it
        inbox._do("UPDATE inbox SET done = 0")
    shop.connector.work()
    assert [e.source for e in shop.book.entries()] == ["whatsapp:w1"]


def test_a_customer_who_hides_their_number_is_never_taken_for_a_clerk(shop):
    shop.arrive("w1", sender=None, body="2 bori cheeni")
    shop.connector.work()
    assert shop.last().message.sender == "WhatsApp user unknown"
    assert "not a customer" in shop.last().checked.problems[0].text


def test_a_file_that_does_not_arrive_is_tried_again_and_then_handed_to_a_person(shop):
    shop.meta.down = True
    shop.arrive("w1", "audio", id="m1")
    shop.arrive("w2", body="2 bori cheeni")
    shop.connector.work()
    assert [e.source for e in shop.book.entries()] == ["whatsapp:w2"]  # the others go on
    shop.clock.time += timedelta(minutes=11)
    shop.connector.work()
    assert shop.last().message.media == Media(OTHER) and shop.last().checked is None


def test_other_kinds_of_message(shop):
    shop.arrive("w1", "reaction", emoji="👍")
    shop.arrive("w2", "document", id="m1", caption="list")
    shop.connector.work()
    [entry] = shop.book.entries()
    assert (entry.message.media.kind, entry.message.text, entry.checked) == (OTHER, "list", None)


def test_a_message_that_breaks_marlo_stays_and_does_not_hold_up_the_rest(shop):
    real = shop.connector._handle
    shop.connector._handle = lambda row, *rest: 1 / 0 if row.source.endswith("w1") else real(row, *rest)
    shop.arrive("w1", body="x")
    shop.arrive("w2", body="2 bori cheeni")
    shop.connector.work()
    shop.connector.work()
    assert len(shop.book.entries()) == 1 and sum("still waiting" in s for s in shop.said) == 1
    shop.clock.time += timedelta(minutes=6)
    with shop.connector.inbox() as inbox:
        assert inbox.stuck() == 1


def test_without_a_gemini_key_the_message_is_still_an_order_to_type_in(shop):
    shop.failing = NotSetUp("no key")
    shop.arrive("w1", "audio", id="m1")
    shop.connector.work()
    assert shop.last().status == "waiting" and any("no key" in s for s in shop.said)


def ask(shop, text="Which dal?"):
    shop.arrive("w1", body="paanch kilo dal")
    shop.connector.work()
    with shop.connector.inbox() as inbox:
        sent = send_question(shop.whatsapp, inbox, shop.last().message.sender, text)
    with OrderFlow(shop.book, reader) as flow:
        return flow.ask_customer("ORD-1", text, "Asha", 1, sent)


def test_a_question_goes_out_and_the_answer_comes_back_to_the_order(shop):
    assert ask(shop).question == "Which dal?"
    assert shop.meta.sent[0]["to"] == "+" + SHARMA and shop.meta.sent[0]["text"]["body"] == "Which dal?"
    shop.hears = "toor wali"
    shop.arrive("w2", "audio", id="m1", context="wamid.out1")
    for _ in range(2):
        shop.connector.work()
        with shop.connector.inbox() as inbox:
            inbox._do("UPDATE inbox SET done = 0")
    [entry] = shop.book.entries()
    assert (entry.question, entry.reply, entry.reply_media.kind) == (None, "toor wali", VOICE)
    assert entry.check_number == 1  # a person still puts it into the order


def test_an_answer_marlo_cannot_hear_is_still_kept(shop):
    ask(shop)
    shop.failing = ReaderFailed("AI down")
    shop.arrive("w2", "audio", id="m1")
    shop.connector.work()
    assert "AI down" in shop.last().reply and shop.last().reply_media.file


def test_another_customers_message_is_no_answer(shop):
    ask(shop)
    shop.arrive("w2", sender="910000000003", body="2 bori cheeni", context="wamid.out1")
    shop.connector.work()
    assert len(shop.book.entries()) == 2 and shop.book.get("ORD-1").question


def test_a_question_that_does_not_arrive_is_open_again(shop):
    ask(shop)
    assert shop.call({"statuses": [{"id": "wamid.out1", "status": "failed", "errors": [{"code": 131047}]},
                                   {"id": "wamid.out1", "status": "read"}]}) == 200
    shop.connector.work()
    entry = shop.book.get("ORD-1")
    assert entry.question is None and "24 hours" in entry.not_sent


def test_questions_that_whatsapp_would_refuse(shop):
    shop.arrive("w1", body="paanch kilo dal")
    with shop.connector.inbox() as inbox:
        for to in (None, "WhatsApp user IN.1", "+910000000003"):
            with pytest.raises(WhatsAppFailed):
                send_question(shop.whatsapp, inbox, to, "?")
        shop.meta.error = 190
        with pytest.raises(WhatsAppFailed, match="access token"):
            send_question(shop.whatsapp, inbox, "+" + SHARMA, "?")
        shop.clock.time += timedelta(hours=25)
        with pytest.raises(WhatsAppFailed, match="24 hours"):
            send_question(shop.whatsapp, inbox, "+" + SHARMA, "?")
    assert shop.meta.sent == []


# Tally

def approved(shop, text="2 bori cheeni", sender=SHARMA):
    with OrderFlow(shop.book, reader) as flow:
        entry = flow.take(Message(text, "+" + sender))
        return flow.approve(entry.order_id, entry.check_number, "Asha").entry


def test_an_answer_that_got_lost_does_not_make_a_second_invoice(shop):
    approved(shop)
    shop.books.lose_answer = True
    shop.connector.work()
    assert len(shop.books.vouchers) == 1 and shop.book.tally("ORD-1") is None
    shop.books.lose_answer = False
    shop.connector.work()
    shop.connector.work()
    assert len(shop.books.vouchers) == 1 and shop.book.tally("ORD-1").reason == "Already in Marlo Test"


def test_a_closed_tally_is_tried_again_and_told_once(shop):
    approved(shop)
    shop.books.closed = True
    shop.connector.work()
    shop.connector.work()
    assert len(shop.said) == 1 and "Is it open?" in shop.said[0]
    shop.books.closed = False
    shop.connector.work()
    assert shop.book.tally("ORD-1").action == "tally_sent"


def test_nothing_goes_into_another_company(shop):
    approved(shop)
    shop.books.company = "Real shop"
    shop.connector.work()
    assert not shop.books.vouchers and "is not open" in shop.said[-1]


def test_what_tally_refuses_waits_for_a_person(shop):
    approved(shop)
    del shop.books.names["LEDGER"]["Sharma Kirana Store"]
    shop.connector.work()
    count = len(shop.books.requests)
    shop.connector.work()
    assert len(shop.books.requests) == count  # not tried again by itself
    assert "does not exist" in shop.book.tally("ORD-1").reason
    shop.books.names["LEDGER"]["Sharma Kirana Store"] = Decimal(0)
    shop.book.tally_again("ORD-1", "Asha")
    shop.connector.work()
    assert shop.book.tally("ORD-1").action == "tally_sent"


def test_the_same_reference_on_another_invoice_is_not_taken_for_ours(shop):
    approved(shop)
    shop.connector.work()
    voucher = next(iter(shop.books.vouchers.values()))
    voucher.find("LEDGERENTRIES.LIST/AMOUNT").text = "-99.00"
    entry = shop.book.get("ORD-1")
    with pytest.raises(TallyRefused, match="another invoice"):
        shop.tally.send(entry, shop.book.invoice("ORD-1"), shop.book.shop)


def test_a_cancelled_order_is_not_sent(shop):
    approved(shop)
    shop.book.cancel("ORD-1", "Asha", "no")
    assert send_invoices(shop.tally, shop.book) == [] and not shop.books.vouchers


def test_every_product_can_be_invoiced_with_the_right_total(shop):
    from marlo.checker import check_draft
    for product in shop.book.shop.list_products():
        for unit in product.units:
            order = check_draft(Draft(True, (DraftLine(product.product_id, Decimal("1"), unit.unit),), "sharma-kirana"),
                                shop.book.shop)
            line = order.lines[0]
            assert line.total == unit.price
            quantity, rate = unit.size, (unit.price / unit.size).quantize(Decimal("0.0001"))
            assert abs(quantity * rate - unit.price) < Decimal("0.01"), (product.name, unit.unit)


def test_other_names_and_the_first_of_the_month(shop, tmp_path):
    (tmp_path / "tally_names.csv").write_text(
        "shop_id,kind,marlo_id,tally_name\nkirana,customer,sharma-kirana,SHARMA & SONS\nkirana,unit,kg,Kgs\n", encoding="utf-8")
    other = Tally("Marlo Test", names=load_names(tmp_path), first_of_month=True, transport=httpx.MockTransport(shop.books))
    assert other.missing(shop.book.shop) == {"Unit": ["Kgs"], "Ledger": ["SHARMA & SONS"], "StockItem": []}
    assert other.fill(shop.book.shop) == 2
    approved(shop)
    assert "Draft in" in send_invoices(other, shop.book)[0]
    [voucher] = shop.books.vouchers.values()
    assert voucher.findtext("PARTYLEDGERNAME") == "SHARMA & SONS" and voucher.findtext("DATE") == "20261201"
    assert "30 Dec 2026" in voucher.findtext("NARRATION") and "100 Kgs" == voucher.find(".//BILLEDQTY").text


def test_comparing_changes_nothing(shop):
    for product in shop.book.shop.list_products():
        shop.books.names["STOCKITEM"][product.name] = shop.book.shop.check_stock(product.product_id).on_hand
    for customer in shop.book.shop.list_customers():
        shop.books.names["LEDGER"][customer.name] = -shop.book.shop.get_balance(customer.customer_id).owed
    assert shop.tally.differences(shop.book.shop) == []
    shop.books.names["STOCKITEM"]["Sugar"] = Decimal("1750.5")
    asked = len(shop.books.requests)
    [line] = shop.tally.differences(shop.book.shop)
    assert line == "Sugar: 1800 kg in Marlo, 1750.5 in Tally"
    assert all(r.findtext("HEADER/TALLYREQUEST") == "Export" for r in shop.books.requests[asked:])


def test_strange_answers_from_tally():
    assert _parse("\ufeff<A>&#4; x&#x1F;&#10;</A>".encode("utf-16")).text == " x\n"
    assert _parse(b"<A>&#14;&#31;y</A>").text == "y"
    with pytest.raises(TallyRefused):
        _parse(b"Unknown Request")
    silent = Tally("X", transport=httpx.MockTransport(lambda r: httpx.Response(200, text="<RESPONSE>TDL Error</RESPONSE>")))
    with pytest.raises(TallyRefused, match="TDL Error"):
        silent.open_company()


# Settings and the command

def test_setup_keeps_what_is_there(monkeypatch):
    answers = {"  Phone number ID (a long number, not the phone number): ": "555"}
    connect.setup(lambda q: answers.get(q, ""), lambda q: "secret=1" if "Access" in q else "")
    connect.setup(lambda q: "", lambda q: "")
    assert settings.saved() == {"WHATSAPP_PHONE_ID": "555", "WHATSAPP_TOKEN": "secret=1"}
    monkeypatch.setenv("WHATSAPP_TOKEN", "from outside")
    monkeypatch.setenv("WHATSAPP_PHONE_ID", "")
    monkeypatch.delenv("WHATSAPP_PHONE_ID")
    settings.load()
    assert settings.get("WHATSAPP_TOKEN") == "from outside" and settings.get("WHATSAPP_PHONE_ID") == "555"


def test_check_says_what_is_missing(shop, monkeypatch):
    monkeypatch.setenv("MARLO_DATABASE", str(shop.database))
    assert "not set up" in connect.main(["check"])
    monkeypatch.setattr(connect.whatsapp, "from_settings", lambda shop_id: shop.whatsapp)
    monkeypatch.setattr(connect.tally, "from_settings", lambda shop_id: shop.tally)
    del shop.books.names["LEDGER"]["Gupta General Store"]
    said = connect.main(["check"])
    assert "number +1 555 (Test)" in said and "does not have: Gupta General Store" in said
    with pytest.raises(TallyRefused):
        connect.main(["fill-test-company", "Real shop"])
    assert connect.main(["fill-test-company", "Marlo Test"]) == "Created 1 names in “Marlo Test”."


def test_the_round_ends_when_it_is_told_to(shop):
    with TestClient(make_app(shop.connector, PHONE, SECRET, "my words")) as web:  # entered: the thread runs
        shop.web = web
        shop.arrive("w1", body="2 bori cheeni")
        for _ in range(100):
            if shop.book.entries() and shop.last().checked:
                break
            shop.connector.stop.wait(0.05)
    assert shop.last().checked.status == "clear" and not Inbox(shop.database, "kirana").new()
