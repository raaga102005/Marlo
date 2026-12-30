"""The straight run: read a message, check it, and leave it in the Order book for a person.

Block 7 replaces this with a flow that can pause and resume.
"""

from collections.abc import Callable

from marlo.checker import check
from marlo.forms import Message, NotSetUp, Reply
from marlo.orderbook import Entry, OrderBook
from marlo.reader import ReaderFailed, read


def take(message: Message, book: OrderBook, reader: Callable[[Message], Reply] = read,
         model: str | None = None) -> Entry:
    """The message is saved first, so an AI failure never loses it."""
    return read_again(book.receive(message), book, reader, model)


def read_again(entry: Entry, book: OrderBook, reader: Callable[[Message], Reply] = read,
               model: str | None = None) -> Entry:
    """Read and check a message the Order book already has."""
    message = entry.message
    try:
        reply = reader(message)
    except (ReaderFailed, NotSetUp) as e:
        failed = book.record_failure(entry.order_id, str(e), model)
        if isinstance(e, NotSetUp):  # no message can be read until someone fixes it
            raise
        return failed
    book.record_reading(entry.order_id, reply.answer, model, reply.cost_usd)
    return book.record_check(entry.order_id, check(reply.answer, message.sender, book.shop))
