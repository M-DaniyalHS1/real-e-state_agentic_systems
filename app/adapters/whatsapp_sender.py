"""WhatsApp sender: really sends a WhatsApp message through Meta, when the company switches it on.

What it does: the messaging adapter (messaging.py) always saves every
message in the outbound_messages table. When a message's channel is
"whatsapp" AND GAT_WHATSAPP_ENABLED=true in .env, it also calls send()
here, which hands the message to Meta's WhatsApp Cloud API, and Meta
delivers it to the customer's phone.

Why it is OFF by default: a Meta (Facebook) business account is needed,
and that belongs to the real-estate company that buys the system, not to
the student. Until they switch it on, the FYP demo uses the website chat
page (/chat), and nothing here ever runs. Handover guide:
docs/WHATSAPP_SETUP.md.

Safety, in order:
  1. Nothing here runs unless the approval gate and the Claim Checker have
     already let the message through. Only the executor reaches adapters.
  2. The default is GAT_WHATSAPP_ENABLED=false: nothing is ever sent.
  3. A reply only goes to a number that wrote to us on WhatsApp in the last
     24 hours (WhatsApp's own rule for free-text replies). Made-up sandbox
     customers never wrote to us, so they can never get a real message.
  4. The access token is never written to the database, the audit log or
     the screen.

This file also checks the "signature" on messages Meta sends us
(signature_ok), so a stranger cannot pretend to be Meta.
"""
# hashlib + hmac check Meta's signature on incoming messages.
import hashlib
import hmac
# timedelta = a length of time (the 24-hour window).
from datetime import datetime, timedelta
# Any = any type.
from typing import Any

# httpx = talks to websites; here, to Meta's WhatsApp API.
import httpx
# select builds database questions; Session = an open conversation with the database.
from sqlalchemy import select
from sqlalchemy.orm import Session

# The settings (all the GAT_ switches from .env).
from app.config import Settings


# A special error meaning "the WhatsApp message could not be sent".
class WhatsAppError(Exception):
    """Meta refused the message, or the WhatsApp settings are not complete."""


# Is real WhatsApp switched on?
def enabled(settings: Settings) -> bool:
    """True only when the company has set GAT_WHATSAPP_ENABLED=true."""
    return bool(settings.whatsapp_enabled)


# What is missing from .env, if anything?
def settings_problem(settings: Settings) -> str | None:
    """Why real WhatsApp cannot work with these settings, or None if they look complete."""
    # Switched off: nothing is needed.
    if not enabled(settings):
        return None
    # Each setting the company must fill in, with its .env name.
    needed = [
        (settings.whatsapp_access_token, "GAT_WHATSAPP_ACCESS_TOKEN"),
        (settings.whatsapp_phone_number_id.strip(), "GAT_WHATSAPP_PHONE_NUMBER_ID"),
        (settings.whatsapp_verify_token, "GAT_WHATSAPP_VERIFY_TOKEN"),
        (settings.whatsapp_app_secret, "GAT_WHATSAPP_APP_SECRET"),
    ]
    # The names of the ones still empty.
    missing = [name for value, name in needed if not value]
    # Something missing: say exactly what.
    if missing:
        return f"WhatsApp is on (GAT_WHATSAPP_ENABLED=true) but these are empty in .env: {', '.join(missing)}"
    # All there.
    return None


# Turn any way of writing a phone number into WhatsApp's form.
def normalize_phone(phone: str | None) -> str:
    """'+92 300-1234567' -> '923001234567' (digits only). Empty text if there are no digits."""
    # Keep only the digits (drops +, spaces, dashes and brackets).
    digits = "".join(ch for ch in (phone or "") if ch.isdigit())
    # A Pakistani number written the local way (03001234567): add the country code 92.
    if len(digits) == 11 and digits.startswith("03"):
        digits = "92" + digits[1:]
    return digits


# --- incoming messages: is it really Meta? ------------------------------------------------

def signature_ok(settings: Settings, body: bytes, header: str | None) -> bool:
    """True if the X-Hub-Signature-256 header proves Meta sent exactly this body."""
    # No app secret, or no signature on the message: we cannot trust it.
    if settings.whatsapp_app_secret is None or not header or not header.startswith("sha256="):
        return False
    # Work out what the signature should be, using the shared app secret.
    secret = settings.whatsapp_app_secret.get_secret_value().encode("utf-8")
    expected = hmac.new(secret, body, hashlib.sha256).hexdigest()
    # Compare safely (compare_digest is safe against timing tricks).
    return hmac.compare_digest(expected, header.removeprefix("sha256=").strip())


def verify_token_ok(settings: Settings, token: str | None) -> bool:
    """True if Meta's set-up check sent the same verify token the company put in .env."""
    # No token set, or none sent: no.
    if settings.whatsapp_verify_token is None or not token:
        return False
    # Compare safely.
    return hmac.compare_digest(settings.whatsapp_verify_token.get_secret_value(), token)


# --- the 24-hour window ---------------------------------------------------------------------

