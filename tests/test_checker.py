"""The Checker must never turn a doubt into an order, and never let a stop pass."""

from decimal import Decimal

import pytest

from check_message import show
from marlo.bench.cases import load_open
from marlo.bench.scoring import score
from marlo.checker import check, check_draft, rupees
from marlo.forms import Draft, DraftLine, Form, FormItem
from marlo.matching import Matcher
from marlo.records import NotFound, RecordsUnavailable, ShopRecords
from marlo.records.build import build

SHARMA, GUPTA, KHAN = "+91 00000 00001", "+91 00000 00003", "+91 00000 00005"
BALAJI, NEW_MORNING, STRANGER = "+91 00000 00010", "+91 00000 00012", "+91 00000 00099"


@pytest.fixture(scope="module")
def names(shop):
    return Matcher(shop)


def order(shop, *items, sender=SHARMA, customer=None):
    return check(Form(True, tuple(FormItem(*i) for i in items), customer), sender, shop)


def kinds(checked):
    return [(p.level, p.kind) for p in checked.problems]


# Matching names

@pytest.mark.parametrize("text, expected", [
    ("chinni", {"sugar"}), ("चिनी", {"sugar"}), ("arhr dal", {"dal-toor"}), ("mggi", {"maggi-70"}),
    ("basmti chaval", {"rice-basmati"}), ("turmaric", {"haldi"}), ("surff excell", {"surf-excel-1kg"}),
    ("fortun oil", {"oil-soya-1l"}), ("हलदी", {"haldi"}), ("surfexcel", {"surf-excel-1kg"}),
    # Filler words, sizes and word order
    ("aashirvaad atta 10kg wala", {"atta-aashirvaad-10"}), ("atta aashirwad 10 kilo", {"atta-aashirvaad-10"}),
    ("parle g 5 rs wali", {"parle-g-5"}), ("पारले जी ५ वाला", {"parle-g-5"}), ("tata namak 1 kilo", {"salt-tata"}),
    # Several products fit, so all of them come back
    ("parle g wala", {"parle-g-5", "parle-g-10"}), ("chna", {"chana-kabuli", "chana-kala", "dal-chana"}),
    ("chane", {"chana-kabuli", "chana-kala", "dal-chana"}), ("desi ghee", {"ghee-amul-1l", "ghee-gowardhan-1l"}),
    ("चाय पत्ती", {"tea-loose", "tea-red-label-500", "tea-tata-gold-500"}),
    ("dhana", {"dhaniya", "peanuts"}),
])
def test_products_are_found(names, text, expected):
    assert set(names.product(text).ids) == expected


@pytest.mark.parametrize("text", """dalia, daliya, sabudana, soda, kheera, kali mirch, kala namak, til, elaichi, makki
    atta, coconut oil, moongfali tel, rice bran oil, amul butter, maggi masala, haldiram, haldiram bhujia, good day,
    idli rava, corn flour, fortune besan, aashirvaad maida, sabut moong, काली मिर्च, साबूदाना, तिल, tata salt 500g,
    surf excel 500g, aashirvaad atta 2 kg, parle g 20 wala, maggi 140g, safed, kala, black, gram, 10 kg, 10 wala,
    bottle, powder, wala, !!""".replace("\n", " ").split(","))
def test_what_the_shop_does_not_sell_matches_nothing(names, text):
    assert names.product(" ".join(text.split())).ids == ()


def test_every_name_in_the_records_still_finds_the_same_products(shop, names):
    for known_as in shop.product_names().values():
        for name in known_as:
            match = names.product(name)
            assert set(match.ids) == {p.product_id for p in shop.find_product(name)}, name
            assert not match.guessed


def test_a_dropped_or_doubled_vowel_never_finds_the_wrong_product(shop, names):
    for known_as in shop.product_names().values():
        for name in (n.lower() for n in known_as if n.isascii()):
            right = set(names.product(name).ids)
            for i, letter in enumerate(name):
                if letter in "aeiou":
                    for typo in (name[:i] + name[i + 1:], name[:i] + letter + name[i:]):
                        found = set(names.product(typo).ids)
                        assert len(found) != 1 or found == right, typo


@pytest.mark.parametrize("text, unit, expected", [
    ("soyabean oil", "tin", {"oil-soya-tin"}), ("soya tel", "tin", {"oil-soya-tin"}),
    ("mustard oil", "tin", {"oil-mustard-tin"}), ("soyabean oil", "packet", {"oil-soya-1l"}),
    ("parle g", "peti", {"parle-g-5", "parle-g-10"}), ("chana", "katta", {"chana-kabuli", "chana-kala", "dal-chana"}),
    ("tel", "bottle", {"oil-soya-1l", "oil-mustard-1l", "oil-soya-tin", "oil-mustard-tin"}),
])
def test_the_unit_decides_only_when_the_shop_names_that_pack(names, text, unit, expected):
    assert set(names.product(text, unit).ids) == expected


