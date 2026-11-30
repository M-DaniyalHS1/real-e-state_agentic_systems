"""Appointment agent: offers viewing slots, books viewings and sends reminders.

What it does, by job (the task's payload says which one):

  offer   "When can I see P-008?"  Looks up the free hours of the staff
          member who shows P-008 and proposes offer_viewing_slots with the
          next three free slots inside office hours.
  book    "Book me for Wednesday 11:00."  If that hour is free, proposes
          book_viewing. If it is taken, proposes the next free slots instead.
  remind  (run by the daily scheduler) For every viewing in the next 24
          hours that has not had a reminder, proposes send_viewing_reminder.

    {"job": "offer",  "lead_id": "L-0002", "property_id": "P-009"}
    {"job": "book",   "lead_id": "L-0002", "property_id": "P-009", "start": "2026-12-02T11:00:00+05:00"}
    {"job": "remind"}

What the gate does with it (brief, section 4: "bookings outside hours"
need approval):
  * a booking inside office hours (Mon-Sat, 10:00-19:00 Karachi) is
    allowed straight away (rule 12); outside hours it waits for a person
  * slot offers and reminders are fixed templates, so they are allowed
    too (rules 12 and 13)
  * if the request came from the public (the website, a customer
    message), the run is "untrusted" and everything waits for a senior
    person (rule 10), even an in-hours booking.

No AI model is used here. Picking free hours from a calendar is simple
arithmetic, and plain code cannot be talked into booking a sold flat. The
customer's own words, if the task carries any, are logged as untrusted and
never used to decide anything.
"""
# timedelta = a length of time (the viewing length).
from datetime import timedelta
# Any = any type; ClassVar = a value that belongs to the class.
from typing import Any, ClassVar

# The toolbox each agent gets.
from app.agents.base import AgentContext
# Lead = a customer record.
from app.models import Lead
# Read-only tools: calendar (free slots), crm (is the lead active), listings (facts).
from app.tools import calendar, crm, listings