def last_message_at(session: Session, phone: str | None) -> datetime | None:
    """When this number last wrote to us on WhatsApp (naive UTC), or None if never."""
    # Imported here, not at the top, because app.models is loaded after the adapters.
    from app.models import WhatsAppMessage

    # Same digits-only form as we stored it.
    digits = normalize_phone(phone)
    if not digits:
        return None
    # The newest message from this number.
    return session.execute(
        select(WhatsAppMessage.received_at).where(WhatsAppMessage.phone == digits)
        .order_by(WhatsAppMessage.received_at.desc()).limit(1)
    ).scalar_one_or_none()


# Could a WhatsApp message to this customer go out? (Asked BEFORE a manager is asked to approve,
# and again just before sending.)
def check(settings: Settings, session: Session, phone: str | None, now: datetime) -> str | None:
    """Why a WhatsApp message to this number cannot be sent right now, or None if it can."""
    # Step 1: the .env settings must be complete.
    if problem := settings_problem(settings):
        return problem
    # Step 2: we need a phone number.
    if not normalize_phone(phone):
        return "this customer has no WhatsApp number"
    # Step 3: they must have written to us within the last 24 hours (WhatsApp's rule).
    last = last_message_at(session, phone)
    window = timedelta(hours=settings.whatsapp_reply_window_hours)
    if last is None or now - last > window:
        return (f"WhatsApp only allows a reply within {settings.whatsapp_reply_window_hours} hours of the "
                "customer's last WhatsApp message (template messages are not set up); contact them another way")
    # All good.
    return None


# --- sending ----------------------------------------------------------------------------------

def _messages_url(settings: Settings) -> str:
    """Meta's address for sending, e.g. https://graph.facebook.com/v25.0/1065.../messages."""
    return (f"{settings.whatsapp_api_base.rstrip('/')}/{settings.whatsapp_api_version.strip()}/"
            f"{settings.whatsapp_phone_number_id.strip()}/messages")


def _headers(settings: Settings) -> dict[str, str]:
    """The secret access token, in the form Meta expects (never printed or saved)."""
    token = settings.whatsapp_access_token.get_secret_value() if settings.whatsapp_access_token else ""
    return {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}


def _meta_error(resp: httpx.Response) -> str:
    """Meta's reason for saying no, in short ("(#131047) Re-engagement message")."""
    try:
        err = resp.json().get("error", {})
        return f"(#{err.get('code')}) {err.get('message', '')}".strip()
    except ValueError:  # the answer was not JSON
        return f"HTTP {resp.status_code}"


def send(settings: Settings, phone: str | None, text: str,
         client: httpx.Client | None = None) -> dict[str, Any]:
    """Really send one WhatsApp text message. Returns a receipt; raises WhatsAppError if it fails."""
    # Step 1: settings complete?
    if problem := settings_problem(settings):
        raise WhatsAppError(problem)
    # Step 2: a number to send to?
    to = normalize_phone(phone)
    if not to:
        raise WhatsAppError("this customer has no WhatsApp number")
    # Step 3: the message in Meta's format (a plain text message; WhatsApp allows up to 4,096 letters).
    body = {"messaging_product": "whatsapp", "recipient_type": "individual", "to": to,
            "type": "text", "text": {"preview_url": False, "body": text[:4096]}}
    # Step 4: send it (tests hand in a pretend client, so nothing really goes to Meta).
    own_client = client is None
    http = client or httpx.Client(timeout=settings.whatsapp_timeout_seconds)
    try:
        resp = http.post(_messages_url(settings), json=body, headers=_headers(settings))
    except httpx.HTTPError as exc:
        # Could not reach Meta at all (no internet, Meta down...).
        raise WhatsAppError(f"could not reach WhatsApp: {type(exc).__name__}") from None
    finally:
        # Close the connection if we opened it.
        if own_client:
            http.close()
    # Step 5: Meta said no: explain why (wrong token, outside the 24 hours, bad number...).
    if resp.status_code >= 400:
        raise WhatsAppError(f"WhatsApp refused the message: {_meta_error(resp)}")
    # Step 6: the receipt: Meta's id for the message, and the number it went to.
    data = resp.json()
    wa_id = (data.get("messages") or [{}])[0].get("id")
    return {"whatsapp_sent_to": to, "whatsapp_message_id": wa_id}


def phone_number_info(settings: Settings, client: httpx.Client | None = None) -> dict[str, Any]:
    """Ask Meta which WhatsApp number these settings belong to (used by the check command)."""
    # The phone number's own page on Meta, with the fields we want to show.
    url = (f"{settings.whatsapp_api_base.rstrip('/')}/{settings.whatsapp_api_version.strip()}/"
           f"{settings.whatsapp_phone_number_id.strip()}")
    params = {"fields": "display_phone_number,verified_name,quality_rating"}
    own_client = client is None
    http = client or httpx.Client(timeout=settings.whatsapp_timeout_seconds)
    try:
        resp = http.get(url, params=params, headers=_headers(settings))
    except httpx.HTTPError as exc:
        raise WhatsAppError(f"could not reach WhatsApp: {type(exc).__name__}") from None
    finally:
        if own_client:
            http.close()
    # Meta said no (usually a wrong or expired token, or a wrong Phone number ID).
    if resp.status_code >= 400:
        raise WhatsAppError(f"WhatsApp said no: {_meta_error(resp)}")
    return resp.json()
