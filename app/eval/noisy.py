"""A pretend AI that sometimes gets facts slightly wrong, on purpose.

Why: our offline stand-in AI never makes mistakes, so it cannot show the
value of the Claim Checker. Real AI models do slip, e.g. writing PKR
39,900,000 when the listing says PKR 42,000,000. This file adds such slips
at random (but repeatably), so we can see the checker catch them.

A simulated imperfect drafting model, for evaluation only.

The offline StubProvider never makes mistakes when it is given the facts,
so on its own it cannot show what the Claim Checker adds on top of RAG.
Real models do slip even with the right facts in the prompt: a price is
rounded, an amenity is added, a sold listing is called available.
NoisyProvider wraps the stub and, with probability `rate`, makes one such
slip in a drafted reply. It is seeded, so every run is reproducible.

    python -m app.eval.traps --noise 0.5

It is a stand-in for measuring the mechanism. The real comparison of the
four configurations needs a real provider.
"""
# random makes random choices; a fixed "seed" makes them the same every run.
import random
# re = "regular expressions", a way to find patterns in text (like "PKR 42,000,000").
import re

# The request/response envelopes and the always-correct stand-in AI.
from app.llm.client import ModelRequest, ModelResponse, StubProvider


# Mistake 1: change a price a little. Returns the changed text, or None if no price was found.
def _drift_price(text: str, rng: random.Random) -> str | None:
    """Slip 1: change the first price by 5-10%."""
    # Find the first "PKR <number>" in the text.
    m = re.search(r"PKR ([\d,]+)", text)
    # No price in the text: this mistake cannot be made.
    if not m:
        return None
    # Read the number, removing commas ("42,000,000" -> 42000000).
    value = int(m.group(1).replace(",", ""))
    # Multiply by 0.9, 0.95 or 1.05 and round to the nearest thousand.
    # ("or value + 1000" covers the rare case where the result is 0.)
    wrong = int(round(value * rng.choice([0.9, 0.95, 1.05]), -3)) or value + 1000
    # Put the wrong number back into the text where the old one was.
    return text[:m.start(1)] + f"{wrong:,}" + text[m.end(1):]


# Mistake 2: claim a feature the property does not have.
def _invent_amenity(text: str, rng: random.Random) -> str | None:
    """Slip 2: add an amenity the listing does not have, like a swimming pool."""
    # Find a line like "P-003 is ...".
    m = re.search(r"\b(P-\d{3}) is [^\n]*\n", text)
    # None found: cannot make this mistake.
    if not m:
        return None
    # Pick a made-up feature.
    amenity = rng.choice(["a swimming pool", "a standby generator", "a private lawn"])
    # Insert "P-003 also has a swimming pool." right after that line.
    return text[:m.end()] + f"{m.group(1)} also has {amenity}.\n" + text[m.end():]


# Mistake 3: say a sold or missing listing is available.
def _flip_availability(text: str, rng: random.Random) -> str | None:
    """Slip 3: call a sold or missing listing "available"."""
    # If the reply says a listing was sold/rented...
    if ", is no longer available: it has been" in text:
        # ...change it to say "is available" instead.
        return re.sub(r", is no longer available: it has been \w+\.", ", is available.", text, count=1)
    # If the reply says nothing matched...
    if "I could not find a listing that matches" in text:
        # ...change it to falsely say we have one.
        return text.replace("I could not find a listing that matches your requirements right now.",
                            "Yes, we have a listing available that matches your budget.")
    # Neither phrase found: cannot make this mistake.
    return None


# Mistake 4: change the size of a property a little.
def _drift_size(text: str, rng: random.Random) -> str | None:
    """Slip 4: change the size in sq ft a little."""
    # Find "<number> sq ft".
    m = re.search(r"([\d,]+) sq ft", text)
    # None found: cannot make this mistake.
    if not m:
        return None
    # Read the number.
    value = int(m.group(1).replace(",", ""))
    # Add 100 or 200, or take away 100, and put it back in the text.
    return text[:m.start(1)] + f"{value + rng.choice([100, 200, -100]):,}" + text[m.end(1):]


# The list of all possible mistakes. Add a new function here to add a new kind of mistake.
SLIPS = [_drift_price, _invent_amenity, _flip_availability, _drift_size]


# The "clumsy AI": it uses the correct stand-in AI, then sometimes adds a mistake.
class NoisyProvider:
    """Wraps the stand-in AI and, with chance `rate`, adds one slip to a drafted reply."""

    # Its name, shown in results.
    name = "noisy-stub"

    # rate = chance of a mistake (0.5 = half the time); seed = makes the randomness repeatable.
    def __init__(self, rate: float = 0.5, seed: int = 7):
        # Remember the chance.
        self.rate = rate
        # A random number generator that gives the same sequence every run.
        self.rng = random.Random(seed)
        # The always-correct stand-in AI underneath.
        self.inner = StubProvider()
        # Counter of how many mistakes were made.
        self.slips = 0

    # Called whenever an agent asks this "AI" something.
    def generate(self, request: ModelRequest) -> ModelResponse:
        # First get the correct answer from the stand-in.
        response = self.inner.generate(request)
        # Only replies are changed (not structured data), and only some of the time.
        if request.json_output or self.rng.random() >= self.rate:
            return response
        # Try the mistakes in a random order...
        for slip in self.rng.sample(SLIPS, len(SLIPS)):
            # ...see if this mistake can be made in this reply...
            changed = slip(response.text, self.rng)
            # ...if it worked and actually changed something...
            if changed is not None and changed != response.text:
                # ...use the changed text...
                response.text = changed
                # ...mark that the noisy AI touched it...
                response.provider = self.name
                # ...count the mistake...
                self.slips += 1
                # ...and stop (only one mistake per reply).
                break
        # Return the (possibly wrong) reply.
        return response
