"""Practice mode: how would Marlo have done on the orders this shop already took?

    python -m marlo.practice                  with the AI, on data/practice/past_messages.csv
    python -m marlo.practice --prepared       with the answers in the file, to see what a report looks like

Marlo reads each past message and its answer is compared with the order the shop recorded. Nothing is
ordered or sent. The report is kept for the owner to accept on the desk.

The file needs the columns message_id, order_id (empty when it was not an order), sender and text.
For a real shop: get the owner's written permission, and use the paid AI tier.
"""

import argparse
import csv
import sys
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path

from marlo import settings
from marlo.bench.cases import BadCases, Case, Line
from marlo.bench.scoring import CAUGHT, CORRECT, MISSED, Result, _show, run
from marlo.checker import check, rupees
from marlo.forms import CheckedOrder, Form, FormItem, Message, NotSetUp, Reply
from marlo.orderbook import OrderBook
from marlo.records import NotFound, RecordsUnavailable, ShopRecords
from marlo.records.lookups import DATABASE, Order
from marlo.trust import PracticeReport

PAST = DATABASE.with_name("practice") / "past_messages.csv"
PREPARED = "prepared answers, no AI"


def load_past(path: Path, shop: ShopRecords) -> tuple[list[Case], dict[str, Order], dict[str, Form]]:
    """The messages with the orders the shop recorded, those orders, and any prepared answers."""
    recorded = {o.order_id: o for c in shop.list_customers() for o in shop.recent_orders(c.customer_id, limit=10**9)}
    try:
        with open(path, encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))
    except FileNotFoundError:
        raise BadCases(f"{path} is not here") from None
    cases, orders, prepared = [], {}, {}
    for number, row in enumerate(rows, start=2):
        try:
            id_, order_id, text = row["message_id"].strip(), row["order_id"].strip(), row["text"]
            if not id_ or id_ in {c.message_id for c in cases}:
                raise ValueError("every message needs its own message_id")
            if order_id and order_id not in recorded:
                raise ValueError(f"the shop has no order {order_id}")
            order = recorded.get(order_id)
            lines = tuple(Line(i.quantity, i.unit, i.product_name, i.product_id, i.quantity, i.unit)
                          for i in order.items) if order else ()
            cases.append(Case(id_, "past", Message(text, row["sender"].strip() or None), bool(order), lines, None,
                              order.customer_id if order else None))
            if order:
                orders[id_] = order
            if row.get("prepared_answer"):
                prepared[text] = _form(row["prepared_answer"])
        except (KeyError, AttributeError, ValueError) as e:
            raise BadCases(f"{path.name} row {number}: {e}") from e
    if not cases:
        raise BadCases(f"{path.name} has no messages")
    return cases, orders, prepared


def _form(text: str) -> Form:
    if text.strip() == "not an order":
        return Form(False)
    items = []
    for line in text.splitlines():
        quantity, unit, item = (None if p.strip() == "?" else p.strip() for p in line.split("|"))
        items.append(FormItem(item, quantity, unit))
    return Form(True, tuple(items))


def _verdict(result: Result, checked: CheckedOrder | None) -> str:
    """Right, flagged (Marlo would have asked) or missed (nobody would have been warned)."""
    if not result.problems:
        return CORRECT
    if checked is None:
        return CAUGHT
    # A line Marlo could not match may stand for the ones it left out: "the usual", for example.
    unmatched = any(line.product_id is None for line in checked.lines)
    return CAUGHT if all(p.caught or unmatched and p.what.startswith("left out") for p in result.problems) else MISSED


def practise(book: OrderBook, reader: Callable[[Message], Reply] | None, read_by: str, path: Path = PAST,
             pause: float = 0) -> PracticeReport:
    """Run every past message through the Reader and the Checker, and keep the report. No reader: prepared answers."""
    cases, orders, prepared = load_past(path, book.shop)
    if reader is None:
        missing = [c.message_id for c in cases if c.message.text not in prepared]
        if missing:
            raise BadCases(f"{path.name} has no prepared answer for {', '.join(missing)}")
        reader, read_by = (lambda message: Reply(prepared[message.text])), PREPARED
    seen: list[CheckedOrder | None] = []

    def read_and_check(message: Message) -> Reply:
        seen.append(None)  # stays None when the reader fails
        reply = reader(message)
        seen[-1] = check(reply.answer, message.sender, book.shop)
        return Reply(seen[-1].draft, reply.cost_usd)

    report = run(read_and_check, cases, book.shop, pause)
    rows = []
    for result, checked in zip(report.results, seen, strict=True):
        order = orders.get(result.case.message_id)
        rows.append({
            "message_id": result.case.message_id, "order_id": order and order.order_id,
            "customer_id": order and order.customer_id, "text": result.case.message.text,
            "total": str(order.total) if order else None, "verdict": _verdict(result, checked),
            "problems": [p.what for p in result.problems],
            "recorded": [f"{_show(i.quantity)} {i.unit} {i.product_name}" for i in order.items] if order else [],
            "marlo": [f"{'?' if l.quantity is None else _show(l.quantity)} {l.unit or '?'} {l.name or '?'}"
                      for l in checked.lines] if checked else []})
    return book.trust.save_report(read_by, rows)


def summary(report: PracticeReport) -> str:
    lines = [f"Practice report {report.report_id}: {len(report.rows)} past messages, read by {report.read_by}"]
    for verdict, words in ((CORRECT, "right"), (CAUGHT, "wrong or unsure, and Marlo would have asked"),
                           (MISSED, "wrong, and nobody would have been warned")):
        rows = report.having(verdict)
        lines.append(f"  {len(rows):>3}  {words}")
        if verdict != CORRECT:
            for r in rows:
                worth = f", {rupees(Decimal(r['total']))}" if r["total"] else ""
                lines.append(f"       {r['message_id']} ({r['order_id'] or 'not an order'}{worth}): {'; '.join(r['problems'])}")
    return "\n".join(lines)


def main(arguments: list[str]) -> str:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("file", nargs="?", type=Path, default=PAST)
    parser.add_argument("--prepared", action="store_true", help="use the prepared answers instead of the AI")
    parser.add_argument("--pause", type=float, default=5, help="seconds between messages (5)")
    o = parser.parse_args(arguments)
    settings.load()
    with OrderBook(settings.shop(), settings.database()) as book:
        if o.prepared:
            return summary(practise(book, None, PREPARED, o.file))
        from marlo.reader import make_reader, model_and_prices
        model = model_and_prices(None)[0]
        return summary(practise(book, make_reader(model), model, o.file, o.pause))


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")  # Hindi on older Windows consoles
    try:
        print(main(sys.argv[1:]))
    except (BadCases, NotFound, NotSetUp, RecordsUnavailable, ValueError) as e:
        sys.exit(str(e))
