"""Block 7, the Order flow: moves each order to its next step, and waits as long as a person needs.

    with OrderBook() as book, OrderFlow(book) as flow:
        entry = flow.take(Message("2 bori cheeni", "+91 00000 00001"))   read, checked, now waiting
        flow.approve(entry.order_id, entry.check_number, by="Asha")      minutes or days later

LangGraph runs the steps. It writes down where each order stands before every step, so after a
restart an order goes on from there. The Order book stays the official record: the flow keeps only
its place, and if that file is lost, it is worked out again from the Order book.

Every step may run a second time after a crash. So each one first looks at what the Order book
already has, and the Order book itself saves an order only once.
"""

import sqlite3
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, TypedDict

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from langgraph.types import Command, interrupt

from marlo.checker import check
from marlo.forms import Draft, DraftLine, Investigation, Media, Message, NotSetUp, Reply
from marlo.orderbook import AlreadyDecided, CannotApprove, Changed, Decision, Entry, OrderBook, WrongStep
from marlo.listener import Heard, listen, product_words
from marlo.reader import read
from marlo.records import NotFound, RecordsUnavailable, store

PERSON, INVESTIGATE = "person_decides", "investigate"
REFUSED = (AlreadyDecided, CannotApprove, Changed, WrongStep, NotFound, RecordsUnavailable, ValueError)


class Busy(Exception):
    """Another window is moving this order right now."""


class Place(TypedDict, total=False):
    """All that the flow keeps about an order. Plain values only, and never the customer's message."""
    order_id: str
    answer: dict | None  # what a person decided, until it has been carried out
    next: str


@dataclass
class Run:
    """What the steps work with during one call. It is never written down."""
    book: OrderBook
    reader: Callable[[Message], Reply]
    model: str | None
    listener: Callable[..., Heard]
    investigator: Callable[[Entry], Investigation] | None = None
    result: Any = None
    error: Exception | None = None


# The steps

def _read(place: Place, runtime: Runtime[Run]) -> Place:
    run, id_ = runtime.context, place["order_id"]
    entry = run.book.get(id_)
    if entry.status != "waiting":
        return {"next": END}
    if entry.checked or entry.form:  # done before a crash
        return {"next": "check"}
    try:
        if entry.message.media and entry.heard is None:
            found = run.listener(run.book.media, entry.message.media, product_words(run.book.shop))
            entry = run.book.record_heard(id_, found.text, run.model, found.cost_usd)
        reply = run.reader(entry.message)
    except Exception as e:  # whatever went wrong with the AI, a person can type the order in
        if isinstance(e, NotSetUp):  # no message can be read until someone fixes it, so say so
            run.error = e
        run.book.record_failure(id_, str(e) or type(e).__name__, run.model)
        return {"next": PERSON}
    run.book.record_reading(id_, reply.answer, run.model, reply.cost_usd)
    return {"next": "check"}


def _check(place: Place, runtime: Runtime[Run]) -> Place:
    book = runtime.context.book
    entry = book.get(place["order_id"])
    if entry.status == "waiting" and not entry.checked:
        entry = book.record_check(entry.order_id, check(entry.form, entry.message.sender, book.shop))
    return {"next": choose_path(entry)}


def choose_path(entry: Entry) -> str:
    """Where a checked order goes. Only a clear one is weighed for passing without a person."""
    if entry.status != "waiting":
        return END
    return {"unclear": INVESTIGATE, "clear": "choose"}.get(entry.checked.status, PERSON)


def _choose(place: Place, runtime: Runtime[Run]) -> Place:
    """Let Trust (block 9) decide. An order that may pass still pauses, so that a person can stop it."""
    book = runtime.context.book
    entry = book.get(place["order_id"])
    if entry.status != "waiting":
        return {"next": END}
    if entry.check_number == 1:  # else a person is already on it
        book.choose(entry.order_id)
    return {"next": PERSON}


