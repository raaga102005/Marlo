"""Block 4, the Checker: matches a form to the shop's records, prices it and lists every problem.

    with ShopRecords() as shop:
        check(form, "+91 00000 00001", shop)   what the Reader made of a message
        check_draft(draft, shop)               an order a person corrected, or one about to be saved

Plain code only: the same order and the same records always give the same answer. Whatever is not
certain stays blank with a problem beside it. If the records cannot be read, RecordsUnavailable
comes through, so no order is ever checked against missing stock or credit.
"""

from collections import defaultdict
from dataclasses import replace
from decimal import ROUND_HALF_UP, Decimal

from marlo.forms import (ASK, DECIDE, NOTE, CheckedLine, CheckedOrder, Draft, Form, FormItem, Message,
                         Problem, Reply)
from marlo.matching import MEASURES, Matcher
from marlo.records import NotFound, ShopRecords
from marlo.records.lookups import Product, _words

# Weights the shop does not sell by, in kilos.
IN_KILOS = {"gram": Decimal("0.001"), "pav": Decimal("0.25")}
PAV = {"pav", "paav", "pao", "पाव"}
COUNTED = {"packet", "bottle", "tin", "piece"}  # base units that cannot be split
SMALLEST = Decimal("0.001")  # the records keep three decimals


def rupees(amount: Decimal) -> str:
    """₹1,25,000 the Indian way; paise only when there are any."""
    whole, _, paise = f"{abs(amount):.2f}".partition(".")
    head, tail = whole[:-3], whole[-3:]
    while head:
        head, tail = head[:-2], f"{head[-2:]},{tail}"
    return ("-" if amount < 0 else "") + "₹" + tail + (f".{paise}" if paise != "00" else "")


def _number(value: Decimal) -> str:
    text = f"{value:f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


# Matching a form

def in_kilos(unit: str) -> Decimal | None:
    """How many kilos one gram or pav is; None for any other word."""
    word = " ".join(_words(unit))
    return IN_KILOS.get("pav" if word in PAV else MEASURES.get(word, ""))


def _unit(item: FormItem, product: Product | None, shop: ShopRecords) -> tuple[Decimal | None, str | None, str | None]:
    """The quantity and unit in the shop's terms, and what kind of problem there is, if any."""
    known = shop.find_unit(item.unit) if item.unit else None
    if product is None:
        return item.quantity, known, None
    sold = [u.unit for u in product.units]
    if not item.unit:
        return (item.quantity, sold[0], None) if len(sold) == 1 else (item.quantity, None, "unit_missing")
    if known in sold:
        return item.quantity, known, None
    kilos = in_kilos(item.unit)
    if kilos and "kg" in sold:
        return item.quantity and item.quantity * kilos, "kg", None
    return item.quantity, None, "unit_not_sold" if known else "unit_unknown"


def _match_line(number: int, item: FormItem, matcher: Matcher,
                shop: ShopRecords) -> tuple[CheckedLine, list[Problem]]:
    problems, product = [], None
    said = f"“{item.item}”"
    if not item.item:
        problems.append(Problem(ASK, "item_missing", "The message does not say which product.", number))
    else:
        match = matcher.product(item.item, shop.find_unit(item.unit) if item.unit else None)
        found = [shop.get_product(id_) for id_ in match.ids]
        if len(found) == 1:
            product = found[0]
            if match.guessed:
                problems.append(Problem(NOTE, "spelling", f"Read {said} as {product.name}.", number))
        elif found:
            problems.append(Problem(ASK, "item_ambiguous", f"{said} could be "
                                    f"{', '.join(p.name for p in found[:-1])} or {found[-1].name}.",
                                    number, match.ids))
        else:
            problems.append(Problem(ASK, "item_unknown", f"{said} matches no product in the shop.", number))

    quantity, unit, trouble = _unit(item, product, shop)
    name = product.name if product else said if item.item else "this line"
    if quantity is None or quantity <= 0:
        quantity = None
        problems.append(Problem(ASK, "quantity_missing", f"No clear quantity for {name}.", number))
    if trouble:
        sold = " or ".join(u.unit for u in product.units)
        amount = f"{_number(quantity)} " if quantity else ""
        problems.append(Problem(ASK, trouble, {
            "unit_missing": f"{amount}{name}: {sold}? The message does not say.",
            "unit_not_sold": f"{name} is not sold by the {item.unit}, only by the {sold}.",
            "unit_unknown": f"“{item.unit}” is not a unit the shop knows. {name} is sold by the {sold}.",
        }[trouble], number))
    return CheckedLine(product and product.product_id, quantity, unit, item.item), problems


