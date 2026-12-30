"""Try the shop records: python look_up.py cheeni   or   python look_up.py "sharma ji" """

import sys

from marlo import settings
from marlo.records import RecordsUnavailable, ShopRecords


def show(shop: ShopRecords, text: str) -> None:
    products, customers = shop.find_product(text), shop.find_customer(text)
    unit = shop.find_unit(text)
    if unit:
        print(f"UNIT      {unit}")
    for p in products:
        stock = shop.check_stock(p.product_id)
        prices = ", ".join(
            f"₹{u.price:,.2f} per {u.unit}" + ("" if u.size == 1 else f" of {u.size:f} {p.base_unit}")
            for u in p.units)
        print(f"PRODUCT   {p.name} / {p.name_hi}\n          {prices}")
        print(f"          {stock.available:f} {stock.base_unit} available "
              f"({stock.on_hand:f} in the shop, {stock.promised:f} promised)")
        if stock.available <= 0:
            allowed = ", ".join(s.name for s in shop.get_substitutes(p.product_id)) or "none"
            print(f"          Out of stock. Allowed substitutes: {allowed}")
    for c in customers:
        b = shop.get_balance(c.customer_id)
        print(f"CUSTOMER  {c.name} ({c.contact}, {c.area})")
        print(f"          Owes ₹{b.owed:,.2f}, promised ₹{b.promised:,.2f}, limit ₹{b.credit_limit:,.2f}: "
              + (f"₹{b.available:,.2f} credit left" if b.available >= 0 else f"OVER by ₹{-b.available:,.2f}"))
        for o in shop.recent_orders(c.customer_id, limit=3):
            items = ", ".join(f"{i.quantity:f} {i.unit} {i.product_name}" for i in o.items)
            print(f"          {o.order_date} {o.order_id} ₹{o.total:,.2f}: {items}")
    if not (unit or products or customers):
        print("Nothing in the shop's records has that name.")


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")  # Hindi on older Windows consoles
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    try:
        settings.load()
        with ShopRecords(settings.shop(), settings.database()) as records:
            show(records, " ".join(sys.argv[1:]))
    except RecordsUnavailable as e:
        sys.exit(str(e))