def _investigate(place: Place, runtime: Runtime[Run]) -> Place:
    """Look for what an unclear order means. Whatever comes of it, a person decides next."""
    run, id_ = runtime.context, place["order_id"]
    entry = run.book.get(id_)
    if entry.status != "waiting":
        return {"next": END}
    tried = any(e.action in ("investigated", "investigation_failed") for e in run.book.history(id_))
    unheard = any(p.kind == "not_heard" for p in entry.checked.problems)  # past orders cannot tell what was said
    if run.investigator and not tried and not unheard and entry.check_number == 1:  # else a person is already on it
        try:
            found = run.investigator(entry)
        except Exception as e:  # a suggestion is a help, so the order never waits for one
            run.book.record_no_suggestion(id_, str(e) or type(e).__name__, run.model)
        else:
            run.book.record_investigation(id_, found, run.model)
    return {"next": PERSON}


def _person_decides(place: Place) -> Command:
    """Only asks. For an order in its wait, the clock may answer instead (`release`). LangGraph runs a paused step again from its first line, so nothing is saved here."""
    answer = interrupt({"order_id": place["order_id"]})
    return Command(update={"answer": answer}, goto=answer["action"])


def _carry_out(book: OrderBook, answer: dict) -> Decision | Entry:
    values = {k: v for k, v in answer.items() if k != "action"}
    if "draft" in values:
        draft = values["draft"]
        values["draft"] = Draft(draft["is_order"], tuple(DraftLine(**l) for l in draft["lines"]), draft["customer_id"])
    return getattr(book, answer["action"])(**values)


def _act(place: Place, runtime: Runtime[Run]) -> Place:
    """Ask the Order book for what the person decided. If it refuses, the order waits for a person again."""
    run = runtime.context
    try:
        run.result = _carry_out(run.book, place["answer"])
    except REFUSED as e:
        run.error = e
    done = isinstance(run.result, Decision) or isinstance(run.error, AlreadyDecided)
    return {"answer": None, "next": END if done else PERSON}


ACTIONS = ("approve", "correct", "reject", "ask_customer", "customer_replied", "stop_hold", "save_alone")  # methods of the Order book


def _graph() -> StateGraph:
    graph = StateGraph(Place, context_schema=Run)
    graph.add_node("read", _read)
    graph.add_node("check", _check)
    graph.add_node(INVESTIGATE, _investigate)
    graph.add_node("choose", _choose)
    graph.add_node(PERSON, _person_decides, destinations=("read", *ACTIONS))
    graph.add_edge(START, "read")
    graph.add_conditional_edges("read", lambda p: p["next"], ["check", PERSON, END])
    graph.add_conditional_edges("check", lambda p: p["next"], [INVESTIGATE, "choose", PERSON, END])
    graph.add_conditional_edges(INVESTIGATE, lambda p: p["next"], [PERSON, END])
    graph.add_conditional_edges("choose", lambda p: p["next"], [PERSON, END])
    for action in ACTIONS:
        graph.add_node(action, _act)
        graph.add_conditional_edges(action, lambda p: p["next"], [PERSON, END])
    return graph


