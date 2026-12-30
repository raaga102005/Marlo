"""Block 10, WhatsApp: messages in, and the questions a person sends out. Uses Meta's own Cloud API.

Meta calls Marlo's web address whenever something arrives. The `Inbox` keeps that on disk before Meta gets its "200",
because Meta only sends a message again if it did not get one. What becomes of a message is decided in connector.py.
"""

import hashlib
import hmac
import json
import re
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import quote

import httpx

from marlo import settings
from marlo.forms import NotSetUp
from marlo.media import LARGEST
from marlo.people import INDIA
from marlo.records import RecordsUnavailable

if TYPE_CHECKING:
    from marlo.orderbook import OrderBook
    from marlo.payments import Reminder

GRAPH = "https://graph.facebook.com/v26.0"
WINDOW = timedelta(hours=24)  # after a customer's last message. Later, WhatsApp takes only templates it approved
SOURCE = "whatsapp:"

MEANING = {
    190: "The WhatsApp access token has run out or is wrong. Make a new one and run: python connect.py setup",
    131030: "This number is not on the list of numbers your WhatsApp test number may write to.",
    131047: "The customer last wrote more than 24 hours ago, so WhatsApp does not allow this message.",
}


class WhatsAppFailed(Exception):
    """WhatsApp did not do what was asked. The text can be shown to a person. `unsure`: it may have gone out all the same."""

    def __init__(self, text: str, unsure: bool = False):
        super().__init__(text)
        self.unsure = unsure


@dataclass(frozen=True)
class Incoming:
    """One row of the inbox."""
    source: str
    received_at: datetime
    sender: str | None
    body: dict

    @property
    def type(self) -> str:
        return self.body.get("type") or "unknown"


def _reason(error: dict) -> str:
    return MEANING.get(error.get("code")) or f"WhatsApp said: {error.get('message') or error.get('title') or error}"


class WhatsApp:
    def __init__(self, token: str, phone_id: str, transport: httpx.BaseTransport | None = None):
        self.phone_id = phone_id
        self._http = httpx.Client(headers={"Authorization": f"Bearer {token}"}, timeout=30, transport=transport)

    def _ask(self, method: str, url: str, **values) -> dict:
        try:
            reply = self._http.request(method, url, **values)
            data = reply.json()
        except (httpx.HTTPError, ValueError) as e:
            raise WhatsAppFailed(f"WhatsApp cannot be reached: {type(e).__name__}",
                                 not isinstance(e, (httpx.ConnectError, httpx.ConnectTimeout))) from e
        if reply.is_error or not isinstance(data, dict) or "error" in data:
            raise WhatsAppFailed(_reason(data.get("error") or {}) if isinstance(data, dict) else "WhatsApp gave no answer")
        return data

    def number(self) -> str:
        """The phone number behind the settings. Proves that they work."""
        found = self._ask("GET", f"{GRAPH}/{self.phone_id}", params={"fields": "display_phone_number,verified_name"})
        return f"{found.get('display_phone_number')} ({found.get('verified_name')})"

    def fetch(self, media_id: str) -> tuple[bytes, str | None]:
        """A voice note or photo, and its type. Too large a file comes back empty."""
        about = self._ask("GET", f"{GRAPH}/{media_id}")
        url = str(about.get("url"))
        if not url.startswith("https://"):  # the token goes along, so never in the open
            raise WhatsAppFailed("WhatsApp gave no address for the file")
        data = bytearray()
        try:
            with self._http.stream("GET", url) as reply:
                reply.raise_for_status()
                for part in reply.iter_bytes():
                    data += part
                    if len(data) > LARGEST:
                        return b"", about.get("mime_type")
        except httpx.HTTPError as e:
            raise WhatsAppFailed(f"The file did not arrive: {type(e).__name__}") from e
        return bytes(data), about.get("mime_type")

    def send(self, to: str, text: str) -> str:
        """Send a text, and return the number WhatsApp gives it."""
        sent = self._ask("POST", f"{GRAPH}/{self.phone_id}/messages", json={
            "messaging_product": "whatsapp", "recipient_type": "individual", "to": to, "type": "text",
            "text": {"preview_url": False, "body": text}})
        try:
            return sent["messages"][0]["id"]
        except (KeyError, IndexError, TypeError) as e:
            raise WhatsAppFailed("WhatsApp did not confirm the message. Look in WhatsApp whether it went out.", True) from e


def from_settings() -> WhatsApp | None:
    """None until someone has set it up."""
    if settings.missing(settings.WHATSAPP):
        return None
    return WhatsApp(settings.get("WHATSAPP_TOKEN"), settings.get("WHATSAPP_PHONE_ID"))


def signed(body: bytes, signature: str | None, secret: str) -> bool:
    """Whether Meta sent this. Anyone can find the web address, so nothing else is believed."""
    wanted = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return bool(secret) and hmac.compare_digest(wanted.encode(), (signature or "").encode())


def _sender(message: dict) -> str:
    """The phone number, or for customers who hide it, the id WhatsApp gives instead. Never empty: an empty sender
    means that a clerk typed the message, and then the name in it is trusted."""
    number = str(message.get("from") or "")
    return f"+{number}" if number.isdigit() else f"WhatsApp user {number or message.get('from_user_id') or 'unknown'}"


