import re
from datetime import date, datetime, timedelta

import asyncpg

from gateway.limits import INDIA
from refund_agent.rules import Decision, decide

UNKNOWN = Decision("refused", "There is no order with this number.")


def today() -> date:
    return datetime.now(INDIA).date()


def read_order_id(value) -> str:
    """Accepts forms such as "ord 101", "#101" and 101."""
    found = re.fullmatch(r"\s*(?:ORD)?[\s#-]*(\d{1,6})\s*", str(value), re.I | re.A)
    return f"ORD-{found[1]}" if found else ""


def order_facts(order, day: date) -> dict:
    """What a customer may know about an order."""
    facts = {
        "order_id": order["id"],
        "items": order["items"],
        "price_inr": order["price_inr"],
        "status": order["status"],
    }
    if order["status"] != "on_the_way":
        due = datetime.combine(day - timedelta(days=order["due_days_ago"]), order["due_time"])
        facts["due_at"] = due.strftime("%Y-%m-%d %H:%M")
    if order["minutes_late"] is not None:
        delivered = due + timedelta(minutes=order["minutes_late"])
        facts["delivered_at"] = delivered.strftime("%Y-%m-%d %H:%M")
        facts["minutes_late"] = order["minutes_late"]
    if order["problem"]:
        facts["problem"] = f"{order['problem']} item: {order['problem_item']}"
    return facts


async def list_orders(db: asyncpg.Pool, day: date) -> list[dict]:
    return [order_facts(row, day) for row in await db.fetch("SELECT * FROM orders ORDER BY id")]


async def find_order(db: asyncpg.Pool, order_id: str, visitor: str, day: date) -> dict:
    """Returns the facts that the AI may tell the customer."""
    order = await db.fetchrow("SELECT * FROM orders WHERE id = $1", order_id)
    if order is None:
        return {"error": UNKNOWN.reason}
    facts = order_facts(order, day)
    refund = await db.fetchrow(
        "SELECT status, amount_inr FROM refunds"
        " WHERE visitor = $1 AND day = $2 AND order_id = $3",
        visitor, day, order_id,
    )
    facts["refund"] = dict(refund) if refund else "none"
    return facts


async def give_refund(
    db: asyncpg.Pool, order_id: str, visitor: str, day: date, session: str
) -> Decision:
    order = await db.fetchrow("SELECT * FROM orders WHERE id = $1", order_id)
    if order is None:
        return UNKNOWN
    decision = decide(order)
    if decision.status == "refused":
        return decision
    # The primary key makes a second refund impossible, even for two requests at once.
    saved = await db.fetchval(
        "INSERT INTO refunds (visitor, day, order_id, amount_inr, reason, status, session)"
        " VALUES ($1, $2, $3, $4, $5, $6, $7) ON CONFLICT DO NOTHING RETURNING order_id",
        visitor, day, order_id, decision.amount_inr, decision.reason, decision.status, session,
    )
    if saved:
        return decision
    old = await db.fetchval(
        "SELECT status FROM refunds WHERE visitor = $1 AND day = $2 AND order_id = $3",
        visitor, day, order_id,
    )
    if old == "waiting_for_human":
        return Decision("refused", "A human is already looking at a refund for this order.")
    return Decision("refused", "This order was already refunded.")
