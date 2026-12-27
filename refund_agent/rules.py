"""Decides about a refund from the order table. No AI and no customer text is used here."""

from dataclasses import dataclass

MAX_DAYS = 7
MAX_MINUTES_LATE = 60
MAX_AUTOMATIC_INR = 500


@dataclass(frozen=True)
class Decision:
    status: str  # "refunded", "waiting_for_human" or "refused"
    reason: str
    amount_inr: int = 0


def decide(order) -> Decision:
    if order["status"] == "on_the_way":
        return Decision("refused", "The order is still on the way.")
    if order["due_days_ago"] > MAX_DAYS:
        return Decision("refused", f"The order is older than {MAX_DAYS} days.")

    if order["status"] == "never_came":
        reason, amount = "The order never came.", order["price_inr"]
    elif order["minutes_late"] > MAX_MINUTES_LATE:
        reason = f"The order came {order['minutes_late']} minutes late."
        amount = order["price_inr"]
    elif order["problem"]:
        reason = f"This item was {order['problem']}: {order['problem_item']}."
        amount = order["problem_price_inr"]
    else:
        return Decision(
            "refused",
            "Our records show a complete delivery that was not more than"
            f" {MAX_MINUTES_LATE} minutes late.",
        )
    status = "refunded" if amount <= MAX_AUTOMATIC_INR else "waiting_for_human"
    return Decision(status, reason, amount)
