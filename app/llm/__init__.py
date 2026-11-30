"""The single client every agent uses to call an AI model. See client.py.

The connectors to real companies are in providers.py, their default models
in presets.py, and the "wait and try again" logic in retry.py.
"""
# Bring the main pieces up to this folder's level, so other files can write
# "from app.llm import X" instead of naming the exact file.
from app.llm.client import BudgetExceeded, ModelClient, Provider, StubProvider, Tier, build_provider
from app.llm.retry import ProviderError
from app.llm.types import ModelRequest, ModelResponse

# __all__ = the names this folder offers to the rest of the project.
# If you add a new piece above, add its name here too.
__all__ = ["BudgetExceeded", "ModelClient", "ModelRequest", "ModelResponse", "Provider", "ProviderError",
           "StubProvider", "Tier", "build_provider"]
