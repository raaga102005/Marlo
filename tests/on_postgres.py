"""Runs tests against PostgreSQL instead of a SQLite file (block 12).

    MARLO_TEST_POSTGRES=postgresql://admin@localhost:5432/postgres python -m pytest

Without that variable, tests that need PostgreSQL are skipped. The admin must be allowed to create databases and roles.
Use a PostgreSQL of your own for this, never one that holds anything: it makes and drops databases.
"""

import atexit
import os
import secrets
import sqlite3
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

ADMIN = os.environ.get("MARLO_TEST_POSTGRES", "")
_made: list[str] = []
_databases: dict[str, str] = {}  # what a test calls it -> the administrator's address
_template: list[str] = []
needed: list = []  # the real Logins.needed


def _in(name: str, user: str | None = None) -> str:
    parts = urlsplit(ADMIN)
    host = parts.netloc.rpartition("@")[2]
    return urlunsplit(parts._replace(path=f"/{name}", netloc=f"{user}@{host}" if user else parts.netloc))


def _do(command: str) -> None:
    import psycopg
    with psycopg.connect(ADMIN, autocommit=True) as db:
        db.execute(command)


def _drop() -> None:
    from marlo.records import store
    store.close_idle()
    for name in _made:
        _do(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")


def new_database() -> str:
    """An empty one with Marlo's tables. Returns the administrator's address."""
    import psycopg

    from marlo.records import postgres, store
    if not _template:
        atexit.register(_drop)
        name = f"marlo_test_{secrets.token_hex(6)}"
        _do(f"CREATE DATABASE {name} ENCODING 'UTF8' TEMPLATE template0")
        _made.append(name)
        for attempt in range(10):
            try:
                postgres.set_up(_in(name))
                break
            except (psycopg.errors.UniqueViolation, psycopg.errors.DuplicateObject, psycopg.errors.InternalError):
                if attempt == 9:  # else another test process made the same roles at that moment
                    raise
        store.close_idle()
        _template.append(name)
    name = f"marlo_test_{secrets.token_hex(6)}"
    _do(f"CREATE DATABASE {name} TEMPLATE {_template[0]}")
    _made.append(name)
    return _in(name)


def for_marlo(admin_url: str) -> str:
    return _in(urlsplit(admin_url).path[1:], "marlo_app")


def admin_of(url: str) -> str:
    return _databases[url]


def copy(database: str, name) -> str:
    """Stands in for copying the file."""
    from marlo.records import store
    store.close_idle()
    admin = _in(f"marlo_test_{secrets.token_hex(6)}")
    _do(f"CREATE DATABASE {urlsplit(admin).path[1:]} TEMPLATE {urlsplit(database).path[1:]}")
    _made.append(urlsplit(admin).path[1:])
    _databases[str(name)] = _databases[for_marlo(admin)] = admin
    return for_marlo(admin)


def look_inside(database, *_, **__):
    """Stands in for sqlite3.connect where a test looks at what was saved."""
    from marlo.records import store
    if store.is_postgres(database):
        db = store.Postgres(database, "kirana", write=True)
        db.commit = lambda: None  # every statement has been saved already
        return db
    return _sqlite(database, *_, **__)


def use() -> None:
    """Before any test module asks for these by name. The desk goes on without a sign-in, as its older tests expect;
    test_logins.py turns that on again."""
    import marlo.records.build
    from marlo.logins import Logins
    marlo.records.build.build = build
    sqlite3.connect = look_inside
    needed.append(Logins.needed)
    Logins.needed = lambda self: False


_sqlite = sqlite3.connect


def build(folder=None, database="shop.db") -> str:
    """Stands in for marlo.records.build.build."""
    from marlo.records import postgres
    from marlo.records.build import SHOP_FOLDER
    if str(database) not in _databases:
        admin = new_database()
        _databases[str(database)] = _databases[for_marlo(admin)] = admin
    admin = _databases[str(database)]
    postgres.load(Path(folder or SHOP_FOLDER), admin)
    return for_marlo(admin)
