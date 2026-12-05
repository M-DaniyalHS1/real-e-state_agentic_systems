"""Lead Qualification agent: decides how promising a new enquiry is.

What it does, step by step, for an enquiry such as
"I want to buy a 3 bed apartment in DHA Phase 6, budget up to 4.5 crore.
 Cash buyer, ready to buy this week."

  1. Pull out the facts: buy (not rent), apartment, 3 bedrooms,
     DHA Phase 6, Karachi, budget PKR 45,000,000, high urgency.
  2. Look up how many available listings match, using the listings tool.
  3. Give a score out of 100 in three parts: intent (up to 40), budget (up
     to 30) and area (up to 30). The reasons for every point are kept.
  4. Label the lead hot, warm or cold, and pick the staff member who
     covers that area (here S-03, who covers DHA Phase 6).

Why the score is plain code and not AI: the same enquiry always gets the
same score, and we can explain every point to the agency.

Lead Qualification agent.

Scores a new enquiry on intent, budget and area (0-100), then routes it to
the staff agent who covers the area. It only writes the lead's own score and
assignment, so it needs no approval (brief, section 4).

Split of work:
  * the model (SMALL tier) extracts structured fields from free text;
  * the score is plain code over those fields plus inventory facts from the
    listings tool, so it is explainable and repeatable.
In week 1 the extraction runs through the StubProvider, which uses the
rule-based extractor below. The same extractor is the fallback contract a
real model's JSON output must match.
"""
# re finds patterns in text (money amounts, "3 bed", "10 marla").
import re
# Any = any type; ClassVar = a value that belongs to the class.
from typing import Any, ClassVar

# select builds database questions.
from sqlalchemy import select

# The toolbox each agent gets.
from app.agents.base import AgentContext
# Tier picks the SMALL or LARGE model.
from app.llm import Tier
# Lead = customers; utcnow = the current time.
from app.models import Lead, utcnow
# Read-only tools: listings (properties) and staff.
from app.tools import listings, staff

# Instructions for the AI model when it reads an enquiry. (Today the stand-in
# model ignores these and uses rule_based_extract() below instead.)
EXTRACTION_SYSTEM = (
    "You extract structured facts from a real estate enquiry in Pakistan. "
    "Return JSON with keys: listing_type (sale|rent|null), property_type "
    "(house|apartment|plot|commercial|null), budget_min_pkr, budget_max_pkr "
    "(integers or null), area (one of the known areas or null), city, "
    "bedrooms, size_marla, urgency (high|medium|low|null). Never guess a "
    "number that is not in the text."
)

# Money words people use in Pakistan and what they are worth in rupees.
# 1 crore = 10,000,000 and 1 lakh = 100,000, so "4.5 crore" = PKR 45,000,000.
_UNITS = {
    "crore": 10_000_000, "cr": 10_000_000, "karor": 10_000_000,
    "lakh": 100_000, "lac": 100_000, "lacs": 100_000, "lakhs": 100_000,
    "million": 1_000_000, "mn": 1_000_000, "m": 1_000_000,
    "thousand": 1_000, "k": 1_000,
    # "hazar" / "hazaar" / "hzr" = thousand in Urdu ("70 hazar" = PKR 70,000).
    "hazar": 1_000, "hazaar": 1_000, "hzr": 1_000,
}
# A pattern that finds money amounts in text, e.g. "PKR 150,000", "4.5 crore", "80 lakh".
_AMOUNT_RE = re.compile(
    r"(?:(?:pkr|rs\.?)\s*)?(\d+(?:[.,]\d+)*)\s*(crore|karor|cr|lakhs|lakh|lacs|lac|million|mn|thousand|hazaar|hazar|hzr|k|m)?\b",
    re.IGNORECASE,
)
# A budget of this much or more means "buy", a smaller one means "rent" (when the customer
# does not say). 10 lakh: monthly rents above that are very rare. EDIT HERE to change it.
BUY_BUDGET_FROM = 1_000_000
# Cities we recognise if no known area is mentioned. EDIT HERE to add a city.
_CITIES = ["karachi", "lahore", "islamabad", "rawalpindi"]

