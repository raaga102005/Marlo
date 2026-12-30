import shutil

import pytest

from marlo import settings
from marlo.records.build import SHOP_FOLDER, build
from marlo.records.lookups import ShopRecords


@pytest.fixture(autouse=True)
def no_real_keys(tmp_path, monkeypatch):
    """No test may use, or change, the keys of whoever runs it."""
    monkeypatch.setenv("MARLO_KEYS", str(tmp_path / "keys.env"))
    for name in (*settings.WHATSAPP, *settings.TALLY):
        monkeypatch.delenv(name, raising=False)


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
