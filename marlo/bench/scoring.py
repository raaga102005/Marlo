"""Compare answers with the correct ones.

Every message ends as one of three:

    correct  everything is right, including what was left blank for a person
    caught   something is wrong, but each wrong part was left blank or matches nothing,
             so the order stops and a person sees it
    missed   something is wrong and nothing would have warned anyone
"""

import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from decimal import Decimal

from marlo.forms import Draft, DraftLine, Form, FormItem, Message, NotSetUp, Reply
from marlo.records import RecordsUnavailable, ShopRecords
from marlo.records.lookups import _words

from .cases import Case, Line

CORRECT, CAUGHT, MISSED = "correct", "caught", "missed"


@dataclass(frozen=True)
class Problem:
    what: str
    caught: bool


@dataclass(frozen=True)
class Result:
    case: Case
    answer: Form | Draft | None  # None when the reader failed
    problems: tuple[Problem, ...]
    cost_usd: Decimal = Decimal(0)
    seconds: float = 0.0

    @property
    def verdict(self) -> str:
        if not self.problems:
            return CORRECT
        return CAUGHT if all(p.caught for p in self.problems) else MISSED


@dataclass(frozen=True)
class Report:
    results: tuple[Result, ...] = field(default=())

    def count(self, verdict: str, topic: str | None = None) -> int:
        return sum(r.verdict == verdict and topic in (None, r.case.topic) for r in self.results)

    @property
    def failed(self) -> int:
        return sum(r.answer is None for r in self.results)

    @property
    def cost_usd(self) -> Decimal:
        return sum((r.cost_usd for r in self.results), Decimal(0))

    @property
    def seconds(self) -> float:
        return sum(r.seconds for r in self.results)


# A form, in the customer's words

def _product_ids(text: str | None, shop: ShopRecords) -> set[str]:
    return {p.product_id for p in shop.find_product(text)} if text else set()


def _same_name(line: Line, got: FormItem, case: Case, shop: ShopRecords) -> bool:
    if line.item is None or got.item is None:
        return line.item is got.item
    if _words(line.item) == _words(got.item):
        return True
    found = _product_ids(got.item, shop)
    meant = {line.product_id} if line.product_id else _product_ids(line.item, shop)
    if meant:  # another of the shop's names for exactly the same product or choice of products
        return found == meant
    # "wahi pichli baar wala": any of the message's own words will do, if they match no product
    words = set(_words(got.item))
    return not found and bool(words) and words <= set(_words(case.message.text))


def _compare_form_line(line: Line, got: FormItem, case: Case, shop: ShopRecords) -> list[tuple[str, Problem]]:
    wrong = []
    if not _same_name(line, got, case, shop):
        wrong.append(("item", Problem(f"item: {got.item} instead of {line.item}",
                                      len(_product_ids(got.item, shop)) != 1)))
    unit = shop.find_unit(got.unit) if got.unit else None
    if (got.quantity, unit) == (line.order_quantity, line.order_unit) and unit:
        return wrong  # "0.5 kg" for "500 gram"
    if got.quantity != line.quantity:
        wrong.append(("quantity", Problem(
            f"{line.item}: quantity {_show(got.quantity)} instead of {_show(line.quantity)}",
            got.quantity is None)))
    allowed = {shop.find_unit(line.unit) if line.unit else None}
    if line.quantity == line.order_quantity:  # not for "500 gram", where the shop's unit is kg
        allowed.add(line.order_unit)
    same_unit = _words(got.unit or "") == _words(line.unit or "") or unit is not None and unit in allowed
    if not same_unit:
        sold = not line.product_id or unit in [u.unit for u in shop.get_product(line.product_id).units]
        wrong.append(("unit", Problem(
            f"{line.item}: unit {_show(got.unit)} instead of {_show(line.unit)}", unit is None or not sold)))
    return wrong


def _extra_form_line(got: FormItem, shop: ShopRecords) -> Problem:
    return Problem(f"added: {_show(got.quantity)} {got.unit} {got.item}",
                   got.quantity is None or got.unit is None or len(_product_ids(got.item, shop)) != 1)


# An order, in the shop's terms

