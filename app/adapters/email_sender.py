"""Email sender: really sends an email through Gmail, when you switch it on.

What it does: the messaging adapter (messaging.py) always saves every
message in the outbound_messages table. When a message's channel is
"email" AND you have set GAT_EMAIL_PROVIDER=gmail in .env, it also calls
send() here, which logs in to Gmail and sends a real email.

Why Gmail with an "App Password": it is the simplest safe way for a
student demo. You do not give the app your normal Gmail password. Google
gives you a separate 16-letter password just for this app, which you can
delete at any time (myaccount.google.com/apppasswords). It needs 2-Step
Verification to be on. Step-by-step setup: docs/GMAIL_SETUP.md.

Safety, in order:
  1. Nothing here runs unless the approval gate and the Claim Checker have
     already let the message through. Only the executor reaches adapters.
  2. The default is GAT_EMAIL_PROVIDER=sandbox: no email ever leaves the PC.
  3. GAT_EMAIL_TEST_RECIPIENT (recommended for the demo): every real email
     goes to that one inbox instead of the customer, with a line saying
     who it was meant for. So a demo can never email a stranger.
  4. Made-up addresses such as mehwish@example.com (the sandbox customers)
     are refused, because no real person reads them.
  5. The password is never written to the database, the audit log or the
     screen.

Later, for the company: switch GAT_EMAIL_SMTP_HOST / GAT_EMAIL_ADDRESS /
GAT_EMAIL_PASSWORD to the company's own mail server (for example Google
Workspace on their domain); nothing else changes.
"""
# smtplib = Python's built-in tool for sending email (no extra install).
import smtplib
# ssl = makes the connection to Gmail encrypted, so nobody can read it on the way.
import ssl
# EmailMessage = a ready-made "envelope" for one email (to, from, subject, body).
from email.message import EmailMessage
# formataddr turns ("Sandbox Estates", "me@gmail.com") into "Sandbox Estates <me@gmail.com>".
from email.utils import formataddr

# The settings (all the GAT_ switches from .env).
from app.config import Settings

# Email domains that are made up on purpose and never reach a real person.
# The sandbox customers use them (e.g. tariq@example.com).
_FAKE_DOMAINS = ("example.com", "example.org", "example.net")
# Endings that are also reserved for testing and never real.
_FAKE_ENDINGS = (".test", ".example", ".invalid", ".localhost")

# A subject line for each kind of message, so the email does not arrive blank.
SUBJECTS = {
    "reply": "Re: your property enquiry",
    "send_followup": "Still looking for a property?",
    "offer_viewing_slots": "Viewing times for your property",
    "send_viewing_reminder": "Reminder: your property viewing",
}


# A special error meaning "the email could not be sent".
class EmailError(Exception):
    """Gmail refused the email, or the email settings are not complete."""


# Is real email switched on?
def enabled(settings: Settings) -> bool:
    """False for the sandbox (the default); True for anything else, e.g. "gmail"."""
    # Lower-case it, so "Gmail" and "GMAIL" also work. A typo such as "gmial"
    # also counts as "on", so settings_problem() can tell you about it
    # instead of silently staying in the sandbox.
    return settings.email_provider.strip().lower() not in ("", "sandbox")


# What is missing from .env, if anything?
def settings_problem(settings: Settings) -> str | None:
    """Why real email cannot work with these settings, or None if they look complete."""
    # Sandbox mode: nothing is needed.
    if not enabled(settings):
        return None
    # The provider must be one we know.
    if settings.email_provider.strip().lower() not in ("gmail", "smtp"):
        return f"unknown GAT_EMAIL_PROVIDER {settings.email_provider!r} (use sandbox or gmail)"
    # We need the Gmail address to send from...
    if not settings.email_address:
        return "real email is on (GAT_EMAIL_PROVIDER=gmail) but GAT_EMAIL_ADDRESS is empty in .env"
    # ...and its App Password.
    if settings.email_password is None:
        return "real email is on (GAT_EMAIL_PROVIDER=gmail) but GAT_EMAIL_PASSWORD is empty in .env"
    # All there.
    return None


