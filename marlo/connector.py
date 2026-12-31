"""Block 10, the program that keeps Marlo connected while it runs. Start it with: python connect.py run

It does four things: takes what WhatsApp delivers, turns it into orders or answers, saves the orders whose wait is
over (block 9), and sends approved invoices to Tally. Everything it still has to do is on disk, so it can be
stopped at any moment, and it goes on from there.
"""

import json
import threading
from collections.abc import Callable
from contextlib import asynccontextmanager
from datetime import datetime, timedelta

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import PlainTextResponse
from starlette.routing import Route

from marlo import settings
from marlo.flow import Busy, OrderFlow
from marlo.forms import OTHER, Media, Message, NotSetUp
from marlo.investigator import make_investigator
from marlo.listener import listen, product_words
from marlo.media import keep
from marlo.orderbook import AlreadyDecided, OrderBook, WrongStep
from marlo.people import INDIA
from marlo.reader import DEFAULT_MODEL, ReaderFailed, read
from marlo.records import store
from marlo.tally import Tally, TallyClosed, TallyRefused, send_invoices
from marlo.whatsapp import SOURCE, Inbox, Incoming, WhatsApp, WhatsAppFailed, failure, signed

EVERY = 20  # seconds between rounds when nothing arrives
KEEP_TRYING = timedelta(minutes=10)  # to fetch a voice note or photo. Then the order goes on without it
LARGEST_CALL = 3_000_000  # bytes. Meta sends at most 3 MB, and never the voice note or photo itself
SILENT = ("reaction", "system")  # nothing for the shop to do
BY = "WhatsApp"  # who noted an answer, in the history


class Connector:
    def __init__(self, database: store.Where, whatsapp: WhatsApp | None = None, tally: Tally | None = None, reader=read,
                 listener=listen, investigator=None, model: str | None = None, say: Callable[[str], None] = print,
                 now: Callable[[], datetime] = lambda: datetime.now(INDIA), shop_id: str = settings.SHOP):
        self.database, self.shop_id, self.whatsapp, self.tally = database, shop_id, whatsapp, tally
        self._reader, self._listener, self._investigator, self._model = reader, listener, investigator, model
        self._now, self._tell, self._last = now, say, {}
        self.wake, self.stop = threading.Event(), threading.Event()

    def inbox(self) -> Inbox:
        return Inbox(self.database, self.shop_id, now=self._now)

    def _say(self, about: str, text: str | None) -> None:
        """Tell the person at the screen, but not the same trouble every twenty seconds."""
        if text and self._last.get(about) != text:
            self._tell(f"{self._now():%H:%M}  {text}")
        self._last[about] = text

    def _flow(self, book: OrderBook) -> OrderFlow:
        return OrderFlow(book, self._reader, self._model, self._investigator, self._listener)

    # One round

    def work(self) -> None:
        with OrderBook(self.shop_id, self.database, now=self._now) as book, self._flow(book) as flow, self.inbox() as inbox:
            for row in inbox.new():
                try:
                    if self._handle(row, book, flow):
                        inbox.done(row.source)
                except Exception as e:  # one bad message must not hold up the others. It stays in the inbox
                    self._say(row.source, f"A WhatsApp message is still waiting. {type(e).__name__}: {e}")
            for entry in flow.release():
                self._tell(f"{self._now():%H:%M}  {entry.order_id} "
                           f"{'saved by Marlo' if entry.unchecked else 'needs a person'}")
            if self.tally:
                trouble = None
                try:
                    for line in send_invoices(self.tally, book):
                        self._tell(f"{self._now():%H:%M}  {line}")
                except (TallyClosed, TallyRefused) as e:
                    trouble = f"Invoices wait for Tally. {e}"
                self._say("tally", trouble)

    def _handle(self, row: Incoming, book: OrderBook, flow: OrderFlow) -> bool:
        """Deal with one thing from the inbox. False: not yet, try again next round."""
        if not row.source.startswith(SOURCE):
            sent_as, why = failure(row.body)
            if book.payments.failed_as(sent_as, why):
                return True
            order_id = book.asked_as(sent_as)
            if order_id:
                book.question_failed(order_id, why)
            return True
        if row.type in SILENT or book.from_source(row.source):  # the second: dealt with just before a crash
            return True
        part = row.body.get(row.type)
        part = part if isinstance(part, dict) else {}
        text, media = str(part.get("body") or part.get("caption") or "").strip(), None
        if row.type != "text":
            media = self._media(row, part, book)
            if media is None:
                return False
        order_id = self._answers(row, book)
        if order_id:
            try:
                flow.customer_replied(order_id, self._words(text, media, book), BY, row.source, media)
                self._tell(f"{self._now():%H:%M}  The customer answered about {order_id}")
                return True
            except (AlreadyDecided, WrongStep):  # a person was faster, so it is a message of its own
                pass
            except Busy:
                return False
        try:
            entry = flow.take(Message(text, row.sender, media), row.source)
        except NotSetUp as e:  # the order is saved, and a person can type it in
            self._say("ai", f"Marlo cannot read messages now. {e}")
        else:
            self._say("ai", None)
            self._tell(f"{self._now():%H:%M}  New message, {entry.order_id}")
        return True

    def _media(self, row: Incoming, part: dict, book: OrderBook) -> Media | None:
        """The voice note or photo, on this computer. None: it did not arrive yet."""
        if row.type not in ("audio", "image") or not part.get("id"):
            return Media(OTHER)
        try:
            if self.whatsapp is None:
                raise WhatsAppFailed("WhatsApp is not connected")
            data, mime = self.whatsapp.fetch(str(part["id"]))
        except WhatsAppFailed as e:
            if self._now() - row.received_at < KEEP_TRYING:
                self._say(row.source, f"A file from a customer has not arrived yet. {e}")
                return None
            return Media(OTHER)
        return keep(book.media, data, mime or part.get("mime_type"))

    def _answers(self, row: Incoming, book: OrderBook) -> str | None:
        """The order whose question this message answers: the one it quotes, or else the customer's only open one."""
        quoted = (row.body.get("context") or {}).get("id")
        asked = [e.order_id for e in book.entries("waiting") if e.question and e.message.sender == row.sender]
        exact = quoted and book.asked_as(quoted)
        return exact if exact in asked else asked[0] if len(asked) == 1 else None

    def _words(self, text: str, media: Media | None, book: OrderBook) -> str:
        if media is None:
            return text or "(an empty message)"
        try:
            heard = self._listener(book.media, media, product_words(book.shop)).text
        except (ReaderFailed, NotSetUp) as e:
            heard = f"(a {media.kind}. {e})"
        return "\n".join(t for t in (text, heard) if t)

    # Running

    def run(self) -> None:
        """Rounds until someone stops it."""
        first = True
        while not self.stop.is_set():
            self.wake.clear()
            try:
                if first:
                    with OrderBook(self.shop_id, self.database) as book, self._flow(book) as flow:
                        flow.catch_up()
                    first = False
                self.work()
                self._say("work", None)
            except Exception as e:  # such as a locked database. The next round tries again
                self._say("work", f"Marlo could not do its round. {type(e).__name__}: {e}")
            self.wake.wait(EVERY)


