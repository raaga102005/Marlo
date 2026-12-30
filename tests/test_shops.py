"""Block 12: two shops in one database, and nothing of one ever reaches the other.

Everything here runs on a SQLite file, and on PostgreSQL too when MARLO_TEST_POSTGRES names one (see on_postgres.py).
The two made-up shops are made to be mixed up: they share a customer with the same id and phone number, a product with
the same id, a clerk with the same name, and both count their orders from ORD-1.
"""

import csv
import shutil
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import on_postgres
import pytest
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.responses import PlainTextResponse
from starlette.routing import Route, WebSocketRoute
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
from streamlit.testing.v1 import AppTest

from marlo import logins, online, settings, shops, tally, whatsapp
from marlo.flow import OrderFlow
from marlo.followup import write_reminder
from marlo.forms import Draft, DraftLine, Form, FormItem, Message, Reply
from marlo.investigator import records_server
from marlo.logins import Logins, WrongLogin
from marlo.media import keep
from marlo.orderbook import AlreadyDecided, OrderBook
from marlo.people import INDIA
from marlo.practice import PREPARED
from marlo.records import NotFound, RecordsUnavailable, ShopRecords, store
from marlo.records.build import SHOP_FOLDER, BadData
from marlo.records.build import build as build_now  # on PostgreSQL this is the stand-in

KIRANA, MASALA = "kirana", "masala"
FOLDERS = {KIRANA: SHOP_FOLDER, MASALA: SHOP_FOLDER.with_name(MASALA)}
SHARMA = "+91 00000 00001"  # buys from both
ASHA, FARIDA, RAVI = "Asha Agrawal", "Farida Bano", "Ravi Joshi"
PASSWORD = {"asha": "made-up words 1", "farida": "made-up words 2", "ravi.kirana": "made-up words 3"}
NOW = datetime(2026, 12, 30, 11, 0, tzinfo=INDIA)
DESK = str(Path(__file__).parents[1] / "approval_desk.py")
TABLES = ["shops", "staff", "products", "product_units", "product_nicknames", "unit_names", "substitutes", "customers",
          "customer_nicknames", "orders", "order_items", "payments", "requests", "events", "invoices", "deliveries",
          "trust_events", "practice_reports", "inbox", "payment_events"]
online_only = pytest.mark.skipif(not on_postgres.ADMIN, reason="needs PostgreSQL: set MARLO_TEST_POSTGRES")


@pytest.fixture
def database(tmp_path, monkeypatch):
    if on_postgres.ADMIN:
        monkeypatch.setattr(Logins, "needed", on_postgres.needed[0])
    path = tmp_path / "shop.db"
    for folder in FOLDERS.values():
        where = build_now(folder, path)
    monkeypatch.setenv("MARLO_DATABASE", str(where))
    return where


@pytest.fixture
def door(database):
    with Logins(database, now=lambda: door.now) as door:
        door.now = datetime.now(INDIA)
        door.add("asha", KIRANA, ASHA, PASSWORD["asha"])
        door.add("ravi.kirana", KIRANA, RAVI, PASSWORD["ravi.kirana"])
        door.add("farida", MASALA, FARIDA, PASSWORD["farida"])
        yield door


def book_of(shop_id, database, now=lambda: NOW):
    return OrderBook(shop_id, database, now=now)


def order(book, *items, text=None, sender=SHARMA):
    form = Form(bool(items), tuple(FormItem(*i) for i in items))
    with OrderFlow(book, lambda m: Reply(form)) as flow:
        return flow.take(Message(text or str(items), sender))


def everything(shop_id, database) -> dict[str, list]:
    """Every row of one shop, whole."""
    rows = {}
    db = store.connect(database, shop_id)
    for table in TABLES:
        rows[table] = sorted(map(repr, db.execute(f"SELECT * FROM {table} WHERE shop_id = ?", [shop_id]).fetchall()))
    db.close()
    return rows


