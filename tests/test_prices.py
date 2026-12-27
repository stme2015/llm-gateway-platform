import pytest

from gateway.prices import PRICES, cheapest_first, cost, rupees
from shared.settings import settings
from tests.fakes import ALL

MILLION = 1_000_000


@pytest.fixture(autouse=True)
def fixed_rate(monkeypatch):
    monkeypatch.setattr(settings, "usd_to_inr", 94)


@pytest.mark.parametrize(
    "model, input_price, output_price",
    [
        ("openai/gpt-oss-120b", 0.33 * 94, 0.71 * 94),
        ("openai/gpt-oss-20b", 0.17 * 94, 0.36 * 94),
        ("gemini-3.5-flash-lite", 0.30 * 94, 2.50 * 94),
        ("gemini-embedding-2", 0.20 * 94, 0),
        ("sarvam-105b", 15, 60),
        ("evon-v3.5", 18.81, 18.81),
    ],
)
def test_cost_of_a_million_tokens_in_rupees(model, input_price, output_price):
    assert cost(model, MILLION, 0) / MILLION == pytest.approx(input_price)
    assert cost(model, 0, MILLION) / MILLION == pytest.approx(output_price)


def test_dollar_rate_comes_from_settings(monkeypatch):
    monkeypatch.setattr(settings, "usd_to_inr", 100)
    assert cost("openai/gpt-oss-120b", MILLION, 0) == 33 * MILLION
    assert cost("sarvam-105b", MILLION, 0) == 15 * MILLION


def test_estimated_price_goes_last_even_when_it_is_low():
    assert sum(rupees("evon-v3.5")) < min(sum(rupees(m)) for m in PRICES if m != "evon-v3.5")
    assert sorted(PRICES, key=cheapest_first)[-1] == "evon-v3.5"


def test_unknown_model_is_not_free():
    assert cost("no-such-model", 10, 10) >= max(cost(m, 10, 10) for m in PRICES)
    assert cheapest_first("no-such-model")[0] is True


def test_every_price_has_a_source_and_every_model_has_a_price():
    assert all(p.source and p.date for p in PRICES.values())
    assert all(p.model in PRICES for p in ALL)