# All 70 open messages

def test_the_open_messages_are_all_matched_correctly(shop):
    for case in load_open(shop):
        form = Form(case.is_order, tuple(FormItem(l.item, l.quantity, l.unit) for l in case.lines), case.customer)
        checked = check(form, case.message.sender, shop)
        assert score(case, checked.draft, shop) == (), case.message_id
        blank = any(None in (l.product_id, l.order_quantity, l.order_unit) for l in case.lines)
        if blank:
            assert checked.status == "unclear", case.message_id


# Quantities and units

def test_a_clear_order_is_priced(shop):
    checked = order(shop, ("cheeni", 2, "bori"), ("haldi", 5, "kg"))
    assert [(l.product_id, l.price, l.total) for l in checked.lines] == [("sugar", 2150, 4300), ("haldi", 190, 950)]
    assert (checked.total, checked.customer_id, checked.status) == (5250, "sharma-kirana", "clear")
    assert checked.problems == ()


@pytest.mark.parametrize("item, quantity, unit, problem", [
    ("cheeni", 2, "bori", None),
    ("cheeni", 2, None, "unit_missing"),
    ("aashirvaad atta 10kg wala", 5, None, None),  # sold only by the packet
    ("jeera", 500, "gram", None),
    ("jeera", 2, "pav", None),
    ("jeera", 5, "truck", "unit_unknown"),
    ("maggi", 1, "dozen", "unit_not_sold"),
    ("maggi", 500, "gram", "unit_unknown"),
    ("maggi", Decimal("0.5"), "peti", None),
    ("maggi", Decimal("0.5"), "packet", "part_pack"),
    ("cheeni", None, "bori", "quantity_missing"),
    ("cheeni", 0, "bori", "quantity_missing"),
    ("cheeni", -3, "bori", "quantity_missing"),
    ("jeera", Decimal("0.3333"), "kg", "quantity_missing"),
    ("surf", 5, "packet", "item_ambiguous"),
    ("haldiram bhujia", 5, "packet", "item_unknown"),
    (None, 2, "bori", "item_missing"),
])
def test_what_must_be_asked(shop, item, quantity, unit, problem):
    checked = order(shop, (item, quantity, unit))
    assert kinds(checked) == ([("ask", problem)] if problem else [])
    assert checked.status == ("unclear" if problem else "clear")
    assert (checked.lines[0].total is None) == bool(problem)


def test_grams_are_priced_as_kilos(shop):
    line = order(shop, ("jeera", 500, "gram")).lines[0]
    assert (line.quantity, line.unit, line.total) == (Decimal("0.5"), "kg", 155)


def test_an_unclear_name_lists_its_choices(shop):
    assert order(shop, ("surf", 5, "packet")).problems[0].choices == ("surf-excel-1kg", "wheel-1kg")


def test_a_corrected_spelling_is_shown(shop):
    checked = order(shop, ("mggi", 1, "peti"))
    assert kinds(checked) == [("note", "spelling")] and checked.status == "clear"


# Stock

def test_short_stock_stops_and_offers_what_the_shop_allows(shop):
    checked = order(shop, ("amul ghee", 6, "packet"))
    assert kinds(checked) == [("decide", "short_stock")] and checked.status == "stopped"
    assert checked.problems[0].choices == ("ghee-gowardhan-1l",)


def test_stock_promised_to_others_is_not_available(shop):
    assert order(shop, ("besan", 25, "kg")).status == "clear"  # 75 in the shop, 50 promised
    assert kinds(order(shop, ("besan", 26, "kg"))) == [("decide", "short_stock")]


def test_two_lines_of_one_product_share_its_stock(shop):
    checked = order(shop, ("besan", 15, "kg"), ("gram flour", 15, "kg"))
    assert kinds(checked) == [("note", "listed_twice"), ("decide", "short_stock")]


# Credit