def _time(seconds) -> datetime | None:
    try:
        return datetime.fromtimestamp(int(seconds), INDIA)
    except (TypeError, ValueError, OverflowError, OSError):
        return None


class Inbox:
    """Everything WhatsApp sent. Its own small table, apart from the Order book."""

    def __init__(self, database: Path, shop_id: str = "kirana",
                 now: Callable[[], datetime] = lambda: datetime.now(INDIA)):
        self.shop_id, self._now = shop_id, now
        try:
            self._db = sqlite3.connect(f"{Path(database).resolve().as_uri()}?mode=rw", uri=True, isolation_level=None,
                                       timeout=15)
        except sqlite3.Error as e:
            raise RecordsUnavailable(str(e)) from e

    def __enter__(self) -> "Inbox":
        return self

    def __exit__(self, *_) -> None:
        self._db.close()

    def _do(self, sql: str, **values) -> list[tuple]:
        try:
            return self._db.execute(sql, {"shop": self.shop_id, **values}).fetchall()
        except sqlite3.Error as e:
            raise RecordsUnavailable(f"The inbox cannot be used: {e}") from e

    def _keep(self, source: str, body: dict, sender: str | None = None, sent_at: datetime | None = None) -> None:
        self._do("INSERT INTO inbox (shop_id, source, received_at, sender, sent_at, body) VALUES "
                 "(:shop, :source, :now, :sender, :sent, :body) ON CONFLICT DO NOTHING", source=source,
                 now=self._now().astimezone(INDIA).isoformat(), sender=sender,
                 sent=sent_at and sent_at.isoformat(), body=json.dumps(body, ensure_ascii=False))

    def keep(self, payload: dict, phone_id: str) -> None:
        """Keep what one call from Meta brings for this phone number. The same thing twice is kept once."""
        for entry in payload.get("entry") or ():
            for change in entry.get("changes") or ():
                value = change.get("value") or {}
                if (value.get("metadata") or {}).get("phone_number_id") != phone_id:
                    continue
                for message in value.get("messages") or ():
                    if message.get("id"):
                        self._keep(SOURCE + message["id"], message, _sender(message), _time(message.get("timestamp")))
                for status in value.get("statuses") or ():
                    if status.get("status") == "failed" and status.get("id"):
                        self._keep(f"failed:{status['id']}", status)

    def new(self) -> list[Incoming]:
        """What nobody has dealt with yet, oldest first."""
        return [Incoming(source, datetime.fromisoformat(at), sender, json.loads(body)) for source, at, sender, body in
                self._do("SELECT source, received_at, sender, body FROM inbox WHERE shop_id = :shop AND NOT done "
                         "ORDER BY rowid")]

    def done(self, source: str) -> None:
        self._do("UPDATE inbox SET done = 1 WHERE shop_id = :shop AND source = :source", source=source)

    def stuck(self) -> int:
        """Messages that have been waiting for more than five minutes."""
        limit = self._now() - timedelta(minutes=5)
        return sum(row.received_at < limit for row in self.new())

    def may_write(self, sender: str | None) -> bool:
        """Whether WhatsApp lets the shop write to this customer now."""
        [(last,)] = self._do("SELECT max(sent_at) FROM inbox WHERE shop_id = :shop AND sender = :sender", sender=sender)
        return last is not None and self._now() - datetime.fromisoformat(last) < WINDOW


def failure(status: dict) -> tuple[str, str]:
    """Which message did not arrive, and why."""
    errors = status.get("errors") or [{}]
    return str(status.get("id")), _reason(errors[0])


def send_question(service: WhatsApp, inbox: Inbox, to: str | None, question: str) -> str:
    if not (question or "").strip():
        raise ValueError("Write down what you want to ask")
    if not to or not to.startswith("+"):
        raise WhatsAppFailed("There is no phone number to write to.")
    if not inbox.may_write(to):
        raise WhatsAppFailed(MEANING[131047] + " Call them, or write from your own phone.")
    return service.send(to, question.strip())


def number(phone: str) -> str:
    """A customer's phone number the way WhatsApp writes it. Empty without a country code."""
    digits = re.sub(r"\D", "", phone)
    return f"+{digits}" if phone.strip().startswith("+") and digits else ""


def link(phone: str, text: str) -> str | None:
    """Opens WhatsApp on the person's own phone or computer with the words filled in. They still press send there."""
    to = number(phone)
    return to and f"https://wa.me/{to[1:]}?text={quote(text)}" or None


def send_reminder(service: WhatsApp, inbox: Inbox, book: "OrderBook", draft_id: int, by: str) -> "Reminder":
    """Send a payment reminder that a person approved, exactly as approved, and only once."""
    reminder = book.payments.start_sending(draft_id, by)
    to = number(book.payments.account(reminder.customer_id).customer.phone)
    try:
        sent_as = send_question(service, inbox, to, reminder.text)
    except Exception as e:
        if not getattr(e, "unsure", False):  # else a person has to look whether it went out
            book.payments.not_sent(draft_id, str(e))
        raise
    return book.payments.sent(draft_id, by, sent_as)


def need_setup() -> NotSetUp:
    return NotSetUp("WhatsApp is not connected yet. Run: python connect.py setup")
