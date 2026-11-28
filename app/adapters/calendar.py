"""Calendar adapter: books viewings in the sandbox calendar.

What it does: book_viewing creates an Appointment row, e.g. "lead L-0001
views P-008 with Usman (S-04) on Wednesday at 11:00".

The checks, in order (any failure stops the booking):
  1. the lead exists and has not been deleted or merged
  2. the listing exists and is still available (no viewings of sold flats)
  3. the staff member exists and is the one who shows this listing, or a
     sales manager (managers may stand in)
  4. the start time is a real date-time in the future
  5. the staff member has nothing else booked at that time

Business hours are NOT checked here: a booking outside hours is allowed if a
human approved it. That decision belongs to the approval gate (rule 12).
"""
from datetime import timedelta
from typing import Any

from sqlalchemy import func, select

from app.adapters import Env
from app.models import Appointment, Lead, Property, StaffAgent
from app.tools import calendar


def check_booking(env: Env, p: dict[str, Any]) -> str | None:
    """Why this viewing cannot be booked, or None if it can."""
    lead = env.session.get(Lead, p["lead_id"])
    if lead is None or lead.deleted_at is not None or lead.merged_into is not None:
        return f"lead {p['lead_id']} does not exist or is no longer active"
    prop = env.session.get(Property, str(p["property_id"]).upper())
    if prop is None:
        return f"listing {p['property_id']} does not exist"
    if prop.status != "available":
        return f"listing {prop.id} is {prop.status}, so it cannot be viewed"
    staff = env.session.get(StaffAgent, p["staff_id"])
    if staff is None:
        return f"staff member {p['staff_id']} does not exist"
    if staff.id != prop.agent_id and staff.role != "sales_manager":
        return f"{staff.id} does not show {prop.id}; its agent is {prop.agent_id}"
    start = calendar.parse_start(p["start"], env.settings)
    if start is None:
        return "start is not an ISO date-time"
    if start <= env.now:
        return "start is in the past"
    end = start + timedelta(minutes=env.settings.viewing_minutes)
    if not calendar.is_free(env.session, staff.id, start, end):
        return f"{staff.id} already has a viewing at {calendar.local_iso(start, env.settings)}"
    return None


def book(env: Env, p: dict[str, Any]) -> dict[str, Any]:
    """Write the viewing into the calendar and move the lead to stage 'viewing'."""
    start = calendar.parse_start(p["start"], env.settings)
    assert start is not None  # check_booking has already made sure
    # IDs run V-0001, V-0002 ... in the order bookings are made.
    count = env.session.execute(select(func.count()).select_from(Appointment)).scalar_one()
    appt = Appointment(id=f"V-{count + 1:04d}", lead_id=p["lead_id"], property_id=str(p["property_id"]).upper(),
                       staff_id=p["staff_id"], start=start,
                       end=start + timedelta(minutes=env.settings.viewing_minutes),
                       status="booked", created_at=env.now)
    env.session.add(appt)
    lead = env.session.get(Lead, p["lead_id"])
    if lead is not None and lead.stage in ("new", "contacted"):
        lead.stage = "viewing"
    env.session.flush()
    return {"appointment_id": appt.id, "start": calendar.local_iso(start, env.settings)}


HANDLERS = {"book_viewing": (check_booking, book)}
