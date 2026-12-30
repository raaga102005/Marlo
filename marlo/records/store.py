"""Opens a shop's data, in a SQLite file or in PostgreSQL. Everything else in Marlo asks for it here.

A SQLite file is one computer's own. PostgreSQL is for several shops in one database (block 12). There, the shop is
not only a condition in each query: every statement tells the database which shop it is for, and the database's own
rules (marlo/records/postgres.sql) hide and refuse the rows of every other shop, even if a query forgets to ask.

The SQL is the same for both. `Postgres` looks like a sqlite3 connection as far as Marlo uses one.
"""

import os
import re
import sqlite3
import time
from collections import defaultdict, deque
from functools import lru_cache
from pathlib import Path
from threading import Lock
from urllib.parse import urlsplit

try:
    import psycopg
except ImportError:  # a single shop in a SQLite file does not need it
    psycopg = None

VERSION = 6
Errors = (sqlite3.Error, *((psycopg.Error,) if psycopg else ()))
Where = Path | str  # a file, or a postgresql:// address

# What a statement may touch in PostgreSQL. The desk can become the first two, never the third.
SHOP, DOOR, LOADER = "marlo_shop", "marlo_door", "marlo_loader"

IDLE_SECONDS = 60  # a connection unused for longer may have been closed by the other side
MOST_IDLE = 8


def is_postgres(database: Where) -> bool:
    return isinstance(database, str) and database.startswith(("postgresql://", "postgres://"))


def place(database: Where) -> Where:
    return database if is_postgres(database) else Path(database)


def called(database: Where) -> str:
    """For messages. An address holds a password."""
    return "the PostgreSQL database" if is_postgres(database) else str(database)


ADDRESS = "MARLO_DATABASE_FOR_LOOKUPS"  # how a program that Marlo starts is told the address


def argument(database: Where | None) -> list[str]:
    """For the records servers. An address is not among them, because others on the computer can see arguments."""
    return [] if database is None or is_postgres(database) else ["--where", str(Path(database).resolve())]


def env(database: Where | None) -> dict[str, str] | None:
    return {ADDRESS: database} if is_postgres(database) else None


def beside(database: Where, shop_id: str, ending: str) -> Path:
    """Where a shop's own files go: next to the database file. Without such a file, in MARLO_FILES or data/online/."""
    if is_postgres(database):
        folder = Path(os.environ.get("MARLO_FILES") or Path(__file__).resolve().parents[2] / "data" / "online")
        folder.mkdir(parents=True, exist_ok=True)
        return folder / f"{shop_id}-{ending}"
    name = database.stem if shop_id == "kirana" else f"{database.stem}-{shop_id}"
    return database.with_name(f"{name}-{ending}")


def connect(database: Where, shop_id: str | None, write: bool = False, role: str = SHOP, timeout: float = 5):
    """A connection for one shop. Only the door, which knows no shop yet, has none."""
    if is_postgres(database):
        return Postgres(database, shop_id, write, role)
    # mode=ro: SQLite itself refuses any write. In both modes a missing file is an error.
    return sqlite3.connect(f"{Path(database).resolve().as_uri()}?mode={'rw' if write else 'ro'}", uri=True,
                           isolation_level=None, timeout=timeout)


def version(db) -> int:
    if isinstance(db, Postgres):
        return db.execute("SELECT version FROM about").fetchall()[0][0]
    return db.execute("PRAGMA user_version").fetchone()[0]


class Rows(list):
    def fetchall(self) -> list[tuple]:
        return self

    def fetchone(self) -> tuple | None:
        return self[0] if self else None


@lru_cache(maxsize=500)
def _in_postgres(sql: str) -> str:
    """:name and ? the way psycopg writes them. Text in quotes stays as it is."""
    count = iter(range(1_000_000))

    def change(found: re.Match) -> str:
        text = found[0]
        if text[0] == "'":
            return text.replace("%", "%%")
        return "%%" if text == "%" else f"%(p{next(count)})s" if text == "?" else f"%({text[1:]})s"
    return re.sub(r"'[^']*'|::\w+|(?<!:):[a-z_]\w*|\?|%", lambda m: m[0] if m[0].startswith("::") else change(m), sql)


_idle: dict[str, deque] = defaultdict(deque)
_idle_lock = Lock()


