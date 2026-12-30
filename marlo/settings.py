"""The keys and addresses Marlo needs for outside services.

They live in one file in the person's home folder, outside this repo, because the repo is public. A setting that is
already in the environment wins over the file.
"""

import os
from pathlib import Path

from marlo.records import store
from marlo.records.lookups import DATABASE

WHATSAPP = {
    "WHATSAPP_PHONE_ID": "Phone number ID (a long number, not the phone number)",
    "WHATSAPP_TOKEN": "Access token",
    "WHATSAPP_APP_SECRET": "App secret",
    "WHATSAPP_VERIFY_TOKEN": "Verify token (any words you make up; you type the same ones at Meta)",
}
TALLY = {"MARLO_TALLY_COMPANY": "Company name, exactly as Tally shows it"}
SECRET = {"WHATSAPP_TOKEN", "WHATSAPP_APP_SECRET", "GEMINI_API_KEY"}
SHOP = "kirana"  # the made-up shop


def file() -> Path:
    return Path(os.environ.get("MARLO_KEYS") or Path.home() / ".marlo" / "keys.env")


def saved() -> dict[str, str]:
    try:
        lines = file().read_text(encoding="utf-8-sig").splitlines()
    except FileNotFoundError:
        return {}
    pairs = (line.partition("=") for line in lines if "=" in line and not line.lstrip().startswith("#"))
    return {name.strip(): value.strip() for name, _, value in pairs}


def load() -> None:
    for name, value in saved().items():
        if value:
            os.environ.setdefault(name, value)


def save(values: dict[str, str]) -> None:
    """Add these to the file. Only this computer's user may read it."""
    path, everything = file(), saved() | values
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch(mode=0o600)
    path.write_text("".join(f"{name}={value}\n" for name, value in everything.items()), encoding="utf-8")


def get(name: str) -> str:
    return os.environ.get(name, "").strip()


def missing(names) -> list[str]:
    return [name for name in names if not get(name)]


def database() -> store.Where:
    """The file or the address with the shops' data."""
    return store.place(get("MARLO_DATABASE") or DATABASE)


def shop() -> str:
    """The shop that this computer works for when nobody signs in, and whose WhatsApp number and Tally the keys open."""
    return get("MARLO_SHOP") or SHOP


def shop_folder() -> Path:
    """Where that shop's CSV files are."""
    return Path(get("MARLO_SHOP_FOLDER") or DATABASE.with_name(shop()))


def ready(names, shop_id: str) -> bool:
    """Whether these keys are here, and are this shop's. Another shop must never write from its number."""
    return shop_id == shop() and not missing(names)
