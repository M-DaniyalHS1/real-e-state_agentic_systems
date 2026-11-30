"""Tests that API keys pasted into .env with extra characters still work.

What it checks: a key surrounded by spaces, tabs, a Windows line ending,
straight or curly quote marks is cleaned before the app sends it to Groq,
Gemini, Claude or any other company. A key with nothing but those
characters counts as "no key". The real middle of a key is never changed.

Why: Daniyal's Groq key was rejected with "401 wrong key" because the .env
line carried quotes and spaces around it. The same key worked once trimmed.
"""
import pytest

from app.config import Settings

# A made-up key, shaped like a Groq key. Not a real secret.
KEY = "gsk_test1234567890abcdef"


@pytest.mark.parametrize(
    "raw",
    [
        KEY,                              # already clean: stays the same
        f"  {KEY}  ",                     # spaces on both sides
        f"\t{KEY}\r",                     # a tab, and a Windows line ending
        f'"{KEY}"',                       # straight double quotes
        f"'{KEY}'",                       # straight single quotes
        f' "{KEY}" ',                     # a mix: space, quotes, space
        f"“{KEY}”",             # curly quotes from Word / WhatsApp
        f"`{KEY}`",                       # backticks from a chat message
    ],
)
def test_every_key_field_is_trimmed(raw):
    """Each API key setting ends up as exactly the real key."""
    # Step 1: build settings with the messy value in every key field.
    s = Settings(groq_api_key=raw, gemini_api_key=raw, anthropic_api_key=raw, model_api_key=raw)
    # Step 2: each key, read back as plain text, is the clean key.
    for secret in (s.groq_api_key, s.gemini_api_key, s.anthropic_api_key, s.model_api_key):
        assert secret.get_secret_value() == KEY


def test_key_from_environment_variable_is_trimmed(monkeypatch):
    """The cleaning also happens when the key comes from an environment variable / .env."""
    # Step 1: set the variable the way a messy .env line would.
    monkeypatch.setenv("GAT_GROQ_API_KEY", f' "{KEY}"\t')
    # Step 2: the app reads the clean key.
    assert Settings().groq_api_key.get_secret_value() == KEY


def test_key_made_only_of_spaces_and_quotes_means_no_key():
    """A value like '""' is treated as if no key was set at all."""
    assert Settings(groq_api_key=' "" ').groq_api_key is None


def test_middle_of_key_is_untouched():
    """Characters inside the key (even a quote mark) are kept as they are."""
    s = Settings(groq_api_key=' "ab\'cd" ')
    assert s.groq_api_key.get_secret_value() == "ab'cd"
