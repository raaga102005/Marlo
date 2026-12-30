"""Take orders through the Order book from the command line. The Approval desk (block 6) does more.

    python order_book.py add "2 bori cheeni aur 5 kilo besan" --from "+91 00000 00001"
    python order_book.py list
    python order_book.py show ORD-1
    python order_book.py approve ORD-1 --check 1 --by Asha
    python order_book.py reject ORD-1 --by Asha --reason "Customer cancelled"
    python order_book.py release                        saves the orders whose wait is over (block 9)
    python order_book.py stop --by Asha                 nothing is saved without a person any more

`add` needs the Gemini key. --check is the check number that `show` prints.
"""

import argparse
import os
import sys

from check_message import show
from marlo import settings
from marlo.checker import rupees
from marlo.desk import order_words
from marlo.flow import Busy, OrderFlow
from marlo.investigator import make_investigator
from marlo.forms import Message, NotSetUp
from marlo.orderbook import AlreadyDecided, CannotApprove, Changed, Decision, Entry, OrderBook
from marlo.reader import DEFAULT_MODEL
from marlo.records import NotFound, RecordsUnavailable


def describe(entry: Entry, book: OrderBook) -> str:
    rows = [f"{entry.order_id}  {entry.status}  “{entry.message.text}”"]
    if entry.checked:
        rows += [f"Check {entry.check_number}", show(entry.checked, book.shop)]
    if entry.suggestion:
        found = entry.suggestion
        if found.draft:
            rows += ["Suggestion: " + "; ".join(order_words(found.draft, book.shop)), *found.evidence]
        if found.question:
            rows.append(f"Ask the customer: {found.question}")
    rows.append("History")
    for e in book.history(entry.order_id):
        rows.append(f"  {e.at:%d %b %H:%M}  {e.action} by {e.by}" + (f": {e.reason}" if e.reason else ""))
    return "\n".join(rows)


def result(decision: Decision) -> str:
    text = f"{decision.entry.order_id} {'was already' if decision.already_done else 'is'} " \
           f"{decision.entry.status} by {decision.by}, {decision.at:%d %b %H:%M}."
    if decision.invoice:
        text += f" Draft invoice: {rupees(decision.invoice.total)}, due {decision.invoice.due_date:%d %b %Y}."
    return text


def main(arguments: list[str]) -> str:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    add = commands.add_parser("add")
    add.add_argument("text")
    add.add_argument("--from", dest="sender", help="the customer's phone number")
    commands.add_parser("list")
    commands.add_parser("release")
    commands.add_parser("stop").add_argument("--by", required=True)
    commands.add_parser("show").add_argument("order")
    approve, reject = commands.add_parser("approve"), commands.add_parser("reject")
    for command in (approve, reject):
        command.add_argument("order")
        command.add_argument("--by", required=True)
        command.add_argument("--reason", required=command is reject)
    approve.add_argument("--check", type=int, required=True)
    o = parser.parse_args(arguments)
    settings.load()
    with OrderBook(settings.shop(), settings.database()) as book:
        if o.command == "add":
            with OrderFlow(book, model=os.environ.get("MARLO_MODEL") or DEFAULT_MODEL,
                           investigator=make_investigator(database=book.database, shop_id=book.shop_id)) as flow:
                return describe(flow.take(Message(o.text, o.sender)), book)
        if o.command == "release":
            with OrderFlow(book) as flow:
                return "\n".join(f"{e.order_id} {'saved by Marlo' if e.unchecked else 'needs a person'}"
                                 for e in flow.release()) or "No order was due."
        if o.command == "stop":
            book.trust.stop(o.by)
            return "Marlo saves nothing without a person now. The owner can switch it on again on the desk."
        if o.command == "list":
            return "\n".join(
                f"{e.order_id:<8}{e.status:<10}{e.checked.status if e.checked else 'not checked':<14}"
                f"{rupees(e.checked.total) if e.checked else '':>10}  {e.message.text}"
                for e in book.entries()) or "The order book is empty."
        if o.command == "show":
            return describe(book.get(o.order), book)
        try:
            with OrderFlow(book) as flow:
                if o.command == "approve":
                    return result(flow.approve(o.order, o.check, o.by, o.reason))
                return result(flow.reject(o.order, o.by, o.reason))
        except Changed as e:
            return f"{e}\n{describe(e.entry, book)}"


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")  # Hindi on older Windows consoles
    try:
        print(main(sys.argv[1:]))
    except (AlreadyDecided, Busy, CannotApprove, NotFound, NotSetUp, RecordsUnavailable, ValueError) as e:
        sys.exit(str(e))
