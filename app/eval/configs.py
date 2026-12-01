"""The four evaluation configurations of the brief, as settings overrides.

Each one switches features on or off, so the report can compare them:
  1. No RAG                        the AI only sees the customer's message
  2. RAG                           the AI also gets the real listing facts
  3. RAG + claim check             ...and every reply is fact-checked
  4. RAG + claim check + routing   ...and cheap jobs go to the small model
"""
# Settings holds every switch of the system (read from GAT_* settings).
from app.config import Settings

# A table of the four set-ups. Each name points to three on/off switches:
#   rag_enabled            = give the AI the real listing facts to read
#   claim_check_enabled    = fact-check every reply before it goes out
#   model_routing_enabled  = send easy jobs to the cheaper, smaller AI model
CONFIGS: dict[str, dict[str, bool]] = {
    # Set-up 1: everything off. The AI answers from its own "memory" only.
    "no_rag": {"rag_enabled": False, "claim_check_enabled": False, "model_routing_enabled": False},
    # Set-up 2: the AI gets the real facts, but nobody checks its reply.
    "rag": {"rag_enabled": True, "claim_check_enabled": False, "model_routing_enabled": False},
    # Set-up 3: real facts, and the Claim Checker checks every reply.
    "rag_check": {"rag_enabled": True, "claim_check_enabled": True, "model_routing_enabled": False},
    # Set-up 4: all of the above, plus cheap jobs go to the small model.
    "rag_check_routing": {"rag_enabled": True, "claim_check_enabled": True, "model_routing_enabled": True},
}

# Names used in printed tables.
# The short code names above are for the computer; these are for people.
LABELS = {
    "no_rag": "No RAG",
    "rag": "RAG",
    "rag_check": "RAG + claim check",
    "rag_check_routing": "RAG + claim check + routing",
}


# Give this function a set-up name (for example "rag") and, optionally, the
# current settings. It returns new settings with that set-up's switches.
def settings_for(name: str, base: Settings | None = None) -> Settings:
    """A copy of the settings with one configuration's switches applied."""
    # If no settings were given, load the normal ones.
    base = base or Settings()
    # Make a copy and overwrite only the three switches. The original
    # settings are left untouched, so one experiment cannot affect another.
    # Email is always kept in the sandbox here: an evaluation sends hundreds of
    # pretend messages and must never send real emails, even if .env has Gmail on.
    return base.model_copy(update={**CONFIGS[name], "email_provider": "sandbox"})