def make_app(connector: Connector, phone_id: str, secret: str, verify_token: str) -> Starlette:
    """The web address that Meta calls."""

    def hello(request: Request) -> PlainTextResponse:
        """Meta's check, once, when the address is entered there."""
        ask = request.query_params
        if verify_token and ask.get("hub.mode") == "subscribe" and ask.get("hub.verify_token") == verify_token:
            return PlainTextResponse(ask.get("hub.challenge", ""))
        return PlainTextResponse("No", 403)

    def store(payload: dict) -> None:
        with connector.inbox() as inbox:
            inbox.keep(payload, phone_id)

    async def deliver(request: Request) -> PlainTextResponse:
        body = bytearray()
        async for part in request.stream():
            body += part
            if len(body) > LARGEST_CALL:
                return PlainTextResponse("Too large", 413)
        if not signed(bytes(body), request.headers.get("x-hub-signature-256"), secret):
            return PlainTextResponse("No", 403)
        payload = json.loads(body)
        await run_in_threadpool(store, payload)  # if this fails, Meta gets an error and sends it again
        connector.wake.set()
        return PlainTextResponse("OK")

    @asynccontextmanager
    async def life(app):
        worker = threading.Thread(target=connector.run, name="marlo")
        worker.start()
        yield
        connector.stop.set()
        connector.wake.set()
        worker.join(60)

    return Starlette(routes=[Route("/whatsapp", hello, methods=["GET"]), Route("/whatsapp", deliver, methods=["POST"])],
                     lifespan=life)


def from_settings(shop_id: str, database: store.Where, whatsapp: WhatsApp | None, tally: Tally | None) -> Connector:
    return Connector(database, whatsapp, tally, investigator=make_investigator(database=database, shop_id=shop_id),
                     shop_id=shop_id,
                     model=settings.get("MARLO_MODEL") or DEFAULT_MODEL)
