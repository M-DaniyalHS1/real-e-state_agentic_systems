"""Listings tool: look up the agency's properties. It only reads, never changes.

What it does: answers questions like "how many flats for rent in Clifton
under PKR 150,000?" or "what is the exact price and size of P-004?".

Why: the AI is not trusted to remember prices or sizes. The Responder agent
writes replies using facts from here, and the Claim Checker compares every
number in a reply with these same facts before the reply can be sent.
"""
# dataclass = a simple box of named values.
from dataclasses import dataclass

# func gives SQL functions (count, lower...); select builds database questions.
from sqlalchemy import func, select
# Session = an open conversation with the database.
from sqlalchemy.orm import Session

# Property = listings; StaffAgent = staff members.
from app.models import Property, StaffAgent


# An area and its city. frozen=True: cannot be changed.
@dataclass(frozen=True)
class AreaRef:
    """An area and the city it is in, e.g. ("DHA Phase 6", "Karachi")."""

    area: str
    city: str


# Every area the agency knows about.
def known_areas(session: Session) -> list[AreaRef]:
    """Every area the agency covers, from listings and staff coverage."""
    # area name (small letters) -> AreaRef.
    seen: dict[str, AreaRef] = {}
    # Areas that have listings.
    for area, city in session.execute(select(Property.area, Property.city).distinct()):
        seen[area.lower()] = AreaRef(area, city)
    # Areas covered by staff (added only if not already known).
    for agent in session.execute(select(StaffAgent)).scalars():
        for area in agent.areas or []:
            seen.setdefault(area.lower(), AreaRef(area, agent.city))
    # Longest names first, so "DHA Phase 6" is matched before plain "DHA".
    return sorted(seen.values(), key=lambda a: (-len(a.area), a.area))


# Count matching listings. Every filter is optional (None = any).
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
    # Start with "count available listings".
    stmt = select(func.count()).select_from(Property).where(Property.status == "available")
    # Add each filter only if given (comparisons ignore capital letters).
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
    # Run it and return the number.
    return int(session.execute(stmt).scalar_one())


# Fetch matching listings (up to "limit").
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
    # Most expensive first (= closest to the budget), at most "limit" results.
    return list(session.execute(stmt.order_by(Property.price_pkr.desc()).limit(limit)).scalars())


# --- Fact tools (weeks 5-6) ---------------------------------------------------
# The Responder drafts from these, and the Claim Checker verifies every
# outgoing claim against them. They read the listing row directly, never
# the model, and they work on any status (a sold listing is a fact too).

# All the checked facts of one listing. frozen=True: cannot be changed.
@dataclass(frozen=True)
class ListingFacts:
    """The checked facts about one listing, copied straight from the database."""

    # e.g. "P-004".
    property_id: str
    # e.g. "3-bed apartment, Clifton Block 5".
    title: str
    listing_type: str  # sale | rent (rent prices are per month)
    # e.g. "apartment", "house", "plot".
    property_type: str
    city: str
    area: str
    # Price in rupees (or monthly rent).
    price_pkr: int
    # Size in square feet and/or marla (either may be unknown).
    size_sqft: int | None
    size_marla: float | None
    bedrooms: int | None
    status: str  # available | sold | rented ...
    # e.g. ("parking", "lift").
    features: tuple[str, ...]

    # Read as facts.available (no brackets needed).
    @property
    def available(self) -> bool:
        """True if the listing can still be bought or rented."""
        return self.status == "available"

    # The facts as a plain dictionary.
    def as_dict(self) -> dict:
        """The same facts as a plain dictionary (for the audit log and the API)."""
        return {"property_id": self.property_id, "title": self.title, "listing_type": self.listing_type,
                "property_type": self.property_type, "city": self.city, "area": self.area,
                "price_pkr": self.price_pkr, "size_sqft": self.size_sqft, "size_marla": self.size_marla,
                "bedrooms": self.bedrooms, "status": self.status, "features": list(self.features)}


# Helper: copy a database row into a ListingFacts box.
def _facts(p: Property) -> ListingFacts:
    """Copy a database row into a ListingFacts."""
    return ListingFacts(p.id, p.title, p.listing_type, p.property_type, p.city, p.area, int(p.price_pkr),
                        p.size_sqft, p.size_marla, p.bedrooms, p.status, tuple(p.features or ()))


# All facts for one listing.
def get_listing(session: Session, property_id: str) -> ListingFacts | None:
    """All facts for one listing ID such as "P-004", or None if there is no such listing."""
    # Look it up ("p-004" -> "P-004").
    p = session.get(Property, property_id.upper())
    return _facts(p) if p is not None else None


# Just the price.
def get_price(session: Session, property_id: str) -> int | None:
    """Sale price, or monthly rent, in PKR."""
    f = get_listing(session, property_id)
    return f.price_pkr if f else None


# Just the size.
def get_size(session: Session, property_id: str) -> dict | None:
    """Size as stored: square feet and/or marla, plus bedrooms."""
    f = get_listing(session, property_id)
    return {"size_sqft": f.size_sqft, "size_marla": f.size_marla, "bedrooms": f.bedrooms} if f else None


# Just the status.
def get_availability(session: Session, property_id: str) -> str | None:
    """The listing's status: "available", "sold", "rented"..."""
    f = get_listing(session, property_id)
    return f.status if f else None