# Is this a made-up address that no real person reads?
def is_fake_address(address: str) -> bool:
    """True for sandbox addresses such as 'tariq@example.com'."""
    # Take the part after the @ and lower-case it ("Example.COM" -> "example.com").
    domain = address.rsplit("@", 1)[-1].strip().lower()
    # Fake if it is one of the reserved domains, or a sub-part of one, or ends in a test ending.
    return (domain in _FAKE_DOMAINS or domain.endswith(tuple("." + d for d in _FAKE_DOMAINS))
            or domain.endswith(_FAKE_ENDINGS))


# Who will really receive it?
def recipient_for(settings: Settings, customer_email: str | None) -> str | None:
    """The address the email will really go to, or None if there is nowhere safe to send it."""
    # Demo safety switch: everything goes to the test inbox.
    if settings.email_test_recipient:
        return settings.email_test_recipient.strip()
    # No address on the customer, or a made-up one: nowhere safe.
    if not customer_email or is_fake_address(customer_email):
        return None
    # Otherwise the customer's own address.
    return customer_email.strip()


# Could an email to this customer go out? (Asked BEFORE a human is asked to approve.)
def check(settings: Settings, customer_email: str | None) -> str | None:
    """Why an email to this customer cannot be sent, or None if it can."""
    # Step 1: the .env settings must be complete.
    if problem := settings_problem(settings):
        return problem
    # Step 2: there must be a safe address to send to.
    if recipient_for(settings, customer_email) is None:
        # Explain which of the two problems it is.
        if not customer_email:
            return "this customer has no email address"
        return (f"{customer_email} is a made-up sandbox address; set GAT_EMAIL_TEST_RECIPIENT "
                "in .env to send demo emails to your own inbox")
    # Fine.
    return None


# Build the email "envelope".
def build_message(settings: Settings, to: str, subject: str, body: str,
                  meant_for: str | None = None) -> EmailMessage:
    """Make the email: who from, who to, subject and text."""
    # A fresh, empty email.
    msg = EmailMessage()
    # From: "Sandbox Estates <your.gmail@gmail.com>".
    msg["From"] = formataddr((settings.email_from_name, settings.email_address))
    # To: the real recipient.
    msg["To"] = to
    # The subject line.
    msg["Subject"] = subject
    # In test-inbox mode, say at the top who the email was really for.
    if meant_for is not None and meant_for != to:
        body = f"[Demo: this email was meant for {meant_for}]\n\n{body}"
    # The text of the email.
    msg.set_content(body)
    # Ready.
    return msg


# Really send it.
def send(settings: Settings, customer_email: str | None, action_type: str, body: str) -> dict:
    """Send one email through Gmail and return a short receipt (never the password)."""
    # Step 1: check the settings and the address once more, right before sending.
    if problem := check(settings, customer_email):
        raise EmailError(problem)
    # Step 2: work out where it goes (the test inbox, or the customer).
    to = recipient_for(settings, customer_email)
    # Step 3: pick the subject for this kind of message.
    subject = SUBJECTS.get(action_type, "A message from " + settings.email_from_name)
    # Step 4: in test-inbox mode, remember who it was really meant for.
    meant_for = (customer_email or "(no address)") if settings.email_test_recipient else None
    # Step 5: build the email.
    msg = build_message(settings, to, subject, body, meant_for=meant_for)
    # Step 6: Google shows App Passwords as "abcd efgh ijkl mnop"; take the spaces out.
    password = settings.email_password.get_secret_value().replace(" ", "")
    try:
        # Step 7: open an encrypted connection to Gmail (smtp.gmail.com, port 465).
        with smtplib.SMTP_SSL(settings.email_smtp_host, settings.email_smtp_port,
                              timeout=settings.email_timeout_seconds,
                              context=ssl.create_default_context()) as server:
            # Step 8: log in with the Gmail address and its App Password.
            server.login(settings.email_address, password)
            # Step 9: hand the email over to Gmail, which delivers it.
            server.send_message(msg)
    # Wrong password, or 2-Step Verification not on.
    except smtplib.SMTPAuthenticationError:
        raise EmailError("Gmail refused the login: check GAT_EMAIL_ADDRESS and the 16-letter "
                         "App Password in .env (see docs/GMAIL_SETUP.md)") from None
    # Any other email or network problem (no internet, Gmail busy...).
    except (smtplib.SMTPException, OSError) as exc:
        raise EmailError(f"email could not be sent: {type(exc).__name__}: {exc}") from None
    # Step 10: a receipt for the records: where it went and with which subject.
    return {"email_sent_to": to, "email_subject": subject, "email_provider": "gmail"}
