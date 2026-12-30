import shutil

import pytest

from marlo.records.build import SHOP_FOLDER, build
from marlo.records.lookups import ShopRecords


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
