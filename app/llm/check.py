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
import argparse
import sys
import time

from app.config import Settings
from app.llm.client import build_provider
from app.llm.retry import ProviderError
from app.llm.types import ModelRequest


def main(argv: list[str] | None = None) -> int:
    """Run the checks and print the results. Returns 0 if all worked, 1 if not."""
    parser = argparse.ArgumentParser(description="Check the AI model connection.")
    parser.add_argument("--list", action="store_true", help="list the model names the provider offers")
    args = parser.parse_args(argv)

    # Step 1: read the settings and say what we are about to test.
    s = Settings()
    print(f"Provider: {s.model_provider}   small: {s.model_small}   large: {s.model_large}")
    if s.model_provider == "stub":
        print("This is the offline stand-in. Set GAT_MODEL_PROVIDER (e.g. groq) in .env to test a real model.")
    try:
        provider = build_provider(s)
    except ProviderError as err:
        print(f"Problem: {err}")
        return 1

    # Step 2 (--list only): show the company's current model names.
    if args.list:
        if not hasattr(provider, "list_models"):
            print("This provider cannot list its models here. See its website.")
            return 1
        try:
            for name in provider.list_models():
                print(" ", name)
        except ProviderError as err:
            print(f"Problem: {err}")
            return 1
        return 0

    # Step 3: three tiny questions, like the agents ask.
    checks = [
        ("small", "text", ModelRequest(
            model=s.model_small, system="You are a test. Answer with one word.", prompt="Say OK.",
            stub=lambda: "OK")),
        ("small", "json", ModelRequest(
            model=s.model_small,
            system="Extract facts from a real estate enquiry. Return keys: area, budget_max_pkr (integer).",
            prompt="3 bed flat in DHA Phase 6, budget 4.5 crore", json_output=True,
            stub=lambda: {"area": "DHA Phase 6", "budget_max_pkr": 45_000_000})),
        ("large", "text", ModelRequest(
            model=s.model_large, system="You write short, polite WhatsApp replies for a real estate agency.",
            prompt="Customer Kamran asks: is the DHA flat still available? Reply in one sentence.",
            stub=lambda: "Assalam o Alaikum Kamran, yes it is. Shall we book a viewing?")),
    ]
    ok = True
    for tier, kind, request in checks:
        started = time.monotonic()
        try:
            resp = provider.generate(request)
        except ProviderError as err:
            print(f"{tier:5}  {kind:4}  FAILED: {err}")
            ok = False
            continue
        seconds = time.monotonic() - started
        shown = resp.data if kind == "json" else resp.text.strip().replace("\n", " ")[:80]
        if kind == "json" and resp.data is None:
            shown, ok = f"NOT JSON: {resp.text[:80]!r}", False
        print(f"{tier:5}  {kind:4}  {shown}   ({resp.input_tokens} in / {resp.output_tokens} out tokens, "
              f"{seconds:.1f} s)")
    print("All good." if ok else "Something failed; see above.")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
