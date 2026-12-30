"""Try the Reader on one message: python read_message.py "2 bori cheeni aur 5 kilo besan" """

import sys

from marlo.forms import Message, NotSetUp
from marlo.reader import ReaderFailed, read


def main(text: str) -> None:
    reply = read(Message(text))
    form = reply.answer
    if not form.is_order:
        print("Not an order")
    if form.customer:
        print(f"Customer  {form.customer}")
    for i in form.items:
        quantity = "?" if i.quantity is None else f"{i.quantity:f}"
        print(f"{quantity:>8}  {i.unit or '?':<10}{i.item or '?'}")
    print(f"Cost ${reply.cost_usd:.5f}")


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")  # Hindi on older Windows consoles
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    try:
        main(" ".join(sys.argv[1:]))
    except (NotSetUp, ReaderFailed) as e:
        sys.exit(str(e))