# Phrases that show how soon the person wants to act.
# EDIT HERE to change which phrases count as high, medium or low urgency.
_HIGH_URGENCY = ["urgent", "asap", "immediately", "this week", "ready to buy", "cash buyer",
                 "token", "ready to move", "within a week", "today"]
_MEDIUM_URGENCY = ["this month", "next month", "soon", "within 2 months", "few weeks"]
_LOW_URGENCY = ["just looking", "browsing", "in future", "next year", "maybe", "no rush", "exploring"]


# A pattern for budget ranges such as "5 to 5.5 crore" or "80-90 lakh".
_RANGE_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*(?:to|-|and)\s*(\d+(?:\.\d+)?)\s*(crore|karor|cr|lakhs|lakh|lacs|lac|million|mn|hazaar|hazar|hzr|k)\b",
    re.IGNORECASE,
)


def _amounts(text: str) -> list[int]:
    """Money amounts with a unit, or bare numbers written in full (>= 10,000).
    In a range such as "5 to 5.5 crore" the unit applies to both ends."""
    # "5 to 5.5 crore" becomes "5 crore to 5.5 crore", so both numbers get the unit.
    text = _RANGE_RE.sub(r"\1 \3 to \2 \3", text)
    # The amounts found so far.
    found: list[int] = []
    # Look at every number in the text.
    for m in _AMOUNT_RE.finditer(text):
        # raw = the digits ("4.5"); unit = the money word after it ("crore"), if any.
        raw, unit = m.group(1), (m.group(2) or "").lower()
        # Skip sizes and counts, e.g. "10 marla", "3 bed".
        tail = text[m.end(): m.end() + 10].lower().lstrip()
        if tail.startswith(("marla", "kanal", "bed", "sq", "yard", "room", "bath", "floor")):
            continue
        # Was it written with "PKR" or "Rs" in front?
        has_currency = m.group(0).lower().startswith(("pkr", "rs"))
        # Skip phone numbers such as "0300 1234567" or "+92 300 ...".
        # The few characters just before the number.
        before = text[max(0, m.start() - 6): m.start()]
        if not unit and not has_currency and (raw.startswith("0") or "+" in before or re.search(r"\d\s*$", before)):
            continue
        # With a unit: multiply, e.g. 4.5 x 10,000,000.
        if unit:
            value = float(raw.replace(",", "")) * _UNITS[unit]
        # Without a unit: take the number as it is.
        else:
            value = float(raw.replace(",", ""))
            # A bare small number like "2" or "500" is probably not money.
            if value < 10_000 and not has_currency:
                continue
        # Keep it as a whole number of rupees.
        found.append(int(round(value)))
    return found


def _first_match(text: str, options: dict[str, list[str]]) -> str | None:
    """Return the first option whose words appear in the text, e.g. "flat" -> "apartment"."""
    # Try each option in order; the first one whose word appears wins.
    for value, words in options.items():
        if any(re.search(rf"\b{re.escape(w)}\b", text) for w in words):
            return value
    return None