def _match_customer(form: Form, sender: str | None, matcher: Matcher,
                    shop: ShopRecords) -> tuple[str | None, list[Problem]]:
    """The phone number decides. A name in the message counts only when a clerk typed it in."""
    named = matcher.customer(form.customer) if form.customer else None
    if sender:
        found = shop.find_customer(sender)
        if len(found) != 1:
            return None, [Problem(DECIDE, "new_customer", "This phone number is not a customer's yet."
                                  if not found else "Several customers have this phone number.",
                                  choices=tuple(c.customer_id for c in found) or (named.ids if named else ()))]
        customer = found[0]
        if named and customer.customer_id not in named.ids:
            return customer.customer_id, [Problem(
                DECIDE, "other_customer", f"The number is {customer.name}'s, but the message names "
                f"“{form.customer}”.", choices=(customer.customer_id, *named.ids))]
        return customer.customer_id, []
    if not form.customer:
        return None, [Problem(ASK, "customer_missing", "Nobody is named as the customer.")]
    names = [shop.get_customer(id_).name for id_ in named.ids]
    if len(names) == 1:
        note = Problem(NOTE, "spelling", f"Read “{form.customer}” as {names[0]}.")
        return named.ids[0], [note] if named.guessed else []
    if names:
        return None, [Problem(ASK, "customer_ambiguous", f"“{form.customer}” could be "
                              f"{', '.join(names[:-1])} or {names[-1]}.", choices=named.ids)]
    return None, [Problem(ASK, "customer_unknown", f"“{form.customer}” matches no customer.")]


# Checking against the records

def _price(number: int, line: CheckedLine, shop: ShopRecords) -> tuple[CheckedLine, Decimal, list[Problem]]:
    """The line with its price, how much stock it needs, and anything that stops it being sold."""
    if line.product_id is None:
        return line, Decimal(0), []
    product = shop.get_product(line.product_id)
    line = replace(line, name=product.name)
    if line.unit is None or line.quantity is None:
        return line, Decimal(0), []
    unit = next(u for u in product.units if u.unit == line.unit)
    needs = line.quantity * unit.size
    if product.base_unit in COUNTED and needs != needs.to_integral_value():
        problem = Problem(ASK, "part_pack", f"{_number(line.quantity)} {line.unit} of {product.name} is "
                          f"{_number(needs)} {product.base_unit}, and a {product.base_unit} cannot be split.", number)
        return replace(line, quantity=None), Decimal(0), [problem]
    if line.quantity % SMALLEST:
        problem = Problem(ASK, "quantity_missing", f"{_number(line.quantity)} {line.unit} of {product.name} "
                          "is too exact to weigh.", number)
        return replace(line, quantity=None), Decimal(0), [problem]
    price = shop.get_price(product.product_id, line.unit)
    total = (line.quantity * price).quantize(Decimal("0.01"), ROUND_HALF_UP)
    return replace(line, price=price, total=total), needs, []


def _check_stock(needed: dict[str, Decimal], lines: dict[str, list[int]], shop: ShopRecords) -> list[Problem]:
    problems = []
    for product_id, amount in needed.items():
        stock = shop.check_stock(product_id)
        if amount <= stock.available:
            continue
        have = max(stock.available, Decimal(0))
        others = [p for p in shop.get_substitutes(product_id) if shop.check_stock(p.product_id).available > 0]
        text = (f"{shop.get_product(product_id).name}: {_number(amount)} {stock.base_unit} ordered, "
                f"{_number(have) if have else 'none'} available")
        text += f" ({_number(stock.promised)} promised to other orders)." if stock.promised else "."
        if others:
            text += f" The shop allows instead: {', '.join(p.name for p in others)}."
        problems.append(Problem(DECIDE, "short_stock", text, lines[product_id][0],
                                tuple(p.product_id for p in others)))
    return problems


