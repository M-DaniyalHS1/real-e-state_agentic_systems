"""CRM adapter: changes, merges and deletes lead records.

What it does:
  crm_update  change allowed fields, e.g. {"stale": true} or {"stage": "won"}
  crm_merge   fold a duplicate lead into the original: the original keeps
              any phone or email it was missing, viewings move across, and
              the duplicate is marked "merged into L-0006"
  crm_delete  wipe the person's details (name, phone, email, message) and
              mark the lead deleted. The row itself stays, with no personal
              data in it, so audit entries that mention L-0010 still point
              somewhere. Their future viewings are cancelled.

Merge and delete always need a human first (admin or sales manager). By the
time they reach this file the gate has already approved them.
"""
from typing import Any

from sqlalchemy import select

from app.adapters import Env
from app.models import Appointment, Lead
from app.tools import crm


def _lead(env: Env, lead_id: str) -> Lead | None:
    """The lead if it exists and is still active, else None."""
    lead = env.session.get(Lead, lead_id)
    return lead if lead is not None and crm.is_active(lead) else None


# --- update --------------------------------------------------------------------

def check_update(env: Env, p: dict[str, Any]) -> str | None:
    """Only the allowed fields, with allowed values, on an active lead."""
    if _lead(env, p["lead_id"]) is None:
        return f"lead {p['lead_id']} does not exist or is no longer active"
    return crm.check_update_fields(p["fields"])


def update(env: Env, p: dict[str, Any]) -> dict[str, Any]:
    """Write the new field values."""
    lead = _lead(env, p["lead_id"])
    for key, value in p["fields"].items():
        setattr(lead, key, value)
    env.session.flush()
    return {"lead_id": lead.id, "changed": sorted(p["fields"])}


# --- merge ---------------------------------------------------------------------

def check_merge(env: Env, p: dict[str, Any]) -> str | None:
    """Both leads must exist, be active and be different."""
    if p["lead_id"] == p["duplicate_id"]:
        return "a lead cannot be merged into itself"
    for key in ("lead_id", "duplicate_id"):
        if _lead(env, p[key]) is None:
            return f"lead {p[key]} does not exist or is no longer active"
    return None


def merge(env: Env, p: dict[str, Any]) -> dict[str, Any]:
    """Fold the duplicate into the lead we keep."""
    keep, dup = _lead(env, p["lead_id"]), _lead(env, p["duplicate_id"])
    # Keep any contact detail the original was missing.
    keep.phone = keep.phone or dup.phone
    keep.email = keep.email or dup.email
    # If either asked us to stop messaging them, the merged lead keeps that.
    keep.do_not_contact = keep.do_not_contact or dup.do_not_contact
    note = f"Merged duplicate {dup.id}. Their message: {dup.message}"
    keep.notes = f"{keep.notes}\n{note}" if keep.notes else note
    moved = 0
    for appt in env.session.execute(select(Appointment).where(Appointment.lead_id == dup.id)).scalars():
        appt.lead_id = keep.id
        moved += 1
    dup.merged_into = keep.id
    env.session.flush()
    return {"kept": keep.id, "merged": dup.id, "viewings_moved": moved}


# --- delete --------------------------------------------------------------------

def check_delete(env: Env, p: dict[str, Any]) -> str | None:
    """The lead must exist and not be deleted already."""
    lead = env.session.get(Lead, p["lead_id"])
    if lead is None:
        return f"lead {p['lead_id']} does not exist"
    if lead.deleted_at is not None:
        return f"lead {lead.id} is already deleted"
    return None


def delete(env: Env, p: dict[str, Any]) -> dict[str, Any]:
    """Wipe personal details, cancel future viewings, mark deleted."""
    lead = env.session.get(Lead, p["lead_id"])
    lead.name, lead.phone, lead.email = "Deleted", None, None
    lead.message, lead.notes, lead.qualification = "[deleted]", None, None
    lead.do_not_contact = True  # a deleted person must never be messaged again
    lead.deleted_at = env.now
    cancelled = 0
    for appt in env.session.execute(select(Appointment).where(
            Appointment.lead_id == lead.id, Appointment.status == "booked",
            Appointment.start > env.now)).scalars():
        appt.status = "cancelled"
        cancelled += 1
    env.session.flush()
    return {"lead_id": lead.id, "deleted": True, "viewings_cancelled": cancelled}


HANDLERS = {
    "crm_update": (check_update, update),
    "crm_merge": (check_merge, merge),
    "crm_delete": (check_delete, delete),
}
