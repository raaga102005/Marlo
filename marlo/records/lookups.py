"""Read-only answers about one shop.

    with ShopRecords() as shop:
        shop.find_product("cheeni")
        shop.get_price("sugar", "bori")

Prices and amounts are Decimal rupees; quantities are Decimal.
"""

import re
import unicodedata
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from . import store

DATABASE = Path(__file__).resolve().parents[2] / "data" / "shop.db"

DESK = "DESK-"  # payment numbers that start so were recorded on the desk, not in payments.csv


class NotFound(LookupError):
    """The shop has no such product, customer or unit."""


class RecordsUnavailable(RuntimeError):
    """The records could not be read. Stop: never assume stock, price or credit."""


@dataclass(frozen=True)
class Unit:
    unit: str
    size: Decimal   # how many base units it holds
    price: Decimal  # rupees for one


@dataclass(frozen=True)
class Product:
    product_id: str
    name: str
    name_hi: str
    category: str
    base_unit: str
    units: tuple[Unit, ...]


@dataclass(frozen=True)
class Stock:
    base_unit: str
    on_hand: Decimal    # last count, less what was delivered since; below zero when the count is wrong
    promised: Decimal   # in approved orders that have not been delivered
    available: Decimal  # on_hand - promised


@dataclass(frozen=True)
class Customer:
    customer_id: str
    name: str
    contact: str
    phone: str
    area: str
    credit_limit: Decimal
    credit_days: int


@dataclass(frozen=True)
class Person:
    """Someone in the shop who may decide on orders."""
    name: str
    role: str


@dataclass(frozen=True)
class Balance:
    credit_limit: Decimal
    owed: Decimal       # delivered orders minus payments
    promised: Decimal   # approved orders that have not been delivered
    available: Decimal  # credit_limit - owed - promised; below zero means over the limit


@dataclass(frozen=True)
class OrderItem:
    product_id: str
    product_name: str
    unit: str
    quantity: Decimal
    unit_price: Decimal  # the price on that day, not today's
    total: Decimal


@dataclass(frozen=True)
class Order:
    order_id: str
    customer_id: str
    order_date: date
    status: str
    items: tuple[OrderItem, ...]
    total: Decimal


@dataclass(frozen=True)
class Payment:
    payment_id: str
    paid_on: date
    order_id: str | None  # None when paid on account
    amount: Decimal
    method: str


@dataclass(frozen=True)
class Bill:
    order_id: str
    order_date: date
    due_date: date
    amount: Decimal
    paid: Decimal  # payments made against this order; excludes on-account payments


@dataclass(frozen=True)
class PaymentHistory:
    bills: tuple[Bill, ...]        # newest first
    payments: tuple[Payment, ...]  # newest first


def _rupees(paise: int) -> Decimal:
    return Decimal(paise) / 100


def _quantity(milli: int) -> Decimal:
    return Decimal(milli) / 1000


def _line_paise(quantity_milli: int, price_paise: int) -> int:
    return int((Decimal(quantity_milli * price_paise) / 1000).quantize(Decimal(1), ROUND_HALF_UP))


def _words(text: str) -> tuple[str, ...]:
    """Lower-case words without punctuation. Keeps Hindi vowel signs, which \\w drops."""
    text = unicodedata.normalize("NFKC", text).casefold()
    return tuple("".join(c if unicodedata.category(c)[0] in "LMN" else " " for c in text).split())


def _match(text: str, names: list[tuple[str, str]]) -> list[str]:
    """Ids whose name is exactly `text`; if none, ids with a name containing all its words."""
    wanted = _words(text)
    if not wanted:
        return []
    split = [(id_, _words(name)) for id_, name in names]
    found = [id_ for id_, words in split if words == wanted]
    if not found:
        found = [id_ for id_, words in split if set(wanted) <= set(words)]
    return list(dict.fromkeys(found))


def _customer(row: tuple) -> Customer:
    *who, limit, days = row
    return Customer(*who, credit_limit=_rupees(limit), credit_days=days)


def _pairs(names: dict[str, tuple[str, ...]]) -> list[tuple[str, str]]:
    return [(id_, name) for id_, known_as in names.items() for name in known_as]


