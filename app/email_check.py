"""Check your Gmail setup, and send yourself one test email.

What it does: reads the email settings from .env, says in plain words what
is right or missing, and (with --send) sends ONE test email so you can see
it arrive. It never prints your App Password.

How to run it (in the project folder, with the virtual environment on):

    python -m app.email_check            only checks the settings
    python -m app.email_check --send     also sends one test email

The test email goes to GAT_EMAIL_TEST_RECIPIENT, or to your own Gmail
address if that is empty. It does not go through the approval gate,
because it is not a message to a customer: it is only a "does the
connection work?" check, like the AI model check in app/llm/check.py.
"""
# argparse = reads the words typed after the command (here: --send).
import argparse
# sys = lets us end the program with "it worked" (0) or "it failed" (1).
import sys

# The email sender (does the real work) and the settings.
from app.adapters import email_sender
from app.config import Settings


# The main program.
def main(argv: list[str] | None = None) -> int:
    """Check the settings and optionally send a test email. Returns 0 if all is well."""
    # Step 1: understand the command (is --send there?).
    parser = argparse.ArgumentParser(description="Check the Gmail settings in .env.")
    parser.add_argument("--send", action="store_true", help="also send one test email")
    args = parser.parse_args(argv)
    # Step 2: read the settings from .env.
    settings = Settings()
    # Step 3: show what we found (the password only as "set" / "missing").
    print(f"GAT_EMAIL_PROVIDER       = {settings.email_provider}")
    print(f"GAT_EMAIL_ADDRESS        = {settings.email_address or '(empty)'}")
    print(f"GAT_EMAIL_PASSWORD       = {'set (hidden)' if settings.email_password else '(missing)'}")
    print(f"GAT_EMAIL_TEST_RECIPIENT = {settings.email_test_recipient or '(empty: emails go to the customers)'}")
    # Step 4: sandbox mode? Then there is nothing to check.
    if not email_sender.enabled(settings):
        print("\nReal email is OFF (sandbox). Set GAT_EMAIL_PROVIDER=gmail in .env to switch it on.")
        return 0
    # Step 5: are the settings complete?
    if problem := email_sender.settings_problem(settings):
        print(f"\nPROBLEM: {problem}")
        return 1
    print("\nSettings look complete.")
    # Step 6: without --send we stop here.
    if not args.send:
        print("Run again with --send to send yourself one test email.")
        return 0
    # Step 7: send the test email, to the test inbox or to yourself.
    to = settings.email_test_recipient or settings.email_address
    try:
        receipt = email_sender.send(settings, to, "test",
                                    "Salam! This is a test email from the real-estate agent system.\n"
                                    "If you can read this, Gmail is connected correctly.")
    except email_sender.EmailError as exc:
        # Step 8a: it failed: say why in plain words.
        print(f"\nFAILED: {exc}")
        return 1
    # Step 8b: it worked.
    print(f"\nSent! Check the inbox of {receipt['email_sent_to']} (and the Spam folder).")
    return 0


# Run main() when started with "python -m app.email_check".
if __name__ == "__main__":
    sys.exit(main())