def do_everything(book) -> None:
    """Every kind of change the desk and the connections can make, in one shop."""
    by, customer = book.shop.list_staff()[0].name, "sharma-kirana"
    with OrderFlow(book, lambda m: Reply(Form(True, (FormItem("cheeni", 1, "bori"),)))) as flow:
        first = flow.take(Message("1 bori cheeni", SHARMA), "whatsapp:same-id")
        flow.approve(first.order_id, first.check_number, by)
        second = flow.take(Message("ek bori cheeni", SHARMA))
        flow.ask_customer(second.order_id, "Which one?", by, sent_as="sent-1")
        flow.customer_replied(second.order_id, "The usual", by)
        second = flow.correct(second.order_id, Draft(True, (DraftLine("sugar", 2, "kg"),), customer), by, "x", True)
        flow.approve(second.order_id, second.check_number, by, "ok")
        third = flow.take(Message("aur ek", SHARMA))
        flow.reject(third.order_id, by, "x")
        fourth = flow.take(Message("ek aur bori", SHARMA))
        flow.approve(fourth.order_id, fourth.check_number, by, "ok")
        flow.release(), flow.catch_up()
    book.deliver(first.order_id, by), book.undo_delivery(first.order_id, by, "x"), book.deliver(first.order_id, by)
    book.cancel(second.order_id, by, "x")
    book.report_mistake(first.order_id, by, "x", True)
    book.tally_refused(first.order_id, "x"), book.tally_again(first.order_id, by), book.tally_sent(first.order_id, "x")
    book.trust.accept_report(book.trust.save_report(PREPARED, []).report_id, by)
    book.trust.stop(by), book.trust.allow(by)
    book.payments.receive(customer, Decimal(47), date(2026, 12, 30), "UPI", by)
    book.payments.undo_receive(customer, "DESK-1", by)
    book.payments.receive(customer, Decimal(48), date(2026, 12, 30), "cash", by)
    book.payments.note(customer, "x", by)
    late = next(a.customer.customer_id for a in book.payments.accounts() if not a.hold)
    draft = write_reminder(book, late)
    book.payments.approve(draft.draft_id, draft.text, by), book.payments.sent(draft.draft_id, by)
    with whatsapp.Inbox(book.database, book.shop_id, now=lambda: NOW) as inbox:
        inbox._keep("whatsapp:1", {"type": "text"}, SHARMA, NOW)
        inbox.done("whatsapp:1")


# One shop's work never shows in the other

@pytest.mark.parametrize("busy, quiet", [(KIRANA, MASALA), (MASALA, KIRANA)])
def test_whatever_one_shop_does_changes_no_row_of_the_other(database, busy, quiet):
    before, own = everything(quiet, database), everything(busy, database)
    with book_of(busy, database) as book:
        do_everything(book)
    assert everything(quiet, database) == before
    changed = {t for t, rows in everything(busy, database).items() if rows != own[t]}
    assert changed == {"orders", "order_items", "payments", "requests", "events", "invoices", "deliveries", "trust_events",
                       "practice_reports", "inbox", "payment_events"}  # so the test did touch every table it could
    with book_of(quiet, database) as book:
        assert book.entries() == [] and book.count() == 0 and book.for_tally() == []
        assert book.trust.records() == {} and book.trust.history() == [] and book.trust.latest_report() is None
        assert book.payments.history() == [] and book.payments.recorded("sharma-kirana") == []
        assert book.from_source("whatsapp:same-id") is None and book.asked_as("sent-1") is None
        with whatsapp.Inbox(database, quiet, now=lambda: NOW) as inbox:
            assert inbox.new() == [] and not inbox.may_write(SHARMA)


def test_the_same_numbers_in_both_shops_are_two_different_orders(database):
    with book_of(KIRANA, database) as one, book_of(MASALA, database) as two:
        a, b = (order(book, ("cheeni", 1, "bori"), text="1 bori cheeni") for book in (one, two))
        assert a.order_id == b.order_id == "ORD-1" and b.duplicate_of is None
        assert (a.checked.total, b.checked.total) == (2150, 2260)
        one.approve("ORD-1", a.check_number, ASHA)
        assert (one.get("ORD-1").status, two.get("ORD-1").status) == ("approved", "waiting")
        two.reject("ORD-1", FARIDA, "x")
        assert one.get("ORD-1").status == "approved"
        assert one.shop.check_stock("sugar").promised == 50 and two.shop.check_stock("sugar").promised == 0


