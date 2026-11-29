"""The two small "envelopes" passed between agents and AI model companies.

What it does: ModelRequest is what we send (instructions + question),
ModelResponse is what comes back (reply text + token counts). They live in
their own file so both client.py and providers.py can use them without
importing each other.
"""
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any


@dataclass
class ModelRequest:
    """What we send to the model: instructions (system) and the question (prompt)."""

    model: str
    system: str
    prompt: str
    json_output: bool = False
    # What a deterministic stand-in should return. Real providers ignore it.
    stub: Callable[[], Any] | None = None


@dataclass
class ModelResponse:
    """What the model sent back, plus how many tokens it used."""

    text: str
    model: str
    provider: str
    input_tokens: int = 0
    output_tokens: int = 0
    data: Any = field(default=None)


