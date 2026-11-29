"""Turning tokens into money.

What it does: AI companies charge by the "token" (roughly 4 letters of
text), with one price for the text we send (input) and another, usually
higher, for the text that comes back (output). Prices are quoted per one
million tokens. This file looks up a model's price in the settings and works
out what one call cost.

Example with the placeholder price of the large stub model
(USD 3 in, USD 15 out, per million tokens):
    800 tokens in   ->  800 / 1,000,000 x 3   = USD 0.0024
    150 tokens out  ->  150 / 1,000,000 x 15  = USD 0.00225
    total                                     = USD 0.00465  (about PKR 1.30)

Why a table in settings: the brief leaves the model provider open. When one
is chosen, only GAT_MODEL_PRICES changes; no code does.
"""
from dataclasses import dataclass

from app.config import Settings

# Prices are quoted for this many tokens.
PER = 1_000_000


@dataclass(frozen=True)
class Price:
    """A model's price in US dollars per million tokens, for input and output."""

    input: float
    output: float


def price_for(settings: Settings, model: str) -> Price | None:
    """The price of `model` from the settings table, or None if it is not listed."""
    entry = settings.model_prices.get(model)
    if not entry:
        return None
    # A price must have both halves and neither may be negative; anything
    # else is treated as "no price", so a typo never produces a fake cost.
    try:
        price = Price(float(entry["input"]), float(entry["output"]))
    except (KeyError, TypeError, ValueError):
        return None
    if price.input < 0 or price.output < 0:
        return None
    return price


def price_call(price: Price | None, input_tokens: int, output_tokens: int) -> float | None:
    """What one call cost in US dollars, or None when the model has no price."""
    if price is None:
        return None
    return input_tokens / PER * price.input + output_tokens / PER * price.output


def to_pkr(settings: Settings, usd: float) -> float:
    """Dollars to Pakistani rupees, at the rate in settings."""
    return usd * settings.usd_to_pkr
