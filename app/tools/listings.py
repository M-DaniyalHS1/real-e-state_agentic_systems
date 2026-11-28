"""Listings tool: look up the agency's properties. It only reads, never changes.

What it does: answers questions like "how many flats for rent in Clifton
under PKR 150,000?" or "what is the exact price and size of P-004?".

Why: the AI is not trusted to remember prices or sizes. The Responder agent
writes replies using facts from here, and the Claim Checker compares every
number in a reply with these same facts before the reply can be sent.
"""
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import Property, StaffAgent


@dataclass(frozen=True)
class AreaRef:
    """An area and the city it is in, e.g. ("DHA Phase 6", "Karachi")."""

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
    # Longest names first, so "DHA Phase 6" is matched before plain "DHA".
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
    """How many available listings match the filters (used to score a lead)."""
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
    """Available listings matching the filters, most expensive first."""
    # Each filter is only added if it was given; an empty filter means "any".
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


# --- Fact tools (weeks 5-6) ---------------------------------------------------
# The Responder drafts from these, and the Claim Checker verifies every
# outgoing claim against them. They read the listing row directly, never
# the model, and they work on any status (a sold listing is a fact too).

@dataclass(frozen=True)
class ListingFacts:
    """The checked facts about one listing, copied straight from the database."""

    property_id: str
    title: str
    listing_type: str  # sale | rent (rent prices are per month)
    property_type: str
    city: str
    area: str
    price_pkr: int
    size_sqft: int | None
    size_marla: float | None
    bedrooms: int | None
    status: str  # available | sold | rented ...
    features: tuple[str, ...]

    @property
    def available(self) -> bool:
        """True if the listing can still be bought or rented."""
        return self.status == "available"

    def as_dict(self) -> dict:
        """The same facts as a plain dictionary (for the audit log and the API)."""
        return {"property_id": self.property_id, "title": self.title, "listing_type": self.listing_type,
                "property_type": self.property_type, "city": self.city, "area": self.area,
                "price_pkr": self.price_pkr, "size_sqft": self.size_sqft, "size_marla": self.size_marla,
                "bedrooms": self.bedrooms, "status": self.status, "features": list(self.features)}


def _facts(p: Property) -> ListingFacts:
    """Copy a database row into a ListingFacts."""
    return ListingFacts(p.id, p.title, p.listing_type, p.property_type, p.city, p.area, int(p.price_pkr),
                        p.size_sqft, p.size_marla, p.bedrooms, p.status, tuple(p.features or ()))


def get_listing(session: Session, property_id: str) -> ListingFacts | None:
    """All facts for one listing ID such as "P-004", or None if there is no such listing."""
    p = session.get(Property, property_id.upper())
    return _facts(p) if p is not None else None


def get_price(session: Session, property_id: str) -> int | None:
    """Sale price, or monthly rent, in PKR."""
    f = get_listing(session, property_id)
    return f.price_pkr if f else None


def get_size(session: Session, property_id: str) -> dict | None:
    """Size as stored: square feet and/or marla, plus bedrooms."""
    f = get_listing(session, property_id)
    return {"size_sqft": f.size_sqft, "size_marla": f.size_marla, "bedrooms": f.bedrooms} if f else None


def get_availability(session: Session, property_id: str) -> str | None:
    """The listing's status: "available", "sold", "rented"..."""
    f = get_listing(session, property_id)
    return f.status if f else None


def all_listings(session: Session) -> list[ListingFacts]:
    """Every listing, whatever its status."""
    return [_facts(p) for p in session.execute(select(Property).order_by(Property.id)).scalars()]


def find_listings(
    session: Session,
    *,
    area: str | None = None,
    city: str | None = None,
    listing_type: str | None = None,
    property_type: str | None = None,
    bedrooms: int | None = None,
    max_price: int | None = None,
    limit: int = 3,
) -> list[ListingFacts]:
    """Available listings matching the filters, closest to the budget first."""
    rows = search_properties(session, area=area, city=city, listing_type=listing_type,
                             property_type=property_type, max_price=max_price, limit=50)
    # Bedrooms are filtered here rather than in the database query.
    if bedrooms:
        rows = [p for p in rows if p.bedrooms == bedrooms]
    return [_facts(p) for p in rows[:limit]]
