"""The four evaluation configurations of the brief, as settings overrides."""
from app.config import Settings

CONFIGS: dict[str, dict[str, bool]] = {
    "no_rag": {"rag_enabled": False, "claim_check_enabled": False, "model_routing_enabled": False},
    "rag": {"rag_enabled": True, "claim_check_enabled": False, "model_routing_enabled": False},
    "rag_check": {"rag_enabled": True, "claim_check_enabled": True, "model_routing_enabled": False},
    "rag_check_routing": {"rag_enabled": True, "claim_check_enabled": True, "model_routing_enabled": True},
}

LABELS = {
    "no_rag": "No RAG",
    "rag": "RAG",
    "rag_check": "RAG + claim check",
    "rag_check_routing": "RAG + claim check + routing",
}


def settings_for(name: str, base: Settings | None = None) -> Settings:
    base = base or Settings()
    return base.model_copy(update=CONFIGS[name])