def test_an_order_over_the_credit_limit_always_stops(shop):
    for customer in shop.list_customers():
        left = shop.get_balance(customer.customer_id).available
        bori = int(left // 2150) + 1 if left > 0 else 1
        checked = order(shop, ("cheeni", bori, "bori"), sender=customer.phone)
        assert ("decide", "over_credit") in kinds(checked), customer.name
        assert checked.status == "stopped", customer.name


def test_credit_may_be_used_up_to_the_last_rupee(folder, tmp_path):
    # Gupta General Store: leave exactly one bori of sugar of credit, then one rupee less.
    with ShopRecords("kirana", build(folder, tmp_path / "a.db")) as shop:
        balance = shop.get_balance("gupta-general")
    exact = balance.owed + balance.promised + 2150
    csv = folder / "customers.csv"
    text = csv.read_text(encoding="utf-8-sig")
    for limit, expected in [(exact, []), (exact - 1, [("decide", "over_credit")])]:
        csv.write_text(text.replace("Rajwada,50000", f"Rajwada,{limit}"), encoding="utf-8")
        with ShopRecords("kirana", build(folder, tmp_path / f"{limit}.db")) as shop:
            assert kinds(order(shop, ("cheeni", 1, "bori"), sender=GUPTA)) == expected


def test_a_customer_already_over_the_limit_is_stopped_before_anything_is_priced(shop):
    checked = order(shop, ("surf", 1, "packet"), sender=BALAJI)
    assert kinds(checked) == [("ask", "item_ambiguous"), ("decide", "over_credit")]


def test_undelivered_orders_use_up_credit(shop):
    problem = order(shop, ("cheeni", 40, "bori"), sender="+91 00000 00004").problems[-1]
    assert problem.kind == "over_credit" and "not yet delivered" in problem.text


# Who is ordering

@pytest.mark.parametrize("sender, customer, expected, problems", [
    (SHARMA, None, "sharma-kirana", []),
    (SHARMA, "sharma ji", "sharma-kirana", []),
    (KHAN, "patel bhai", "khan-kirana", [("decide", "other_customer")]),
    (STRANGER, None, None, [("decide", "new_customer")]),
    (STRANGER, "khan bhai", None, [("decide", "new_customer")]),  # anyone can type a name
    (NEW_MORNING, None, "new-morning", [("decide", "new_customer")]),  # known, but never ordered
    (None, "sharma mithai wale", "sharma-sweets", []),
    (None, "gupta bhai", "gupta-general", [("note", "spelling")]),
    (None, "sharma ji", None, [("ask", "customer_ambiguous")]),
    (None, "mehta ji", None, [("ask", "customer_unknown")]),
    (None, None, None, [("ask", "customer_missing")]),
])
def test_who_is_ordering(shop, sender, customer, expected, problems):
    checked = order(shop, ("maida", 5, "kg"), sender=sender, customer=customer)
    assert (checked.customer_id, kinds(checked)) == (expected, problems)


# Whole orders

def test_not_an_order(shop):
    checked = check(Form(False), SHARMA, shop)
    assert (checked.status, checked.draft) == ("not an order", Draft(False))


def test_an_order_without_items_is_unclear(shop):
    assert order(shop).status == "unclear"
    assert check_draft(Draft(True, (), "khan-kirana"), shop).status == "unclear"


def test_a_corrected_order_is_checked_again(shop):
    first = order(shop, ("cheeni", 2, None))
    assert first.status == "unclear"
    fixed = check_draft(Draft(True, (DraftLine("sugar", 2, "bori"),), first.customer_id), shop)
    assert (fixed.status, fixed.total) == ("clear", 4300)
    again = check_draft(Draft(True, (DraftLine("besan", 40, "kg"),), "balaji-mart"), shop)
    assert kinds(again) == [("decide", "short_stock"), ("decide", "over_credit")]


@pytest.mark.parametrize("line, customer", [
    (DraftLine("gold", 1, "kg"), "khan-kirana"), (DraftLine("sugar", 1, "tin"), "khan-kirana"),
    (DraftLine("sugar", 1, "kg"), "nobody"),
])
def test_a_draft_with_an_unknown_id_is_a_fault(shop, line, customer):
    with pytest.raises(NotFound):
        check_draft(Draft(True, (line,), customer), shop)


def test_unreadable_records_stop_the_check(folder, tmp_path):
    shop = ShopRecords("kirana", build(folder, tmp_path / "shop.db"))
    shop.close()
    with pytest.raises(RecordsUnavailable):
        order(shop, ("cheeni", 1, "bori"))


@pytest.mark.parametrize("amount, text", [
    ("0", "₹0"), ("987.5", "₹987.50"), ("2150", "₹2,150"), ("125000", "₹1,25,000"), ("-12345678", "-₹1,23,45,678"),
])
def test_rupees(amount, text):
    assert rupees(Decimal(amount)) == text


def test_the_printed_order(shop):
    text = show(order(shop, ("cheeni", 2, "bori"), ("surf", 5, "packet")), shop)
    assert "UNCLEAR  Sharma Kirana Store" in text and "₹4,300" in text and "? (surf)" in text
