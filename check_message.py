"""Read a message and check it against the shop's records:

    python check_message.py "2 bori cheeni aur 5 kilo besan" --from "+91 00000 00001"

Leave out --from when a clerk typed the message; then it must say whose order it is.
"""

import argparse
import sys

from marlo import settings
from marlo.checker import check, rupees
from marlo.forms import CheckedOrder, Message, NotSetUp
from marlo.reader import ReaderFailed, read
from marlo.records import RecordsUnavailable, ShopRecords


def show(order: CheckedOrder, shop: ShopRecords) -> str:
    if not order.is_order:
        return "Not an order"
    customer = shop.get_customer(order.customer_id).name if order.customer_id else "?"
    rows = [f"{order.status.upper()}  {customer}"]
    for line in order.lines:
        quantity = "?" if line.quantity is None else f"{line.quantity:f}"
        total = rupees(line.total) if line.total is not None else "?"
        rows.append(f"{quantity:>8}  {line.unit or '?':<8}{line.name or f'? ({line.written})':<28}{total:>12}")
    unpriced = any(line.total is None for line in order.lines)
    rows.append(f"{'Total so far' if unpriced else 'Total':>46}{rupees(order.total):>12}")
    return "\n".join(rows + [f"{p.level:<8}{p.text}" for p in order.problems])


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")  # Hindi on older Windows consoles
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("text")
    parser.add_argument("--from", dest="sender", help="the customer's phone number")
    options = parser.parse_args()
    try:
        settings.load()
        with ShopRecords(settings.shop(), settings.database()) as records:
            form = read(Message(options.text, options.sender)).answer
            print(show(check(form, options.sender, records), records))
    except (NotSetUp, ReaderFailed, RecordsUnavailable) as e:
        sys.exit(str(e))
