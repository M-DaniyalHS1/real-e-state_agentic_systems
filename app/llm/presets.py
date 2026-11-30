"""Ready-made settings for each AI model company we can talk to.

What it does: for every provider name you can put in GAT_MODEL_PROVIDER
("stub", "groq", "gemini", "ollama", "anthropic", "openai_compatible") this
file says:
  - where its web address (base URL) is,
  - which setting holds its API key (the password the company gives you),
  - which SMALL and LARGE model to use if you do not choose one yourself,
  - where to go to get a key.

Why: so switching company is ONE setting. For example
    GAT_MODEL_PROVIDER=groq        -> free Llama models on Groq
    GAT_MODEL_PROVIDER=anthropic   -> paid Claude Haiku and Sonnet
and the right model names come with it. You can still pick other models with
GAT_MODEL_SMALL and GAT_MODEL_LARGE.

Free for development: Groq, Gemini (free tier) and Ollama (runs on your own
computer). Paid, for the public version: Anthropic Claude.

Model names change over time. If a company retires one, run
`python -m app.llm.check --list` to see the names it offers today, and set
GAT_MODEL_SMALL / GAT_MODEL_LARGE.
"""
# dataclass = a simple box of named values.
from dataclasses import dataclass


# One "fact card" per AI company. frozen=True: it cannot be changed while running.
@dataclass(frozen=True)
class Preset:
    """Everything we need to know to talk to one AI company."""

    # "openai" = the common chat format that Groq, Gemini and Ollama all accept,
    # "anthropic" = Claude's own format, "stub" = the offline stand-in.
    kind: str
    # The default SMALL model (cheap: understanding, pulling out facts)
    # and LARGE model (stronger: writing replies to customers).
    small: str
    large: str
    # Web address of the company's API, for the "openai" kind.
    base_url: str = ""
    # Name of the setting in app/config.py that holds the API key ("" = no key needed).
    key_setting: str = ""
    # Where a person goes to create a key (shown in error messages).
    signup_url: str = ""
    # Can we ask this company to reply in strict JSON mode? (Groq and Ollama can.
    # For Gemini we only ask in words, which is safer across its versions.)
    json_mode: bool = False
    # Is it free? Only used in messages and docs.
    free: bool = False


# The table of all companies we know: provider name -> its fact card.
# TO ADD A COMPANY: add one entry here (and its key setting in app/config.py).
# TO CHANGE A DEFAULT MODEL: change "small" or "large" in that company's entry.
PRESETS: dict[str, Preset] = {
    # The offline stand-in: fixed answers, no internet, no key. Tests use this.
    "stub": Preset(kind="stub", small="stub-small", large="stub-large", free=True),
    # Groq: very fast, free tier with daily limits, open-weight models.
    # Groq shut down the Llama models (llama-3.1-8b-instant, llama-3.3-70b-versatile)
    # on 2026-08-16 and named these two as their replacements.
    "groq": Preset(
        kind="openai",
        small="openai/gpt-oss-20b",
        large="openai/gpt-oss-120b",
        base_url="https://api.groq.com/openai/v1",
        key_setting="groq_api_key",
        signup_url="https://console.groq.com/keys",
        json_mode=True,
        free=True,
    ),
    # Google Gemini through its OpenAI-style door. Free tier with daily limits.
    "gemini": Preset(
        kind="openai",
        small="gemini-2.5-flash-lite",
        large="gemini-2.5-flash",
        base_url="https://generativelanguage.googleapis.com/v1beta/openai",
        key_setting="gemini_api_key",
        signup_url="https://aistudio.google.com/apikey",
        json_mode=False,
        free=True,
    ),
    # Ollama: open models running on your own computer. Free, no key, no limits,
    # but needs a decent laptop. Install from https://ollama.com, then e.g.
    # `ollama pull llama3.2:3b` and `ollama pull llama3.1:8b`.
    "ollama": Preset(
        kind="openai",
        small="llama3.2:3b",
        large="llama3.1:8b",
        base_url="http://localhost:11434/v1",
        json_mode=True,
        free=True,
    ),
    # Any other company that speaks the same OpenAI-style format (OpenRouter,
    # Together...). You must set GAT_MODEL_BASE_URL, GAT_MODEL_API_KEY and both
    # model names yourself.
    "openai_compatible": Preset(kind="openai", small="", large="", key_setting="model_api_key"),
    # Anthropic Claude: paid. Haiku is the cheap small model, Sonnet the strong one.
    "anthropic": Preset(
        kind="anthropic",
        small="claude-haiku-5-5",
        large="claude-sonnet-5-5",
        key_setting="anthropic_api_key",
        signup_url="https://console.anthropic.com/settings/keys",
    ),
}


# Look up the fact card for a provider name, e.g. preset_for("groq").
def preset_for(provider: str) -> Preset:
    """The preset for a provider name, or a clear error listing the valid names."""
    try:
        # Find it in the table.
        return PRESETS[provider]
    # Not in the table (e.g. a typo like "grok")...
    except KeyError:
        # ...list all valid names in A-Z order...
        names = ", ".join(sorted(PRESETS))
        # ...and stop with a clear message.
        raise ValueError(f"Unknown model provider {provider!r}. Choose one of: {names}.") from None
