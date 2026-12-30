"""What the blocks hand to each other: a message, the form read from it, and the matched order.

A blank (None) always means "not known, a person must look". No block may guess to fill one.
"""

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation


class NotSetUp(Exception):
    """A block cannot work at all until someone fixes its settings, such as a missing key."""


def _quantity(value) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        raise ValueError(f"{value!r} is not a quantity") from None
    if not number.is_finite():
        raise ValueError(f"{value!r} is not a quantity")
    return number


@dataclass(frozen=True)
class Message:
    text: str
    sender: str | None = None  # phone number; None when a clerk typed or pasted the message


@dataclass(frozen=True)
class FormItem:
    """One line in the customer's own words: "cheeni", 2, "boriyan"."""
    item: str | None
    quantity: Decimal | None = None
    unit: str | None = None

    def __post_init__(self):
        object.__setattr__(self, "item", self.item or None)
        object.__setattr__(self, "unit", self.unit or None)
        object.__setattr__(self, "quantity", _quantity(self.quantity))


@dataclass(frozen=True)
class Form:
    """What the Reader (block 3) makes of a message."""
    is_order: bool
    items: tuple[FormItem, ...] = ()
    customer: str | None = None  # only when the message itself says whose order it is


@dataclass(frozen=True)
class DraftLine:
    """One line in the shop's terms: "sugar", 2, "bori"."""
    product_id: str | None
    quantity: Decimal | None = None
    unit: str | None = None

    def __post_init__(self):
        object.__setattr__(self, "quantity", _quantity(self.quantity))


@dataclass(frozen=True)
class Draft:
    """What the Checker (block 4) makes of a form."""
    is_order: bool
    lines: tuple[DraftLine, ...] = ()
    customer_id: str | None = None


# How serious a problem is
ASK = "ask"        # not known: the customer, or a person, has to say
DECIDE = "decide"  # known, but only a person may let it through
NOTE = "note"      # worth seeing; stops nothing


@dataclass(frozen=True)
class Problem:
    level: str
    kind: str                       # a fixed name for code, such as "over_credit"
    text: str                       # a sentence for the person
    line: int | None = None         # which line, counted from 0; None for the whole order
    choices: tuple[str, ...] = ()   # ids to pick from: products, substitutes or customers


@dataclass(frozen=True)
class CheckedLine:
    product_id: str | None
    quantity: Decimal | None
    unit: str | None
    written: str | None = None      # the customer's own words for the product
    name: str | None = None         # the shop's name for it
    price: Decimal | None = None    # rupees for one unit, today
    total: Decimal | None = None    # rupees for the line


@dataclass(frozen=True)
class CheckedOrder:
    """A priced order and everything wrong with it, from the Checker (block 4)."""
    is_order: bool
    lines: tuple[CheckedLine, ...] = ()
    customer_id: str | None = None
    total: Decimal = Decimal(0)     # of the lines that have a price
    problems: tuple[Problem, ...] = ()

    @property
    def status(self) -> str:
        """"not an order", "unclear" (something to ask), "stopped" (a person decides) or "clear"."""
        if not self.is_order:
            return "not an order"
        levels = {p.level for p in self.problems}
        return "unclear" if ASK in levels else "stopped" if DECIDE in levels else "clear"

    @property
    def draft(self) -> Draft:
        return Draft(self.is_order, tuple(DraftLine(l.product_id, l.quantity, l.unit) for l in self.lines),
                     self.customer_id)


@dataclass(frozen=True)
class Reply:
    """An answer and what the AI call behind it cost."""
    answer: Form | Draft
    cost_usd: Decimal = Decimal(0)
