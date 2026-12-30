"""The same answers as ShopRecords, straight from a folder of spreadsheets, with no database.

This is the second record system behind marlo/records/server.py. It knows only the four lookups an
agent may use. The spreadsheets do not hold orders approved inside Marlo, so those are missing here.
"""

import csv
from collections import defaultdict
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

from .lookups import (NotFound, Order, OrderItem, Product, RecordsUnavailable, Stock, Unit, _line_paise, _match,
                      _rupees)

FOLDER = Path(__file__).resolve().parents[2] / "data" / "kirana"


class SheetRecords:
    def __init__(self, shop_id: str = "kirana", folder: Path = FOLDER):
        self.shop_id, self.folder = shop_id, Path(folder)

    def _sheet(self, name: str) -> list[dict[str, str]]:
        try:
            with open(self.folder / f"{name}.csv", encoding="utf-8-sig", newline="") as f:
                return [row for row in csv.DictReader(f) if row["shop_id"] == self.shop_id]
        except (OSError, KeyError, ValueError, csv.Error) as e:
            raise RecordsUnavailable(f"{name}.csv cannot be read: {e!r}") from e

    def _products(self) -> dict[str, Product]:
        units = defaultdict(list)
        try:
            for row in self._sheet("product_units"):
                units[row["product_id"]].append(
                    Unit(row["unit"], Decimal(row["size_in_base"]), Decimal(row["price_rupees"])))
            return {row["product_id"]: Product(
                row["product_id"], row["name"], row["name_hi"], row["category"], row["base_unit"],
                tuple(sorted(units[row["product_id"]], key=lambda u: u.size))) for row in self._sheet("products")}
        except (KeyError, InvalidOperation, TypeError) as e:
            raise RecordsUnavailable(f"The product sheets have a wrong row: {e!r}") from e

    def get_product(self, product_id: str) -> Product:
        products = self._products()
        if product_id not in products:
            raise NotFound(f"No product {product_id!r}")
        return products[product_id]

    def find_product(self, text: str) -> list[Product]:
        products = self._products()
        names = [(p.product_id, name) for p in products.values() for name in (p.name, p.name_hi)]
        names += [(row["product_id"], row["nickname"]) for row in self._sheet("product_nicknames")]
        found = set(_match(text, names))
        return [p for id_, p in products.items() if id_ in found]

    def get_price(self, product_id: str, unit: str) -> Decimal:
        product = self.get_product(product_id)
        for u in product.units:
            if u.unit == unit:
                return u.price
        raise NotFound(f"{product.name} is not sold by the {unit}, only by: "
                       f"{', '.join(u.unit for u in product.units)}")

    def _orders(self) -> list[Order]:
        """Every order that was not cancelled, newest first."""
        products, items = self._products(), defaultdict(list)
        try:
            for row in self._sheet("order_items"):
                quantity, price = Decimal(row["quantity"]), Decimal(row["unit_price_rupees"])
                items[row["order_id"]].append(OrderItem(
                    row["product_id"], products[row["product_id"]].name, row["unit"], quantity, price,
                    _rupees(_line_paise(int(quantity * 1000), int(price * 100)))))
            rows = [(date.fromisoformat(row["order_date"]), number, row)
                    for number, row in enumerate(self._sheet("orders")) if row["status"] != "cancelled"]
            return [Order(row["order_id"], row["customer_id"], day, row["status"], tuple(items[row["order_id"]]),
                          sum((i.total for i in items[row["order_id"]]), Decimal(0)))
                    for day, _, row in sorted(rows, key=lambda r: r[:2], reverse=True)]
        except (KeyError, InvalidOperation, TypeError, ValueError) as e:
            raise RecordsUnavailable(f"The order sheets have a wrong row: {e!r}") from e

    def recent_orders(self, customer_id: str, product_id: str | None = None, limit: int = 5) -> list[Order]:
        if limit < 1:
            raise ValueError("limit must be at least 1")
        if customer_id not in {row["customer_id"] for row in self._sheet("customers")}:
            raise NotFound(f"No customer {customer_id!r}")
        if product_id is not None:
            self.get_product(product_id)
        return [o for o in self._orders() if o.customer_id == customer_id
                and (product_id is None or any(i.product_id == product_id for i in o.items))][:limit]

    def check_stock(self, product_id: str) -> Stock:
        product = self.get_product(product_id)
        sizes = {u.unit: u.size for u in product.units}
        try:
            on_hand = next(Decimal(r["stock"]) for r in self._sheet("products") if r["product_id"] == product_id)
        except (KeyError, InvalidOperation) as e:
            raise RecordsUnavailable(f"products.csv has a wrong stock number for {product_id}") from e
        promised = sum((i.quantity * sizes[i.unit] for o in self._orders() if o.status == "approved"
                        for i in o.items if i.product_id == product_id), Decimal(0))
        return Stock(product.base_unit, on_hand, promised, on_hand - promised)
