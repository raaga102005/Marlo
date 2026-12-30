from decimal import Decimal

import pytest

from marlo.bench import BadCases, load_hidden, load_open, run, score
from marlo.bench.bad_reader import PLANTED, bad_reader, right_form
from marlo.bench.cases import FINGERPRINT, HIDDEN, fingerprint, load
from marlo.bench.scoring import CAUGHT, CORRECT, MISSED
from marlo.forms import Draft, DraftLine, Form, FormItem, Message, Reply
from marlo.records import RecordsUnavailable


@pytest.fixture(scope="session")
def cases(shop):
    return {c.message_id: c for c in load_open(shop)}


@pytest.fixture(scope="session")
def all_cases(shop, cases):
    """The hidden messages are only checked where the file exists."""
    return [*cases.values(), *(load_hidden(shop) if HIDDEN.exists() else [])]


def right_draft(case):
    return Draft(case.is_order, tuple(DraftLine(l.product_id, l.order_quantity, l.order_unit) for l in case.lines),
                 case.customer_id)


def verdict(problems):
    return CORRECT if not problems else CAUGHT if all(p.caught for p in problems) else MISSED


# The finish line for this block

def test_the_bad_reader_is_scored_exactly(shop, cases):
    report = run(bad_reader(cases.values()), cases.values(), shop)
    assert {r.case.message_id: r.verdict for r in report.results if r.problems} == {
        id_: expected for id_, (_, expected, _) in PLANTED.items()}
    assert [report.count(v) for v in (CORRECT, CAUGHT, MISSED)] == [53, 6, 11]
    assert report.failed == 1
    assert report.cost_usd == Decimal("0.0069")  # 69 answers; the failed one cost nothing
    # One planted mistake each, so one problem each
    assert all(len(r.problems) == 1 for r in report.results if r.problems)


# The answer key

def test_there_are_70_open_messages(cases):
    assert len(cases) == 70


@pytest.mark.skipif(not HIDDEN.exists(), reason="the hidden messages are not in the public repo")
def test_there_are_30_hidden_messages_on_the_same_topics(shop, cases):
    hidden = load_hidden(shop)
    assert len(hidden) == 30
    assert {c.topic for c in hidden} == {c.topic for c in cases.values()}
    assert not {c.message.text for c in hidden} & {c.message.text for c in cases.values()}


def test_the_correct_answers_score_as_correct(shop, all_cases):
    for case in all_cases:
        assert score(case, right_form(case), shop) == (), case.message_id
        assert score(case, right_draft(case), shop) == (), case.message_id


def test_answers_agree_with_the_shop_records(shop, all_cases):
    for case in all_cases:
        for line in case.lines:
            where = f"{case.message_id} {line.item}"
            found = {p.product_id for p in shop.find_product(line.item)} if line.item else set()
            if line.product_id is None:
                assert len(found) != 1, where  # the name must really be unclear or unknown
            elif case.topic == "spelling":
                assert found <= {line.product_id}, where
            elif line.order_unit == "tin":
                assert line.product_id in found, where  # "sarson tel" alone is also sold in bottles
            else:
                assert found == {line.product_id}, where
            if line.product_id and line.order_unit is None:
                units = [u.unit for u in shop.get_product(line.product_id).units]
                assert len(units) > 1 and (line.unit is None or shop.find_unit(line.unit) not in units), where


def test_written_words_are_in_the_message(all_cases):
    for case in all_cases:
        text = case.message.text.casefold()
        for words in [case.customer, *(w for l in case.lines for w in (l.item, l.unit))]:
            assert words is None or words.casefold() in text, (case.message_id, words)


def test_who_is_ordering(cases):
    assert cases["M001"].customer_id == "sharma-kirana"  # from the phone number
    assert cases["M067"].customer_id == "sharma-sweets"  # from the message
    assert cases["M068"].customer_id is None             # two customers are Sharma ji
    assert cases["M070"].customer_id is None             # a new customer


# What counts as right

def one(case, shop, item, quantity, unit):
    """Score a one-line answer."""
    return verdict(score(case, Form(True, (FormItem(item, quantity, unit),), case.customer), shop))


@pytest.mark.parametrize("item, quantity, unit, expected", [
    ("cheeni", 3, "bori", CORRECT),
    ("Cheeni", 3.0, "BORI", CORRECT),
    ("चीनी", "3", "sack", CORRECT),       # another of the shop's words for the same thing
    ("cheeni", 3, "kg", MISSED),
    ("cheeni", 3, "peti", CAUGHT),        # sugar is not sold by the peti
    ("cheeni", 3, None, CAUGHT),
    ("maida", 3, "bori", MISSED),
    ("cheenee", 3, "bori", CAUGHT),       # matches nothing
    (None, 3, "bori", CAUGHT),
    ("cheeni", -3, "bori", MISSED),
    ("cheenee", 30, "bori", MISSED),      # the name is caught, the quantity is not
])
def test_a_clear_line(shop, cases, item, quantity, unit, expected):
    assert one(cases["M057"], shop, item, quantity, unit) == expected


@pytest.mark.parametrize("item, expected", [
    ("chinni", CORRECT),  # as written
    ("cheeni", CORRECT),  # corrected to the right product
    ("chana", CAUGHT),
    ("besan", MISSED),
])
def test_a_spelling_mistake(shop, cases, item, expected):
    form = right_form(cases["M035"])
    form = Form(True, (FormItem(item, 2, "bori"), form.items[1]))
    assert verdict(score(cases["M035"], form, shop)) == expected


