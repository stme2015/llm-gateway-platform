from dataclasses import dataclass

from shared.settings import settings


@dataclass(frozen=True)
class Price:
    """Price of one million tokens."""

    input: float
    output: float
    currency: str
    source: str
    date: str
    estimated: bool = False

    def in_rupees(self) -> tuple[float, float]:
        rate = settings.usd_to_inr if self.currency == "USD" else 1
        return self.input * rate, self.output * rate


LITELLM = "LiteLLM public price list"

PRICES = {
    "openai/gpt-oss-120b": Price(0.33, 0.71, "USD", LITELLM, "2026-12-26"),
    "openai/gpt-oss-20b": Price(0.17, 0.36, "USD", LITELLM, "2026-12-26"),
    "gemini-3.5-flash-lite": Price(0.30, 2.50, "USD", LITELLM, "2026-12-26"),
    "sarvam-105b": Price(
        15, 60, "INR", "given by the owner; LiteLLM shows about 10 / 25 rupees", "2026-12-27"
    ),
    "evon-v3.5": Price(
        18.81,
        18.81,
        "INR",
        "Gnani account, blended rate from 4 requests and a rounded cost",
        "2026-12-27",
        estimated=True,
    ),
}

# Makes vectors for the cache. It never answers a customer, so it is not in the list above.
# It writes nothing, so there is no output price.
VECTOR_PRICES = {
    "gemini-embedding-2": Price(0.20, 0, "USD", "Google's price page", "2026-12-27"),
}


def rupees(model: str) -> tuple[float, float]:
    if model in PRICES:
        return PRICES[model].in_rupees()
    if model in VECTOR_PRICES:
        return VECTOR_PRICES[model].in_rupees()
    # A model without a price is charged at the highest known one, so it is never free.
    known = [price.in_rupees() for price in PRICES.values()]
    return max(i for i, _ in known), max(o for _, o in known)


def cost(model: str, input_tokens: int, output_tokens: int) -> int:
    """Returns millionths of a rupee, because whole numbers add up without rounding errors."""
    input_price, output_price = rupees(model)
    # Rupees per million tokens is the same number as millionths of a rupee per token.
    return round(input_tokens * input_price + output_tokens * output_price)


def cheapest_first(model: str) -> tuple[bool, float]:
    """A sort key. Models with an estimated price, or none, go last."""
    unsure = model not in PRICES or PRICES[model].estimated
    return unsure, sum(rupees(model))
