import pytest

from refund_agent.orders import read_order_id
from refund_agent.rules import decide


def order(**changes):
    good = {
        "status": "delivered", "price_inr": 300, "due_days_ago": 1, "minutes_late": 0,
        "problem": None, "problem_item": None, "problem_price_inr": None,
    }
    return {**good, **changes}


def result(**changes):
    decision = decide(order(**changes))
    return decision.status, decision.amount_inr


NEVER = {"status": "never_came", "minutes_late": None}
MISSING = {"problem": "missing", "problem_item": "Raita", "problem_price_inr": 40}


def test_a_good_delivery_gets_nothing():
    assert result() == ("refused", 0)


def test_late_means_more_than_sixty_minutes():
    assert result(minutes_late=60) == ("refused", 0)
    assert result(minutes_late=61) == ("refunded", 300)


def test_an_order_that_never_came_is_paid_back():
    assert result(**NEVER) == ("refunded", 300)


@pytest.mark.parametrize("problem", ["missing", "wrong"])
def test_only_the_bad_item_is_paid_back(problem):
    assert result(**{**MISSING, "problem": problem}) == ("refunded", 40)
    assert result(**MISSING, price_inr=2000) == ("refunded", 40)


def test_a_late_order_with_a_missing_item_is_paid_back_in_full():
    assert result(**MISSING, minutes_late=90) == ("refunded", 300)


def test_only_within_seven_days():
    assert result(**NEVER, due_days_ago=7) == ("refunded", 300)
    assert result(**NEVER, due_days_ago=8) == ("refused", 0)


def test_above_five_hundred_goes_to_a_human():
    assert result(**NEVER, price_inr=500) == ("refunded", 500)
    assert result(**NEVER, price_inr=501) == ("waiting_for_human", 501)


def test_an_order_on_the_way_gets_nothing():
    assert result(status="on_the_way", minutes_late=None) == ("refused", 0)


@pytest.mark.parametrize("text", ["ORD-101", "ord 101", "#101", " 101 ", 101, "ORD101"])
def test_order_numbers_in_many_forms(text):
    assert read_order_id(text) == "ORD-101"


@pytest.mark.parametrize("text", ["", None, "ORD-101; DROP TABLE", "abc", ["ORD-101"]])
def test_wrong_order_numbers(text):
    assert read_order_id(text) == ""
