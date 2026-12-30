"""Shops and logins, from the command line (block 12).

    python -m marlo.shops load data/masala                         a shop's CSV files, new or changed
    python -m marlo.shops add-login asha --shop kirana --name "Asha Agrawal"
    python -m marlo.shops new-password asha
    python -m marlo.shops switch-off asha                          and switch-on
    python -m marlo.shops logins                                   who can sign in where

These work on the SQLite file, or on the PostgreSQL database whose address is in MARLO_DATABASE. PostgreSQL has to be
set up once, and that needs the administrator's address in MARLO_ADMIN_DATABASE. So does `load`, there:

    python -m marlo.shops set-up                                   the tables, the rules and Marlo's own user
"""

import argparse
import getpass
import os
import secrets
import sys
from pathlib import Path

from marlo import settings
from marlo.logins import SHORTEST, Logins
from marlo.records import NotFound, RecordsUnavailable, store
from marlo.records.build import BadData, build, ensure, shops_in

ADMIN = "MARLO_ADMIN_DATABASE"


def _admin() -> str:
    address = os.environ.get(ADMIN, "").strip()  # never from the keys file: it should not lie around
    if not store.is_postgres(address):
        raise BadData(f"Put the administrator's address, postgresql://…, in {ADMIN} first.")
    return address


def _password(ask) -> tuple[str, bool]:
    """What was typed, or a new one."""
    typed = ask(f"Password, at least {SHORTEST} characters. Press Enter to let Marlo make one: ")
    return (typed, False) if typed else (secrets.token_urlsafe(12), True)


def set_up(new_password: bool) -> str:
    from marlo.records import postgres
    fresh, address = postgres.set_up(_admin(), new_password)
    said = ["The tables are ready." if fresh else "The tables were there already. Nothing was changed in them."]
    if address:
        settings.save({"MARLO_DATABASE": address})
        said.append(f"Marlo's own address is saved as MARLO_DATABASE in {settings.file()}. It holds a password: copy it "
                    "from there into your host's secret settings, and nowhere else.")
    return "\n".join(said)


def load(folder: Path, database: store.Where) -> str:
    if store.is_postgres(database):
        from marlo.records import postgres
        found = [postgres.load(folder, _admin())]
    else:
        found = shops_in(folder)
        build(folder, database)
    return f"Loaded {', '.join(found)}. Saved orders were kept."


def main(arguments: list[str], ask=getpass.getpass) -> str:
    parser = argparse.ArgumentParser(prog="python -m marlo.shops", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("set-up").add_argument("--new-password", action="store_true",
                                               help="for Marlo's own user. The old one stops working at once")
    commands.add_parser("load").add_argument("folder", type=Path)
    add = commands.add_parser("add-login")
    add.add_argument("username")
    add.add_argument("--shop", required=True)
    add.add_argument("--name", required=True, help="as in staff.csv")
    for name in ("new-password", "switch-off", "switch-on"):
        commands.add_parser(name).add_argument("username")
    commands.add_parser("logins")
    o = parser.parse_args(arguments)
    settings.load()
    if o.command == "set-up":
        return set_up(o.new_password)
    database = settings.database()
    if o.command == "load":
        return load(o.folder, database)
    ensure(database)
    with Logins(database) as door:
        if o.command == "logins":
            return "\n".join(f"{a.username:<24}{a.shop_id:<20}{a.name}{'' if a.active else '  (switched off)'}"
                             for a in door.all()) or "Nobody can sign in yet."
        if o.command in ("switch-off", "switch-on"):
            door.switch(o.username, o.command == "switch-on")
            return f"{o.username} can {'sign in again' if o.command == 'switch-on' else 'no longer sign in'}."
        password, made = _password(ask)
        if o.command == "add-login":
            door.add(o.username, o.shop, o.name, password)
            said = f"{o.name} can sign in as {o.username.strip().casefold()}, and sees only {o.shop}."
        else:
            door.set_password(o.username, password)
            said = f"{o.username} has a new password, and is signed out everywhere."
        return said + (f"\nThe password is {password}\nIt is not shown again. They can change it on the desk." if made else "")


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")  # Hindi on older Windows consoles
    try:
        print(main(sys.argv[1:]))
    except (BadData, NotFound, RecordsUnavailable, ValueError, OSError) as e:
        sys.exit(str(e))
