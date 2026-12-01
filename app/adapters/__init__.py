"""Sandbox adapters: the pretend outside world (calendar, CRM, messaging,
social media, payments, phone).

What it does: each module here carries out one family of actions, e.g. the
calendar adapter books a viewing and the payments adapter issues a refund.
In the sandbox nothing really leaves the computer: a "sent" WhatsApp
message is a row in outbound_messages, a "published" post is a row in
social_posts, and so on. Real connectors replace these modules later,
behind the same two functions.

Every adapter offers two functions per action type:

  check(...)  "Could this action happen right now?" For example: is that
              time slot still free, does invoice INV-2026-114 really say
              PKR 150,000, has this customer unsubscribed? Returns the
              reason it cannot, or None if it can.
  apply(...)  Do it. Runs check() again first, because the world may have
              changed while a human was deciding (someone else booked the
              slot, the tenant already paid).

Who may call this package: ONLY the executor in app/tools/actions.py, after
the approval gate has said yes, and the orchestrator, which calls check()
so a human is never asked to approve something impossible. AI agents never
import it; tests/test_adapters.py fails if one does.

    calendar.py   book_viewing
    messaging.py  send_reply, negotiate_price, send_followup, send_payment_reminder,
                  offer_viewing_slots, send_viewing_reminder
                  (email_sender.py really sends the email ones through Gmail when
                  GAT_EMAIL_PROVIDER=gmail; see docs/GMAIL_SETUP.md)
    crm.py        crm_update, crm_delete, crm_merge
    social.py     publish_post
    payments.py   issue_refund
    voice.py      voice_commitment, voice_handover
"""
# HOW TO ADD A NEW ACTION: write a check function and an apply function in
# the right adapter file, add them to that file's HANDLERS table, and add the
# action type to app/approval/catalog.py so the gate knows who may approve it.
# Callable = a function type.
from collections.abc import Callable
# dataclass = a simple box of named values.
from dataclasses import dataclass
# datetime = a date and time.
from datetime import datetime
# "Any" = a value of any type.
from typing import Any

# Session = an open conversation with the database.
from sqlalchemy.orm import Session

# All the system's switches.
from app.config import Settings


# A special error meaning "the outside world said no".
class AdapterError(Exception):
    """The outside world refused the action (slot taken, invoice already paid...)."""


# The toolbox every adapter function receives. frozen=True: cannot be changed.
@dataclass(frozen=True)
class Env:
    """What every adapter function gets besides the action's parameters."""

    # The database connection.
    session: Session
    # The settings.
    settings: Settings
    now: datetime  # naive UTC


# One entry per action type: (check, apply).
# "Check" is a function that takes (Env, details) and returns a reason or None.
Check = Callable[[Env, dict[str, Any]], str | None]
# "Apply" is a function that takes (Env, details) and returns what happened.
Apply = Callable[[Env, dict[str, Any]], dict[str, Any]]


# Builds one big table of all actions from all adapter files.
def _handlers() -> dict[str, tuple[Check, Apply]]:
    """Collect every adapter's handlers into one table (imported lazily to
    keep start-up simple and avoid import loops)."""
    from app.adapters import calendar, crm, messaging, payments, social, voice

    # Start with an empty table.
    table: dict[str, tuple[Check, Apply]] = {}
    # Add each adapter file's HANDLERS to it.
    for module in (calendar, crm, messaging, payments, social, voice):
        table.update(module.HANDLERS)
    # Return the full table, e.g. {"book_viewing": (check_booking, book), ...}.
    return table


# Ask: could this action happen right now?
def check(env: Env, action_type: str, params: dict[str, Any]) -> str | None:
    """Why this action cannot happen right now, or None if it can."""
    # Find the (check, apply) pair for this action type.
    handler = _handlers().get(action_type)
    # Unknown action: refuse.
    if handler is None:
        return f"no sandbox adapter handles {action_type}"
    try:
        # Run the check function (handler[0] is the check; handler[1] is the apply).
        return handler[0](env, params)
    except Exception as exc:  # a broken check must stop the action, not let it through
        # If the check itself crashed, refuse rather than allow (safe default).
        return f"adapter check failed: {type(exc).__name__}"


# Actually do the action.
def apply(env: Env, action_type: str, params: dict[str, Any]) -> dict[str, Any]:
    """Carry the action out and return what happened, e.g. {"appointment_id": "V-0003"}.
    Raises AdapterError if it cannot happen (checked again here on purpose)."""
    # Find the (check, apply) pair.
    handler = _handlers().get(action_type)
    # Unknown action: stop with an error.
    if handler is None:
        raise AdapterError(f"no sandbox adapter handles {action_type}")
    # Check again right before doing it (things may have changed while waiting for approval).
    if reason := check(env, action_type, params):
        raise AdapterError(reason)
    # All fine: run the apply function and return its result.
    return handler[1](env, params)
