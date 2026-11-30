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
# timedelta = a length of time, e.g. 45 minutes.
from datetime import timedelta
# "Any" = a value of any type.
from typing import Any

# func.count() counts rows; select builds a database question.
from sqlalchemy import func, select

# Env = the adapter's toolbox (database, settings, current time).
from app.adapters import Env
# The database tables this file reads and writes.
from app.models import Appointment, Lead, Property, StaffAgent
# Calendar helpers: read a time, check a slot is free, format a time.
from app.tools import calendar


# Can this viewing be booked? Returns a reason why not, or None if it can.
# "p" holds the details: lead_id, property_id, staff_id, start.
def check_booking(env: Env, p: dict[str, Any]) -> str | None:
    """Why this viewing cannot be booked, or None if it can."""
    # Check 1: find the lead (customer) in the database.
    lead = env.session.get(Lead, p["lead_id"])
    # Missing, deleted, or merged into another record: refuse.
    if lead is None or lead.deleted_at is not None or lead.merged_into is not None:
        return f"lead {p['lead_id']} does not exist or is no longer active"
    # Check 2: find the listing (".upper()" turns "p-008" into "P-008").
    prop = env.session.get(Property, str(p["property_id"]).upper())
    # No such listing: refuse.
    if prop is None:
        return f"listing {p['property_id']} does not exist"
    # Sold or rented already: nobody should view it.
    if prop.status != "available":
        return f"listing {prop.id} is {prop.status}, so it cannot be viewed"
    # Check 3: find the staff member who will show the property.
    staff = env.session.get(StaffAgent, p["staff_id"])
    # No such staff member: refuse.
    if staff is None:
        return f"staff member {p['staff_id']} does not exist"
    # They must be this listing's own agent, or a sales manager standing in.
    if staff.id != prop.agent_id and staff.role != "sales_manager":
        return f"{staff.id} does not show {prop.id}; its agent is {prop.agent_id}"
    # Check 4: turn the start time text into a real date-time.
    start = calendar.parse_start(p["start"], env.settings)
    # It could not be read (e.g. "next Tuesday-ish"): refuse.
    if start is None:
        return "start is not an ISO date-time"
    # It is now or in the past: refuse.
    if start <= env.now:
        return "start is in the past"
    # Check 5: work out when the viewing ends (start + viewing length from settings).
    end = start + timedelta(minutes=env.settings.viewing_minutes)
    # Is the staff member free for that whole time?
    if not calendar.is_free(env.session, staff.id, start, end):
        return f"{staff.id} already has a viewing at {calendar.local_iso(start, env.settings)}"
    # Every check passed: the booking may go ahead.
    return None


# Actually book the viewing (runs only after check_booking said yes).
def book(env: Env, p: dict[str, Any]) -> dict[str, Any]:
    """Write the viewing into the calendar and move the lead to stage 'viewing'."""
    # Turn the start time text into a date-time.
    start = calendar.parse_start(p["start"], env.settings)
    assert start is not None  # check_booking has already made sure
    # IDs run V-0001, V-0002 ... in the order bookings are made.
    count = env.session.execute(select(func.count()).select_from(Appointment)).scalar_one()
    # Build the new appointment row. "{count + 1:04d}" writes the number with 4 digits, e.g. 0003.
    appt = Appointment(id=f"V-{count + 1:04d}", lead_id=p["lead_id"], property_id=str(p["property_id"]).upper(),
                       staff_id=p["staff_id"], start=start,
                       end=start + timedelta(minutes=env.settings.viewing_minutes),
                       status="booked", created_at=env.now)
    # Queue the row to be saved.
    env.session.add(appt)
    # Find the lead again so we can update their stage.
    lead = env.session.get(Lead, p["lead_id"])
    # If they were still at an early stage, move them forward to "viewing".
    if lead is not None and lead.stage in ("new", "contacted"):
        lead.stage = "viewing"
    # Send the changes to the database now.
    env.session.flush()
    # Report what was booked: the appointment id and the local start time.
    return {"appointment_id": appt.id, "start": calendar.local_iso(start, env.settings)}


# Action name -> (check function, do-it function). Read by app/adapters/__init__.py.
HANDLERS = {"book_viewing": (check_booking, book)}
