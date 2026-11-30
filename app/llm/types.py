"""The two small "envelopes" passed between agents and AI model companies.

What it does: ModelRequest is what we send (instructions + question),
ModelResponse is what comes back (reply text + token counts). They live in
their own file so both client.py and providers.py can use them without
importing each other.
"""
# "Callable" means "something you can call", i.e. a function.
from collections.abc import Callable
# "dataclass" turns a class into a simple box of named values.
# "field" lets us give one of those values a default.
from dataclasses import dataclass, field
# "Any" means the value can be of any type (text, number, list...).
from typing import Any


# @dataclass makes Python write the boring set-up code for us automatically.
@dataclass
class ModelRequest:
    """What we send to the model: instructions (system) and the question (prompt)."""

    # Which AI model to ask, for example "openai/gpt-oss-20b".
    model: str
    # Standing instructions for the AI, e.g. "You are a polite estate agent".
    system: str
    # The actual question or job, e.g. the customer's message.
    prompt: str
    # True if we want the AI to answer in JSON (a structured, computer-readable format).
    json_output: bool = False
    # What a deterministic stand-in should return. Real providers ignore it.
    # (In tests we use a fake AI; this is the answer the fake should give.)
    stub: Callable[[], Any] | None = None


# The reply envelope, also a simple box of values.
@dataclass
class ModelResponse:
    """What the model sent back, plus how many tokens it used."""

    # The words the AI wrote back.
    text: str
    # The model that actually answered.
    model: str
    # The company that ran it, e.g. "groq" or "anthropic".
    provider: str
    # How many "tokens" (word pieces) we sent. Companies charge per token.
    input_tokens: int = 0
    # How many tokens the AI wrote back (also charged).
    output_tokens: int = 0
    # The reply already turned into Python data, when we asked for JSON.
    data: Any = field(default=None)


