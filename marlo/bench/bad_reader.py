"""A reader that is wrong on purpose, to prove that the bench notices.

It copies the correct answers, then spoils the messages in PLANTED in ways a real reader
might. The bench must report exactly these, with these verdicts, and call the rest correct.
"""

from collections.abc import Callable, Iterable
from dataclasses import replace
from decimal import Decimal

from marlo.forms import Form, FormItem, Message, Reply

from .cases import Case
from .scoring import CAUGHT, MISSED


def right_form(case: Case) -> Form:
    return Form(case.is_order, tuple(FormItem(l.item, l.quantity, l.unit) for l in case.lines), case.customer)


def _first(form: Form, **changes) -> Form:
    return replace(form, items=(replace(form.items[0], **changes), *form.items[1:]))


def _crash(form: Form) -> Form:
    raise TimeoutError("no answer from the AI")


PLANTED: dict[str, tuple[str, str, Callable[[Form], Form]]] = {
    # message: what goes wrong, the verdict it deserves, and how to spoil the form
    "M001": ("doubles a quantity", MISSED, lambda f: _first(f, quantity=4)),
    "M002": ("swaps peti for packet", MISSED, lambda f: _first(f, unit="packet")),
    "M003": ("leaves a quantity blank", CAUGHT, lambda f: _first(f, quantity=None)),
    "M006": ("takes the shopkeeper's name for the customer", CAUGHT, lambda f: replace(f, customer="Raju bhai")),
    "M007": ("invents an item", MISSED, lambda f: replace(f, items=(*f.items, FormItem("besan", 5, "kg")))),
    "M014": ("garbles a name into nonsense", CAUGHT, lambda f: _first(f, item="चनीी")),
    "M015": ("does not answer", CAUGHT, _crash),
    "M022": ("drops the last item of a list", MISSED, lambda f: replace(f, items=f.items[:-1])),
    "M028": ("hears do as das", MISSED, lambda f: _first(f, quantity=10)),
    "M042": ("fills in a quantity nobody gave", MISSED, lambda f: _first(f, quantity=1)),
    "M048": ("guesses which dal", MISSED, lambda f: _first(f, item="toor dal")),
    "M049": ("guesses which surf", MISSED, lambda f: _first(f, item="surf excel")),
    "M054": ("finds no items in 'the usual'", CAUGHT, lambda f: replace(f, items=())),
    "M057": ("ignores the correction", MISSED, lambda f: _first(f, quantity=2)),
    "M062": ("turns a price question into an order", MISSED,
             lambda f: Form(True, (FormItem("cheeni", 50, "kg"),))),
    "M068": ("decides which Sharma ji", MISSED, lambda f: replace(f, customer="Sharma Sweets")),
    "M069": ("calls an order not an order", CAUGHT, lambda f: Form(False)),
}


def bad_reader(cases: Iterable[Case]) -> Callable[[Message], Reply]:
    by_message = {c.message: c for c in cases}

    def read(message: Message) -> Reply:
        case = by_message[message]
        form = right_form(case)
        if case.message_id in PLANTED:
            form = PLANTED[case.message_id][2](form)
        return Reply(form, Decimal("0.0001"))

    return read
