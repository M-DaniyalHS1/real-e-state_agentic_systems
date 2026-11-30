"""Calendar tool: who is free when, and which viewings are coming up. Read only.

What it does: answers questions like "when is Usman (S-04) free this week
for a one-hour viewing?" or "which viewings start in the next 24 hours and
have not had a reminder yet?". It also writes the exact text of the two
calendar messages (the slot offer and the reminder), so the wording is
fixed by code and an AI cannot change it.

Why read only: the Appointment agent may look at the calendar, but it can
never book anything here. Booking happens in app/adapters/calendar.py, and
only after the approval gate has said yes.

About times: everything in the database is stored as UTC without a time
zone ("naive UTC"). Customers and staff think in Karachi time, so slots are
offered as Karachi times such as "2026-12-02T11:00:00+05:00".
Example: 11:00 in Karachi is 06:00 UTC.
"""
# datetime = a date and time; timedelta = a length of time; timezone.utc = UTC.
from datetime import datetime, timedelta, timezone
# ZoneInfo knows the time zones, e.g. "Asia/Karachi".
from zoneinfo import ZoneInfo

# select builds database questions.
from sqlalchemy import select
# Session = an open conversation with the database.
from sqlalchemy.orm import Session

# Settings: office hours, viewing length, time zone, etc.
from app.config import Settings
# Appointment = a viewing; Property = a listing.
from app.models import Appointment, Property

# The UTC time zone.
UTC = ZoneInfo("UTC")


# --- time helpers ----------------------------------------------------------------

# Read a start time typed as text.
def parse_start(value: str, settings: Settings) -> datetime | None:
    """Turn an ISO date-time into naive UTC. A time with no zone is taken as
    agency (Karachi) time. Returns None for text that is not a date-time."""
    try:
        # Read text like "2026-12-02T11:00:00+05:00".
        start = datetime.fromisoformat(value)
    # Not a valid date-time.
    except (TypeError, ValueError):
        return None
    # No time zone was written...
    if start.tzinfo is None:
        # "2026-12-02T11:00" means 11:00 in Karachi, not 11:00 UTC.
        start = start.replace(tzinfo=ZoneInfo(settings.agency_timezone))
    # Convert to UTC and drop the zone label (how the database stores times).
    return start.astimezone(timezone.utc).replace(tzinfo=None)


# Show a stored time as Karachi time text.
def local_iso(utc_naive: datetime, settings: Settings) -> str:
    """Naive UTC -> Karachi time as ISO text, e.g. '2026-12-02T11:00:00+05:00'."""
    # Label it UTC, convert to Karachi, write as text.
    return utc_naive.replace(tzinfo=UTC).astimezone(ZoneInfo(settings.agency_timezone)).isoformat()


# Show a stored time in friendly words.
def human_time(utc_naive: datetime, settings: Settings) -> str:
    """Naive UTC -> a friendly Karachi time, e.g. 'Wednesday 2 December, 11:00'."""
    # Convert to Karachi time.
    local = utc_naive.replace(tzinfo=UTC).astimezone(ZoneInfo(settings.agency_timezone))
    # %A = weekday name, %B = month name, %H:%M = hours:minutes.
    return f"{local:%A} {local.day} {local:%B}, {local:%H:%M}"


# --- lookups -----------------------------------------------------------------------

# Who shows this listing?
def listing_agent(session: Session, property_id: str) -> str | None:
    """The staff member who shows this listing (its agent_id), if any."""
    # Look up the listing.
    prop = session.get(Property, property_id.upper())
    # Its agent's id, or None if the listing does not exist.
    return prop.agent_id if prop else None


# Is this staff member free between start and end?
def is_free(session: Session, staff_id: str, start: datetime, end: datetime,
            ignore_id: str | None = None) -> bool:
    """True if the staff member has no booked viewing overlapping [start, end)."""
    # Two time ranges overlap when each one starts before the other ends.
    stmt = select(Appointment.id).where(
        Appointment.staff_id == staff_id,
        Appointment.status == "booked",
        Appointment.start < end,
        Appointment.end > start,
    )
    # Optionally skip one viewing (e.g. the one being moved).
    if ignore_id:
        stmt = stmt.where(Appointment.id != ignore_id)
    # Free if no clashing viewing was found.
    return session.execute(stmt).first() is None