# Every listing, as facts.
def all_listings(session: Session) -> list[ListingFacts]:
    """Every listing, whatever its status."""
    return [_facts(p) for p in session.execute(select(Property).order_by(Property.id)).scalars()]


# Search, returning facts (used by the Responder).
# A marla is 272.25 sq ft (30.25 gaz) by the government measure, but many housing
# societies (DHA, Bahria) count 225 sq ft. Sizes are compared using both.
MARLA_SMALL, MARLA_LARGE = 225.0, 272.25


def sqft_range(p) -> tuple[float, float] | None:
    """A listing's size in square feet as (smallest, largest) reading, or None if unknown.
    E.g. a 5 marla house is 1,125 to 1,361 sq ft; a 1,800 sq ft flat is exactly 1,800."""
    if p.size_sqft:
        return float(p.size_sqft), float(p.size_sqft)
    if p.size_marla:
        return float(p.size_marla) * MARLA_SMALL, float(p.size_marla) * MARLA_LARGE
    return None


def area_sqft(p) -> float | None:
    """A listing's size in square feet (the middle of its range), or None if unknown."""
    r = sqft_range(p)
    return (r[0] + r[1]) / 2 if r else None


def size_matches(p, size_sqft: float, tolerance: float = 0.25) -> bool:
    """True if the listing is within 25% of the size asked for, under either marla measure.
    "120 gaz" (1,080 sq ft) matches 4 and 5 marla houses."""
    r = sqft_range(p)
    return bool(r) and r[0] <= size_sqft * (1 + tolerance) and r[1] >= size_sqft * (1 - tolerance)


def closest_in_size(session: Session, size_sqft: float, *, city: str | None = None, area: str | None = None,
                    listing_type: str | None = None, property_type: str | None = None,
                    max_price: int | None = None, limit: int = 3) -> list[ListingFacts]:
    """When nothing matches the size asked for: the available listings closest to that size
    (same place, type and budget), so the customer still gets something useful."""
    rows = search_properties(session, area=area, city=city, listing_type=listing_type,
                             property_type=property_type, max_price=max_price, limit=50)
    # Only listings with a known size, nearest first.
    sized = sorted((p for p in rows if area_sqft(p)), key=lambda p: abs(area_sqft(p) - size_sqft))
    return [_facts(p) for p in sized[:limit]]


def find_listings(
    session: Session,
    *,
    area: str | None = None,
    city: str | None = None,
    listing_type: str | None = None,
    property_type: str | None = None,
    bedrooms: int | None = None,
    max_price: int | None = None,
    size_sqft: float | None = None,
    limit: int = 3,
) -> list[ListingFacts]:
    """Available listings matching the filters, closest to the budget first.

    size_sqft (e.g. 1,080 for "120 gaz"): keep only listings within 25% of that size."""
    # Get up to 50 matches from the database.
    rows = search_properties(session, area=area, city=city, listing_type=listing_type,
                             property_type=property_type, max_price=max_price, limit=50)
    # Bedrooms are filtered here rather than in the database query.
    if bedrooms:
        rows = [p for p in rows if p.bedrooms == bedrooms]
    # Size: a listing with no size on record cannot be shown as a size match.
    if size_sqft:
        rows = [p for p in rows if size_matches(p, size_sqft)]
    # Keep the first "limit" and turn them into facts.
    return [_facts(p) for p in rows[:limit]]


# --- listing cards for the website chat (December 2026) ---------------------------

def pkr_words(amount: int) -> str:
    """Rupees the way Pakistani customers say them: 95000000 -> "PKR 9.5 crore",
    150000 -> "PKR 1.5 lakh", 55000 -> "PKR 55,000". The Claim Checker reads all three."""
    # 1 crore = 10,000,000: two decimals at most, no trailing zeros ("9.50" -> "9.5").
    if amount >= 10_000_000:
        return f"PKR {amount / 10_000_000:.2f}".rstrip("0").rstrip(".") + " crore"
    # 1 lakh = 100,000.
    if amount >= 100_000:
        return f"PKR {amount / 100_000:.2f}".rstrip("0").rstrip(".") + " lakh"
    # Smaller amounts: digits with commas.
    return f"PKR {amount:,}"


def card(f: ListingFacts) -> dict:
    """One listing as a tidy card for the chat page, built straight from the database facts
    (never from AI text), so every detail on it is correct. Example:
        {"ref": "P-012", "title": "1 kanal house, DHA Phase 5 Lahore",
         "price": "PKR 9.5 crore", "details": ["5 bedrooms", "20 marla"], ...}"""
    # Price, plus "per month" for a rental.
    price = pkr_words(f.price_pkr) + (" per month" if f.listing_type == "rent" else "")
    # Bedrooms and size, each as its own short line.
    details = []
    if f.bedrooms:
        details.append(f"{f.bedrooms} bedrooms")
    if f.size_marla:
        details.append(f"{f.size_marla:g} marla")
    elif f.size_sqft:
        details.append(f"{f.size_sqft:,} sq ft")
    # The card, with at most 4 features so it stays short.
    return {"ref": f.property_id, "title": f.title, "place": f"{f.area}, {f.city}",
            "deal": "For rent" if f.listing_type == "rent" else "For sale", "price": price,
            "details": details, "features": list(f.features)[:4]}