class OrderFlow:
    def __init__(self, book: OrderBook, reader: Callable[[Message], Reply] = read, model: str | None = None,
                 investigator: Callable[[Entry], Investigation] | None = None,
                 listener: Callable[..., Heard] = listen):
        """Without an `investigator`, unclear orders go to a person with no suggestion."""
        self.book, self._reader, self._model, self._investigator = book, reader, model, investigator
        self._listener = listener
        path = store.beside(book.database, book.shop_id, "flow.db")
        self._locks = path.with_suffix(".locks")
        try:
            self._locks.mkdir(exist_ok=True)
            self._db = sqlite3.connect(path, check_same_thread=False, timeout=30)
        except (OSError, sqlite3.Error) as e:
            raise RecordsUnavailable(f"Marlo cannot open {path}: {e}") from e
        try:
            self._saver = SqliteSaver(self._db)
            self._saver.setup()
        except sqlite3.Error as e:
            self._db.close()
            raise RecordsUnavailable(f"Marlo cannot open {path}: {e}") from e
        self._graph = _graph().compile(checkpointer=self._saver)

    def close(self) -> None:
        self._db.close()

    def __enter__(self) -> "OrderFlow":
        return self

    def __exit__(self, *_) -> None:
        self.close()

    # What people and messages can do

    def take(self, message: Message, source: str | None = None) -> Entry:
        """A new message. It is saved first, so nothing that goes wrong later can lose it.

        With `source`, its number where it came from, the same message makes only one order.
        """
        known = source and self.book.from_source(source)
        id_ = self.book.receive(message, source).order_id
        if known:  # `catch_up` finishes it if it was cut off
            return self.book.get(id_)
        with self._alone(id_):
            self._forget(id_)  # a place left over from an order book that is gone
            self._go(id_, {"order_id": id_})
        return self.book.get(id_)

    def approve(self, order_id: str, check_number: int, by: str, reason: str | None = None) -> Decision:
        return self._answer("approve", order_id, check_number=check_number, by=by, reason=reason)

    def correct(self, order_id: str, draft: Draft, by: str, reason: str, marlos_mistake: bool,
                check_number: int | None = None) -> Entry:
        plain = asdict(draft)
        for line in plain["lines"]:
            line["quantity"] = None if line["quantity"] is None else str(line["quantity"])
        return self._answer("correct", order_id, draft=plain, by=by, reason=reason,
                            marlos_mistake=marlos_mistake, check_number=check_number)

    def reject(self, order_id: str, by: str, reason: str, check_number: int | None = None,
               marlos_mistake: bool = False) -> Decision:
        return self._answer("reject", order_id, by=by, reason=reason, check_number=check_number,
                            marlos_mistake=marlos_mistake)

    def stop_hold(self, order_id: str, by: str) -> Entry:
        return self._answer("stop_hold", order_id, by=by)

    def ask_customer(self, order_id: str, question: str, by: str, check_number: int | None = None,
                     sent_as: str | None = None) -> Entry:
        return self._answer("ask_customer", order_id, question=question, by=by, check_number=check_number,
                            sent_as=sent_as)

    def customer_replied(self, order_id: str, reply: str, by: str, source: str | None = None,
                         media: Media | None = None) -> Entry:
        return self._answer("customer_replied", order_id, reply=reply, by=by, source=source,
                            media=media and asdict(media))

    def read_again(self, order_id: str) -> Entry:
        """Let the AI try once more. Does nothing if the message has been read or typed in since."""
        with self._alone(order_id):
            self._waiting(order_id)
            self._settle(order_id)
            if not self._waiting(order_id).checked:
                self._go(order_id, Command(resume={"action": "read"}))
        return self.book.get(order_id)

    def catch_up(self) -> list[str]:
        """After a restart: finish every step that was cut off. Orders waiting for a person stay as they are."""
        moved = []
        for entry in self.book.entries("waiting"):
            try:
                with self._alone(entry.order_id, wait=0):
                    if self.book.get(entry.order_id).status == "waiting" and self._settle(entry.order_id):
                        moved.append(entry.order_id)
            except Busy:  # not cut off: another window is working on it
                pass
        return moved

    def release(self) -> list[Entry]:
        """Finish every order whose wait is over: saved, or sent to a person. Something has to call this:
        the desk does while it is open. Late is safe, because everything is checked again."""
        done = []
        for entry in self.book.entries("waiting"):
            if entry.held_until is None or entry.held_until > self.book.time():
                continue
            try:
                with self._alone(entry.order_id, wait=0):
                    self._settle(entry.order_id)
                    if self.book.get(entry.order_id).held_until:
                        self._go(entry.order_id, Command(resume={"action": "save_alone", "order_id": entry.order_id}))
                        done.append(self.book.get(entry.order_id))
            except (AlreadyDecided, Busy):  # a person is on it right now
                pass
        return done

    # How an order moves

    def _waiting(self, order_id: str) -> Entry:
        entry = self.book.get(order_id)
        if entry.status != "waiting":
            raise AlreadyDecided(f"{order_id} is already {entry.status}", entry)
        return entry

    def _answer(self, action: str, order_id: str, **values) -> Decision | Entry:
        answer = {"action": action, "order_id": order_id, **values}
        with self._alone(order_id):
            if self.book.get(order_id).status == "waiting":
                self._settle(order_id)
            if self.book.get(order_id).status != "waiting":  # the Order book says who was first
                return _carry_out(self.book, answer)
            return self._go(order_id, Command(resume=answer))

    def _settle(self, order_id: str) -> bool:
        """Bring the flow to its pause. True if a step had been cut off and was finished now."""
        with self._kept(order_id):
            place = self._graph.get_state(self._config(order_id))
        if place.interrupts:
            return False
        cut_off = bool(place.next) or len(self.book.history(order_id)) == 1  # 1: received, then nothing
        if not place.next:  # never started, from before block 7, or its place was lost
            self._forget(order_id)
            if cut_off:
                self._go(order_id, {"order_id": order_id}, quiet=True)
                return True
            entry = self.book.get(order_id)
            step = "check" if entry.form and not entry.checked else PERSON
            with self._kept(order_id):
                self._graph.update_state(self._config(order_id), {"order_id": order_id, "next": step}, as_node="read")
        self._go(order_id, None, quiet=True)
        return cut_off

    def _go(self, order_id: str, what, quiet: bool = False) -> Any:
        """Run until the order waits or is closed. `quiet` is for finishing an earlier call, whose person has gone."""
        run = Run(self.book, self._reader, self._model, self._listener, self._investigator)
        with self._kept(order_id):
            # "sync": a step starts only after the one before it is on disk
            self._graph.invoke(what, self._config(order_id), context=run, durability="sync")
        if self.book.get(order_id).status != "waiting":
            self._forget(order_id)
        if run.error and not quiet:
            raise run.error
        return run.result

    def _forget(self, order_id: str) -> None:
        with self._kept(order_id):
            self._saver.delete_thread(self._config(order_id)["configurable"]["thread_id"])

    def _config(self, order_id: str) -> dict:
        return {"configurable": {"thread_id": f"{self.book.shop_id}/{order_id}"}}

    @contextmanager
    def _kept(self, order_id: str) -> Iterator[None]:
        try:
            yield
        except sqlite3.Error as e:
            raise RecordsUnavailable(f"Marlo could not note where {order_id} stands. Open the order again to see "
                                     f"what was saved. {e}") from e

    @contextmanager
    def _alone(self, order_id: str, wait: float = 10) -> Iterator[None]:
        """Only one window or program moves an order at a time.

        The lock is a SQLite one on an empty file, because the system frees it even after a crash, on
        Windows too. Orders 100 apart share a file, so there are never more than 100.
        """
        self.book.get(order_id)  # NotFound for a made-up number
        if store.is_postgres(self.book.database):  # the other program may be on another computer
            with self._alone_online(order_id, wait):
                yield
            return
        lock = sqlite3.connect(self._locks / f"{int(order_id.rsplit('-', 1)[-1]) % 100:02}", timeout=wait,
                               isolation_level=None)
        try:
            try:
                lock.execute("BEGIN EXCLUSIVE")
            except sqlite3.OperationalError as e:
                raise Busy(f"Marlo is still working on {order_id}. Try again in a moment.") from e
            yield
        finally:
            lock.close()

    @contextmanager
    def _alone_online(self, order_id: str, wait: float) -> Iterator[None]:
        """The same, with a lock in the database. It ends with the connection, so also after a crash."""
        lock, until = store.Postgres(self.book.database, self.book.shop_id), time.monotonic() + wait
        try:
            lock.start()
            while not lock.try_lock(order_id):
                if time.monotonic() >= until:
                    raise Busy(f"Marlo is still working on {order_id}. Try again in a moment.")
                time.sleep(0.2)
            yield
        except store.Errors as e:
            raise RecordsUnavailable(str(e)) from e
        finally:
            lock.close()


def take(message: Message, book: OrderBook, reader: Callable[[Message], Reply] = read,
         model: str | None = None, investigator: Callable[[Entry], Investigation] | None = None) -> Entry:
    """Send one message through the flow."""
    with OrderFlow(book, reader, model, investigator) as flow:
        return flow.take(message)
