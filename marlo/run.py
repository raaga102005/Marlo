"""The straight run: read a message, check it, and leave it in the Order book for a person.

Block 7 replaces this with a flow that can pause and resume.
"""

from collections.abc import Callable

from marlo.checker import check
from marlo.forms import Message, Reply
from marlo.orderbook import Entry, OrderBook
from marlo.reader import ReaderFailed, read


def take(message: Message, book: OrderBook, reader: Callable[[Message], Reply] = read,
         model: str | None = None) -> Entry:
    """The message is saved first, so an AI failure never loses it."""
    entry = book.receive(message)
    try:
        reply = reader(message)
    except ReaderFailed as e:
        return book.record_failure(entry.order_id, str(e), model)
    book.record_reading(entry.order_id, reply.answer, model, reply.cost_usd)
    return book.record_check(entry.order_id, check(reply.answer, message.sender, book.shop))