def _compare_draft_line(line: Line, got: DraftLine, case: Case, shop: ShopRecords) -> list[tuple[str, Problem]]:
    name, wrong = line.item, []
    for part, right, answer in [
            ("item", line.product_id, got.product_id),
            ("quantity", line.order_quantity, got.quantity),
            ("unit", line.order_unit, got.unit)]:
        if answer == right or (part == "unit" and answer is None and line.product_id is None):
            continue
        wrong.append((part, Problem(
            f"{name}: {'product' if part == 'item' else part} {_show(answer)} instead of {_show(right)}",
            answer is None)))
    return wrong


def _extra_draft_line(got: DraftLine, shop: ShopRecords) -> Problem:
    return Problem(f"added: {_show(got.quantity)} {got.unit} {got.product_id}",
                   None in (got.product_id, got.quantity, got.unit))


def _show(value) -> str:
    return "blank" if value is None else f"{value:f}" if isinstance(value, Decimal) else str(value)


WEIGHT = {"item": 4, "quantity": 2, "unit": 1}


def _compare_lines(case: Case, answers: Iterable, compare: Callable, extra: Callable,
                   shop: ShopRecords) -> list[Problem]:
    """Pair each expected line with the answer most like it, in any order, then list what differs."""
    answers = list(answers)
    pairs = []
    for i, line in enumerate(case.lines):
        for j, got in enumerate(answers):
            wrong = compare(line, got, case, shop)
            pairs.append((sum(WEIGHT[part] for part, _ in wrong), abs(i - j), i, j, wrong))
    lines_left, answers_left, problems = set(range(len(case.lines))), set(range(len(answers))), []
    for _, _, i, j, wrong in sorted(pairs, key=lambda p: p[:4]):
        if i in lines_left and j in answers_left:
            lines_left.remove(i)
            answers_left.remove(j)
            problems += [p for _, p in wrong]
    problems += [Problem(f"left out: {case.lines[i].item}", False) for i in sorted(lines_left)]
    problems += [extra(answers[j], shop) for j in sorted(answers_left)]
    return problems


def score(case: Case, answer: Form | Draft, shop: ShopRecords) -> tuple[Problem, ...]:
    """Everything wrong with one answer; empty when it is fully correct."""
    if isinstance(answer, Form):
        lines, compare, extra = answer.items, _compare_form_line, _extra_form_line
    elif isinstance(answer, Draft):
        lines, compare, extra = answer.lines, _compare_draft_line, _extra_draft_line
    else:
        raise TypeError(f"Expected a Form or a Draft, not {type(answer).__name__}")

    if not answer.is_order:
        # A person reads whatever is called "not an order", so an order lost here is caught.
        return (Problem("called not an order", True),) if case.is_order else ()
    if not lines:
        return (Problem("no items", True),)
    problems = _compare_lines(case, lines, compare, extra, shop)
    if not case.is_order:
        return tuple(problems)

    if isinstance(answer, Form):
        same = _words(answer.customer or "") == _words(case.customer or "")
        if not same and case.customer and answer.customer:
            same = shop.find_customer(answer.customer) == shop.find_customer(case.customer) != []
        if not same:
            known = shop.find_customer(answer.customer) if answer.customer else []
            problems.append(Problem(f"customer: {_show(answer.customer)} instead of {_show(case.customer)}",
                                    len(known) != 1))
    elif answer.customer_id != case.customer_id:
        problems.append(Problem(f"customer: {_show(answer.customer_id)} instead of {_show(case.customer_id)}",
                                answer.customer_id is None))
    return tuple(problems)


def run(read: Callable[[Message], Reply], cases: Iterable[Case], shop: ShopRecords, pause: float = 0) -> Report:
    """Give each message to `read` and score its answers. `read` never sees the correct ones.

    `pause` waits that many seconds between messages, for an AI that limits calls per minute.
    """
    results = []
    for case in cases:
        if results and pause:
            time.sleep(pause)
        started = time.perf_counter()
        try:
            reply = read(case.message)
        except (RecordsUnavailable, NotSetUp):
            raise  # these would fail every message and say nothing about the reader
        except Exception as e:
            # A failed read goes to a person to type in, so nothing wrong gets through.
            results.append(Result(case, None, (Problem(f"reader failed: {e}", True),),
                                  seconds=time.perf_counter() - started))
            continue
        seconds = time.perf_counter() - started
        results.append(Result(case, reply.answer, score(case, reply.answer, shop), reply.cost_usd, seconds))
    return Report(tuple(results))
