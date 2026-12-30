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


@dataclass(frozen=True)
class Reply:
    """An answer and what the AI call behind it cost."""
    answer: Form | Draft
    cost_usd: Decimal = Decimal(0)
