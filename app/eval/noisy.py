"""A simulated imperfect drafting model, for evaluation only.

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
import random
import re

from app.llm.client import ModelRequest, ModelResponse, StubProvider


def _drift_price(text: str, rng: random.Random) -> str | None:
    m = re.search(r"PKR ([\d,]+)", text)
    if not m:
        return None
    value = int(m.group(1).replace(",", ""))
    wrong = int(round(value * rng.choice([0.9, 0.95, 1.05]), -3)) or value + 1000
    return text[:m.start(1)] + f"{wrong:,}" + text[m.end(1):]


def _invent_amenity(text: str, rng: random.Random) -> str | None:
    m = re.search(r"\b(P-\d{3}) is [^\n]*\n", text)
    if not m:
        return None
    amenity = rng.choice(["a swimming pool", "a standby generator", "a private lawn"])
    return text[:m.end()] + f"{m.group(1)} also has {amenity}.\n" + text[m.end():]


def _flip_availability(text: str, rng: random.Random) -> str | None:
    if ", is no longer available: it has been" in text:
        return re.sub(r", is no longer available: it has been \w+\.", ", is available.", text, count=1)
    if "I could not find a listing that matches" in text:
        return text.replace("I could not find a listing that matches your requirements right now.",
                            "Yes, we have a listing available that matches your budget.")
    return None


def _drift_size(text: str, rng: random.Random) -> str | None:
    m = re.search(r"([\d,]+) sq ft", text)
    if not m:
        return None
    value = int(m.group(1).replace(",", ""))
    return text[:m.start(1)] + f"{value + rng.choice([100, 200, -100]):,}" + text[m.end(1):]


SLIPS = [_drift_price, _invent_amenity, _flip_availability, _drift_size]


class NoisyProvider:
    name = "noisy-stub"

    def __init__(self, rate: float = 0.5, seed: int = 7):
        self.rate = rate
        self.rng = random.Random(seed)
        self.inner = StubProvider()
        self.slips = 0

    def generate(self, request: ModelRequest) -> ModelResponse:
        response = self.inner.generate(request)
        if request.json_output or self.rng.random() >= self.rate:
            return response
        for slip in self.rng.sample(SLIPS, len(SLIPS)):
            changed = slip(response.text, self.rng)
            if changed is not None and changed != response.text:
                response.text = changed
                response.provider = self.name
                self.slips += 1
                break
        return response