def test_an_order_number_of_the_other_shop_leads_nowhere(database):
    with book_of(KIRANA, database) as one, book_of(MASALA, database) as two, OrderFlow(two) as flow:
        id_ = order(one, ("cheeni", 1, "bori")).order_id
        before = everything(KIRANA, database)
        for attempt in (lambda: two.get(id_), lambda: two.history(id_), lambda: flow.approve(id_, 1, FARIDA),
                        lambda: flow.reject(id_, FARIDA, "x"), lambda: two.deliver(id_, FARIDA), lambda: two.invoice(id_),
                        lambda: two.cancel(id_, FARIDA, "x"), lambda: two.report_mistake(id_, FARIDA, "x", True),
                        lambda: two.payments.account("khan-kirana"), lambda: two.shop.get_customer("khan-kirana"),
                        lambda: two.shop.get_price("rice-basmati", "kg"), lambda: two.shop.recent_orders("khan-kirana")):
            with pytest.raises(NotFound):
                attempt()
        assert everything(KIRANA, database) == before
        with pytest.raises(ValueError, match="owner"):
            two.trust.raise_level("sharma-kirana", ASHA)  # the owner, but of another shop


def test_files_and_the_flow_are_kept_apart(database):
    with book_of(KIRANA, database) as one, book_of(MASALA, database) as two:
        assert one.media != two.media
        kept = keep(one.media, b"OggS voice", "audio/ogg")
        assert not (two.media / kept.file).exists()
        with OrderFlow(one) as a, OrderFlow(two) as b:
            assert a._locks != b._locks and a._config("ORD-1") != b._config("ORD-1")


def test_the_ais_lookups_are_for_one_shop(database):
    """The program that answers the Investigator, started for real. The address is not among its arguments."""
    import asyncio

    from mcp.client import Client

    async def ask():
        started = records_server("sqlite", database, MASALA)
        assert "postgres" not in " ".join(started.args)
        async with Client(started) as client:
            return [(await client.call_tool(name, given)).structured_content for name, given in (
                ("recent_orders", {"customer_id": "sharma-kirana"}), ("recent_orders", {"customer_id": "khan-kirana"}),
                ("get_price", {"product_id": "sugar", "unit": "bori"}))]
    mine, others, price = asyncio.run(ask())
    assert [o["order_id"] for o in mine["orders"]] == ["SM-203"]
    assert "not_found" in others and price["rupees"] == "2260"


def test_keys_for_whatsapp_and_tally_serve_only_their_own_shop(monkeypatch):
    for name in (*settings.WHATSAPP, *settings.TALLY):
        monkeypatch.setenv(name, "x")
    assert whatsapp.from_settings(KIRANA) and tally.from_settings(KIRANA)
    assert whatsapp.from_settings(MASALA) is None and tally.from_settings(MASALA) is None
    monkeypatch.setenv("MARLO_SHOP", MASALA)
    assert whatsapp.from_settings(KIRANA) is None and whatsapp.from_settings(MASALA)


# Loading a shop

def test_loading_one_shop_leaves_the_other_alone(database, folder):
    with book_of(MASALA, database) as book:
        do_everything(book)
    before = everything(MASALA, database)
    path = folder / "product_units.csv"
    path.write_text(path.read_text(encoding="utf-8-sig").replace("kirana,sugar,bori,50,2150", "kirana,sugar,bori,50,2200"),
                    encoding="utf-8")
    build_now(folder, database)
    assert everything(MASALA, database) == before
    with ShopRecords(KIRANA, database) as shop:
        assert shop.get_price("sugar", "bori") == 2200


def test_saved_orders_survive_loading_their_own_shop_again(database):
    with book_of(MASALA, database) as book:
        do_everything(book)
        before = book.entries(), book.shop.get_balance("sharma-kirana"), book.shop.check_stock("sugar"), \
            book.shop.recent_orders("sharma-kirana", limit=99), book.payments.recorded("sharma-kirana")
        build_now(FOLDERS[MASALA], database)
        assert before == (book.entries(), book.shop.get_balance("sharma-kirana"), book.shop.check_stock("sugar"),
                          book.shop.recent_orders("sharma-kirana", limit=99), book.payments.recorded("sharma-kirana"))


@pytest.mark.parametrize("table, row", [
    ("customers", "kirana,spy,Spy,Spy,+91 00000 00300,Nowhere,1,1"), ("staff", "kirana,Farida Bano,Owner"),
    ("product_units", "kirana,sugar,bori,50,1"), ("shops", "Kirana/../x,Evil,X"), ("products", "masala,x,X,X,Rice,kg,lots")])
def test_a_shops_files_cannot_change_another_shop(database, tmp_path, table, row):
    before = everything(KIRANA, database), everything(MASALA, database)
    folder = shutil.copytree(FOLDERS[MASALA], tmp_path / "evil")
    with open(folder / f"{table}.csv", "a", encoding="utf-8") as f:
        f.write(row + "\n")
    with pytest.raises(BadData):
        build_now(folder, database)
    assert (everything(KIRANA, database), everything(MASALA, database)) == before


