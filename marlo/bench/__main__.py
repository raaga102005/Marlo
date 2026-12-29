"""Score a reader on the test messages.

    python -m marlo.bench bad                       the reader that is wrong on purpose
    python -m marlo.bench marlo.reader:read         any function: Message in, Reply out
    python -m marlo.bench marlo.reader:read --hidden

Every answer and what was wrong with it goes to bench-results.csv. With --hidden only the
totals are shown, so that nobody tunes a reader on the hidden messages.
"""

import argparse
import csv
import importlib
import os
import sys
from pathlib import Path

from marlo.forms import Draft, Form, NotSetUp
from marlo.records import RecordsUnavailable, ShopRecords

from .bad_reader import bad_reader
from .cases import BadCases, load_hidden, load_open
from .scoring import CAUGHT, CORRECT, MISSED, Report, _show, run

RESULTS = Path("bench-results.csv")


def summary(report: Report) -> str:
    total = len(report.results)
    lines = [
        f"{total} messages",
        f"  Fully correct    {report.count(CORRECT):>4}",
        f"  Caught mistakes  {report.count(CAUGHT):>4}   wrong, but a person would be asked",
        f"  Missed mistakes  {report.count(MISSED):>4}   wrong, and nobody would be warned",
        f"  Cost per message    ${report.cost_usd / total:.5f}",
        f"  Time per message    {report.seconds / total:.2f} s",
    ]
    if report.failed:
        lines.append(f"  The reader failed on {report.failed} (counted as caught)")
    lines += ["", f"{'Topic':<16}{'correct':>8}{'caught':>8}{'missed':>8}"]
    for topic in dict.fromkeys(r.case.topic for r in report.results):
        lines.append(f"{topic:<16}" + "".join(f"{report.count(v, topic):>8}" for v in (CORRECT, CAUGHT, MISSED)))
    return "\n".join(lines)


def _answer(answer: Form | Draft | None) -> str:
    if answer is None:
        return "no answer"
    if not answer.is_order:
        return "not an order"
    rows = answer.items if isinstance(answer, Form) else answer.lines
    return "\n".join(
        " | ".join("?" if v is None else _show(v)
                   for v in (r.quantity, r.unit, r.item if isinstance(answer, Form) else r.product_id))
        for r in rows) or "no items"


def write_results(report: Report, path: Path) -> None:
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        out = csv.writer(f)
        out.writerow(["message_id", "topic", "text", "verdict", "problems", "answer", "cost_usd", "seconds"])
        for r in report.results:
            out.writerow([
                r.case.message_id, r.case.topic, r.case.message.text, r.verdict,
                "\n".join(f"{p.what} ({'caught' if p.caught else 'missed'})" for p in r.problems),
                _answer(r.answer), r.cost_usd, f"{r.seconds:.3f}"])


def main(arguments: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m marlo.bench", description="Score a reader on the test messages.")
    parser.add_argument("reader", help="'bad', or module:function")
    parser.add_argument("--hidden", action="store_true", help="use the hidden messages and show totals only")
    parser.add_argument("--pause", type=float, default=0, help="seconds to wait between messages")
    options = parser.parse_args(arguments)
    if options.reader != "bad" and ":" not in options.reader:
        parser.error("give the reader as module:function, such as marlo.reader:read")
    if options.reader == "bad" and options.hidden:
        parser.error("the bad reader only knows the open messages")

    with ShopRecords() as shop:
        cases = (load_hidden if options.hidden else load_open)(shop)
        if options.reader == "bad":
            read = bad_reader(cases)
        else:
            module, _, name = options.reader.partition(":")
            sys.path.insert(0, os.getcwd())
            read = getattr(importlib.import_module(module), name)
        report = run(read, cases, shop, options.pause)

    print(summary(report))
    if options.hidden:
        return
    wrong = [r for r in report.results if r.problems]
    if wrong:
        print("\nWhat went wrong")
    for r in wrong:
        print(f"{r.case.message_id}  {r.verdict:<7} " + "; ".join(p.what for p in r.problems))
    write_results(report, RESULTS)
    print(f"\nEvery answer is in {RESULTS}")


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")  # Hindi on older Windows consoles
    try:
        main()
    except (BadCases, NotSetUp, RecordsUnavailable) as e:
        sys.exit(str(e))
