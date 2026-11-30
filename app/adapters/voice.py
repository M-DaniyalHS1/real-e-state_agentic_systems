"""Voice adapter: hands calls over to staff.

What it does: both voice actions end with a person calling the customer
back, so both create a Callback row for a staff member.

  voice_handover    the AI hands the call to a person ("let me connect you
                    to Usman"). Safe, so the gate allows it without waiting.
  voice_commitment  the caller asked for a promise ("hold the flat until
                    Friday"). The AI cannot promise anything. A sales
                    manager or admin must approve first; once they have,
                    the lead's agent gets a callback to confirm it.
"""
# "Any" = a value of any type.
from typing import Any

# Env = the adapter's toolbox (database, settings, current time).
from app.adapters import Env
# Callback = a "please call this customer back" note; Lead = a customer; StaffAgent = a staff member.
from app.models import Callback, Lead, StaffAgent
# The staff directory tool, used to find a fallback person.
from app.tools import staff as staff_tool


# Helper: is this lead real and active? Returns a reason if not.
def _lead_ok(env: Env, lead_id: str) -> str | None:
    """Why this lead cannot get a callback, or None."""
    # Look up the lead.
    lead = env.session.get(Lead, lead_id)
    # Missing or deleted: refuse.
    if lead is None or lead.deleted_at is not None:
        return f"lead {lead_id} does not exist"
    # Fine.
    return None


# Can the call be handed over? (details: lead_id, staff_id, summary)
def check_handover(env: Env, p: dict[str, Any]) -> str | None:
    """Real lead, real staff member, a note of sensible length."""
    # Check the lead first; ":=" stores the reason and tests it in one go.
    if reason := _lead_ok(env, p["lead_id"]):
        return reason
    # Check the staff member exists.
    if env.session.get(StaffAgent, p["staff_id"]) is None:
        return f"staff member {p['staff_id']} does not exist"
    # Check the hand-over note is not too long (limit from the settings).
    if len(p["summary"]) > env.settings.handover_summary_max_chars:
        return "hand-over note is too long"
    # All good.
    return None


# Do the hand-over: add a callback note for the staff member.
def handover(env: Env, p: dict[str, Any]) -> dict[str, Any]:
    """Put the call in the staff member's callback list."""
    # Build the callback row.
    cb = Callback(lead_id=p["lead_id"], staff_id=p["staff_id"], summary=p["summary"], created_at=env.now)
    # Queue it to be saved.
    env.session.add(cb)
    # Save now so it gets an id.
    env.session.flush()
    # Report the callback id and who will call.
    return {"callback_id": cb.id, "staff_id": cb.staff_id}


# Helper: who should confirm an approved promise to the customer?
def _confirmer(env: Env, lead: Lead) -> str | None:
    """Who confirms an approved promise: the lead's own agent, else a sales manager."""
    # If the lead already has an agent, that agent confirms.
    if lead.assigned_agent_id:
        return lead.assigned_agent_id
    # Otherwise ask the staff directory for any sales manager.
    fallback = staff_tool.find_agent_for(env.session, area=None, city=None)
    # Return their id, or None if there is nobody.
    return fallback.id if fallback else None


# Can a promise be passed on? (details: lead_id, commitment)
def check_commitment(env: Env, p: dict[str, Any]) -> str | None:
    """Only a real lead can be promised anything, and someone must confirm it."""
    # The lead must be real.
    if reason := _lead_ok(env, p["lead_id"]):
        return reason
    # Someone must be available to confirm.
    if _confirmer(env, env.session.get(Lead, p["lead_id"])) is None:
        return "no staff member is available to confirm the commitment"
    # All good.
    return None


# A manager approved the promise: ask a staff member to confirm it to the customer.
def commitment(env: Env, p: dict[str, Any]) -> dict[str, Any]:
    """The commitment was approved: ask the lead's agent to confirm it to the customer."""
    # Find the lead.
    lead = env.session.get(Lead, p["lead_id"])
    # Find who confirms it.
    who = _confirmer(env, lead)
    # Build a callback note that says what was promised.
    cb = Callback(lead_id=lead.id, staff_id=who, summary=f"Approved commitment, please confirm: {p['commitment']}",
                  created_at=env.now)
    # Queue it and save it.
    env.session.add(cb)
    env.session.flush()
    # Report the callback id and who will call.
    return {"callback_id": cb.id, "staff_id": who}


# Action name -> (check function, do-it function).
HANDLERS = {
    "voice_handover": (check_handover, handover),
    "voice_commitment": (check_commitment, commitment),
}
