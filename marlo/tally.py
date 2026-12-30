"""Block 10, Tally: approved orders go to TallyPrime as draft invoices, and Tally's records are compared with Marlo's.

TallyPrime answers XML over HTTP on the computer it runs on, usually at http://localhost:9000.

An invoice goes in as an "optional" voucher. That is Tally's own kind of draft: it changes no balance and no stock
until a person opens it and makes it regular. Marlo never changes or deletes anything in Tally.
"""

import csv
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

import httpx

from marlo import settings
from marlo.checker import rupees
from marlo.orderbook import Entry, Invoice, OrderBook
from marlo.records import NotFound, ShopRecords
from marlo.records.build import SHOP_FOLDER

URL = "http://localhost:9000"
NAMES = "tally_names.csv"  # for whatever has another name in Tally


class TallyClosed(Exception):
    """Tally did not answer, or the company is not open. Trying later is enough."""


class TallyRefused(Exception):
    """Tally answered, and a person has to put something right first."""


@dataclass(frozen=True)
class Voucher:
    day: str
    party: str
    amount: Decimal


@dataclass(frozen=True)
class Names:
    """Marlo's names in Tally's words. What is not in the file has the same name in both."""
    given: dict[tuple[str, str], str]

    def of(self, kind: str, id_: str, name: str) -> str:
        return self.given.get((kind, id_), name)


def load_names(folder: Path = SHOP_FOLDER, shop_id: str = "kirana") -> Names:
    try:
        with open(folder / NAMES, encoding="utf-8-sig", newline="") as f:
            rows = [r for r in csv.DictReader(f) if r["shop_id"] == shop_id]
        for row in rows:
            if row["kind"] not in ("customer", "product", "unit") or not row["marlo_id"] or not row["tally_name"]:
                raise TallyRefused(f"{NAMES} has a row that is not complete: {', '.join(map(str, row.values()))}")
        return Names({(r["kind"], r["marlo_id"].strip()): r["tally_name"].strip() for r in rows})
    except FileNotFoundError:
        return Names({})
    except (KeyError, ValueError, csv.Error) as e:
        raise TallyRefused(f"{NAMES} cannot be read: {e!r}") from e


# XML

def _tag(name: str, *inside, **attributes) -> ET.Element:
    """A tag with text or other tags in it. ElementTree escapes the text."""
    tag = ET.Element(name, attributes)
    for part in inside:
        if isinstance(part, ET.Element):
            tag.append(part)
        else:
            tag.text = str(part)
    return tag


def _request(what: str, type_: str, id_: str, company: str | None, *rest: ET.Element, **static: str) -> bytes:
    static = {"SVEXPORTFORMAT": "XML (Data Interchange)"} | static if what == "Export" else static
    if company:
        static["SVCURRENTCOMPANY"] = company
    body = _tag("BODY", _tag("DESC", _tag("STATICVARIABLES", *(_tag(n, v) for n, v in static.items())),
                             *(r for r in rest if r.tag == "TDL")), *(r for r in rest if r.tag != "TDL"))
    return ET.tostring(_tag("ENVELOPE", _tag("HEADER", _tag("VERSION", 1), _tag("TALLYREQUEST", what),
                                             _tag("TYPE", type_), _tag("ID", id_)), body), encoding="utf-8")


