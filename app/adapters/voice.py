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
from typing import Any

from app.adapters import Env
from app.models import Callback, Lead, StaffAgent
from app.tools import staff as staff_tool


def _lead_ok(env: Env, lead_id: str) -> str | None:
    """Why this lead cannot get a callback, or None."""
    lead = env.session.get(Lead, lead_id)
    if lead is None or lead.deleted_at is not None:
        return f"lead {lead_id} does not exist"
    return None


def check_handover(env: Env, p: dict[str, Any]) -> str | None:
    """Real lead, real staff member, a note of sensible length."""
    if reason := _lead_ok(env, p["lead_id"]):
        return reason
    if env.session.get(StaffAgent, p["staff_id"]) is None:
        return f"staff member {p['staff_id']} does not exist"
    if len(p["summary"]) > env.settings.handover_summary_max_chars:
        return "hand-over note is too long"
    return None


def handover(env: Env, p: dict[str, Any]) -> dict[str, Any]:
    """Put the call in the staff member's callback list."""
    cb = Callback(lead_id=p["lead_id"], staff_id=p["staff_id"], summary=p["summary"], created_at=env.now)
    env.session.add(cb)
    env.session.flush()
    return {"callback_id": cb.id, "staff_id": cb.staff_id}


def _confirmer(env: Env, lead: Lead) -> str | None:
    """Who confirms an approved promise: the lead's own agent, else a sales manager."""
    if lead.assigned_agent_id:
        return lead.assigned_agent_id
    fallback = staff_tool.find_agent_for(env.session, area=None, city=None)
    return fallback.id if fallback else None


def check_commitment(env: Env, p: dict[str, Any]) -> str | None:
    """Only a real lead can be promised anything, and someone must confirm it."""
    if reason := _lead_ok(env, p["lead_id"]):
        return reason
    if _confirmer(env, env.session.get(Lead, p["lead_id"])) is None:
        return "no staff member is available to confirm the commitment"
    return None


def commitment(env: Env, p: dict[str, Any]) -> dict[str, Any]:
    """The commitment was approved: ask the lead's agent to confirm it to the customer."""
    lead = env.session.get(Lead, p["lead_id"])
    who = _confirmer(env, lead)
    cb = Callback(lead_id=lead.id, staff_id=who, summary=f"Approved commitment, please confirm: {p['commitment']}",
                  created_at=env.now)
    env.session.add(cb)
    env.session.flush()
    return {"callback_id": cb.id, "staff_id": who}


HANDLERS = {
    "voice_handover": (check_handover, handover),
    "voice_commitment": (check_commitment, commitment),
}
