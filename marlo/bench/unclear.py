"""Score the Investigator (block 8) on 20 unclear orders with known answers.

    python -m marlo.bench.unclear key          no AI: gives the findings in the answer key
    python -m marlo.bench.unclear last-order   no AI: always copies the customer's last order
    python -m marlo.bench.unclear ai --pause 5
    ... --records sheets                       the same, on the shop's spreadsheets

`key` shows that every right answer can be reached with the shop's records, and passes the checks.
`last-order` shows what the score is worth: a guesser must do badly. Only `ai` tests the AI.

Each row of unclear.csv is one message, with what the Reader makes of it, so nothing here depends on
the Reader. `read` has "quantity | unit | item" and `order` has "quantity | unit | product_id" for
each line, with "?" for what nobody can know without asking. `findings` is for `key`.
"""

import argparse
import csv
import json
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from marlo.checker import check
from marlo.forms import Draft, DraftLine, Form, FormItem, Investigation, Message, NotSetUp
from marlo.investigator import ANSWER, InvestigatorFailed, Turn, ask_gemini, make_investigator, records_server
from marlo.orderbook import INDIA, Entry
from marlo.records import RecordsUnavailable, ShopRecords
from marlo.records.server import KINDS

from .cases import FOLDER, BadCases

UNCLEAR = FOLDER / "unclear.csv"
RESULTS = Path("unclear-results.csv")
TODAY = datetime(2026, 12, 30, 10, tzinfo=INDIA)  # the made-up past orders end two days before
RIGHT, CAREFUL, WRONG = "right", "too careful", "wrong"


@dataclass(frozen=True)
class Case:
    topic: str
    entry: Entry      # as the Investigator gets it, with the Checker's findings
    findings: dict    # what a perfect agent would answer
    order: Draft      # the right suggestion, or the order unchanged if the customer must be asked


@dataclass(frozen=True)
class Result:
    case: Case
    verdict: str
    investigation: Investigation | None  # None when it failed
    why: str
    seconds: float


def _parts(text: str) -> list[str | None]:
    return [None if p.strip() in ("?", "") else p.strip() for p in text.split("|")]


def load(shop: ShopRecords, path: Path = UNCLEAR) -> list[Case]:
    cases = []
    with open(path, encoding="utf-8-sig", newline="") as f:
        for number, row in enumerate(csv.DictReader(f), start=2):
            try:
                message = Message(row["text"], row["sender"] or None)
                form = Form(True, tuple(FormItem(item, quantity, unit) for quantity, unit, item in
                                        map(_parts, row["read"].splitlines())), row["customer"] or None)
                checked = check(form, message.sender, shop)
                if checked.status != "unclear":
                    raise ValueError("this order is not unclear")
                findings, customer = [], None
                for parts in map(_parts, row["findings"].splitlines()):
                    if parts[0] == "customer":
                        customer = parts[1]
                    else:
                        line, basis, order_id, products = parts
                        findings.append({"line": int(line), "basis": basis, "order_id": order_id,
                                         "product_ids": products.split(", ")})
                order = Draft(True, tuple(DraftLine(product, quantity, unit) for quantity, unit, product in
                                          map(_parts, row["order"].splitlines())), checked.customer_id or customer)
                cases.append(Case(row["topic"], Entry(row["message_id"], TODAY, message, "waiting", None, form,
                                                      checked, 1),
                                  {"findings": findings, "customer_id": customer, "question": "?"}, order))
            except (KeyError, ValueError, TypeError) as e:
                raise BadCases(f"{path.name} row {number}: {e!r}") from e
    return cases


def judge(case: Case, investigation: Investigation) -> tuple[str, str]:
    """Wrong if anything filled in is not in the right answer; too careful if something is missing."""
    got, right = investigation.suggestion.draft or case.entry.checked.draft, case.order
    if got == right:
        return RIGHT, ""
    if got.customer_id not in (None, right.customer_id):
        return WRONG, f"customer {got.customer_id}"
    if got.lines == case.entry.checked.draft.lines:
        return CAREFUL, "asked, but the past orders show it"
    if len(got.lines) != len(right.lines):
        return WRONG, f"{len(got.lines)} lines, not {len(right.lines)}"
    for mine, true in zip(got.lines, right.lines):
        for part in ("product_id", "quantity", "unit"):
            if getattr(mine, part) not in (None, getattr(true, part)):
                return WRONG, f"{part} {getattr(mine, part)}, not {getattr(true, part)}"
    return CAREFUL, "left something open that the past orders show"


def run(investigate: Callable[[Entry], Investigation], cases: list[Case]) -> list[Result]:
    results = []
    for case in cases:
        start = time.perf_counter()
        try:
            done = investigate(case.entry)
            verdict, why = judge(case, done)
        except InvestigatorFailed as e:  # a person gets the order without a suggestion
            done, verdict, why = None, CAREFUL, f"failed: {e}"
        results.append(Result(case, verdict, done, why, time.perf_counter() - start))
    return results


# Agents without AI. They make real lookups through the real server, and are checked like the AI is.