def _parse(data: bytes) -> ET.Element:
    text = data.decode("utf-16" if data[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig", errors="replace")
    # Tally writes control characters, such as &#4;, that XML does not allow.
    text = re.sub(r"&#(?:x0*(?:[0-8bcef]|1[0-9a-f])|0*(?:[0-8]|1[124-9]|2\d|3[01]));", "", text, flags=re.IGNORECASE)
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", text)
    try:
        return ET.fromstring(text)
    except ET.ParseError as e:
        raise TallyRefused(f"Tally's answer cannot be read: {text[:200]!r}") from e


def _amount(text: str | None) -> Decimal:
    """Tally's numbers: "-4300.00", "1,800.00 kg", "" for nothing."""
    found = re.search(r"-?[\d,]*\.?\d+", text or "")
    try:
        return Decimal(found[0].replace(",", "")) if found else Decimal(0)
    except InvalidOperation as e:
        raise TallyRefused(f"Tally gave a number that cannot be read: {text!r}") from e


def _plain(value: Decimal) -> str:
    text = f"{value:f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


def invoice_voucher(entry: Entry, invoice: Invoice, shop: ShopRecords, names: Names, sales: str = "Sales",
                    voucher: str = "Sales", first_of_month: bool = False) -> ET.Element:
    """One draft invoice. Quantities are in the product's base unit, the one Tally counts its stock in."""
    if sum(line.total for line in entry.checked.lines) != invoice.total:
        raise TallyRefused(f"The lines of {entry.order_id} do not add up to its invoice.")
    customer = shop.get_customer(entry.checked.customer_id)
    party = names.of("customer", customer.customer_id, customer.name)
    day = invoice.created_at.date()
    note = "; ".join(f"{_plain(l.quantity)} {l.unit} {l.name} at {rupees(l.price)}" for l in entry.checked.lines)
    note = f"Marlo {entry.order_id}, {day:%d %b %Y}, due {invoice.due_date:%d %b %Y}: {note}"
    if first_of_month:
        day = day.replace(day=1)
    number = f"marlo-{shop.shop_id}-{entry.order_id}-{invoice.created_at:%Y%m%d%H%M%S}"
    items = []
    for line in entry.checked.lines:
        product = shop.get_product(line.product_id)
        size = next(u.size for u in product.units if u.unit == line.unit)
        unit = names.of("unit", product.base_unit, product.base_unit)
        quantity = f"{_plain(line.quantity * size)} {unit}"
        items.append(_tag(
            "ALLINVENTORYENTRIES.LIST", _tag("STOCKITEMNAME", names.of("product", product.product_id, product.name)),
            _tag("ISDEEMEDPOSITIVE", "No"), _tag("RATE", f"{_plain((line.price / size).quantize(Decimal('0.0001')))}/{unit}"),
            _tag("AMOUNT", f"{line.total:.2f}"), _tag("ACTUALQTY", quantity), _tag("BILLEDQTY", quantity),
            _tag("ACCOUNTINGALLOCATIONS.LIST", _tag("LEDGERNAME", sales), _tag("ISDEEMEDPOSITIVE", "No"),
                 _tag("AMOUNT", f"{line.total:.2f}"))))
    owed = f"-{invoice.total:.2f}"  # Tally writes what a customer owes as a negative amount
    return _tag(
        "VOUCHER", _tag("DATE", f"{day:%Y%m%d}"), _tag("VOUCHERTYPENAME", voucher),
        _tag("REFERENCE", entry.order_id), _tag("PARTYLEDGERNAME", party), _tag("NARRATION", note),
        _tag("PERSISTEDVIEW", "Invoice Voucher View"), _tag("ISINVOICE", "Yes"), _tag("ISOPTIONAL", "Yes"),
        _tag("LEDGERENTRIES.LIST", _tag("LEDGERNAME", party), _tag("ISDEEMEDPOSITIVE", "Yes"),
             _tag("ISPARTYLEDGER", "Yes"), _tag("AMOUNT", owed),
             _tag("BILLALLOCATIONS.LIST", _tag("NAME", entry.order_id), _tag("BILLTYPE", "New Ref"), _tag("AMOUNT", owed))),
        *items, REMOTEID=number, VCHTYPE=voucher, ACTION="Create", OBJVIEW="Invoice Voucher View")


class Tally:
    def __init__(self, company: str, url: str = URL, names: Names | None = None, sales: str = "Sales",
                 voucher: str = "Sales", first_of_month: bool = False, transport: httpx.BaseTransport | None = None):
        self.company, self.names = company, names or Names({})
        self._sales, self._voucher, self._first = sales, voucher, first_of_month
        self._http = httpx.Client(base_url=url, timeout=60, transport=transport, trust_env=False,  # no proxy: it is this computer
                                  headers={"Content-Type": "text/xml;charset=utf-8"})

    def _ask(self, request: bytes) -> ET.Element:
        try:
            reply = self._http.post("/", content=request)
            reply.raise_for_status()
        except httpx.HTTPError as e:
            raise TallyClosed(f"Tally did not answer at {self._http.base_url} ({type(e).__name__}). Is it open?") from e
        return _parse(reply.content)

    def _collection(self, type_: str, fetch: str, company: str | None, condition: str | None = None,
                    **static: str) -> list[ET.Element]:
        parts = [_tag("COLLECTION", _tag("TYPE", type_), _tag("FETCH", fetch),
                      *([_tag("FILTER", "MarloOnly")] if condition else []), NAME="Marlo List", ISMODIFY="No")]
        if condition:
            parts.append(_tag("SYSTEM", condition, TYPE="Formulae", NAME="MarloOnly"))
        answer = self._ask(_request("Export", "Collection", "Marlo List", company,
                                    _tag("TDL", _tag("TDLMESSAGE", *parts)), **static))
        problem = answer.find(".//LINEERROR")
        if problem is not None or answer.tag == "RESPONSE":
            raise TallyRefused(f"Tally said: {(problem if problem is not None else answer).text}")
        return list(answer.iter(type_.upper()))

    @staticmethod
    def _name(row: ET.Element) -> str:
        return (row.get("NAME") or row.findtext("NAME") or row.findtext(".//NAME") or "").strip()

    def open_company(self) -> None:
        """Make sure that the right company is open, or an invoice could land in another one's books."""
        companies = [self._name(row) for row in self._collection("Company", "NAME", None)]
        if self.company not in companies:
            raise TallyClosed(f"The company “{self.company}” is not open in Tally. "
                              f"Open now: {', '.join(companies) or 'none'}.")

    def _vouchers(self, reference: str, day: date) -> list[Voucher]:
        rows = self._collection("Voucher", "DATE, REFERENCE, PARTYLEDGERNAME, AMOUNT", self.company,
                                f'$Reference = "{reference}"', SVFROMDATE=f"{day.replace(day=1):%Y%m%d}",
                                SVTODATE=f"{day:%Y%m%d}")
        return [Voucher((row.findtext("DATE") or "").strip(), (row.findtext("PARTYLEDGERNAME") or "").strip(),
                        abs(_amount(row.findtext("AMOUNT")))) for row in rows
                if (row.findtext("REFERENCE") or "").strip() == reference]

    def _import(self, report: str, rows: list[ET.Element]) -> tuple[int, int]:
        """How many Tally created, and how many it changed. One problem is enough to raise it."""
        answer = self._ask(_request("Import", "Data", report, self.company,
                                    _tag("DATA", *(_tag("TALLYMESSAGE", row) for row in rows))))
        problems = [e.text.strip() for e in answer.iter("LINEERROR") if e.text]
        counts = {name: int(_amount(answer.findtext(f".//{name}"))) for name in ("CREATED", "ALTERED", "ERRORS")}
        if problems or counts["ERRORS"]:
            raise TallyRefused("Tally said: " + ("; ".join(dict.fromkeys(problems)) or "there was an error"))
        return counts["CREATED"], counts["ALTERED"]

    def send(self, entry: Entry, invoice: Invoice, shop: ShopRecords) -> str:
        """Put one invoice into Tally as a draft, unless it is there already. Returns a note for the history.

        Marlo looks first, because the last try may have arrived although its answer got lost.
        """
        self.open_company()
        try:
            voucher = invoice_voucher(entry, invoice, shop, self.names, self._sales, self._voucher, self._first)
        except (NotFound, StopIteration) as e:
            raise TallyRefused(f"A product or customer of {entry.order_id} is no longer in the shop's records.") from e
        ours = Voucher(voucher.findtext("DATE"), voucher.findtext("PARTYLEDGERNAME"), invoice.total)
        there = self._vouchers(entry.order_id, invoice.created_at.date())
        if ours in there:
            return f"Already in {self.company}"
        if there:
            raise TallyRefused(f"{self.company} has another invoice with the reference {entry.order_id}: {there[0].party}, "
                               f"{rupees(there[0].amount)}. Nothing was sent.")
        if sum(self._import("Vouchers", [voucher])) != 1:
            raise TallyRefused("Tally did not say that it saved the invoice. Look there before you try again.")
        return f"Draft in {self.company}, reference {entry.order_id}"

    # Setting up and comparing

    def _wanted(self, shop: ShopRecords) -> dict[str, dict[str, str]]:
        """Every name an invoice may need, by Tally's type, with Marlo's id behind it."""
        products = shop.list_products()
        return {"Unit": {self.names.of("unit", p.base_unit, p.base_unit): p.base_unit for p in products},
                "Ledger": {self._sales: ""} | {
                    self.names.of("customer", c.customer_id, c.name): c.customer_id for c in shop.list_customers()},
                "StockItem": {self.names.of("product", p.product_id, p.name): p.product_id for p in products}}

    def missing(self, shop: ShopRecords) -> dict[str, list[str]]:
        """Names an invoice would need that Tally does not have. Tally ignores capitals in names."""
        self.open_company()
        found = {}
        for type_, names in self._wanted(shop).items():
            there = {self._name(row).casefold() for row in self._collection(type_, "NAME", self.company)}
            found[type_] = [name for name in names if name.casefold() not in there]
        return found

    def fill(self, shop: ShopRecords) -> int:
        """Create what is missing. For an empty practice company: a real one gets its names from the shop."""
        missing, products = self.missing(shop), {p.product_id: p for p in shop.list_products()}
        wanted = self._wanted(shop)
        rows = [_tag("UNIT", _tag("NAME", n), _tag("ISSIMPLEUNIT", "Yes"), NAME=n, ACTION="Create")
                for n in missing["Unit"]]
        rows += [_tag("LEDGER", _tag("NAME", n), _tag("PARENT", "Sales Accounts" if n == self._sales else "Sundry Debtors"),
                      _tag("AFFECTSSTOCK" if n == self._sales else "ISBILLWISEON", "Yes"), NAME=n, ACTION="Create")
                 for n in missing["Ledger"]]
        for n in missing["StockItem"]:
            unit = products[wanted["StockItem"][n]].base_unit
            rows.append(_tag("STOCKITEM", _tag("NAME", n), _tag("BASEUNITS", self.names.of("unit", unit, unit)),
                             NAME=n, ACTION="Create"))
        return self._import("All Masters", rows)[0] if rows else 0

    def differences(self, shop: ShopRecords) -> list[str]:
        """Where Tally's stock and balances are not Marlo's. Nothing is changed on either side."""
        self.open_company()
        wanted, found = self._wanted(shop), []
        stock = {self._name(r).casefold(): _amount(r.findtext("CLOSINGBALANCE"))
                 for r in self._collection("StockItem", "NAME, CLOSINGBALANCE", self.company)}
        for name, id_ in wanted["StockItem"].items():
            ours = shop.check_stock(id_)
            if name.casefold() in stock and stock[name.casefold()] != ours.on_hand:
                found.append(f"{name}: {_plain(ours.on_hand)} {ours.base_unit} in Marlo, "
                             f"{_plain(stock[name.casefold()])} in Tally")
        owed = {self._name(r).casefold(): -_amount(r.findtext("CLOSINGBALANCE"))
                for r in self._collection("Ledger", "NAME, CLOSINGBALANCE", self.company)}
        for name, id_ in wanted["Ledger"].items():
            if id_ and name.casefold() in owed and owed[name.casefold()] != shop.get_balance(id_).owed:
                found.append(f"{name}: owes {rupees(shop.get_balance(id_).owed)} in Marlo, "
                             f"{rupees(owed[name.casefold()])} in Tally")
        return found


def from_settings(shop_id: str) -> Tally | None:
    """None until someone has named the company, and for every shop but the one whose company it is."""
    if not settings.ready(settings.TALLY, shop_id):
        return None
    return Tally(settings.get("MARLO_TALLY_COMPANY"), settings.get("MARLO_TALLY_URL") or URL,
                 load_names(settings.shop_folder(), shop_id),
                 settings.get("MARLO_TALLY_SALES") or "Sales", settings.get("MARLO_TALLY_VOUCHER") or "Sales",
                 settings.get("MARLO_TALLY_FIRST_OF_MONTH").lower() in ("1", "yes"))


def send_invoices(tally: Tally, book: OrderBook) -> list[str]:
    """Send every approved invoice that Tally does not have yet. TallyClosed means: try again later."""
    said = []
    for entry in book.for_tally():
        try:
            note = tally.send(entry, book.invoice(entry.order_id), book.shop)
        except TallyRefused as e:
            book.tally_refused(entry.order_id, str(e))
            said.append(f"{entry.order_id} is not in Tally. {e}")
        else:
            book.tally_sent(entry.order_id, note)
            said.append(f"{entry.order_id}: {note}")
    return said