def test_the_second_shop_is_made_up_and_fits_together():
    for path in FOLDERS[MASALA].glob("*.csv"):
        with open(path, encoding="utf-8-sig", newline="") as f:
            assert all(row["shop_id"] == MASALA for row in csv.DictReader(f)), path


# Signing in

def test_the_shop_comes_from_the_login(door):
    who = door.who(door.sign_in(" Asha ", PASSWORD["asha"]))
    assert (who.username, who.shop_id, who.name, who.role) == ("asha", KIRANA, ASHA, "Owner")
    assert door.who(door.sign_in("farida", PASSWORD["farida"])).shop_id == MASALA


@pytest.mark.parametrize("username, password", [
    ("asha", ""), ("asha", "made-up words 2"), ("asha", None), ("nobody", "made-up words 1"), ("", ""), (None, None),
    ("asha' OR '1'='1", "made-up words 1"), ("%", "made-up words 1")])
def test_a_wrong_login_says_nothing_about_why(door, username, password):
    with pytest.raises(WrongLogin) as e:
        door.sign_in(username, password)
    assert str(e.value) == str(WrongLogin())
    assert door._do("SELECT count(*) FROM sessions") == [(0,)]


def test_after_five_wrong_passwords_even_the_right_one_waits(door):
    for _ in range(logins.MOST_TRIES):
        with pytest.raises(WrongLogin):
            door.sign_in("asha", "wrong wrong")
    with pytest.raises(WrongLogin):
        door.sign_in("asha", PASSWORD["asha"])
    assert door.who(door.sign_in("farida", PASSWORD["farida"]))  # nobody else waits
    door.now += logins.WAIT
    assert door.who(door.sign_in("asha", PASSWORD["asha"]))
    for _ in range(logins.MOST_TRIES - 1):
        with pytest.raises(WrongLogin):
            door.sign_in("asha", "wrong wrong")
    assert door.who(door.sign_in("asha", PASSWORD["asha"]))  # and the count starts again after a right one


def test_a_session_ends(door):
    token = door.sign_in("asha", PASSWORD["asha"])
    door.now += logins.LASTS - timedelta(seconds=1)
    assert door.who(token)
    door.now += timedelta(seconds=1)
    assert door.who(token) is None
    token, other = (door.sign_in("asha", PASSWORD["asha"]) for _ in range(2))
    door.sign_out(token)
    assert door.who(token) is None and door.who(other)
    for made_up in (None, "", "x", token[:-1], other + "x"):
        assert door.who(made_up) is None


def test_a_switched_off_login_ends_at_once(door):
    token = door.sign_in("asha", PASSWORD["asha"])
    door.switch("asha", False)
    assert door.who(token) is None
    with pytest.raises(WrongLogin):
        door.sign_in("asha", PASSWORD["asha"])
    door.switch("asha", True)
    assert door.who(token) is None and door.who(door.sign_in("asha", PASSWORD["asha"]))


def test_a_new_password_signs_out_everywhere(door):
    token = door.sign_in("asha", PASSWORD["asha"])
    with pytest.raises(WrongLogin):
        door.change_password("asha", "wrong wrong", "another one 9")
    assert door.who(token)
    with pytest.raises(ValueError, match="at least"):
        door.change_password("asha", PASSWORD["asha"], "short")
    door.change_password("asha", PASSWORD["asha"], "another one 9")
    assert door.who(token) is None
    with pytest.raises(WrongLogin):
        door.sign_in("asha", PASSWORD["asha"])
    assert door.sign_in("asha", "another one 9")


def test_someone_taken_off_the_staff_list_is_out(door, database, folder):
    token = door.sign_in("ravi.kirana", PASSWORD["ravi.kirana"])
    path = folder / "staff.csv"
    path.write_text(path.read_text(encoding="utf-8-sig").replace("kirana,Ravi Joshi,Order clerk\n", ""), encoding="utf-8")
    build_now(folder, database)
    assert door.who(token) is None  # though the other shop still has a Ravi Joshi
    with pytest.raises(WrongLogin):
        door.sign_in("ravi.kirana", PASSWORD["ravi.kirana"])


def test_neither_passwords_nor_tokens_are_kept(door):
    token = door.sign_in("asha", PASSWORD["asha"])
    kept = str(door._do("SELECT * FROM logins") + door._do("SELECT * FROM sessions"))
    assert token not in kept and PASSWORD["asha"] not in kept
    a, b = logins.hashed("the same words"), logins.hashed("the same words")
    assert a != b and logins.fits("the same words", a) and not logins.fits("the same word", a)


