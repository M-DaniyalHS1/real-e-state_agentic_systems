"""Sandbox staff directory tool: who covers which area."""
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import StaffAgent


def find_agent_for(session: Session, *, area: str | None, city: str | None) -> StaffAgent | None:
    """Property agent covering the area, else a sales manager in the city,
    else any sales manager."""
    staff = list(session.execute(select(StaffAgent).order_by(StaffAgent.id)).scalars())
    if area:
        for s in staff:
            if s.role == "property_agent" and area.lower() in (a.lower() for a in s.areas or []):
                return s
    if city:
        for s in staff:
            if s.role == "sales_manager" and s.city.lower() == city.lower():
                return s
    for s in staff:
        if s.role == "sales_manager":
            return s
    return None
