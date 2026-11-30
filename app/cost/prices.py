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
# dataclass = a simple box of named values.
from dataclasses import dataclass

# Settings holds the price table (GAT_MODEL_PRICES) and the dollar rate.
from app.config import Settings

# Prices are quoted for this many tokens.
# (The underscores just make the number easier to read: one million.)
PER = 1_000_000


# A small box holding one model's two prices. frozen=True: cannot be changed later.
@dataclass(frozen=True)
class Price:
    """A model's price in US dollars per million tokens, for input and output."""

    # Dollars per million tokens we send.
    input: float
    # Dollars per million tokens the AI writes back.
    output: float


# Look up a model's price, e.g. price_for(settings, "openai/gpt-oss-20b").
def price_for(settings: Settings, model: str) -> Price | None:
    """The price of `model` from the settings table, or None if it is not listed."""
    # Find the model in the price table. Gives nothing if it is not there.
    entry = settings.model_prices.get(model)
    # Not in the table: we do not know its price.
    if not entry:
        return None
    # A price must have both halves and neither may be negative; anything
    # else is treated as "no price", so a typo never produces a fake cost.
    try:
        # Read both numbers. float() turns "3" or 3 into the number 3.0.
        price = Price(float(entry["input"]), float(entry["output"]))
    # A half is missing, or is not a number (e.g. "three"): treat as unknown.
    except (KeyError, TypeError, ValueError):
        return None
    # Negative prices make no sense: treat as unknown.
    if price.input < 0 or price.output < 0:
        return None
    # The price is fine.
    return price


# Work out what one AI call cost in dollars.
def price_call(price: Price | None, input_tokens: int, output_tokens: int) -> float | None:
    """What one call cost in US dollars, or None when the model has no price."""
    # Unknown price: we cannot say what it cost.
    if price is None:
        return None
    # (tokens sent / 1 million x input price) + (tokens received / 1 million x output price)
    return input_tokens / PER * price.input + output_tokens / PER * price.output


# Convert dollars into Pakistani rupees.
def to_pkr(settings: Settings, usd: float) -> float:
    """Dollars to Pakistani rupees, at the rate in settings."""
    # Multiply by the exchange rate from the settings (e.g. 280).
    return usd * settings.usd_to_pkr
