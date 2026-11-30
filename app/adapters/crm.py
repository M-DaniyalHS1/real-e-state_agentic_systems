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
# "Any" = a value of any type.
from typing import Any

# select builds database questions.
from sqlalchemy import select

# Env = the adapter's toolbox (database, settings, current time).
from app.adapters import Env
# Appointment = viewings; Lead = customers.
from app.models import Appointment, Lead
# CRM helper rules (which fields may be changed, is a lead active...).
from app.tools import crm


# Helper: get the lead only if it is still active.
def _lead(env: Env, lead_id: str) -> Lead | None:
    """The lead if it exists and is still active, else None."""
    # Look it up.
    lead = env.session.get(Lead, lead_id)
    # Return it if found and active (not deleted or merged), otherwise None.
    return lead if lead is not None and crm.is_active(lead) else None


# --- update --------------------------------------------------------------------

# Can these fields be changed? (details: lead_id, fields)
def check_update(env: Env, p: dict[str, Any]) -> str | None:
    """Only the allowed fields, with allowed values, on an active lead."""
    # The lead must exist and be active.
    if _lead(env, p["lead_id"]) is None:
        return f"lead {p['lead_id']} does not exist or is no longer active"
    # Ask the CRM tool whether the fields and values are allowed.
    return crm.check_update_fields(p["fields"])


# Change the fields.
def update(env: Env, p: dict[str, Any]) -> dict[str, Any]:
    """Write the new field values."""
    # Get the lead.
    lead = _lead(env, p["lead_id"])
    # For each field, e.g. "stage" -> "won"...
    for key, value in p["fields"].items():
        # ...set it on the lead ("setattr" sets a field by its name).
        setattr(lead, key, value)
    # Save to the database.
    env.session.flush()
    # Report which lead and which fields changed.
    return {"lead_id": lead.id, "changed": sorted(p["fields"])}


# --- merge ---------------------------------------------------------------------

# Can these two leads be merged? (details: lead_id = keep, duplicate_id = fold in)
def check_merge(env: Env, p: dict[str, Any]) -> str | None:
    """Both leads must exist, be active and be different."""
    # Merging a lead with itself makes no sense.
    if p["lead_id"] == p["duplicate_id"]:
        return "a lead cannot be merged into itself"
    # Both leads must exist and be active.
    for key in ("lead_id", "duplicate_id"):
        if _lead(env, p[key]) is None:
            return f"lead {p[key]} does not exist or is no longer active"
    # All good.
    return None


# Do the merge.
def merge(env: Env, p: dict[str, Any]) -> dict[str, Any]:
    """Fold the duplicate into the lead we keep."""
    # The lead we keep, and the duplicate.
    keep, dup = _lead(env, p["lead_id"]), _lead(env, p["duplicate_id"])
    # Keep any contact detail the original was missing.
    keep.phone = keep.phone or dup.phone
    keep.email = keep.email or dup.email
    # If either asked us to stop messaging them, the merged lead keeps that.
    keep.do_not_contact = keep.do_not_contact or dup.do_not_contact
    # Copy the duplicate's message into the kept lead's notes.
    note = f"Merged duplicate {dup.id}. Their message: {dup.message}"
    # Add it below existing notes, or start the notes with it.
    keep.notes = f"{keep.notes}\n{note}" if keep.notes else note
    # Move the duplicate's viewings to the kept lead, counting them.
    moved = 0
    for appt in env.session.execute(select(Appointment).where(Appointment.lead_id == dup.id)).scalars():
        appt.lead_id = keep.id
        moved += 1
    # Mark the duplicate as "merged into" the kept lead (it is no longer active).
    dup.merged_into = keep.id
    # Save.
    env.session.flush()
    # Report what happened.
    return {"kept": keep.id, "merged": dup.id, "viewings_moved": moved}


# --- delete --------------------------------------------------------------------

# Can this lead be deleted? (details: lead_id, reason)
def check_delete(env: Env, p: dict[str, Any]) -> str | None:
    """The lead must exist and not be deleted already."""
    # Look it up.
    lead = env.session.get(Lead, p["lead_id"])
    # Not found: refuse.
    if lead is None:
        return f"lead {p['lead_id']} does not exist"
    # Already deleted: refuse.
    if lead.deleted_at is not None:
        return f"lead {lead.id} is already deleted"
    # All good.
    return None


# Do the delete (wipe personal data, keep an empty row).
def delete(env: Env, p: dict[str, Any]) -> dict[str, Any]:
    """Wipe personal details, cancel future viewings, mark deleted."""
    # Get the lead.
    lead = env.session.get(Lead, p["lead_id"])
    # Wipe name, phone and email.
    lead.name, lead.phone, lead.email = "Deleted", None, None
    # Wipe their message, notes and score.
    lead.message, lead.notes, lead.qualification = "[deleted]", None, None
    lead.do_not_contact = True  # a deleted person must never be messaged again
    # Record when it was deleted.
    lead.deleted_at = env.now
    # Cancel their future booked viewings, counting them.
    cancelled = 0
    for appt in env.session.execute(select(Appointment).where(
            Appointment.lead_id == lead.id, Appointment.status == "booked",
            Appointment.start > env.now)).scalars():
        appt.status = "cancelled"
        cancelled += 1
    # Save.
    env.session.flush()
    # Report what happened.
    return {"lead_id": lead.id, "deleted": True, "viewings_cancelled": cancelled}


# Action name -> (check function, do-it function).
HANDLERS = {
    "crm_update": (check_update, update),
    "crm_merge": (check_merge, merge),
    "crm_delete": (check_delete, delete),
}
