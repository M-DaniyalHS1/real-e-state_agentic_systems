"""The four evaluation configurations of the brief, as settings overrides.

Each one switches features on or off, so the report can compare them:
  1. No RAG                        the AI only sees the customer's message
  2. RAG                           the AI also gets the real listing facts
  3. RAG + claim check             ...and every reply is fact-checked
  4. RAG + claim check + routing   ...and cheap jobs go to the small model
"""
from app.config import Settings

CONFIGS: dict[str, dict[str, bool]] = {
    "no_rag": {"rag_enabled": False, "claim_check_enabled": False, "model_routing_enabled": False},
    "rag": {"rag_enabled": True, "claim_check_enabled": False, "model_routing_enabled": False},
    "rag_check": {"rag_enabled": True, "claim_check_enabled": True, "model_routing_enabled": False},
    "rag_check_routing": {"rag_enabled": True, "claim_check_enabled": True, "model_routing_enabled": True},
}

# Names used in printed tables.
LABELS = {
    "no_rag": "No RAG",
    "rag": "RAG",
    "rag_check": "RAG + claim check",
    "rag_check_routing": "RAG + claim check + routing",
}


def settings_for(name: str, base: Settings | None = None) -> Settings:
    """A copy of the settings with one configuration's switches applied."""
    base = base or Settings()
    return base.model_copy(update=CONFIGS[name])