# The agent itself.
class AppointmentAgent:
    """Turns viewing requests into proposed slot offers, bookings and reminders."""

    # Its name.
    name: ClassVar[str] = "appointment"
    # It takes "viewing" tasks.
    handles: ClassVar[frozenset[str]] = frozenset({"viewing"})
    # Its actions go through the approval gate.
    needs_approval: ClassVar[bool] = True

    # Called by the orchestrator for one task.
    def run(self, ctx: AgentContext) -> dict[str, Any]:
        """Work out which job this is and do it."""
        # The task's details.
        payload = ctx.task.payload
        # Anything the customer typed ("can we do Sunday evening?") is outside
        # content. Note it, so every proposal faces the stricter rules.
        if payload.get("message"):
            ctx.mark_untrusted("customer message in viewing request")
        # Which job: the one named, or "book" if a time was given, else "offer".
        job = payload.get("job") or ("book" if payload.get("start") else "offer")
        # Reminders are a separate job.
        if job == "remind":
            return self._remind(ctx)
        # Only "offer" and "book" are left; anything else is a mistake.
        if job not in ("offer", "book"):
            raise ValueError(f"unknown appointment job {job!r}")
        return self._offer_or_book(ctx, job)

    # --- offer and book ---------------------------------------------------------

    def _offer_or_book(self, ctx: AgentContext, job: str) -> dict[str, Any]:
        """Book the requested hour if it is free; otherwise offer free hours."""
        # Short names for the task details and settings.
        payload = ctx.task.payload
        s = ctx.settings
        # The customer (stops with an error if not found).
        lead = self._lead(ctx, payload.get("lead_id"))
        # The listing id in capitals.
        pid = str(payload.get("property_id") or "").upper()
        # How to reach the customer: as asked, else their usual channel, else WhatsApp.
        channel = payload.get("channel") or lead.channel or "whatsapp"

        # Step 1: the listing must exist and still be on the market.
        facts = listings.get_listing(ctx.session, pid) if pid else None
        ctx.log(self.name, "tool_call", {"tool": "listings.get_listing", "property_id": pid,
                                         "result": facts.as_dict() if facts else None})
        if facts is None or not facts.available:
            return {"lead_id": lead.id, "property_id": pid, "outcome": "listing_unavailable",
                    "status": facts.status if facts else "not found"}

        # Step 2: who shows this listing? Their calendar is the one we use.
        staff_id = calendar.listing_agent(ctx.session, pid)
        if staff_id is None:
            return {"lead_id": lead.id, "property_id": pid, "outcome": "no_agent_for_listing"}

        # Step 3 (book only): is the requested hour free?
        if job == "book":
            # Read the requested start time.
            start = calendar.parse_start(str(payload.get("start") or ""), s)
            if start is None:
                raise ValueError("start must be an ISO date-time such as 2026-12-02T11:00:00+05:00")
            # When the viewing would end.
            end = start + timedelta(minutes=s.viewing_minutes)
            # Free = in the future AND nothing else booked for the staff member then.
            free = start > ctx.now() and calendar.is_free(ctx.session, staff_id, start, end)
            ctx.log(self.name, "tool_call", {"tool": "calendar.is_free", "staff_id": staff_id,
                                             "start": calendar.local_iso(start, s), "result": free})
            if free:
                # Propose the booking (the gate decides whether a human must approve).
                ctx.propose("book_viewing", {"lead_id": lead.id, "property_id": pid, "staff_id": staff_id,
                                             "start": calendar.local_iso(start, s)})
                return {"lead_id": lead.id, "property_id": pid, "outcome": "booking_proposed",
                        "staff_id": staff_id, "start": calendar.local_iso(start, s),
                        "in_business_hours": calendar.in_business_hours(start, s)}
            # Taken (or in the past): fall through and offer other times.

        # Step 4: offer the next free slots inside office hours.
        slots = calendar.free_slots(ctx.session, s, staff_id, ctx.now())
        ctx.log(self.name, "tool_call", {"tool": "calendar.free_slots", "staff_id": staff_id,
                                         "result": [calendar.local_iso(x, s) for x in slots]})
        # No free slots at all.
        if not slots:
            return {"lead_id": lead.id, "property_id": pid, "outcome": "no_free_slots", "staff_id": staff_id}
        # The slots as local-time text.
        offered = [calendar.local_iso(x, s) for x in slots]
        # Propose sending the customer these times.
        ctx.propose("offer_viewing_slots", {"lead_id": lead.id, "property_id": pid, "channel": channel,
                                            "slots": offered})
        # Report back.
        return {"lead_id": lead.id, "property_id": pid, "staff_id": staff_id,
                "outcome": "requested_time_taken" if job == "book" else "slots_offered", "slots": offered,
                # What the customer will read (the adapter renders the same template).
                "preview": calendar.slot_offer_text(self._first_name(lead), pid, slots, s)}

    # --- reminders --------------------------------------------------------------

    def _remind(self, ctx: AgentContext) -> dict[str, Any]:
        """Propose one reminder for each booked viewing in the next 24 hours."""
        # Viewings coming up that have not had a reminder yet.
        due = calendar.due_for_reminder(ctx.session, ctx.settings, ctx.now())
        ctx.log(self.name, "tool_call", {"tool": "calendar.due_for_reminder", "result": [a.id for a in due]})
        # One reminder per viewing.
        for appt in due:
            # The customer for this viewing.
            lead = ctx.session.get(Lead, appt.lead_id)
            if lead is None or not crm.is_active(lead):
                continue  # deleted or merged since booking: nobody to remind
            # Propose the reminder on their usual channel.
            ctx.propose("send_viewing_reminder", {"appointment_id": appt.id, "channel": lead.channel or "whatsapp"})
        # Report back.
        return {"outcome": "reminders_proposed", "appointments": [a.id for a in due]}

    # --- helpers ----------------------------------------------------------------

    # @staticmethod: a helper that does not need "self".
    @staticmethod
    def _lead(ctx: AgentContext, lead_id: Any) -> Lead:
        """The lead named in the task. A viewing needs a known, active lead."""
        # Look it up (only if the id is text).
        lead = ctx.session.get(Lead, lead_id) if isinstance(lead_id, str) else None
        # Missing or inactive: stop with an error.
        if lead is None or not crm.is_active(lead):
            raise ValueError(f"lead {lead_id} not found")
        return lead

    @staticmethod
    def _first_name(lead: Lead) -> str:
        """'Mehwish Khan' -> 'Mehwish'."""
        # The first word of the name, or "there" ("Hello there") if we do not know it.
        return lead.name.split()[0] if lead.name and lead.name != "Unknown" else "there"