# Does a viewing at this time fit inside office hours?
def in_business_hours(start: datetime, settings: Settings) -> bool:
    """True if a viewing starting at `start` (naive UTC) fits inside opening
    hours: a working day, from business_hour_start to business_hour_end local."""
    # The start in Karachi time.
    local = start.replace(tzinfo=UTC).astimezone(ZoneInfo(settings.agency_timezone))
    # When it would end.
    end = local + timedelta(minutes=settings.viewing_minutes)
    # All four must be true:
    return (local.weekday() in settings.business_days          # a working day (0 = Monday)
            and local.hour >= settings.business_hour_start      # not before opening
            and (end.hour, end.minute) <= (settings.business_hour_end, 0)  # ends by closing
            and end.date() == local.date())                     # does not run past midnight


# Find the next free viewing times.
def free_slots(session: Session, settings: Settings, staff_id: str, now: datetime,
               limit: int | None = None) -> list[datetime]:
    """The next free viewing slots for a staff member, inside business hours.

    Walks forward hour by hour from now, for viewing_search_days days, and
    keeps slots that are (1) in business hours, (2) far enough ahead
    (viewing_min_notice_hours) and (3) not clashing with a booking.
    Returns naive UTC datetimes, earliest first."""
    # How many slots to find (given, or from the settings, e.g. 3).
    limit = limit or settings.viewing_slots_offered
    # The agency's time zone.
    tz = ZoneInfo(settings.agency_timezone)
    # The earliest allowed start (now + minimum notice).
    earliest = now + timedelta(hours=settings.viewing_min_notice_hours)
    # How long a viewing lasts.
    length = timedelta(minutes=settings.viewing_minutes)
    # Start at the top of the current hour, in local time.
    cursor = now.replace(tzinfo=UTC).astimezone(tz).replace(minute=0, second=0, microsecond=0)
    # Stop searching after N days.
    stop = cursor + timedelta(days=settings.viewing_search_days)
    # The slots found.
    slots: list[datetime] = []
    # Step through hour by hour until we have enough or run out of days.
    while cursor < stop and len(slots) < limit:
        # This hour in UTC (how the database stores times).
        start = cursor.astimezone(timezone.utc).replace(tzinfo=None)
        # Keep it if: far enough ahead, in office hours, and the staff member is free.
        if start >= earliest and in_business_hours(start, settings) and \
                is_free(session, staff_id, start, start + length):
            slots.append(start)
        # Move on one hour.
        cursor += timedelta(hours=1)
    return slots


# Fetch one viewing.
def get_appointment(session: Session, appointment_id: str) -> Appointment | None:
    """One viewing by its ID, e.g. 'V-0001'."""
    return session.get(Appointment, appointment_id)


# Which viewings need a reminder now?
def due_for_reminder(session: Session, settings: Settings, now: datetime) -> list[Appointment]:
    """Booked viewings that start within reminder_window_hours and have not
    had a reminder yet. Used by the daily reminder job."""
    # The end of the reminder window (e.g. now + 24 hours).
    until = now + timedelta(hours=settings.reminder_window_hours)
    return list(session.execute(
        select(Appointment).where(
            # Still booked.
            Appointment.status == "booked",
            # No reminder sent yet.
            Appointment.reminder_sent_at.is_(None),
            # Starts in the future...
            Appointment.start > now,
            # ...but within the window.
            Appointment.start <= until,
        # Soonest first.
        ).order_by(Appointment.start)
    ).scalars())


# --- the two fixed calendar messages ----------------------------------------------
# These are templates, not AI text. Because the AI never writes these words,
# a tricked AI cannot slip a fake price or a phishing link into them. That is
# why the gate can let them through without a human (rules 12 and 13).
# EDIT HERE to change the wording of slot offers and reminders.

# The message offering viewing times.
def slot_offer_text(name: str, property_id: str, slots: list[datetime], settings: Settings) -> str:
    """The message that offers viewing times to a customer."""
    # Greeting and opening line.
    lines = [f"Assalam o Alaikum {name},", "",
             f"You can view {property_id} at any of these times:"]
    # One numbered line per slot: "  1. Wednesday 2 December, 11:00".
    lines += [f"  {i}. {human_time(s, settings)}" for i, s in enumerate(slots, 1)]
    # Closing lines, including the AI disclosure.
    lines += ["", "Reply with the number that suits you and we will confirm.",
              "This message was sent by our AI assistant."]
    # Join with line breaks.
    return "\n".join(lines)


# The reminder message before a viewing.
def reminder_text(name: str, appt: Appointment, staff_name: str, settings: Settings) -> str:
    """The reminder sent before a booked viewing."""
    return (f"Assalam o Alaikum {name}, a reminder that your viewing of {appt.property_id} is on "
            f"{human_time(appt.start, settings)} with {staff_name}. Reply CHANGE to pick another time. "
            "This message was sent by our AI assistant.")