def rule_based_extract(message: str, known: list[listings.AreaRef]) -> dict[str, Any]:
    """Pull the key facts out of an enquiry using keyword rules (the stand-in for the AI).

    "kiraya" (Urdu for rent) counts as rent, "flat" counts as apartment, and so on.
    """
    # Small letters, so "Flat" and "flat" match the same.
    text = message.lower()

    # Buy or rent? EDIT HERE to add words.
    listing_type = _first_match(text, {
        "rent": ["rent", "rental", "on rent", "per month", "monthly", "kiraya", "kiraye", "lease"],
        "sale": ["buy", "purchase", "invest", "investment", "for sale", "own"],
    })
    # Which kind of property? EDIT HERE to add words.
    property_type = _first_match(text, {
        "apartment": ["apartment", "flat", "penthouse"],
        "plot": ["plot", "file"],
        "commercial": ["shop", "office", "commercial", "showroom"],
        # "ghar" and "makan" are Roman Urdu for house; "kothi" is a large house.
        "house": ["house", "home", "bungalow", "villa", "portion", "ghar", "makan", "kothi"],
    })

    # With two or more amounts, the smallest is the minimum budget and the largest the maximum.
    # Every money amount in the message.
    amounts = _amounts(message)
    budget_min = min(amounts) if len(amounts) > 1 else None
    budget_max = max(amounts) if amounts else None

    # Which area? Check our known areas against the text.
    area = city = None
    for ref in known:  # longest names first, so "DHA Phase 6" beats "DHA"
        if ref.area.lower() in text:
            area, city = ref.area, ref.city
            break
    # No area found: at least try to find a city.
    if city is None:
        city = next((c.title() for c in _CITIES if c in text), None)

    # Number of bedrooms, e.g. "3 bed" -> 3.
    bedrooms = None
    if m := re.search(r"(\d+)\s*(?:-\s*)?(?:bed|beds|bedroom|bedrooms|bhk)\b", text):
        bedrooms = int(m.group(1))
    # Size in marla, e.g. "10 marla" -> 10.
    size_marla = None
    if m := re.search(r"(\d+(?:\.\d+)?)\s*marla", text):
        size_marla = float(m.group(1))
    elif m := re.search(r"(\d+(?:\.\d+)?)\s*kanal", text):
        size_marla = float(m.group(1)) * 20  # 1 kanal = 20 marla

    # How soon? The first list that has a matching phrase decides.
    urgency = None
    if any(w in text for w in _HIGH_URGENCY):
        urgency = "high"
    elif any(w in text for w in _MEDIUM_URGENCY):
        urgency = "medium"
    elif any(w in text for w in _LOW_URGENCY):
        urgency = "low"

    # The facts found (None where the message did not say).
    return {
        "listing_type": listing_type,
        "property_type": property_type,
        "budget_min_pkr": budget_min,
        "budget_max_pkr": budget_max,
        "area": area,
        "city": city,
        "bedrooms": bedrooms,
        "size_marla": size_marla,
        "urgency": urgency,
    }


def score_lead(fields: dict[str, Any], *, has_contact: bool, inventory: dict[str, int]) -> dict[str, Any]:
    """Deterministic 0-100 score in three parts. Returns the parts and reasons.

    Example: a cash buyer for DHA Phase 6 with a phone number and a budget
    that fits some listings there gets high marks in all three parts.
    """
    # A written reason for every point given, so the score can be explained.
    reasons: list[str] = []

    # Intent, up to 40.
    # Base points from urgency: high 25, medium 15, low 5, unknown 10.
    # EDIT HERE to change how many points each part is worth.
    intent = {"high": 25, "medium": 15, "low": 5}.get(fields.get("urgency") or "", 10)
    reasons.append(f"urgency={fields.get('urgency') or 'unstated'} (+{intent})")
    # +5 if they clearly said buy or rent (not guessed by us).
    if fields.get("listing_type") and not fields.get("listing_type_inferred"):
        intent += 5
        reasons.append(f"wants to {('buy' if fields['listing_type'] == 'sale' else 'rent')} (+5)")
    # +5 if they said what kind of property.
    if fields.get("property_type"):
        intent += 5
        reasons.append(f"property type {fields['property_type']} (+5)")
    # +5 if we have a phone number.
    if has_contact:
        intent += 5
        reasons.append("reachable by phone (+5)")

    # Budget, up to 30.
    # Budget part starts at 0.
    budget = 0
    # +15 for stating a budget...
    if fields.get("budget_max_pkr"):
        budget += 15
        reasons.append(f"budget stated, up to PKR {fields['budget_max_pkr']:,} (+15)")
        # ...+15 more if listings in their area fit it...
        if inventory["in_area_within_budget"] > 0:
            budget += 15
            reasons.append(f"{inventory['in_area_within_budget']} listing(s) fit the budget in the area (+15)")
        # ...or +8 if only listings elsewhere in the city fit it.
        elif inventory["in_city_within_budget"] > 0:
            budget += 8
            reasons.append(f"{inventory['in_city_within_budget']} listing(s) fit the budget in the city (+8)")
        else:
            reasons.append("no available listing fits the budget (+0)")
    else:
        reasons.append("no budget stated (+0)")

    # Area, up to 30.
    # Area part starts at 0.
    area = 0
    # +20 for an area we cover, +10 more if it has matching listings.
    if fields.get("area"):
        area += 20
        reasons.append(f"area {fields['area']} is one we cover (+20)")
        if inventory["in_area"] > 0:
            area += 10
            reasons.append(f"{inventory['in_area']} matching listing(s) in the area (+10)")
    # Only a city: +8.
    elif fields.get("city"):
        area += 8
        reasons.append(f"only city given ({fields['city']}) (+8)")
    else:
        reasons.append("no area or city stated (+0)")

    # The three parts, the total and the reasons.
    return {"intent": intent, "budget": budget, "area": area, "total": intent + budget + area, "reasons": reasons}


