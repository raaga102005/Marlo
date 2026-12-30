import shutil

import pytest

import on_postgres

if on_postgres.ADMIN:
    on_postgres.use()

from marlo import settings
from marlo.records import store
from marlo.records.build import SHOP_FOLDER, build
from marlo.records.lookups import ShopRecords


def pytest_configure(config):
    config.addinivalue_line("markers", "sqlite_file: about the SQLite file itself, so it does not run on PostgreSQL")


def pytest_collection_modifyitems(items):
    for item in items:
        if on_postgres.ADMIN and item.get_closest_marker("sqlite_file"):
            item.add_marker(pytest.mark.skip(reason="about the SQLite file itself"))


@pytest.fixture(autouse=True)
def no_real_keys(tmp_path, monkeypatch):
    """No test may use, or change, the keys of whoever runs it."""
    monkeypatch.setenv("MARLO_KEYS", str(tmp_path / "keys.env"))
    monkeypatch.setenv("MARLO_FILES", str(tmp_path / "files"))
    for name in (*settings.WHATSAPP, *settings.TALLY, "MARLO_DATABASE", "MARLO_SHOP", "MARLO_SHOP_FOLDER"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def few_connections():
    """Every test has its own database, and a server allows only so many connections."""
    yield
    store.close_idle()


@pytest.fixture(scope="session")
def shop(tmp_path_factory):
    """The made-up grocery shop, freshly built from its CSV files."""
    database = build(SHOP_FOLDER, tmp_path_factory.mktemp("shop") / "shop.db")
    with ShopRecords("kirana", database) as records:
        yield records


@pytest.fixture
def folder(tmp_path):
    """A copy of the shop's CSV files that a test may spoil."""
    return shutil.copytree(SHOP_FOLDER, tmp_path / "csv")