def _take(url: str):
    with _idle_lock:
        waiting = _idle[url]
        while waiting:
            connection, since = waiting.pop()
            if time.monotonic() - since < IDLE_SECONDS and not connection.closed:
                return connection
            connection.close()
    # Over the internet, nothing goes to the database unencrypted.
    here = urlsplit(url).hostname in (None, "", "localhost", "127.0.0.1", "::1")
    safe = {} if here or "sslmode=" in url else {"sslmode": "require"}
    return psycopg.connect(url, autocommit=True, connect_timeout=10, prepare_threshold=None,
                           cursor_factory=psycopg.ClientCursor, **safe)


def _give_back(url: str, connection) -> None:
    if connection.closed or connection.info.transaction_status != psycopg.pq.TransactionStatus.IDLE:
        return connection.close()
    with _idle_lock:
        if len(_idle[url]) < MOST_IDLE:
            _idle[url].append((connection, time.monotonic()))
            return None
    return connection.close()


def close_idle() -> None:
    with _idle_lock:
        for connection, _ in (c for waiting in _idle.values() for c in waiting):
            connection.close()
        _idle.clear()


class Postgres:
    """One shop's view of the database.

    The role and the shop are set with SET LOCAL together with every single statement, never for a whole
    connection. So a connection that is used again, here or by a pooler on the way, remembers no shop.
    """

    def __init__(self, url: str, shop_id: str | None, write: bool = False, role: str = SHOP):
        if psycopg is None:
            raise sqlite3.Error('PostgreSQL needs one more package. Run: pip install "psycopg[binary]"')
        self.url, self._shop, self._mine, self._closed = url, shop_id or "", None, False
        self._first = (f"SET LOCAL ROLE {role}; SET LOCAL lock_timeout = '15s'; SET LOCAL search_path = marlo; "
                       f"SET LOCAL transaction_read_only = {'off' if write else 'on'}; "
                       "SELECT set_config('marlo.shop', %(the_shop)s, true); ")

    @property
    def in_transaction(self) -> bool:
        return self._mine is not None

    def execute(self, sql: str, values=()) -> Rows:
        if sql.startswith("BEGIN"):
            return self._begin()
        if sql in ("COMMIT", "ROLLBACK"):
            return self._end(sql)
        values = dict(values) if isinstance(values, dict) else {f"p{n}": v for n, v in enumerate(values)}
        if self._mine:
            return self._ask(self._mine, _in_postgres(sql), values)
        connection = self._connection()
        try:  # sent as one, so it is one transaction
            return self._ask(connection, self._first + _in_postgres(sql), values | {"the_shop": self._shop})
        finally:
            _give_back(self.url, connection)

    @staticmethod
    def _ask(connection, sql: str, values: dict) -> Rows:
        cursor = connection.execute(sql, values)
        while cursor.nextset():
            pass
        return Rows(cursor.fetchall() if cursor.description else ())

    def _begin(self) -> Rows:
        """Like SQLite's BEGIN IMMEDIATE, but only for this shop: its saves run one after the other."""
        self.start("SELECT pg_advisory_xact_lock(hashtextextended(%(the_shop)s, 0))")
        return Rows()

    def _connection(self):
        if self._closed:
            raise psycopg.InterfaceError("this view of the database is closed")
        return _take(self.url)

    def start(self, then: str = "SELECT 1") -> None:
        connection = self._connection()
        try:
            self._ask(connection, "BEGIN; " + self._first + then, {"the_shop": self._shop})
        except BaseException:
            connection.close()
            raise
        self._mine = connection

    def _end(self, how: str) -> Rows:
        connection, self._mine = self._mine, None
        try:
            said = connection.execute(how).statusmessage
        finally:
            _give_back(self.url, connection)
        if said != how:  # PostgreSQL answers ROLLBACK when an earlier statement had failed
            raise psycopg.errors.InFailedSqlTransaction("an earlier step failed")
        return Rows()

    def try_lock(self, name: str) -> bool:
        """Inside a transaction: hold this name until the transaction ends. False if someone else has it."""
        return self.execute("SELECT pg_try_advisory_xact_lock(hashtextextended(:name, 1))",
                            {"name": f"{self._shop}/{name}"})[0][0]

    def close(self) -> None:
        self._closed = True
        if self._mine:
            try:
                self._end("ROLLBACK")
            except psycopg.Error:  # the connection is gone, and with it the transaction
                pass
