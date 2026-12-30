"""Turn a folder of CSV files into the shop's SQLite database.

    python -m marlo.records.build

The CSV files are the ones to edit. The shop's records are replaced from them each time,
and nothing is replaced if any row is wrong. Orders in the Order book (block 5) are kept.
"""

import csv
import os
import sqlite3
from contextlib import closing
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

from .lookups import DATABASE, DESK

SHOP_FOLDER = DATABASE.with_name("kirana")
SCHEMA = Path(__file__).with_name("schema.sql")

# Parents before children, so every reference already exists.
TABLES = [
    "shops", "staff", "products", "product_units", "product_nicknames", "unit_names", "substitutes",
    "customers", "customer_nicknames", "orders", "order_items", "payments",
]


class BadData(ValueError):
    """A CSV row that cannot be loaded. The message names the file and row."""


def _scaled(text: str, scale: int) -> int:
    value = Decimal(text) * scale
    if value != value.to_integral_value():
        raise ValueError(f"{text} has too many decimal places")
    return int(value)


# CSV column -> database column and how to convert it. Other columns load as they are.
CONVERT = {
    "stock": ("stock_milli", lambda t: _scaled(t, 1000)),
    "size_in_base": ("size_milli", lambda t: _scaled(t, 1000)),
    "quantity": ("quantity_milli", lambda t: _scaled(t, 1000)),
    "price_rupees": ("price_paise", lambda t: _scaled(t, 100)),
    "unit_price_rupees": ("unit_price_paise", lambda t: _scaled(t, 100)),
    "credit_limit_rupees": ("credit_limit_paise", lambda t: _scaled(t, 100)),
    "amount_rupees": ("amount_paise", lambda t: _scaled(t, 100)),
    "order_date": ("order_date", lambda t: date.fromisoformat(t).isoformat()),
    "paid_on": ("paid_on", lambda t: date.fromisoformat(t).isoformat()),
}


def _load(db: sqlite3.Connection, table: str, path: Path) -> None:
    # utf-8-sig: Excel only shows Hindi correctly when the file has this marker.
    with open(path, encoding="utf-8-sig", newline="") as f:
        for number, row in enumerate(csv.DictReader(f), start=2):
            try:
                values = {}
                for column, text in row.items():
                    name, convert = CONVERT.get(column, (column, str))
                    text = text.strip()
                    values[name] = convert(text) if text else None
                columns = ", ".join(values)
                marks = ", ".join("?" * len(values))
                db.execute(f"INSERT INTO {table} ({columns}) VALUES ({marks})", list(values.values()))
            except (ValueError, InvalidOperation, AttributeError, TypeError, sqlite3.Error) as e:
                raise BadData(f"{path.name} row {number}: {e}") from e


def _check(db: sqlite3.Connection) -> None:
    """Mistakes that the table rules cannot catch."""
    problems = [
        f"{p}: no price for its own base unit ({u}) with size 1"
        for p, u in db.execute(
            "SELECT product_id, base_unit FROM products p WHERE NOT EXISTS (SELECT 1 FROM product_units u "
            "WHERE u.shop_id = p.shop_id AND u.product_id = p.product_id "
            "AND u.unit = p.base_unit AND u.size_milli = 1000)")
    ] + [
        f"{pay}: pays for order {order}, which belongs to another customer"
        for pay, order in db.execute(
            "SELECT payment_id, p.order_id FROM payments p JOIN orders o USING (shop_id, order_id) "
            "WHERE p.customer_id <> o.customer_id")
    ]
    if problems:
        raise BadData("; ".join(problems))


BOOKED = "(shop_id, order_id) IN (SELECT shop_id, order_id FROM {}requests)"  # orders the Order book saved


def _has_book(database: Path) -> bool:
    """Whether this database can hold saved orders. If that is unclear, stop: never overwrite them."""
    if not database.exists():
        return False
    try:
        with closing(sqlite3.connect(database)) as db:
            version = db.execute("PRAGMA user_version").fetchone()[0]
    except sqlite3.Error as e:
        raise BadData(f"{database} cannot be read, and may hold saved orders. Move it away first: {e}") from e
    if version not in (0, 1, 2, 3, 4, 5):
        raise BadData(f"{database} was made by a newer Marlo")
    return version > 0


def _copy_booked(draft: sqlite3.Connection, database: Path) -> None:
    """Put the saved orders beside the new records, to prove that they still fit."""
    draft.commit()
    draft.execute("ATTACH ? AS live", [str(database)])
    for table in ("orders", "order_items"):
        try:
            draft.execute(f"INSERT INTO main.{table} SELECT * FROM live.{table} WHERE {BOOKED.format('live.')}")
        except sqlite3.IntegrityError as e:
            raise BadData("A saved order needs a customer, product or unit that is no longer in the CSV files. "
                          f"Put it back: {e}") from e
    draft.commit()
    draft.execute("DETACH live")