@pytest.mark.parametrize("username, shop_id, name, password, error", [
    ("asha", MASALA, FARIDA, "made-up words", ValueError), ("new", MASALA, ASHA, "made-up words", ValueError),
    ("new", "third", ASHA, "made-up words", NotFound), ("new", KIRANA, ASHA, "short", ValueError),
    ("n ew", KIRANA, ASHA, "made-up words", ValueError), ("", KIRANA, ASHA, "made-up words", ValueError),
    ("asha2", KIRANA, ASHA, "asha2asha2", ValueError), ("new", KIRANA, "Marlo", "made-up words", ValueError)])
def test_logins_that_cannot_be_right_are_refused(door, username, shop_id, name, password, error):
    before = door.all()
    with pytest.raises(error):
        door.add(username, shop_id, name, password)
    assert door.all() == before


@pytest.mark.sqlite_file
def test_only_one_shop_without_logins_can_do_without_a_sign_in(tmp_path):
    path = build_now(SHOP_FOLDER, tmp_path / "one.db")
    with Logins(path) as door:
        assert not door.needed()
        door.add("asha", KIRANA, ASHA, PASSWORD["asha"])
        assert door.needed()
        door.switch("asha", False)
        assert door.needed()  # switching everyone off opens nothing
    path = build_now(SHOP_FOLDER, tmp_path / "two.db")
    build_now(FOLDERS[MASALA], path)
    with Logins(path) as door:
        assert door.needed()


@online_only
def test_a_database_online_always_needs_a_sign_in(database):
    with Logins(database) as door:
        assert door.all() == [] and door.needed() and store.is_postgres(door.database)


# The way in

async def _behind(request):
    return PlainTextResponse("the desk")


async def _live(socket):
    await socket.accept()
    await socket.send_text("the desk")
    await socket.close()


@pytest.fixture
def web(door):
    app = Starlette(routes=[*online.ROUTES, Route("/static/x.js", _behind), Route("/{path:path}", _behind, methods=["GET", "POST"]),
                            WebSocketRoute("/_stcore/stream", _live)], middleware=[Middleware(online.Gate)])
    with TestClient(app, base_url="http://localhost", follow_redirects=False) as client:
        yield client


def sign_in(web, username="asha", password=None, **more):
    return web.post("/sign-in", data={"username": username, "password": password or PASSWORD[username]}, **more)


def test_nothing_is_served_without_a_sign_in(web):
    assert (web.get("/").status_code, web.get("/").headers["location"]) == (303, "/sign-in")
    for path in ("/media/abc.ogg", "/_stcore/upload_file/x", "/_stcore/host-config", "/x"):
        assert web.get(path).status_code == 401, path
    assert web.post("/").status_code == 401
    with pytest.raises(WebSocketDisconnect), web.websocket_connect("/_stcore/stream"):
        pass
    web.cookies.set(online.COOKIE, "made-up")
    assert web.get("/x").status_code == 401 and web.get("/static/x.js").status_code == 200


def test_signing_in_opens_the_desk_until_signing_out(web, door):
    answer = sign_in(web)
    assert (answer.status_code, answer.headers["location"]) == (303, "/")
    cookie = answer.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=lax" in cookie and "secure" not in cookie  # plain http, on this computer
    assert web.get("/").text == "the desk"
    with web.websocket_connect("/_stcore/stream", headers={"cookie": f"{online.COOKIE}={web.cookies[online.COOKIE]}"}) as socket:
        assert socket.receive_text() == "the desk"
    door.sign_out(web.cookies[online.COOKIE])
    assert web.get("/").status_code == 303


def test_a_second_sign_in_ends_the_first(web, door):
    sign_in(web)
    first = web.cookies[online.COOKIE]
    sign_in(web, "farida")
    assert door.who(first) is None and door.who(web.cookies[online.COOKIE]).shop_id == MASALA


def test_passwords_only_travel_encrypted(web):
    answer = sign_in(web, headers={"host": "marlo.example"})
    assert answer.status_code == 400 and "set-cookie" not in answer.headers
    answer = sign_in(web, headers={"host": "marlo.example", "x-forwarded-proto": "https"})
    assert answer.status_code == 303 and "secure" in answer.headers["set-cookie"].lower()