def test_vague_words_may_be_cut_anywhere_but_not_replaced(shop, cases):
    usual = cases["M054"]
    assert one(usual, shop, "pichli baar wala", None, None) == CORRECT
    assert one(usual, shop, "last order", None, None) == CAUGHT
    assert one(usual, shop, "cheeni", 2, "bori") == MISSED


def test_grams_may_be_given_as_kilos_but_not_mixed_up(shop, cases):
    case = cases["M032"]
    rest = right_form(case).items[1:]
    for quantity, unit, expected in [(500, "gram", CORRECT), (0.5, "kg", CORRECT), (500, "kg", MISSED)]:
        form = Form(True, (FormItem("jeera", quantity, unit), *rest))
        assert verdict(score(case, form, shop)) == expected


def test_a_product_sold_one_way_needs_no_unit(shop, cases):
    assert one(cases["M047"], shop, "aashirvaad atta 10kg", 5, None) == CORRECT
    assert one(cases["M047"], shop, "aashirvaad atta 10kg", 5, "packet") == CORRECT
    assert one(cases["M047"], shop, "aashirvaad atta", 5, None) == CAUGHT  # lost the size


def test_the_order_of_items_does_not_matter(shop, cases):
    form = right_form(cases["M022"])
    assert score(cases["M022"], Form(True, form.items[::-1]), shop) == ()


def test_a_missing_item_is_one_mistake_not_a_shift_of_all(shop, cases):
    form = right_form(cases["M022"])
    problems = score(cases["M022"], Form(True, form.items[1:]), shop)
    assert [p.what for p in problems] == ["left out: cheeni"]


def test_one_caught_mistake_does_not_excuse_a_missed_one(shop, cases):
    items = (FormItem("cheeni", None, "bori"), FormItem("haldi", 50, "kg"))
    assert verdict(score(cases["M001"], Form(True, items), shop)) == MISSED


# Orders in the shop's terms, for the Checker

def test_a_matched_order(shop, cases):
    case = cases["M057"]
    sugar = DraftLine("sugar", 3, "bori")
    assert score(case, Draft(True, (sugar,), "sharma-kirana"), shop) == ()
    for draft, expected in [
        (Draft(True, (sugar,), "sharma-sweets"), MISSED),
        (Draft(True, (sugar,), None), CAUGHT),
        (Draft(True, (DraftLine("sugar", 3, "kg"),), "sharma-kirana"), MISSED),
        (Draft(True, (DraftLine(None, 3, "bori"),), "sharma-kirana"), CAUGHT),
        (Draft(True, (sugar, DraftLine("maida", 1, "bori")), "sharma-kirana"), MISSED),
        (Draft(False), CAUGHT),
    ]:
        assert verdict(score(case, draft, shop)) == expected, draft


def test_an_unclear_product_must_stay_unclear(shop, cases):
    case = cases["M049"]  # "surf 5 packet dena"
    assert score(case, Draft(True, (DraftLine(None, 5, None),), "yadav-store"), shop) == ()
    assert verdict(score(case, Draft(True, (DraftLine("wheel-1kg", 5, "packet"),), "yadav-store"), shop)) == MISSED


# Running

def test_a_nonsense_quantity_counts_as_a_failed_read(shop, cases):
    report = run(lambda m: Reply(Form(True, (FormItem("cheeni", "a few", "bori"),))), [cases["M057"]], shop)
    assert (report.failed, report.results[0].verdict) == (1, CAUGHT)


def test_unreadable_records_stop_the_run(shop, cases):
    def read(message):
        raise RecordsUnavailable("gone")
    with pytest.raises(RecordsUnavailable):
        run(read, [cases["M001"]], shop)


def test_a_reader_sees_only_the_message(shop, cases):
    seen = []
    run(lambda m: seen.append(m) or Reply(Form(False)), cases.values(), shop)
    assert all(type(m) is Message for m in seen) and len(seen) == 70


# Files

HEADER = "message_id,topic,sender,customer,text,order\n"


@pytest.mark.parametrize("rows, complaint", [
    ("M1,t,,,x,2 | bori | cheeni", "row 2"),
    ("M1,t,,,x,2 | bori | cheeni | suger", "No product 'suger'"),
    ("M1,t,,,x,two | bori | cheeni | sugar", "row 2"),
    ("M1,t,,,x,2 | peti | cheeni | sugar", "not sold by the peti"),
    ("M1,t,,,x,", "no order given"),
    ("M1,t,,,x,not an order\nM1,t,,,y,not an order", "used twice"),
])
def test_a_wrong_row_is_named(shop, tmp_path, rows, complaint):
    path = tmp_path / "cases.csv"
    path.write_text(HEADER + rows + "\n", encoding="utf-8")
    with pytest.raises(BadCases, match=complaint):
        load(path, shop)


def test_changed_hidden_messages_are_refused(shop, tmp_path):
    path = tmp_path / "hidden.csv"
    path.write_bytes((HEADER + "H1,t,,,hello,not an order\n").encode())
    original = fingerprint(path)
    assert len(load_hidden(shop, path, original)) == 1
    path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))  # what Git does on Windows
    assert len(load_hidden(shop, path, original)) == 1
    path.write_bytes(path.read_bytes().replace(b"hello", b"hallo"))
    with pytest.raises(BadCases, match="fingerprint"):
        load_hidden(shop, path, original)


def test_the_fingerprint_is_committed():
    assert len(FINGERPRINT.read_text().strip()) == 64