def _check_credit(customer_id: str, total: Decimal, shop: ShopRecords) -> list[Problem]:
    balance = shop.get_balance(customer_id)
    left = balance.available - total
    if left >= 0:
        return []
    used = f"owes {rupees(balance.owed)}"
    if balance.promised:
        used += f" and has {rupees(balance.promised)} in orders not yet delivered"
    return [Problem(DECIDE, "over_credit",
                    f"{rupees(-left)} over the credit limit. {shop.get_customer(customer_id).name} {used}, "
                    f"this order is {rupees(total)}, and the limit is {rupees(balance.credit_limit)}.")]


def _check_records(lines: list[CheckedLine], customer_id: str | None, problems: list[Problem],
                   shop: ShopRecords) -> CheckedOrder:
    priced, needed, where = [], defaultdict(Decimal), defaultdict(list)
    for number, line in enumerate(lines):
        line, needs, trouble = _price(number, line, shop)
        priced.append(line)
        problems += trouble
        if line.product_id:
            where[line.product_id].append(number)
        if needs:
            needed[line.product_id] += needs
    for numbers in where.values():
        if len(numbers) > 1:
            problems.append(Problem(NOTE, "listed_twice",
                                    f"{priced[numbers[0]].name} is on {len(numbers)} lines.", numbers[1]))
    problems += _check_stock(needed, where, shop)  # all lines of a product together

    total = sum((l.total for l in priced if l.total is not None), Decimal(0))
    if customer_id:
        if not shop.recent_orders(customer_id, limit=1):
            problems.append(Problem(DECIDE, "new_customer",
                                    f"First order from {shop.get_customer(customer_id).name}."))
        problems += _check_credit(customer_id, total, shop)
    return CheckedOrder(True, tuple(priced), customer_id, total, tuple(problems))


def check(form: Form, sender: str | None, shop: ShopRecords) -> CheckedOrder:
    """Match what the Reader read, then check it. `sender` is the phone number it came from."""
    if not form.is_order:
        return CheckedOrder(False)
    matcher = Matcher(shop)
    lines, problems = [], []
    if not form.items:
        problems.append(Problem(ASK, "no_items", "The message orders something but names no product."))
    for number, item in enumerate(form.items):
        line, trouble = _match_line(number, item, matcher, shop)
        lines.append(line)
        problems += trouble
    customer_id, trouble = _match_customer(form, sender, matcher, shop)
    return _check_records(lines, customer_id, problems + trouble, shop)


def check_draft(draft: Draft, shop: ShopRecords) -> CheckedOrder:
    """Check an order that is already in the shop's terms, at today's price, stock and credit.

    Raises NotFound for a product, unit or customer the shop does not have: a program chose those
    from a list, so a wrong one is a fault and not something to ask the customer.
    """
    if not draft.is_order:
        return CheckedOrder(False)
    problems = [] if draft.lines else [Problem(ASK, "no_items", "The order is empty.")]
    if draft.customer_id is None:
        problems.append(Problem(ASK, "customer_missing", "The order has no customer."))
    else:
        shop.get_customer(draft.customer_id)
    lines = []
    for number, line in enumerate(draft.lines):
        quantity = line.quantity if line.quantity is not None and line.quantity > 0 else None
        if line.product_id is None:
            problems.append(Problem(ASK, "item_missing", "No product chosen.", number))
        else:
            product = shop.get_product(line.product_id)
            if line.unit is None:
                problems.append(Problem(ASK, "unit_missing", f"No unit chosen for {product.name}.", number))
            elif line.unit not in [u.unit for u in product.units]:
                raise NotFound(f"{product.name} is not sold by the {line.unit}")
        if quantity is None:
            problems.append(Problem(ASK, "quantity_missing", "No quantity given.", number))
        lines.append(CheckedLine(line.product_id, quantity, line.unit))
    return _check_records(lines, draft.customer_id, problems, shop)


def read_and_check(message: Message) -> Reply:
    """Reader and Checker together, for the test bench."""
    from marlo.reader import read
    reply = read(message)
    with ShopRecords() as shop:
        return Reply(check(reply.answer, message.sender, shop).draft, reply.cost_usd)
