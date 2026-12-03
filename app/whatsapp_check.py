"""Check the company's WhatsApp setup, and optionally send one test message.

What it does: reads the WhatsApp settings from .env, says in plain words
what is right or missing, asks Meta which WhatsApp number the settings
belong to, and (with --send NUMBER) sends ONE test message. It never
prints the access token, the verify token or the app secret.

How to run it (in the project folder, with the virtual environment on):

    python -m app.whatsapp_check                       only checks
    python -m app.whatsapp_check --send 923001234567   also sends one test message

WhatsApp's rule: a normal text message only reaches a number that wrote to
the company's WhatsApp number in the last 24 hours. So for the test, first
send "hi" from your phone to the company number, then run --send with your
own number. (The test message does not go through the approval gate: it is
only a "does the connection work?" check, like app/email_check.py.)
"""
# argparse = reads the words typed after the command (here: --send NUMBER).
import argparse
# sys = lets us end the program with "it worked" (0) or "it failed" (1).
import sys

# The WhatsApp sender (does the real work) and the settings.
from app.adapters import whatsapp_sender
from app.config import Settings


def _shown(value) -> str:
    """'set (hidden)' or '(missing)', so secrets never appear on screen."""
    return "set (hidden)" if value else "(missing)"


# The main program.
def main(argv: list[str] | None = None) -> int:
    """Check the settings, ask Meta about the number, optionally send a test. Returns 0 if all is well."""
    # Step 1: understand the command.
    parser = argparse.ArgumentParser(description="Check the WhatsApp settings in .env.")
    parser.add_argument("--send", metavar="NUMBER", help="also send one test message to this number")
    args = parser.parse_args(argv)
    # Step 2: read the settings from .env.
    settings = Settings()
    # Step 3: show what we found (secrets only as "set" / "missing").
    print(f"GAT_WHATSAPP_ENABLED             = {settings.whatsapp_enabled}")
    print(f"GAT_WHATSAPP_PHONE_NUMBER_ID     = {settings.whatsapp_phone_number_id or '(empty)'}")
    print(f"GAT_WHATSAPP_BUSINESS_ACCOUNT_ID = {settings.whatsapp_business_account_id or '(empty)'}")
    print(f"GAT_WHATSAPP_ACCESS_TOKEN        = {_shown(settings.whatsapp_access_token)}")
    print(f"GAT_WHATSAPP_VERIFY_TOKEN        = {_shown(settings.whatsapp_verify_token)}")
    print(f"GAT_WHATSAPP_APP_SECRET          = {_shown(settings.whatsapp_app_secret)}")
    print(f"GAT_WHATSAPP_API_VERSION         = {settings.whatsapp_api_version}")
    # Step 4: switched off? Then there is nothing to check.
    if not whatsapp_sender.enabled(settings):
        print("\nWhatsApp is OFF. Set GAT_WHATSAPP_ENABLED=true in .env to switch it on "
              "(see docs/WHATSAPP_SETUP.md).")
        return 0
    # Step 5: are the settings complete?
    if problem := whatsapp_sender.settings_problem(settings):
        print(f"\nPROBLEM: {problem}")
        return 1
    # Step 6: ask Meta which number these settings belong to (proves the token works).
    try:
        info = whatsapp_sender.phone_number_info(settings)
    except whatsapp_sender.WhatsAppError as exc:
        print(f"\nFAILED: {exc}\n(Usually a wrong or expired access token, or a wrong Phone number ID.)")
        return 1
    print(f"\nConnected to WhatsApp number {info.get('display_phone_number', '?')} "
          f"({info.get('verified_name', 'no name yet')}).")
    # Step 7: without --send we stop here.
    if not args.send:
        print("To send a test: message the company number from your phone, then run again with "
              "--send <your number>.")
        return 0
    # Step 8: send the test message.
    try:
        receipt = whatsapp_sender.send(settings, args.send,
                                       "Salam! Yeh real-estate agent system ka test message hai. "
                                       "Agar aap yeh parh rahe hain, to WhatsApp theek se connect ho gaya hai.")
    except whatsapp_sender.WhatsAppError as exc:
        print(f"\nFAILED: {exc}\n(If it mentions 24 hours / re-engagement: first send 'hi' to the company "
              "number from that phone, then try again.)")
        return 1
    print(f"\nSent! Check WhatsApp on {receipt['whatsapp_sent_to']}.")
    return 0


# Run main() when started with "python -m app.whatsapp_check".
if __name__ == "__main__":
    sys.exit(main())