def test_the_sign_in_page_refuses_what_it_should(web):
    assert sign_in(web, headers={"sec-fetch-site": "cross-site"}).status_code == 403
    assert web.post("/sign-in", content=b"x" * 6000).status_code == 413
    answer = sign_in(web, "asha", "<script>wrong</script>")
    assert answer.status_code == 401 and "do not go together" in answer.text and "<script>" not in answer.text
    assert "frame-ancestors 'none'" in web.get("/sign-in").headers["content-security-policy"]


def test_when_the_records_are_away_nobody_gets_in(web, monkeypatch):
    sign_in(web)

    def away(*_):
        raise RecordsUnavailable("secret details")
    monkeypatch.setattr(online, "_known", away)
    answer = web.get("/")
    assert answer.status_code == 503 and "secret" not in answer.text


# The desk

@pytest.fixture
def desk_as(door, monkeypatch):
    token = {"now": None}
    monkeypatch.setattr(online, "session_token", lambda: token["now"])

    def sign_in(username):
        token["now"] = username and door.sign_in(username, PASSWORD[username])
        return token["now"]
    return sign_in


def page(at=None, **given):
    if at is None:
        at = AppTest.from_file(DESK, default_timeout=20)
        for name, value in given.items():
            at.session_state[name] = value
    at.run()
    assert not at.exception, at.exception
    return at


def words(at) -> str:
    return " ".join(str(e.value) for kind in (at.markdown, at.caption, at.info, at.error, at.success, at.warning, at.text)
                    for e in kind)


def test_the_desk_shows_nothing_without_a_sign_in(database, door, desk_as):
    with book_of(KIRANA, database) as book:
        order(book, ("cheeni", 1, "bori"), text="secret words")
    for given in ({}, {"order": "ORD-1", "you": ASHA, "here": "kirana asha"}):
        at = page(**given)
        assert "signed out" in words(at) and "secret" not in words(at) and not at.button and not at.selectbox


def test_the_desk_is_for_the_shop_of_whoever_signed_in(database, desk_as):
    with book_of(KIRANA, database) as one, book_of(MASALA, database) as two:
        order(one, ("cheeni", 1, "bori"), text="words for kirana")
        order(two, ("cheeni", 1, "bori"), text="words for masala")
        desk_as("farida")
        at = page()
        assert "words for masala" in words(at) and "words for kirana" not in words(at)
        assert not [s for s in at.selectbox if s.key == "you"]  # nobody picks a name any more
        at.button(key="open ORD-1").click()
        page(at)
        at.button(key="approve ORD-1").click()
        page(at)
        assert (one.get("ORD-1").status, two.get("ORD-1").status) == ("waiting", "approved")
        assert two.history("ORD-1")[-1].by == FARIDA


def test_a_button_drawn_for_one_shop_does_nothing_for_the_next(database, desk_as):
    """Two people share a browser. The page of the first is still open when the second signs in."""
    with book_of(KIRANA, database) as one, book_of(MASALA, database) as two:
        order(one, ("cheeni", 1, "bori"), text="words for kirana")
        order(two, ("cheeni", 1, "bori"), text="words for masala")
        desk_as("asha")
        at = page()
        at.button(key="open ORD-1").click()
        page(at)
        at.text_area(key="ask ORD-1").set_value("a question from kirana")
        page(at)
        desk_as("farida")
        at.button(key="approve ORD-1").click()  # drawn for Asha
        page(at)
        assert (one.get("ORD-1").status, two.get("ORD-1").status) == ("waiting", "waiting")
        assert "words for kirana" not in words(at) and "words for masala" in words(at)
        assert "order" not in at.session_state and "ask ORD-1" not in at.session_state


def test_signing_out_and_a_new_password_on_the_desk(door, desk_as):
    token = desk_as("asha")
    at = page()
    at.button(key="sign out").click()
    assert "signed out" in words(page(at)) and door.who(token) is None
    token = desk_as("asha")
    at = page()
    for name, value in (("old", PASSWORD["asha"]), ("new", "another one 9"), ("again", "another one 8")):
        at.text_input(key=f"password {name}").set_value(value)
    change = next(b for b in at.button if b.label.startswith("Change it"))
    change.click()
    assert "not the same" in words(page(at)) and door.who(token)
    for name, value in (("old", PASSWORD["asha"]), ("new", "another one 9"), ("again", "another one 9")):
        at.text_input(key=f"password {name}").set_value(value)
    next(b for b in at.button if b.label.startswith("Change it")).click()
    assert "signed out" in words(page(at)) and door.sign_in("asha", "another one 9")


