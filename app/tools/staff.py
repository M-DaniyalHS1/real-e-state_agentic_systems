"""Staff directory tool: which human staff member should handle a lead.

Example: a lead asking about Gulberg III, Lahore goes to the property agent
who covers Gulberg III (S-06). If nobody covers that area, it goes to the sales manager in
Lahore, and failing that to any sales manager.
"""
# "select" builds a database question, like "give me all staff members".
from sqlalchemy import select
# A Session is our open connection to the database.
from sqlalchemy.orm import Session

# StaffAgent is the table of human staff (id, name, role, city, areas...).
from app.models import StaffAgent


# The function takes the database connection, plus the area and city the
# customer asked about (either may be missing, written "None").
# It gives back one staff member, or None if the agency has nobody suitable.
def find_agent_for(session: Session, *, area: str | None, city: str | None) -> StaffAgent | None:
    """Property agent covering the area, else a sales manager in the city,
    else any sales manager."""
    # Load every staff member from the database, sorted by id (S-01, S-02...)
    # so the same lead always goes to the same person.
    staff = list(session.execute(select(StaffAgent).order_by(StaffAgent.id)).scalars())
    # Step 1: if the customer named an area (for example "DHA Phase 6")...
    if area:
        # ...look at each staff member in turn...
        for s in staff:
            # ...and pick the first property agent whose list of areas contains
            # that area. ".lower()" ignores capital letters, so "dha" matches "DHA".
            if s.role == "property_agent" and area.lower() in (a.lower() for a in s.areas or []):
                # Found a match: hand the lead to this agent and stop here.
                return s
    # Step 2: nobody covers the area, so try a sales manager in the same city.
    if city:
        # Go through the staff list again.
        for s in staff:
            # A sales manager who works in that city (again ignoring capitals).
            if s.role == "sales_manager" and s.city.lower() == city.lower():
                # Found one: they take the lead.
                return s
    # Step 3: still nobody, so fall back to any sales manager at all.
    for s in staff:
        # The first sales manager in the list.
        if s.role == "sales_manager":
            # Give them the lead.
            return s
    # Step 4: the agency has no sales managers at all, so return "nobody".
    return None
