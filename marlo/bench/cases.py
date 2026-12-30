"""The test messages and their correct answers.

Each row of open.csv holds one message. Its `order` column has one line per item:

    quantity | unit | item as the customer wrote it | product_id

A "?" is something the message does not settle, so a person must be asked. "not an order"
stands alone. When the shop's amount differs from the customer's, a fifth part gives it:

    500 | gram | jeera | jeera | 0.5 kg
"""

import csv
import hashlib
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path

from marlo.forms import Message
from marlo.records import NotFound, ShopRecords
from marlo.records.lookups import DATABASE

FOLDER = DATABASE.with_name("bench")
OPEN = FOLDER / "open.csv"
HIDDEN = FOLDER / "hidden.csv"  # never committed until the final score is published
FINGERPRINT = FOLDER / "hidden.sha256"
NOT_AN_ORDER = "not an order"


class BadCases(ValueError):
    """The test messages cannot be used. The message names the file and row."""


@dataclass(frozen=True)
class Line:
    # As the customer wrote it
    quantity: Decimal | None
    unit: str | None
    item: str | None
    # In the shop's terms
    product_id: str | None
    order_quantity: Decimal | None
    order_unit: str | None


@dataclass(frozen=True)
class Case:
    message_id: str
    topic: str
    message: Message
    is_order: bool
    lines: tuple[Line, ...]
    customer: str | None     # as written in the message, if it is
    customer_id: str | None  # None when nobody could tell without asking


def _blank(text: str) -> str | None:
    return None if text == "?" else text


def _line(text: str, shop: ShopRecords) -> Line:
    parts = [p.strip() for p in text.split("|")]
    if len(parts) not in (4, 5) or not all(parts):
        raise ValueError(f"{text!r} should be: quantity | unit | item | product_id")
    quantity, unit, item, product_id = (_blank(p) for p in parts[:4])
    order_quantity, order_unit = quantity, shop.find_unit(unit) if unit else None
    if len(parts) == 5:
        order_quantity, order_unit = (_blank(p) for p in parts[4].split())
    if product_id:
        product = shop.get_product(product_id)
        if order_unit and order_unit not in [u.unit for u in product.units]:
            raise ValueError(f"{product.name} is not sold by the {order_unit}")
    return Line(quantity and Decimal(quantity), unit, item, product_id,
                order_quantity and Decimal(order_quantity), order_unit)


def _customer_id(row: dict, shop: ShopRecords) -> str | None:
    found = shop.find_customer(row["sender"] or row["customer"])
    return found[0].customer_id if len(found) == 1 else None


def load(path: Path, shop: ShopRecords) -> list[Case]:
    try:
        with open(path, encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))
    except FileNotFoundError:
        raise BadCases(f"{path} is not here") from None
    cases = []
    for number, row in enumerate(rows, start=2):
        try:
            is_order = row["order"].strip() != NOT_AN_ORDER
            cases.append(Case(
                row["message_id"], row["topic"], Message(row["text"], row["sender"] or None), is_order,
                tuple(_line(l, shop) for l in row["order"].splitlines()) if is_order else (),
                row["customer"] or None, _customer_id(row, shop)))
            if is_order and not cases[-1].lines:
                raise ValueError("no order given")
        except (KeyError, AttributeError, ValueError, InvalidOperation, NotFound) as e:
            raise BadCases(f"{path.name} row {number}: {e}") from e
    if len({c.message_id for c in cases}) != len(cases):
        raise BadCases(f"{path.name}: a message_id is used twice")
    return cases


def fingerprint(path: Path) -> str:
    # Ignore line endings, which Git changes on Windows.
    return hashlib.sha256(Path(path).read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def load_open(shop: ShopRecords) -> list[Case]:
    return load(OPEN, shop)


def load_hidden(shop: ShopRecords, path: Path = HIDDEN, expected: str | None = None) -> list[Case]:
    """The hidden messages, refused if they changed since their fingerprint was committed."""
    cases = load(path, shop)
    if fingerprint(path) != (expected or FINGERPRINT.read_text().strip()):
        raise BadCases(f"{Path(path).name} is not the file whose fingerprint was committed")
    return cases
