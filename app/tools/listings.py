"""Sandbox listings tool: read-only queries over the agency's properties."""
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import Property, StaffAgent


@dataclass(frozen=True)
class AreaRef:
    area: str
    city: str


def known_areas(session: Session) -> list[AreaRef]:
    """Every area the agency covers, from listings and staff coverage."""
    seen: dict[str, AreaRef] = {}
    for area, city in session.execute(select(Property.area, Property.city).distinct()):
        seen[area.lower()] = AreaRef(area, city)
    for agent in session.execute(select(StaffAgent)).scalars():
        for area in agent.areas or []:
            seen.setdefault(area.lower(), AreaRef(area, agent.city))
    return sorted(seen.values(), key=lambda a: (-len(a.area), a.area))


def count_matching(
    session: Session,
    *,
    area: str | None = None,
    city: str | None = None,
    listing_type: str | None = None,
    property_type: str | None = None,
    max_price: int | None = None,
) -> int:
    stmt = select(func.count()).select_from(Property).where(Property.status == "available")
    if area:
        stmt = stmt.where(func.lower(Property.area) == area.lower())
    if city:
        stmt = stmt.where(func.lower(Property.city) == city.lower())
    if listing_type:
        stmt = stmt.where(Property.listing_type == listing_type)
    if property_type:
        stmt = stmt.where(Property.property_type == property_type)
    if max_price is not None:
        stmt = stmt.where(Property.price_pkr <= max_price)
    return int(session.execute(stmt).scalar_one())


def search_properties(
    session: Session,
    *,
    area: str | None = None,
    city: str | None = None,
    listing_type: str | None = None,
    property_type: str | None = None,
    max_price: int | None = None,
    limit: int = 5,
) -> list[Property]:
    stmt = select(Property).where(Property.status == "available")
    if area:
        stmt = stmt.where(func.lower(Property.area) == area.lower())
    if city:
        stmt = stmt.where(func.lower(Property.city) == city.lower())
    if listing_type:
        stmt = stmt.where(Property.listing_type == listing_type)
    if property_type:
        stmt = stmt.where(Property.property_type == property_type)
    if max_price is not None:
        stmt = stmt.where(Property.price_pkr <= max_price)
    return list(session.execute(stmt.order_by(Property.price_pkr.desc()).limit(limit)).scalars())
