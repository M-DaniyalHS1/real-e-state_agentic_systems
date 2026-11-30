"""A quick test that your AI model connection works, before running the demo.

What it does: reads your settings (.env), then sends two tiny questions to
the SMALL model and one to the LARGE model, and prints what came back, how
many tokens it used and how long it took. Nothing is saved anywhere.

Run it:
    python -m app.llm.check            # test the provider in GAT_MODEL_PROVIDER
    python -m app.llm.check --list     # list the model names the company offers today

Example output with Groq:
    Provider: groq   small: llama-3.1-8b-instant   large: llama-3.3-70b-versatile
    small  text  OK            (31 in / 2 out tokens, 0.4 s)
    small  json  {'area': 'DHA Phase 6', 'budget_max_pkr': 45000000}   (...)
    large  text  Assalam o Alaikum! ...                                 (...)
    All good.
"""
# argparse reads options typed on the command line (like "--list").
import argparse
# sys lets us exit with a success/failure code.
import sys
# time measures how long each call took.
import time

# The settings (provider name, model names, keys).
from app.config import Settings
# Builds the connector for the chosen AI company.
from app.llm.client import build_provider
# The error raised when the AI company refuses (wrong key, no credit...).
from app.llm.retry import ProviderError
# The "question envelope" we send.
from app.llm.types import ModelRequest


# The main program. argv = command-line words (tests pass their own).
def main(argv: list[str] | None = None) -> int:
    """Run the checks and print the results. Returns 0 if all worked, 1 if not."""
    # Describe the program and its one option.
    parser = argparse.ArgumentParser(description="Check the AI model connection.")
    parser.add_argument("--list", action="store_true", help="list the model names the provider offers")
    # Read what the user typed.
    args = parser.parse_args(argv)

    # Step 1: read the settings and say what we are about to test.
    s = Settings()
    print(f"Provider: {s.model_provider}   small: {s.model_small}   large: {s.model_large}")
    # "stub" means the fake offline AI; remind the user how to pick a real one.
    if s.model_provider == "stub":
        print("This is the offline stand-in. Set GAT_MODEL_PROVIDER (e.g. groq) in .env to test a real model.")
    try:
        # Build the connector (fails early if, e.g., the API key is missing).
        provider = build_provider(s)
    except ProviderError as err:
        # Show the problem and exit with "failed" (1).
        print(f"Problem: {err}")
        return 1

    # Step 2 (--list only): show the company's current model names.
    if args.list:
        # Not every connector can list models.
        if not hasattr(provider, "list_models"):
            print("This provider cannot list its models here. See its website.")
            return 1
        try:
            # Print each model name on its own line.
            for name in provider.list_models():
                print(" ", name)
        except ProviderError as err:
            print(f"Problem: {err}")
            return 1
        # Done listing: exit with "success" (0).
        return 0

    # Step 3: three tiny questions, like the agents ask.
    # Each entry: (which model, answer type, the question). "stub" is the
    # answer the offline fake AI gives instead.
    checks = [
        # A one-word answer from the small model.
        ("small", "text", ModelRequest(
            model=s.model_small, system="You are a test. Answer with one word.", prompt="Say OK.",
            stub=lambda: "OK")),
        # A structured (JSON) answer from the small model, like lead qualification needs.
        ("small", "json", ModelRequest(
            model=s.model_small,
            system="Extract facts from a real estate enquiry. Return keys: area, budget_max_pkr (integer).",
            prompt="3 bed flat in DHA Phase 6, budget 4.5 crore", json_output=True,
            stub=lambda: {"area": "DHA Phase 6", "budget_max_pkr": 45_000_000})),
        # A short customer reply from the large model, like the responder writes.
        ("large", "text", ModelRequest(
            model=s.model_large, system="You write short, polite WhatsApp replies for a real estate agency.",
            prompt="Customer Kamran asks: is the DHA flat still available? Reply in one sentence.",
            stub=lambda: "Assalam o Alaikum Kamran, yes it is. Shall we book a viewing?")),
    ]
    # Assume all is well until something fails.
    ok = True
    # Run each question in turn.
    for tier, kind, request in checks:
        # Start the stopwatch.
        started = time.monotonic()
        try:
            # Send the question to the AI company.
            resp = provider.generate(request)
        except ProviderError as err:
            # It failed: print why, remember the failure, and go to the next question.
            print(f"{tier:5}  {kind:4}  FAILED: {err}")
            ok = False
            continue
        # Stop the stopwatch.
        seconds = time.monotonic() - started
        # What to show: the data for JSON, or the first 80 letters of the text on one line.
        shown = resp.data if kind == "json" else resp.text.strip().replace("\n", " ")[:80]
        # We asked for JSON but did not get valid JSON: that counts as a failure.
        if kind == "json" and resp.data is None:
            shown, ok = f"NOT JSON: {resp.text[:80]!r}", False
        # Print one result line: model, type, answer, tokens and time.
        print(f"{tier:5}  {kind:4}  {shown}   ({resp.input_tokens} in / {resp.output_tokens} out tokens, "
              f"{seconds:.1f} s)")
    # Final verdict.
    print("All good." if ok else "Something failed; see above.")
    # 0 = success, 1 = failure (useful for scripts).
    return 0 if ok else 1


# Run main() only when this file is started directly.
if __name__ == "__main__":
    sys.exit(main())
