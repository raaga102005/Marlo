"""Connect Marlo to WhatsApp and Tally (block 10).

    python connect.py setup              type in the keys, once. They are kept outside this folder
    python connect.py check              try each connection, without sending or changing anything
    python connect.py run                leave this open: messages come in, invoices go to Tally
    python connect.py compare            where stock and balances in Tally differ from Marlo's
    python connect.py fill-test-company  put the made-up shop's customers and products into an empty Tally company

It works for one shop: "kirana", or the one named in MARLO_SHOP.
"""

import argparse
import getpass
import socket
import sys

from marlo import connector, settings, tally, whatsapp
from marlo.records import RecordsUnavailable, ShopRecords
from marlo.records.build import BadData, ensure

PORT = 8787


def setup(ask=input, ask_secret=getpass.getpass) -> str:
    print("Press Enter to skip a line or keep what is there. Keys stay hidden while you paste them.")
    given, old = {}, settings.saved()
    for title, names in (("Google Gemini", {"GEMINI_API_KEY": "API key"}), ("WhatsApp", settings.WHATSAPP),
                         ("Tally", settings.TALLY)):
        print(f"\n{title}")
        for name, words in names.items():
            answer = (ask_secret if name in settings.SECRET else ask)(f"  {words}{' [saved]' if old.get(name) else ''}: ")
            if answer.strip():
                given[name] = answer.strip()
    settings.save(given)
    return f"\nSaved in {settings.file()}. Now run: python connect.py check"


def check() -> str:
    said = [f"Gemini     {'key found, not tried' if settings.get('GEMINI_API_KEY') else 'no key yet'}"]
    service, books = whatsapp.from_settings(settings.shop()), tally.from_settings(settings.shop())
    if service is None:
        said.append("WhatsApp   not set up: " + ", ".join(settings.missing(settings.WHATSAPP)))
    else:
        try:
            said.append(f"WhatsApp   works, number {service.number()}")
        except whatsapp.WhatsAppFailed as e:
            said.append(f"WhatsApp   {e}")
    if books is None:
        said.append("Tally      not set up: no company name")
    else:
        try:
            with ShopRecords(settings.shop(), settings.database()) as shop:
                missing = [name for names in books.missing(shop).values() for name in names]
            said.append(f"Tally      works, company “{books.company}”" + (
                f". It does not have: {', '.join(missing)}. If they have other names in Tally, write those in "
                f"{settings.shop_folder() / tally.NAMES}." if missing else ", and every name is there"))
        except (tally.TallyClosed, tally.TallyRefused) as e:
            said.append(f"Tally      {e}")
    return "\n".join(said)


def the_tally() -> tally.Tally:
    books = tally.from_settings(settings.shop())
    if books is None:
        raise tally.TallyClosed("Tally is not set up yet. Run: python connect.py setup")
    return books


def compare() -> str:
    with ShopRecords(settings.shop(), settings.database()) as shop:
        found = the_tally().differences(shop)
    return "\n".join(found) or "Stock and balances are the same in Marlo and Tally."


def fill(company: str) -> str:
    books = the_tally()
    if company != books.company:
        raise tally.TallyRefused(f"Marlo is set up for “{books.company}”, not “{company}”. Nothing was changed.")
    with ShopRecords(settings.shop(), settings.database()) as shop:
        return f"Created {books.fill(shop)} names in “{company}”."


def run(port: int) -> str:
    import uvicorn
    service, books = whatsapp.from_settings(settings.shop()), tally.from_settings(settings.shop())
    try:
        listening = socket.create_server(("127.0.0.1", port))  # also makes sure that only one of these runs
    except OSError as e:
        raise RecordsUnavailable(f"Port {port} is taken. Is Marlo already running in another window? {e}") from e
    print(f"WhatsApp: {'connected' if service else 'not set up'}. Tally: "
          f"{f'company “{books.company}”' if books else 'not set up'}. Stop with Ctrl+C.")
    app = connector.make_app(connector.from_settings(settings.shop(), settings.database(), service, books), settings.get("WHATSAPP_PHONE_ID"),
                             settings.get("WHATSAPP_APP_SECRET"), settings.get("WHATSAPP_VERIFY_TOKEN"))
    uvicorn.Server(uvicorn.Config(app, log_level="warning", access_log=False)).run(sockets=[listening])
    return "Stopped."


def main(arguments: list[str]) -> str:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("setup", "check", "compare"):
        commands.add_parser(name)
    commands.add_parser("run").add_argument("--port", type=int, default=PORT)
    commands.add_parser("fill-test-company").add_argument("company", help="its name again, to be sure")
    o = parser.parse_args(arguments)
    if o.command == "setup":
        return setup()
    settings.load()
    ensure(settings.database())
    if o.command == "check":
        return check()
    if o.command == "compare":
        return compare()
    if o.command == "fill-test-company":
        return fill(o.company)
    return run(o.port)


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")  # Hindi and ₹ on older Windows consoles
    try:
        print(main(sys.argv[1:]))
    except KeyboardInterrupt:
        pass
    except (BadData, RecordsUnavailable, tally.TallyClosed, tally.TallyRefused) as e:
        sys.exit(str(e))