class LeadQualificationAgent:
    """Scores a new enquiry, labels it hot / warm / cold, and assigns a staff member."""

    # Its name (used in logs and the audit diary).
    name: ClassVar[str] = "lead_qualification"
    # It takes "new_enquiry" tasks.
    handles: ClassVar[frozenset[str]] = frozenset({"new_enquiry"})
    # It only writes the lead's own score, so no approval is needed.
    needs_approval: ClassVar[bool] = False

    def run(self, ctx: AgentContext) -> dict[str, Any]:
        """Qualify one lead: extract facts, count matching listings, score, label and route it."""
        # Find the lead, or create it from the message.
        lead = self._load_or_create_lead(ctx)
        # Every area the agency covers.
        known = listings.known_areas(ctx.session)

        # Step 1: ask the small model to pull out the facts from the message.
        response = ctx.model.complete(
            tier=Tier.SMALL,
            task_id=ctx.task.id,
            agent=self.name,
            purpose="extract_enquiry_fields",
            system=EXTRACTION_SYSTEM,
            prompt=f"Known areas: {', '.join(a.area for a in known)}\n\nEnquiry:\n{lead.message}",
            json_output=True,
            stub=lambda: rule_based_extract(lead.message, known),
        )
        # Check what the model returned (model output is never trusted as it is).
        fields = self._validate(response.data, known)
        # Buy or rent not stated but a budget was: guess from the size of the budget.
        if fields["listing_type"] is None and fields["budget_max_pkr"]:
            # Sale prices here run into lakhs and crores, and monthly rents almost never pass
            # 10 lakh, so a budget of 10 lakh or more is a purchase. (It was 50 lakh until
            # December 2026: "anything under 30 lakh?" then showed rentals.) Marked as inferred.
            fields["listing_type"] = "sale" if fields["budget_max_pkr"] >= BUY_BUDGET_FROM else "rent"
            fields["listing_type_inferred"] = True
        # Write the facts to the audit diary.
        ctx.log(self.name, "fields_extracted", {"lead_id": lead.id, "fields": fields})

        # Step 2: count matching listings in the area, and within budget in the area and city.
        # Filters used for every count below.
        filters = {"listing_type": fields["listing_type"], "property_type": fields["property_type"]}
        budget = fields["budget_max_pkr"]
        inventory = {
            "in_area": listings.count_matching(ctx.session, area=fields["area"], **filters) if fields["area"] else 0,
            "in_area_within_budget": (
                listings.count_matching(ctx.session, area=fields["area"], max_price=budget, **filters)
                if fields["area"] and budget else 0
            ),
            "in_city_within_budget": (
                listings.count_matching(ctx.session, city=fields["city"], max_price=budget, **filters)
                if fields["city"] and budget else 0
            ),
        }
        # Note the tool call in the audit diary.
        ctx.log(self.name, "tool_call", {"tool": "listings.count_matching", "filters": {
            "area": fields["area"], "city": fields["city"], "max_price": budget, **filters}, "result": inventory})

        # Step 3: score the lead and turn the score into hot / warm / cold.
        score = score_lead(fields, has_contact=bool(lead.phone), inventory=inventory)
        # Score -> hot / warm / cold. The cut-off scores are in settings (GAT_HOT_THRESHOLD, GAT_WARM_THRESHOLD).
        tier = (
            "hot" if score["total"] >= ctx.settings.hot_threshold
            else "warm" if score["total"] >= ctx.settings.warm_threshold
            else "cold"
        )
        ctx.log(self.name, "lead_scored", {"lead_id": lead.id, "score": score, "tier": tier})

        # Step 4: pick who should follow up, and how fast.
        assignee = staff.find_agent_for(ctx.session, area=fields["area"], city=fields["city"])
        # What the staff member should do next. EDIT HERE to change the wording.
        next_action = {
            "hot": "Call within 1 hour",
            "warm": "Contact within 24 hours",
            "cold": "Add to nurture list",
        }[tier]
        ctx.log(self.name, "lead_routed", {
            "lead_id": lead.id,
            "assigned_agent_id": assignee.id if assignee else None,
            "next_action": next_action,
        })

        # Save the results on the lead itself (this is the agent's only write, so no approval is needed).
        # Mark it qualified and store the score and tier.
        lead.status = "qualified"
        lead.score = score["total"]
        lead.tier = tier
        # Keep everything (facts, score, reasons) so it can be shown later.
        lead.qualification = {"fields": fields, "score": score, "inventory": inventory,
                              "next_action": next_action, "qualified_at": utcnow().isoformat()}
        lead.assigned_agent_id = assignee.id if assignee else None
        # Save.
        ctx.session.flush()

        # What the orchestrator gets back.
        return {
            "lead_id": lead.id,
            "score": score["total"],
            "tier": tier,
            "breakdown": {k: score[k] for k in ("intent", "budget", "area")},
            "fields": fields,
            "assigned_agent_id": lead.assigned_agent_id,
            "assigned_agent_name": assignee.name if assignee else None,
            "next_action": next_action,
        }

    @staticmethod
    def _load_or_create_lead(ctx: AgentContext) -> Lead:
        """Find the lead named in the task, or create a new one from the message in it."""
        # The task's details.
        payload = ctx.task.payload
        # An existing lead was named: load it.
        if lead_id := payload.get("lead_id"):
            lead = ctx.session.get(Lead, lead_id)
            if lead is None:
                raise ValueError(f"lead {lead_id} not found")
            return lead
        # No lead and no message: nothing to work with.
        if not payload.get("message"):
            raise ValueError("new_enquiry needs a lead_id or a message")
        # Count the leads to make the next id, e.g. L-0011.
        existing = ctx.session.execute(select(Lead.id)).scalars().all()
        # Build the new lead from the message details.
        lead = Lead(
            id=f"L-{len(existing) + 1:04d}",
            name=payload.get("name") or "Unknown",
            phone=payload.get("phone"),
            email=payload.get("email"),
            channel=payload.get("channel") or "web_form",
            message=payload["message"],
        )
        # Save it and note it in the audit diary.
        ctx.session.add(lead)
        ctx.session.flush()
        ctx.log("lead_qualification", "lead_created", {"lead_id": lead.id, "channel": lead.channel})
        return lead

    @staticmethod
    def _validate(data: Any, known: list[listings.AreaRef]) -> dict[str, Any]:
        """Treat model output as untrusted: keep only known keys, valid values
        and areas the agency actually covers."""
        # Not a dictionary at all: treat it as empty.
        if not isinstance(data, dict):
            data = {}
        # Our areas, by name in small letters.
        areas = {a.area.lower(): a for a in known}

        # Keep a text value only if it is one of the allowed words.
        def pick(key: str, allowed: set[str]) -> str | None:
            v = data.get(key)
            return v if isinstance(v, str) and v in allowed else None

        # Keep a number only if it is a real positive number.
        def as_int(key: str) -> int | None:
            v = data.get(key)
            return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0 else None

        # Only accept an area we really cover.
        area_ref = areas.get(str(data.get("area") or "").lower())
        # The size, checked below.
        size = data.get("size_marla")
        # Only known keys with valid values survive; anything else becomes None.
        return {
            "listing_type": pick("listing_type", {"sale", "rent"}),
            "property_type": pick("property_type", {"house", "apartment", "plot", "commercial"}),
            "budget_min_pkr": as_int("budget_min_pkr"),
            "budget_max_pkr": as_int("budget_max_pkr"),
            "area": area_ref.area if area_ref else None,
            "city": area_ref.city if area_ref else (data.get("city") if isinstance(data.get("city"), str) else None),
            "bedrooms": as_int("bedrooms"),
            "size_marla": float(size) if isinstance(size, (int, float)) and size > 0 else None,
            "urgency": pick("urgency", {"high", "medium", "low"}),
        }