class ShopRecords:
    def __init__(self, shop_id: str = "kirana", database: store.Where = DATABASE):
        self.shop_id = shop_id
        try:
            self._db = store.connect(database, shop_id)  # read-only: the database itself refuses any write
        except store.Errors as e:
            raise RecordsUnavailable(f"Cannot open {store.called(database)}. Run: python -m marlo.records.build") from e
        try:
            if not self._rows("SELECT 1 FROM shops WHERE shop_id = :shop"):
                raise NotFound(f"No shop {shop_id!r}")
        except Exception:
            self.close()
            raise

    def close(self) -> None:
        self._db.close()

    def __enter__(self) -> "ShopRecords":
        return self

    def __exit__(self, *_) -> None:
        self.close()

    def _rows(self, sql: str, **values) -> list[tuple]:
        try:
            return self._db.execute(sql, {"shop": self.shop_id, **values}).fetchall()
        except store.Errors as e:
            raise RecordsUnavailable(str(e)) from e

    def _names(self, sql: str) -> dict[str, tuple[str, ...]]:
        names: dict[str, tuple[str, ...]] = {}
        for id_, name in self._rows(sql):
            names[id_] = (*names.get(id_, ()), name)
        return names

    # Products

    def list_products(self) -> list[Product]:
        units: dict[str, list[Unit]] = {}
        for id_, unit, size, price in self._rows("SELECT product_id, unit, size_milli, price_paise FROM product_units "
                                                 "WHERE shop_id = :shop ORDER BY size_milli"):
            units.setdefault(id_, []).append(Unit(unit, _quantity(size), _rupees(price)))
        return [Product(*row, units=tuple(units.get(row[0], ()))) for row in self._rows(
            "SELECT product_id, name, name_hi, category, base_unit FROM products WHERE shop_id = :shop ORDER BY rowid")]

    def get_product(self, product_id: str) -> Product:
        rows = self._rows(
            "SELECT product_id, name, name_hi, category, base_unit FROM products "
            "WHERE shop_id = :shop AND product_id = :id", id=product_id)
        if not rows:
            raise NotFound(f"No product {product_id!r}")
        units = self._rows(
            "SELECT unit, size_milli, price_paise FROM product_units "
            "WHERE shop_id = :shop AND product_id = :id ORDER BY size_milli", id=product_id)
        return Product(*rows[0], units=tuple(Unit(u, _quantity(s), _rupees(p)) for u, s, p in units))

    def product_names(self) -> dict[str, tuple[str, ...]]:
        """Every name and nickname of each product, for the Checker's spelling match."""
        return self._names(
            "SELECT product_id, name FROM products WHERE shop_id = :shop "
            "UNION ALL SELECT product_id, name_hi FROM products WHERE shop_id = :shop "
            "UNION ALL SELECT product_id, nickname FROM product_nicknames WHERE shop_id = :shop")

    def find_product(self, text: str) -> list[Product]:
        """Products known by this name: none, one, or several when the name is ambiguous.

        Knows names and nicknames only. It does not guess at spelling mistakes.
        """
        return [self.get_product(id_) for id_ in _match(text, _pairs(self.product_names()))]

    def find_unit(self, text: str) -> str | None:
        """The shop's word for a unit: 'boriyan' and 'sack' are both 'bori'."""
        wanted = _words(text)
        for unit, name in self._rows("SELECT unit, name FROM unit_names WHERE shop_id = :shop"):
            if _words(name) == wanted:
                return unit
        return None

    def get_price(self, product_id: str, unit: str) -> Decimal:
        """Today's price in rupees for one of this unit."""
        product = self.get_product(product_id)
        for u in product.units:
            if u.unit == unit:
                return u.price
        sold_in = ", ".join(u.unit for u in product.units)
        raise NotFound(f"{product.name} is not sold by the {unit}, only by: {sold_in}")

    def check_stock(self, product_id: str) -> Stock:
        """Stock in base units. Approved orders are already taken off `available`."""
        rows = self._rows(
            "SELECT base_unit, stock_milli FROM products WHERE shop_id = :shop AND product_id = :id",
            id=product_id)
        if not rows:
            raise NotFound(f"No product {product_id!r}")
        base_unit, stock = rows[0]
        [(gone,)] = self._rows("SELECT coalesce(sum(quantity_milli), 0) FROM deliveries "
                               "WHERE shop_id = :shop AND product_id = :id", id=product_id)
        stock -= gone
        promised = sum((_quantity(q) * _quantity(size) for q, size in self._rows(
            "SELECT i.quantity_milli, u.size_milli FROM order_items i "
            "JOIN orders o USING (shop_id, order_id) "
            "JOIN product_units u USING (shop_id, product_id, unit) "
            "WHERE i.shop_id = :shop AND i.product_id = :id AND o.status = 'approved'",
            id=product_id)), Decimal(0))
        return Stock(base_unit, _quantity(stock), promised, _quantity(stock) - promised)

    def get_substitutes(self, product_id: str) -> list[Product]:
        """Replacements the shop allows, its first choice first. Does not check their stock."""
        self.get_product(product_id)
        return [self.get_product(id_) for (id_,) in self._rows(
            "SELECT substitute_id FROM substitutes WHERE shop_id = :shop AND product_id = :id "
            "ORDER BY rank", id=product_id)]

    # People

    def name(self) -> str:
        return self._rows("SELECT name FROM shops WHERE shop_id = :shop")[0][0]

    def list_staff(self) -> list[Person]:
        return [Person(*row) for row in self._rows(
            "SELECT name, role FROM staff WHERE shop_id = :shop ORDER BY rowid")]

    # Customers

    def list_customers(self) -> list[Customer]:
        return [_customer(row) for row in self._rows(
            "SELECT customer_id, name, contact, phone, area, credit_limit_paise, credit_days "
            "FROM customers WHERE shop_id = :shop ORDER BY rowid")]

    def get_customer(self, customer_id: str) -> Customer:
        rows = self._rows(
            "SELECT customer_id, name, contact, phone, area, credit_limit_paise, credit_days "
            "FROM customers WHERE shop_id = :shop AND customer_id = :id", id=customer_id)
        if not rows:
            raise NotFound(f"No customer {customer_id!r}")
        return _customer(rows[0])

    def customer_names(self) -> dict[str, tuple[str, ...]]:
        """Every name and nickname of each customer, and the person behind it."""
        return self._names(
            "SELECT customer_id, name FROM customers WHERE shop_id = :shop "
            "UNION ALL SELECT customer_id, contact FROM customers WHERE shop_id = :shop "
            "UNION ALL SELECT customer_id, nickname FROM customer_nicknames WHERE shop_id = :shop")

    def find_customer(self, text: str) -> list[Customer]:
        """Customers with this phone number, name or nickname; several when it is ambiguous."""
        if re.fullmatch(r"[\d\s+()-]{10,}", text.strip()):
            last_ten = re.sub(r"\D", "", text)[-10:]
            return [c for c in self.list_customers() if re.sub(r"\D", "", c.phone)[-10:] == last_ten]
        return [self.get_customer(id_) for id_ in _match(text, _pairs(self.customer_names()))]

    # Past orders and accounts

    def _orders(self, customer_id: str) -> list[Order]:
        """All of a customer's orders, newest first, without cancelled ones."""
        self.get_customer(customer_id)
        items: dict[str, list[OrderItem]] = {}
        for order_id, product_id, name, unit, quantity, price in self._rows(
                "SELECT i.order_id, i.product_id, p.name, i.unit, i.quantity_milli, i.unit_price_paise "
                "FROM order_items i JOIN orders o USING (shop_id, order_id) "
                "JOIN products p USING (shop_id, product_id) "
                "WHERE i.shop_id = :shop AND o.customer_id = :id ORDER BY i.line", id=customer_id):
            items.setdefault(order_id, []).append(OrderItem(
                product_id, name, unit, _quantity(quantity), _rupees(price),
                _rupees(_line_paise(quantity, price))))
        return [
            Order(order_id, customer_id, date.fromisoformat(day), status, tuple(items.get(order_id, ())),
                  sum((i.total for i in items.get(order_id, ())), Decimal(0)))
            for order_id, day, status in self._rows(
                "SELECT order_id, order_date, status FROM orders WHERE shop_id = :shop "
                "AND customer_id = :id AND status <> 'cancelled' "
                "ORDER BY order_date DESC, rowid DESC", id=customer_id)]

    def recent_orders(self, customer_id: str, product_id: str | None = None, limit: int = 5) -> list[Order]:
        """Newest orders first, whole, optionally only those containing a product.

        An empty list means a new customer (or one who never bought that product).
        """
        if limit < 1:
            raise ValueError("limit must be at least 1")
        orders = self._orders(customer_id)
        if product_id is not None:
            self.get_product(product_id)
            orders = [o for o in orders if any(i.product_id == product_id for i in o.items)]
        return orders[:limit]

    def get_balance(self, customer_id: str) -> Balance:
        """What the customer owes and how much credit is left."""
        limit = self.get_customer(customer_id).credit_limit
        orders = self._orders(customer_id)
        paid = sum((p.amount for p in self._payments(customer_id)), Decimal(0))
        owed = sum((o.total for o in orders if o.status == "delivered"), Decimal(0)) - paid
        promised = sum((o.total for o in orders if o.status == "approved"), Decimal(0))
        return Balance(limit, owed, promised, limit - owed - promised)

    def _payments(self, customer_id: str) -> list[Payment]:
        return [Payment(id_, date.fromisoformat(day), order_id, _rupees(amount), method)
                for id_, day, order_id, amount, method in self._rows(
                    "SELECT payment_id, paid_on, order_id, amount_paise, method FROM payments "
                    "WHERE shop_id = :shop AND customer_id = :id "
                    "ORDER BY paid_on DESC, rowid DESC", id=customer_id)]

    def payment_history(self, customer_id: str) -> PaymentHistory:
        """Every delivered order with its due date and what was paid, and every payment."""
        days = timedelta(self.get_customer(customer_id).credit_days)
        payments = self._payments(customer_id)
        bills = [
            Bill(o.order_id, o.order_date, o.order_date + days, o.total,
                 sum((p.amount for p in payments if p.order_id == o.order_id), Decimal(0)))
            for o in self._orders(customer_id) if o.status == "delivered"]
        return PaymentHistory(tuple(bills), tuple(payments))
