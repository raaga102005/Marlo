"""One test for each fact the later blocks will ask for, and for what must never happen."""

import csv
from datetime import date
from decimal import Decimal

import pytest

from marlo.records import store
from marlo.records.build import SHOP_FOLDER, TABLES, BadData, build
from marlo.records.lookups import NotFound, RecordsUnavailable, ShopRecords


def ids(found):
    return {getattr(x, "product_id", None) or x.customer_id for x in found}


def rows(name):
    with open(SHOP_FOLDER / f"{name}.csv", encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


# Finding products, units and customers

@pytest.mark.parametrize("text, expected", [
    ("cheeni", {"sugar"}),
    ("CHEENI!", {"sugar"}),
    ("चीनी", {"sugar"}),
    ("arhar dal", {"dal-toor"}),
    ("Parle-G 5 wala", {"parle-g-5"}),
    # Ambiguous names return every candidate, so nobody guesses silently.
    ("parle g", {"parle-g-5", "parle-g-10"}),
    ("chana", {"chana-kabuli", "chana-kala", "dal-chana"}),
    ("atta", {"atta-loose", "atta-aashirvaad-5", "atta-aashirvaad-10"}),
    ("desi ghee", {"ghee-amul-1l", "ghee-gowardhan-1l"}),
    ("ghee", {"ghee-amul-1l", "ghee-gowardhan-1l", "vanaspati-1l"}),
    ("surf", {"surf-excel-1kg", "wheel-1kg"}),
    ("washing machine", set()),
    ("", set()),
    ("!!", set()),
])
def test_find_product(shop, text, expected):
    assert ids(shop.find_product(text)) == expected


def test_every_name_and_nickname_finds_its_product(shop):
    for row in rows("products"):
        assert row["product_id"] in ids(shop.find_product(row["name"]))
        assert row["product_id"] in ids(shop.find_product(row["name_hi"]))
    for row in rows("product_nicknames"):
        assert row["product_id"] in ids(shop.find_product(row["nickname"])), row["nickname"]


@pytest.mark.parametrize("text, unit", [
    ("bori", "bori"), ("Boriyan", "bori"), ("बोरी", "bori"), ("kilo", "kg"), ("carton", "peti"), ("truck", None),
])
def test_find_unit(shop, text, unit):
    assert shop.find_unit(text) == unit


@pytest.mark.parametrize("text, expected", [
    ("Khan Kirana", {"khan-kirana"}),
    ("imran bhai", {"khan-kirana"}),
    ("sharma ji", {"sharma-kirana", "sharma-sweets"}),
    ("+91 00000 00005", {"khan-kirana"}),
    ("0000000005", {"khan-kirana"}),
    ("99999 99999", set()),
    ("nobody", set()),
])
def test_find_customer(shop, text, expected):
    assert ids(shop.find_customer(text)) == expected


# Prices, stock and substitutes

def test_price_depends_on_the_unit(shop):
    assert shop.get_price("sugar", "kg") == 45
    assert shop.get_price("sugar", "bori") == 2150
    assert shop.get_price("parle-g-5", "packet") == Decimal("4.40")


def test_a_bori_is_counted_in_each_products_own_base_unit(shop):
    size = {id_: {u.unit: u.size for u in shop.get_product(id_).units}["bori"] for id_ in ("sugar", "salt-tata")}
    assert size == {"sugar": 50, "salt-tata": 50}
    assert shop.get_product("sugar").base_unit == "kg"
    assert shop.get_product("salt-tata").base_unit == "packet"


def test_unit_the_product_is_not_sold_in(shop):
    with pytest.raises(NotFound, match="only by: kg, bori, quintal"):
        shop.get_price("sugar", "peti")


def test_approved_orders_hold_stock(shop):
    stock = shop.check_stock("besan")  # 75 kg, with 2 katta of 25 kg promised
    assert (stock.on_hand, stock.promised, stock.available) == (75, 50, 25)
    assert stock.base_unit == "kg"


def test_delivered_orders_do_not_hold_stock(shop):
    assert shop.recent_orders("sharma-kirana", "sugar")
    assert shop.check_stock("sugar").promised == 0


def test_out_of_stock_product_has_a_substitute_in_stock(shop):
    assert shop.check_stock("ghee-amul-1l").available == 0
    first = shop.get_substitutes("ghee-amul-1l")[0]
    assert first.product_id == "ghee-gowardhan-1l"
    assert shop.check_stock(first.product_id).available > 0


def test_substitutes_come_in_the_shops_order(shop):
    assert [p.product_id for p in shop.get_substitutes("tea-red-label-500")] == ["tea-tata-gold-500", "tea-loose"]
    assert shop.get_substitutes("sugar") == []


# Past orders, credit and payments

def test_recent_orders_are_newest_first_and_limited(shop):
    orders = shop.recent_orders("khan-kirana", limit=3)
    assert len(orders) == 3
    assert [o.order_date for o in orders] == sorted((o.order_date for o in orders), reverse=True)
    assert orders[0].order_date == max(
        date.fromisoformat(r["order_date"]) for r in rows("orders") if r["customer_id"] == "khan-kirana")


def test_recent_orders_for_one_product(shop):
    orders = shop.recent_orders("khan-kirana", "haldi", limit=50)
    assert orders and all("haldi" in {i.product_id for i in o.items} for o in orders)
    assert len(orders) < len(shop.recent_orders("khan-kirana", limit=50))


def test_past_orders_keep_the_old_price(shop):
    items = [i for o in shop.recent_orders("sharma-sweets", "sugar", limit=50) for i in o.items
             if (i.product_id, i.unit) == ("sugar", "bori")]
    assert {i.unit_price for i in items} == {2050, 2150}
    assert all(i.total == i.quantity * i.unit_price for i in items)


def test_new_customer_has_no_orders_and_owes_nothing(shop):
    assert shop.recent_orders("new-morning") == []
    balance = shop.get_balance("new-morning")
    assert (balance.owed, balance.promised, balance.available) == (0, 0, 20000)


def test_every_balance_matches_the_csv_files(shop):
    """Add up the CSV files a second way and compare every customer."""
    orders = {r["order_id"]: r for r in rows("orders")}
    owed, promised = {}, {}
    for r in rows("order_items"):
        order = orders[r["order_id"]]
        side = owed if order["status"] == "delivered" else promised
        side[order["customer_id"]] = side.get(order["customer_id"], 0) + Decimal(r["quantity"]) * Decimal(r["unit_price_rupees"])
    for r in rows("payments"):
        owed[r["customer_id"]] -= Decimal(r["amount_rupees"])
    for customer in shop.list_customers():
        b, id_ = shop.get_balance(customer.customer_id), customer.customer_id
        assert (b.owed, b.promised) == (owed.get(id_, 0), promised.get(id_, 0)), id_
        assert b.available == customer.credit_limit - b.owed - b.promised


def test_approved_orders_use_up_credit(shop):
    b = shop.get_balance("jain-namkeen")
    assert b.promised > 0
    assert b.available == b.credit_limit - b.owed - b.promised


def test_shop_has_a_customer_over_the_limit(shop):
    assert shop.get_balance("balaji-mart").available < 0


def test_payment_history(shop):
    history = shop.payment_history("verma-provision")
    bill = history.bills[-1]
    assert (bill.due_date - bill.order_date).days == shop.get_customer("verma-provision").credit_days
    assert bill.paid == bill.amount  # paid in two parts
    assert len([p for p in history.payments if p.order_id == bill.order_id]) == 2
    assert any(b.paid < b.amount for b in history.bills)


def test_payment_on_account_lowers_the_balance(shop):
    history = shop.payment_history("patel-traders")
    on_account = sum(p.amount for p in history.payments if p.order_id is None)
    assert on_account == 10000
    assert shop.get_balance("patel-traders").owed == sum(b.amount - b.paid for b in history.bills) - on_account


# What must never happen


@pytest.mark.parametrize("ask", [
    lambda s: s.get_product("nope"),
    lambda s: s.get_price("nope", "kg"),
    lambda s: s.check_stock("nope"),
    lambda s: s.get_substitutes("nope"),
    lambda s: s.get_customer("nope"),
    lambda s: s.get_balance("nope"),
    lambda s: s.recent_orders("nope"),
    lambda s: s.recent_orders("khan-kirana", "nope"),
    lambda s: s.payment_history("nope"),
])
def test_unknown_ids_raise_instead_of_returning_a_guess(shop, ask):
    with pytest.raises(NotFound):
        ask(shop)


def test_a_list_says_the_same_as_asking_one_by_one(shop):
    assert shop.list_products() == [shop.get_product(p.product_id) for p in shop.list_products()]
    assert shop.list_customers() == [shop.get_customer(c.customer_id) for c in shop.list_customers()]


def test_records_cannot_be_written(shop):
    with pytest.raises(store.Errors, match="read-?only"):
        shop._db.execute("UPDATE products SET stock_milli = 0")


def test_missing_records_stop_instead_of_looking_empty(tmp_path):
    with pytest.raises(RecordsUnavailable):
        ShopRecords("kirana", tmp_path / "missing.db")


def test_damaged_records_stop(tmp_path):
    bad = tmp_path / "bad.db"
    bad.write_text("this is not a database, " * 100)
    with pytest.raises(RecordsUnavailable):
        ShopRecords("kirana", bad)


@pytest.mark.sqlite_file
def test_every_table_has_a_shop_and_shops_stay_apart(folder, tmp_path):
    # A second shop with the same ids as the first, but its own prices.
    for table in TABLES:
        path = folder / f"{table}.csv"
        text = path.read_text(encoding="utf-8-sig")
        assert text.startswith("shop_id,")
        head, *lines = text.splitlines()
        lines += [line.replace("kirana,", "other,", 1) for line in lines]
        if table == "product_units":
            lines = [line.replace("other,sugar,kg,1,45", "other,sugar,kg,1,99") for line in lines]
        path.write_text("\n".join([head, *lines]), encoding="utf-8-sig")
    database = build(folder, tmp_path / "two.db")
    with ShopRecords("kirana", database) as one, ShopRecords("other", database) as two:
        assert (one.get_price("sugar", "kg"), two.get_price("sugar", "kg")) == (45, 99)
        assert len(one.find_product("cheeni")) == len(two.find_product("cheeni")) == 1
        assert one.check_stock("besan") == two.check_stock("besan")  # not doubled
        for customer in one.list_customers():
            id_ = customer.customer_id
            assert one.get_balance(id_) == two.get_balance(id_)
            assert one.recent_orders(id_, limit=99) == two.recent_orders(id_, limit=99)
    with pytest.raises(NotFound):
        ShopRecords("third", database)


@pytest.mark.sqlite_file
@pytest.mark.parametrize("table, row, message", [
    ("products", "kirana,x,X,X,Rice,kg,lots", "products.csv row 44"),
    ("product_units", "kirana,sugar,tin,1,0", "product_units.csv"),
    ("product_nicknames", "kirana,no-such-product,x", "FOREIGN KEY"),
    ("order_items", "kirana,LT-1001,9,sugar,peti,1,45", "FOREIGN KEY"),
    ("payments", "kirana,PAY-1,2026-12-01,new-morning,LT-1001,5,cash", "belongs to another customer"),
])
def test_bad_rows_are_refused_and_the_old_database_stays(folder, tmp_path, table, row, message):
    database = build(folder, tmp_path / "shop.db")
    before = database.read_bytes()
    with open(folder / f"{table}.csv", "a", encoding="utf-8") as f:
        f.write(row + "\n")
    with pytest.raises(BadData, match=message):
        build(folder, database)
    assert database.read_bytes() == before
