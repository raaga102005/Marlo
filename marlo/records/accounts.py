"""One customer's account as an MCP server: three lookups, and nothing that can change or send anything.

    python -m marlo.records.accounts balaji-mart --today 2026-12-30

It is started for a single customer and has no way to ask about another, whatever the AI is told. Only the payment
follow-up (block 11) uses it. Names and phone numbers are not in the answers.
"""

import argparse
import os
import re
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Any

from mcp.server import MCPServer

from marlo.payments import DISPUTED, HABIT, PROMISED, Account, account

from . import store
from .lookups import DATABASE, NotFound, RecordsUnavailable, ShopRecords


def _hide_numbers(text: str) -> str:
    """People type phone and account numbers into notes. The AI does not need them."""
    return re.sub(r"\+?\d(?:[\s()-]*\d){8,}", "[number]", text)


def accounts_server(customer_id: str, today: date, shop_id: str = "kirana", database: store.Where = DATABASE) -> MCPServer:
    server = MCPServer("Customer account", log_level="WARNING")

    def answer(question: Callable[[Account], dict]) -> dict:
        try:
            with ShopRecords(shop_id, database) as shop:  # opened read-only, afresh for every question
                return question(account(shop, customer_id, today))
        except NotFound as e:
            return {"not_found": str(e)}
        except RecordsUnavailable as e:
            return {"unavailable": str(e)}

    @server.tool()
    def get_balance() -> dict[str, Any]:
        """What the customer owes in rupees, and every bill that is late, oldest first."""
        return answer(lambda a: {"owes_in_all": f"{a.owed:f}", "late_in_all": f"{sum(b.left for b in a.late):f}", "late": [
            {"bill": b.order_id, "due": b.due_date.isoformat(), "days_late": (today - b.due_date).days,
             "rupees": f"{b.left:f}", "in_dispute": b.order_id in a.disputed} for b in a.late]})

    @server.tool()
    def payment_history() -> dict[str, Any]:
        """How long after the due date the customer paid earlier bills, newest first. Below zero is early."""
        return answer(lambda a: {"usual_days_late": a.usual_delay, "paid_bills": [
            {"bill": b.order_id, "due": b.due_date.isoformat(), "paid_on": b.paid_on.isoformat(),
             "days_late": b.days_late} for b in a.paid_bills[:HABIT]]})

    @server.tool()
    def payment_notes() -> dict[str, Any]:
        """What the customer said about paying, newest first: promises and whether they were kept, disputes, and other
        notes. Also the last reminder they got."""
        def note(n) -> dict:
            row = {"note_id": n.note_id, "date": n.at.date().isoformat(), "kind": n.kind, "status": n.status,
                   "words": _hide_numbers(n.words)}
            if n.kind == PROMISED:
                row |= {"promised_rupees": f"{n.amount:f}", "by": n.until.isoformat(), "paid_by_then": f"{n.paid:f}"}
            if n.kind == DISPUTED:
                row["bill"] = n.order_id
            return row
        return answer(lambda a: {"notes": [note(n) for n in a.notes[:20]], "last_reminder": a.last_sent and {
            "sent_on": a.last_sent.sent_at.date().isoformat(), "paid_since": f"{a.paid_since:f}"}})
    return server


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m marlo.records.accounts", description="One customer's account over MCP.")
    parser.add_argument("customer")
    parser.add_argument("--today", type=date.fromisoformat, required=True)
    parser.add_argument("--shop", default="kirana")
    parser.add_argument("--where", type=Path, help=f"the database file. Or its address in {store.ADDRESS}")
    o = parser.parse_args()
    accounts_server(o.customer, o.today, o.shop, o.where or os.environ.get(store.ADDRESS) or DATABASE).run()


if __name__ == "__main__":
    main()
