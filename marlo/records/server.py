"""The shop's records as an MCP server: four lookups, and nothing that can change anything.

    python -m marlo.records.server sqlite     Marlo's own database
    python -m marlo.records.server sheets     a folder of spreadsheets

Both offer the same tools with the same answers, so whoever asks cannot tell them apart. A program
starts one of them and talks to it over its input and output; there is nothing to open in a browser.
Accounts (balances and payments) are not here, because the Investigator has no business with them.
"""

import argparse
import os
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import Any

from mcp.server import MCPServer

from . import store
from .lookups import DATABASE, NotFound, Order, Product, RecordsUnavailable, ShopRecords
from .sheets import FOLDER, SheetRecords

MOST_ORDERS = 20
KINDS = ("sqlite", "sheets")


def _product(product: Product) -> dict:
    return {"product_id": product.product_id, "name": product.name, "name_hi": product.name_hi,
            "sold_by": [u.unit for u in product.units]}


def _order(order: Order) -> dict:
    return {"order_id": order.order_id, "date": order.order_date.isoformat(), "items": [
        {"product_id": i.product_id, "name": i.product_name, "quantity": f"{i.quantity.normalize():f}",
         "unit": i.unit} for i in order.items]}


def make_server(look: Callable[[Callable[[Any], dict]], dict]) -> MCPServer:
    """`look` opens the records, passes them to a function and closes them again."""
    server = MCPServer("Shop records", log_level="WARNING")

    def answer(question: Callable[[Any], dict]) -> dict:
        # Both are ordinary answers here, so that the caller can tell a wrong id from a broken shop.
        try:
            return look(question)
        except NotFound as e:
            return {"not_found": str(e)}
        except RecordsUnavailable as e:
            return {"unavailable": str(e)}

    @server.tool()
    def find_product(text: str) -> dict[str, Any]:
        """Products with this name or nickname, in Hindi or English. Does not guess at spelling mistakes."""
        return answer(lambda shop: {"products": [_product(p) for p in sorted(
            shop.find_product(text), key=lambda p: p.product_id)]})

    @server.tool()
    def recent_orders(customer_id: str, product_id: str = "", limit: int = 5) -> dict[str, Any]:
        """A customer's past orders, newest first, each with everything in it. Give a product_id to get
        only orders that contain it. limit is 1 to 20."""
        return answer(lambda shop: {"customer_id": customer_id, "orders": [_order(o) for o in shop.recent_orders(
            customer_id, product_id or None, min(max(limit, 1), MOST_ORDERS))]})

    @server.tool()
    def check_stock(product_id: str) -> dict[str, Any]:
        """How much of a product the shop can still promise."""
        def ask(shop) -> dict:
            stock = shop.check_stock(product_id)
            return {"product_id": product_id, "available": f"{stock.available:f}", "unit": stock.base_unit}
        return answer(ask)

    @server.tool()
    def get_price(product_id: str, unit: str) -> dict[str, Any]:
        """Today's price in rupees for one of this unit. Also tells whether the product is sold by it."""
        return answer(lambda shop: {"product_id": product_id, "unit": unit,
                                    "rupees": f"{shop.get_price(product_id, unit):f}"})
    return server


def sqlite_server(shop_id: str = "kirana", database: store.Where = DATABASE) -> MCPServer:
    def look(question):
        with closing(ShopRecords(shop_id, database)) as shop:  # opened read-only, afresh for every question
            return question(shop)
    return make_server(look)


def sheets_server(shop_id: str = "kirana", folder: Path = FOLDER) -> MCPServer:
    return make_server(lambda question: question(SheetRecords(shop_id, folder)))


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m marlo.records.server", description="The shop's records over MCP.")
    parser.add_argument("kind", choices=KINDS)
    parser.add_argument("--shop", default="kirana")
    parser.add_argument("--where", type=Path, help="the database file, or the folder of spreadsheets")
    o = parser.parse_args()
    make, usual = (sqlite_server, os.environ.get(store.ADDRESS) or DATABASE) if o.kind == "sqlite" else (sheets_server, FOLDER)
    make(o.shop, o.where or usual).run()


if __name__ == "__main__":
    main()