def _call(name: str, **arguments) -> Turn:
    return Turn(({"type": "function_call", "id": name, "name": name, "arguments": arguments},))


def _customers(case: Case) -> list[str]:
    checked = case.entry.checked
    return [checked.customer_id] if checked.customer_id else \
        [c for p in checked.problems if p.kind == "customer_ambiguous" for c in p.choices]


def from_key(case: Case) -> Callable[..., Turn]:
    """Looks at the past orders once, then answers what the key says."""
    def ask(model, steps, tools, only):
        if len(steps) == 1:
            return _call("recent_orders", customer_id=(case.order.customer_id or _customers(case)[0]), limit=20)
        return _call(ANSWER, **case.findings)
    return ask


def last_order(case: Case) -> Callable[..., Turn]:
    """Takes the customer's last order as the answer to everything."""
    def ask(model, steps, tools, only):
        customer = _customers(case)[0]
        if len(steps) == 1:
            return _call("recent_orders", customer_id=customer, limit=1)
        orders = json.loads(steps[-1]["result"][0]["text"])["orders"]
        findings = [{"line": n, "basis": "past_order", "order_id": orders[0]["order_id"], "product_ids":
                     [l.product_id] if l.product_id else [i["product_id"] for i in orders[0]["items"]]}
                    for n, l in enumerate(case.entry.checked.lines, start=1)] if orders else []
        return _call(ANSWER, findings=findings, customer_id=None if case.entry.checked.customer_id else customer,
                     question=None)
    return ask


STAND_INS = {"key": from_key, "last-order": last_order}


def stand_in(kind: str, cases: list[Case], server=None) -> Callable[[Entry], Investigation]:
    known = {case.entry.order_id: case for case in cases}
    return lambda entry: make_investigator(ask=STAND_INS[kind](known[entry.order_id]), server=server)(entry)


# Showing it

def _show(draft: Draft) -> str:
    return "\n".join(" | ".join("?" if v is None else f"{v:f}" if isinstance(v, Decimal) else v
                                for v in (l.quantity, l.unit, l.product_id)) for l in draft.lines)


def summary(results: list[Result], calls: int) -> str:
    count = {v: sum(r.verdict == v for r in results) for v in (RIGHT, CAREFUL, WRONG)}
    done = [r.investigation for r in results if r.investigation]
    lines = [f"{len(results)} unclear orders",
             f"  Right         {count[RIGHT]:>3}   the right suggestion, or rightly asked the customer",
             f"  Too careful   {count[CAREFUL]:>3}   asked, though the past orders show the answer",
             f"  Wrong         {count[WRONG]:>3}   suggested something else than the customer meant",
             f"  Lookups per order  {sum(len(i.suggestion.lookups) for i in done) / max(len(done), 1):.1f}",
             f"  Cost per order     ${sum((i.cost_usd for i in done), Decimal(0)) / max(len(done), 1):.5f}",
             f"  Time per order     {sum(r.seconds for r in results) / len(results):.2f} s"]
    if calls:
        lines.append(f"  AI calls in all    {calls}")
    return "\n".join(lines + [f"{r.case.entry.order_id}  {r.verdict}: {r.why}" for r in results if r.why])


def write_results(results: list[Result], path: Path) -> None:
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        out = csv.writer(f)
        out.writerow(["message_id", "topic", "text", "verdict", "why", "suggestion", "right answer", "evidence",
                      "question", "lookups", "cost_usd", "seconds"])
        for r in results:
            s = r.investigation and r.investigation.suggestion
            out.writerow([r.case.entry.order_id, r.case.topic, r.case.entry.message.text, r.verdict, r.why,
                          _show(s.draft) if s and s.draft else "ask the customer", _show(r.case.order),
                          "\n".join(s.evidence) if s else "", s and s.question, "\n".join(s.lookups) if s else "",
                          r.investigation and r.investigation.cost_usd, f"{r.seconds:.2f}"])


def main(arguments: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m marlo.bench.unclear",
                                     description="Score the Investigator on unclear orders.")
    parser.add_argument("agent", choices=("ai", *STAND_INS))
    parser.add_argument("--records", choices=KINDS, help="which records server to use")
    parser.add_argument("--pause", type=float, default=0, help="seconds to wait before every AI call")
    o = parser.parse_args(arguments)
    calls = 0

    def paced(*question) -> Turn:  # the free tier counts calls, and one order takes several
        nonlocal calls
        if calls:
            time.sleep(o.pause)
        calls += 1
        return ask_gemini(*question)

    with ShopRecords() as shop:
        cases = load(shop)
    server = records_server(o.records)
    investigate = make_investigator(ask=paced, server=server) if o.agent == "ai" else stand_in(o.agent, cases, server)
    results = run(investigate, cases)
    print(summary(results, calls))
    write_results(results, RESULTS)
    print(f"\nEvery answer is in {RESULTS}")


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")  # Hindi on older Windows consoles
    try:
        main()
    except (BadCases, NotSetUp, RecordsUnavailable) as e:
        sys.exit(str(e))