def _upgrade(database: Path) -> None:
    """Bring an older order book up to today's tables. Every row is kept."""
    with closing(sqlite3.connect(database, isolation_level=None)) as db, closing(sqlite3.connect(":memory:")) as new:
        new.executescript(SCHEMA.read_text(encoding="utf-8"))
        tables = dict(new.execute("SELECT name, sql FROM sqlite_master WHERE sql IS NOT NULL"))
        db.execute("PRAGMA foreign_keys = OFF")  # or dropping `orders` would empty the tables that refer to it
        try:
            db.execute("BEGIN IMMEDIATE")
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version == 1:
                for table in ("staff", "deliveries"):
                    db.execute(tables[table])
                for table in ("orders", "invoices"):  # SQLite cannot change a CHECK in place
                    db.execute(tables[table].replace(f"CREATE TABLE {table}", f"CREATE TABLE {table}_new", 1))
                    db.execute(f"INSERT INTO {table}_new SELECT * FROM {table} ORDER BY rowid")
                    db.execute(f"DROP TABLE {table}")
                    db.execute(f"ALTER TABLE {table}_new RENAME TO {table}")
                if db.execute("PRAGMA foreign_key_check").fetchone():
                    raise sqlite3.IntegrityError("the saved orders do not fit together")
            if version < 3:
                for name in ("trust_events", "trust_events_never_change", "trust_events_never_go", "practice_reports"):
                    db.execute(tables[name])
            if version < 4:
                for column in ("media", "heard", "source"):
                    db.execute(f"ALTER TABLE requests ADD COLUMN {column} TEXT")
                for name in ("requests_source", "inbox"):
                    db.execute(tables[name])
            if version < 5:
                for name in ("payment_events", "payment_events_never_change", "payment_events_never_go"):
                    db.execute(tables[name])
                db.execute("PRAGMA user_version = 5")
            db.execute("COMMIT")
        except sqlite3.Error as e:
            if db.in_transaction:
                db.execute("ROLLBACK")
            raise BadData(f"The order book was not upgraded, and nothing changed: {e}") from e


def _swap(draft: Path, database: Path) -> None:
    """Replace the shop's records inside the live database, all at once, and leave the Order book alone."""
    with closing(sqlite3.connect(database, isolation_level=None)) as db:
        db.execute("PRAGMA foreign_keys = ON")
        db.execute("ATTACH ? AS new", [str(draft)])
        try:
            db.execute("BEGIN IMMEDIATE")
            db.execute("PRAGMA defer_foreign_keys = ON")
            # A product with a new count: the count already includes what was delivered.
            db.execute("DELETE FROM main.deliveries WHERE NOT EXISTS (SELECT 1 FROM new.products n "
                       "JOIN main.products m USING (shop_id, product_id) WHERE n.stock_milli = m.stock_milli "
                       "AND n.shop_id = deliveries.shop_id AND n.product_id = deliveries.product_id)")
            for table in TABLES:
                own = f"WHERE NOT {BOOKED.format('main.')}" if table in ("orders", "order_items") else ""
                if table == "payments":  # those recorded on the desk stay, and are not counted again from the CSV
                    db.execute(f"DELETE FROM main.payments WHERE payment_id NOT LIKE '{DESK}%'")
                    own = ("n WHERE NOT EXISTS (SELECT 1 FROM main.payments m WHERE (m.shop_id, m.customer_id, m.paid_on, "
                           "m.amount_paise) = (n.shop_id, n.customer_id, n.paid_on, n.amount_paise))")
                else:
                    db.execute(f"DELETE FROM main.{table} {own}")
                db.execute(f"INSERT INTO main.{table} SELECT * FROM new.{table} {own} ORDER BY rowid")
            # Saved orders are newer than the CSV's, and lookups use row order within a day.
            db.execute(f"UPDATE main.orders SET rowid = rowid + (SELECT max(rowid) FROM main.orders) "
                       f"WHERE {BOOKED.format('main.')}")
            db.execute("COMMIT")
        except sqlite3.Error as e:
            if db.in_transaction:
                db.execute("ROLLBACK")
            raise BadData(f"The shop was not rebuilt, and nothing changed: {e}") from e


def build(folder: Path = SHOP_FOLDER, database: Path = DATABASE) -> Path:
    folder, database = Path(folder), Path(database)
    keep = _has_book(database)
    draft = database.with_suffix(".draft")
    draft.unlink(missing_ok=True)
    try:
        with closing(sqlite3.connect(draft)) as db:
            db.execute("PRAGMA foreign_keys = ON")
            db.executescript(SCHEMA.read_text(encoding="utf-8"))
            for table in TABLES:
                if keep and table == "orders":
                    _copy_booked(db, database)
                _load(db, table, folder / f"{table}.csv")
            _check(db)
            db.commit()
        if keep:
            _upgrade(database)
            _swap(draft, database)
        else:
            os.replace(draft, database)
    finally:
        draft.unlink(missing_ok=True)
    return database


def ensure(database: Path = DATABASE) -> None:
    """Build the shop on first use, and bring an older one up to date. Else leave it alone."""
    if database.exists():
        with closing(sqlite3.connect(database)) as db:
            if db.execute("PRAGMA user_version").fetchone()[0] >= 5:
                return
    build(database=database)


if __name__ == "__main__":
    print(f"Built {build()}")