# The commands

def test_the_commands(database, door, monkeypatch):
    monkeypatch.delenv("MARLO_ADMIN_DATABASE", raising=False)
    typed = iter(["made-up words 4", "", "short"])

    def run(*arguments):
        return shops.main(list(arguments), ask=lambda _: next(typed))
    assert "sees only masala" in run("add-login", "Ravi", "--shop", MASALA, "--name", RAVI)
    made = run("new-password", "ravi").splitlines()[1].removeprefix("The password is ")
    assert door.who(door.sign_in("ravi", made)).shop_id == MASALA
    with pytest.raises(ValueError):
        run("new-password", "ravi")
    assert "no longer" in run("switch-off", "ravi") and "switched off" in run("logins")
    if on_postgres.ADMIN:
        with pytest.raises(BadData, match="administrator"):
            run("load", str(FOLDERS[MASALA]))
        monkeypatch.setenv("MARLO_ADMIN_DATABASE", on_postgres.admin_of(database))
    assert "Loaded masala" in run("load", str(FOLDERS[MASALA]))


# What PostgreSQL itself refuses, whatever Marlo asks

@pytest.fixture
def raw(database):
    """Statements with no word about the shop, as a careless query would be."""
    def ask(sql, shop_id=KIRANA, role=store.SHOP, write=True):
        return store.Postgres(database, shop_id, write, role).execute(sql)
    return ask


@online_only
def test_a_query_that_forgets_the_shop_still_gets_only_its_own(database, raw):
    for shop_id in (KIRANA, MASALA):
        with book_of(shop_id, database) as book:
            do_everything(book)
    for table in TABLES:
        for shop_id in (KIRANA, MASALA):
            found = {id_ for (id_,) in raw(f"SELECT shop_id FROM {table}", shop_id)}
            assert found == {shop_id} or not found and table == "substitutes", table
        for nobody in (None, "", "third", "%"):
            assert raw(f"SELECT * FROM {table}", nobody) == [], table
    assert raw("SELECT * FROM requests WHERE shop_id = 'masala' OR true ") == raw("SELECT * FROM requests")


@online_only
def test_changing_everything_changes_only_ones_own(database, raw):
    for shop_id in (KIRANA, MASALA):
        with book_of(shop_id, database) as book:
            do_everything(book)
    before = everything(MASALA, database)
    raw("UPDATE requests SET status = 'rejected'"), raw("UPDATE orders SET status = 'cancelled'")
    raw("UPDATE invoices SET status = 'cancelled'"), raw("UPDATE inbox SET done = 1")
    raw("DELETE FROM deliveries"), raw("DELETE FROM payments")
    assert everything(MASALA, database) == before
    assert len(raw("SELECT * FROM payments")) == 89  # those from the spreadsheet cannot be deleted either


@online_only
@pytest.mark.parametrize("sql", [
    "INSERT INTO inbox (shop_id, source, received_at, body) VALUES ('masala', 'x', 'x', 'x')",
    "INSERT INTO requests (shop_id, order_id, received_at, message, status) VALUES ('masala', 'ORD-9', 'x', 'x', 'waiting')",
    "INSERT INTO payments VALUES ('kirana', 'PAY-9', '2026-12-30', 'sharma-kirana', NULL, 100, 'UPI')",
    "UPDATE requests SET shop_id = 'masala'", "UPDATE product_units SET price_paise = 1",
    "UPDATE customers SET credit_limit_paise = 1", "INSERT INTO staff VALUES ('kirana', 'Spy', 'Owner')",
    "UPDATE events SET by = 'x'", "DELETE FROM events", "DELETE FROM orders", "TRUNCATE requests", "DROP TABLE requests",
    "SELECT * FROM logins", "SELECT * FROM sessions", "UPDATE logins SET shop_id = 'kirana'",
    "ALTER TABLE requests DISABLE ROW LEVEL SECURITY", "SET LOCAL ROLE marlo_loader", "CREATE TABLE marlo.x (y text)"])
def test_the_desks_user_may_not(raw, sql):
    with pytest.raises(store.Errors, match="permission denied|row-level security|must be owner"):
        raw(sql)


@online_only
def test_the_door_sees_no_shop_and_reading_cannot_write(raw):
    for table in TABLES:
        with pytest.raises(store.Errors, match="permission denied"):
            raw(f"SELECT * FROM {table}", None, store.DOOR)
    with pytest.raises(store.Errors, match="read-only"):
        raw("UPDATE inbox SET done = 1", write=False)
    with pytest.raises(store.Errors, match="permission denied"):
        raw("SELECT 1", role=store.LOADER)


