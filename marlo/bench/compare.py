"""Compare AI models on the open test messages: Reader and Checker together, one model after another.

    python -m marlo.bench.compare --pause 5                 every model in PRICES, three of them
    python -m marlo.bench.compare gemini-3.8-flash --pause 5

Three models are 210 calls. The table is also written to model-comparison.md. A model whose limit
runs out is reported as not finished, and is never given a score from part of the messages.
"""

import argparse
import sys
from collections.abc import Callable, Iterable
from pathlib import Path

from marlo.checker import check
from marlo.forms import Message, NotSetUp, Reply
from marlo.reader import PRICES, make_reader
from marlo.records import RecordsUnavailable, ShopRecords

from .cases import Case, load_open
from .scoring import CAUGHT, CORRECT, MISSED, Report, run

TABLE = Path("model-comparison.md")


def compare(models: Iterable[str], cases: list[Case], shop: ShopRecords, pause: float = 0,
            reader_for: Callable[[str], Callable[[Message], Reply]] = make_reader) -> dict[str, Report | str]:
    """A report for each model, or why it has none."""
    results: dict[str, Report | str] = {}
    for model in models:
        try:
            reader = reader_for(model)

            def read(message: Message) -> Reply:
                reply = reader(message)
                return Reply(check(reply.answer, message.sender, shop).draft, reply.cost_usd)

            results[model] = run(read, cases, shop, pause)
        except NotSetUp as e:
            results[model] = str(e)
    return results


def table(results: dict[str, Report | str]) -> str:
    rows = ["| Model | Correct | Caught | Missed | No answer | Cost per message | Seconds per message |",
            "| --- | --- | --- | --- | --- | --- | --- |"]
    for model, report in results.items():
        if isinstance(report, str):
            rows.append(f"| {model} | not finished: {' '.join(report.split())[:120].replace('|', '/')} | | | | | |")
            continue
        total = len(report.results)
        rows.append(f"| {model} | {report.count(CORRECT)} of {total} | {report.count(CAUGHT)} | {report.count(MISSED)} "
                    f"| {report.failed} | ${report.cost_usd / total:.5f} | {report.seconds / total:.1f} |")
    return "\n".join(rows)


def main(arguments: list[str]) -> str:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("models", nargs="*", default=list(PRICES))
    parser.add_argument("--pause", type=float, default=5, help="seconds between messages (5)")
    o = parser.parse_args(arguments)
    with ShopRecords() as shop:
        found = table(compare(o.models, load_open(shop), shop, o.pause))
    TABLE.write_text(found + "\n", encoding="utf-8")
    return found


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    try:
        print(main(sys.argv[1:]))
    except (NotSetUp, RecordsUnavailable) as e:
        sys.exit(str(e))