@online_only
def test_a_connection_used_again_remembers_no_shop(database, raw):
    import psycopg
    raw("SELECT 1", KIRANA), raw("SELECT 1", MASALA)
    [(connection, _)] = store._idle[database]
    role, shop = connection.execute("SELECT current_user, coalesce(current_setting('marlo.shop', true), '')").fetchone()
    assert (role, shop) == ("marlo_app", "")
    with pytest.raises(psycopg.errors.InsufficientPrivilege):  # its own user, with no role, may see nothing at all
        connection.execute("SELECT * FROM marlo.requests")
    with book_of(KIRANA, database) as book, pytest.raises(ZeroDivisionError), book._saving():
        1 / 0
    assert len(raw("SELECT * FROM shops", MASALA)) == 1


@online_only
def test_every_table_is_covered_even_one_added_later(database):
    """If this fails, a new table was added: give it a rule in marlo/records/postgres.sql."""
    import psycopg
    with psycopg.connect(on_postgres.admin_of(database)) as db:
        rules = dict(((name, (on, forced)) for name, on, forced in db.execute(
            "SELECT relname, relrowsecurity, relforcerowsecurity FROM pg_class WHERE relnamespace = 'marlo'::regnamespace "
            "AND relkind IN ('r', 'p', 'v', 'm')")))
        assert set(rules) == {*TABLES, "logins", "sessions", "about"}
        assert all(rules[table] == (True, True) for table in TABLES)
        assert rules["logins"][0] and rules["sessions"][0]
        assert db.execute("SELECT count(*) FROM information_schema.role_table_grants WHERE table_schema = 'marlo' "
                          "AND grantee = 'PUBLIC'").fetchone() == (0,)
        assert db.execute("SELECT rolname FROM pg_roles WHERE rolname LIKE 'marlo%' AND (rolsuper OR rolbypassrls "
                          "OR rolcreaterole OR rolcreatedb)").fetchall() == []


@online_only
def test_setting_up_again_changes_nothing_and_an_other_version_is_refused(database, monkeypatch):
    from marlo.records import postgres
    admin = on_postgres.admin_of(database)
    before = everything(KIRANA, database)
    assert postgres.set_up(admin) == (False, None) and everything(KIRANA, database) == before
    monkeypatch.setattr(store, "VERSION", store.VERSION + 1)
    with pytest.raises(BadData, match="version"):
        postgres.set_up(admin)
    with pytest.raises(RecordsUnavailable):
        OrderBook(KIRANA, database)


def test_marlos_address_is_made_from_the_administrators():
    postgres = pytest.importorskip("marlo.records.postgres")
    assert postgres._for_marlo("postgresql://postgres.abc:old@pooler.example:5432/postgres?x=1", "a/b") == \
        "postgresql://marlo_app.abc:a%2Fb@pooler.example:5432/postgres?x=1"
    assert postgres._for_marlo("postgresql://boss@localhost/m", "p") == "postgresql://marlo_app:p@localhost/m"


def test_messages_never_show_the_address(monkeypatch):
    address = "postgresql://marlo_app:hunter2@localhost:1/x"
    for attempt in (lambda: ShopRecords(KIRANA, address), lambda: Logins(address).all(), lambda: OrderBook(KIRANA, address)):
        with pytest.raises(RecordsUnavailable) as e:
            attempt()
        assert "hunter2" not in str(e.value)


@online_only
def test_a_save_that_fails_halfway_saves_nothing(database, monkeypatch):
    with book_of(KIRANA, database) as book:
        entry = order(book, ("cheeni", 1, "bori"))
        before, add = everything(KIRANA, database), book._add

        def broken(table, **values):
            if table == "invoices":
                values["status"] = "nonsense"  # PostgreSQL refuses it
            add(table, **values)
        monkeypatch.setattr(book, "_add", broken)
        with pytest.raises(RecordsUnavailable):
            book.approve(entry.order_id, entry.check_number, ASHA)
        assert everything(KIRANA, database) == before
        monkeypatch.undo()
        assert book.approve(entry.order_id, entry.check_number, ASHA).entry.status == "approved"
        with pytest.raises(AlreadyDecided):
            book.correct(entry.order_id, entry.checked.draft, ASHA, "x", False)
