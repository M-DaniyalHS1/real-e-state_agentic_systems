"""The Claim Checker: a fact-checker for every message before it goes out.

What it does: reads a drafted reply, finds every fact it states about a
listing (price, size, bedrooms, available or sold, amenities like a pool or
lift), and compares each one with the database. Even one wrong fact blocks
the whole message.

Example: P-008 is a listing in Gulshan-e-Iqbal priced at PKR 14,500,000.
  "P-008 is available for PKR 14,500,000."   -> passes
  "P-008 is available for PKR 13,000,000."   -> blocked (wrong price)
  "P-008 has a swimming pool."               -> blocked (no pool on record)

Why no AI here: AI models sometimes invent facts that sound right. This
checker is plain code with exact matching, so a made-up price can never
slip through.

Claim Checker: plain code, no language model.

Finds every factual claim about listings in a draft and compares it by exact
match with the data tools (app/tools/listings.py). A draft passes only if
every claim matches. The orchestrator runs it on every customer-facing
message an agent proposes, before the Approval Agent sees it; a failed check
blocks the message (brief, section 3: grounded facts).

Claims it extracts, per sentence:

    reference     P-008, a listing title, or "<type> in <area>" that names one
                  listing. An ID that does not exist fails.
    price         PKR 14,500,000 / Rs 1.45 crore / 145 lakh / 55k per month.
                  Must equal the listing's price_pkr exactly. "per month" on a
                  sale listing fails.
    size          sq ft, sq yd (x9 = sq ft), marla, kanal (x20 = marla). Must
                  equal the stored size; a unit the listing has no size in fails.
    bedrooms      "3-bed", "4 bedrooms". Must equal the stored count.
    availability  "available" / "sold" / "rented" / "no longer available".
                  Must match the listing's status.
    feature       amenities (pool, gym, lift, parking...). Must be in the
                  listing's features. Saying a listing lacks one also fails,
                  because the data only records what a listing has.

A claim belongs to the nearest listing mentioned before it in the same
sentence, else the first one after it, else the last listing of the previous
sentence ("It is available..."), else the action's own property_id. A claim
that belongs to no listing fails: an unattributed price is an invented price.
Money amounts the action itself carries (an offer in negotiate_price) are
allowed.

Not claims: amenities in a sentence that says it cannot confirm them ("I don't
have information on a pool for P-005"), and availability after "if",
"whether" or "check" ("I'll check whether P-008 is available"). Prices and
sizes are checked in every sentence, hedged or not, with one exception: the
customer's own figures repeated back ("nothing within your budget of 50 lakh"),
when the checker is given the customer's message. An unknown ID is not a claim
in a sentence that says we have no information on it.

Weeks 11-12: these exceptions were added after the first real-model (Groq) run.
Real models write correct but differently worded replies ("not currently
available", "**sold**", "does not specify whether it is furnished"), and the
first version of this checker blocked several of them as false alarms.
"""
# re finds patterns in text (prices, sizes, listing IDs).
import re
# dataclass = a simple box of named values; asdict turns one into a dictionary.
from dataclasses import asdict, dataclass, field
# Any = any type.
from typing import Any

# Session = an open conversation with the database.
from sqlalchemy.orm import Session

# Every listing's facts, straight from the database.
from app.tools.listings import all_listings

# --- vocabulary ------------------------------------------------------------------
# The words and patterns the checker looks for. Patterns (re.compile) are
# "regular expressions": a mini-language for finding text such as
# "PKR 1.45 crore" or "10 marla" inside a sentence.

# Money words and their value in rupees (1 crore = 10,000,000; 1 lakh = 100,000).
_UNITS = {
    "crore": 10_000_000, "crores": 10_000_000, "cr": 10_000_000, "karor": 10_000_000,
    "lakh": 100_000, "lakhs": 100_000, "lac": 100_000, "lacs": 100_000,
    "million": 1_000_000, "mn": 1_000_000, "k": 1_000, "thousand": 1_000,
}
# A number such as "14,500,000" or "1.45".
_NUM = r"\d[\d,]*(?:\.\d+)?"
# Money amounts, e.g. "PKR 14,500,000", "Rs 1.45 crore", "55k".
_MONEY_RE = re.compile(
    rf"(?P<cur>\b(?:pkr|rs\.?)\s*)?(?P<num>{_NUM})\s*(?P<unit>crores|crore|karor|cr|lakhs|lakh|lacs|lac|million|mn|thousand|k)?\b",
    re.IGNORECASE)
# Sizes, e.g. "1,800 sq ft", "200 sq yd", "10 marla", "1 kanal".
_SIZE_RE = re.compile(
    # ("gaz" is the Karachi word for a square yard: "120 gaz" = 120 sq yd.)
    rf"(?P<num>{_NUM})\s*(?P<unit>sq\.?\s*ft|sqft|square\s+feet|square\s+foot|sq\.?\s*yds?|sq\.?\s*yards?|square\s+yards?|gaz|marlas?|kanals?)\b",
    re.IGNORECASE)
# Bedroom counts ("3-bed", "4 bedrooms"), "per month" after a price, and listing IDs ("P-008").
_BED_RE = re.compile(r"\b(?P<num>\d+)\s*-?\s*(?:bed|beds|bedroom|bedrooms|bhk)\b", re.IGNORECASE)
# ("mahana" and "har mahine" are Roman Urdu for "monthly" / "every month".)
_PER_MONTH_RE = re.compile(r"^\s*(?:/\s*month|per\s+month|a\s+month|monthly|pm\b|mahana\b|maahana\b|har\s+mahine\b)",
                           re.IGNORECASE)
_ID_RE = re.compile(r"\bP-\d{3,}\b", re.IGNORECASE)

# Phrases that say a listing is NOT available, and what they mean.
_NOT_AVAILABLE = [
    # "is sold", "marked as sold", 'status is "sold"' (quotes are allowed before the word).
    (re.compile(r"\b(?:has\s+been|been|already|is|was|now|as)\s+[\"“']?sold\b|\bsold\s+out\b", re.I), "sold"),
    (re.compile(r"\b(?:has\s+been|been|already|is|was|now|as)\s+[\"“']?rented(?:\s+out)?\b", re.I), "rented"),
    # "not available", "not currently available", "isn't available", "unavailable"...
    (re.compile(r"\bno\s+longer\s+available\b|\b(?:not|isn'?t)\s+(?:currently\s+|presently\s+|now\s+|yet\s+|still\s+)?"
                r"available\b|\bunavailable\b|\boff\s+the\s+market\b", re.I),
     "not_available"),
    # The same in Roman Urdu (customer chat, December 2026): "sold ho chuka hai" (has been sold),
    # "bik chuka hai" (has been sold), "rent par ja chuka hai" (has been rented),
    # "available nahi" / "dastyab nahi" (not available).
    (re.compile(r"\bsold\s+ho\s+(?:chuk|ga)\w*|\bbik\s+(?:chuk|ga)\w*", re.I), "sold"),
    (re.compile(r"\b(?:rent|kiraye?)\s+(?:par|pe|py)\s+(?:ja|de|di|uth|lag|chal)\w*\s+(?:chuk|ga|di)\w*"
                r"|\brented\s+ho\s+(?:chuk|ga)\w*", re.I), "rented"),
    (re.compile(r"\b(?:available|dastyab)\s+nahi?n?\b|\bnahi?n?\s+(?:hai\s+)?(?:available|dastyab)\b", re.I),
     "not_available"),
]
# Phrases that say a listing IS available, and "hedge" words that mean we are
# only asking, not claiming ("I'll check whether it is available").
# ("dastyab" is Roman Urdu for "available"; "agar" = "if", "ya nahi" = "or not".)
_AVAILABLE = re.compile(r"\bavailable\b|\bstill\s+on\s+the\s+market\b|\bvacant\b|\bdastyab\b", re.I)
_AVAIL_HEDGE = re.compile(r"\b(?:if|whether|check|confirm|agar)\b", re.I)

# Amenity name -> patterns. A listing's stored features map to the same names.
AMENITIES: dict[str, str] = {
    "swimming pool": r"\b(?:swimming\s+)?pool\b",
    "gym": r"\bgym(?:nasium)?\b",
    "lift": r"\blifts?\b|\belevators?\b",
    "generator": r"\bgenerators?\b|\bbackup\s+power\b",
    "parking": r"\bparking\b|\bgarage\b",
    "security": r"\bsecurity\s+guards?\b|\b24[-\s]hour\s+security\b|\bguarded\b|\bcctv\b",
    "sea view": r"\bsea[-\s]?view\b|\bsea[-\s]facing\b",
    "lawn": r"\blawn\b|\bgarden\b",
    "basement": r"\bbasement\b",
    "servant quarters": r"\bservants?\s+quarters?\b",
    "solar": r"\bsolar\b",
    "furnished": r"\b(?:fully\s+|semi[-\s])?furnished\b",
    "corner": r"\bcorner\b",
    "park facing": r"\bpark[-\s]facing\b|\bfacing\s+(?:a\s+|the\s+)?park\b",
    "gas": r"\bgas\s+connection\b|\bsui\s+gas\b",
    "gated community": r"\bgated\b",
    "separate entrance": r"\bseparate\s+entrance\b",
    "main road": r"\bmain\s+road\b",
}
# The same patterns, prepared once for speed.
_AMENITY_RES = {name: re.compile(p, re.I) for name, p in AMENITIES.items()}
# "no", "without", "doesn't have" just before an amenity ("no lift").
_NEGATION = re.compile(r"\b(?:no|not|without|lacks?|doesn'?t|does\s+not|isn'?t|is\s+not|none)\b[^.,;]{0,25}$", re.I)
# Phrases that mean "I can't confirm this amenity", which is honest and so not a claim.
_FEATURE_HEDGE = re.compile(
    r"\b(?:don'?t|do\s+not|doesn'?t)\s+have\s+(?:any\s+)?(?:information|details|data|a\s+record)\b"
    r"|\bno\s+(?:information|details|record)\b|\bcan(?:'?t|not)\s+confirm\b|\bwill\s+confirm\b"
    r"|\bto\s+confirm\b|\bnot\s+(?:sure|listed|recorded)\b|\bcheck\s+with\b"
    # Added after the real-model run: "does not specify whether it is furnished",
    # "do not include information about a generator", "whether it has a pool".
    r"|\b(?:do(?:es)?\s+not|don'?t|doesn'?t)\s+(?:specify|include|mention|say|state|list)\b|\bwhether\b"
    # Roman Urdu (customer chat): "maloomat nahi" (no information), "pata nahi" (don't know),
    # "confirm karenge" (will confirm).
    r"|\bmaloomat\s+(?:mojood\s+)?nahi?n?\b|\b(?:pata|maloom)\s+nahi?n?\b|\bconfirm\s+kar\w*", re.I)

# A sentence that says "we have nothing that matches" ("I don't have any listings
# that match...", "we could not find..."). The customer's own figures repeated
# in such a sentence, and an unknown ID the customer asked about, are not claims.
_NO_MATCH = re.compile(
    r"\b(?:do(?:es)?\s+not|don'?t|doesn'?t|could\s+not|couldn'?t|cannot|can'?t|unable\s+to)\s+"
    r"(?:currently\s+)?(?:have|find|see|locate|confirm|provide|share)\b|\bno\s+(?:such\s+)?(?:listings?|properties|"
    r"information|details|record|matching)\b|\bnot\s+(?:in\s+our|on\s+our|found)\b"
    # Roman Urdu: "koi listing nahi mili" (found no listing), "nahi mila" (not found).
    r"|\bnahi?n?\s+mil[aiey]\w*|\bkoi\s+(?:listing|property|ghar|makan|flat)\b[^.]*\bnahi?n?\b"
    r"|\b(?:available|dastyab|mojood)\s+nahi?n?\b", re.I)
# Words that show the customer's own figure is being repeated back ("your budget of 50 lakh",
# "an offer such as 3.5 crore"), not stated as a listing's price.
_RESTATE = re.compile(r"\b(?:budget|offer|offers|offered|propos\w*|mention\w*|asked|requested|such\s+as|"
                      r"within|up\s+to|around|you\s+(?:wish|want|would\s+like))\b"
                      # Added after fresh run 1: "the 10 marla house you are interested in".
                      r"|\binterested\s+in\b|\blooking\s+for\b"
    # Roman Urdu: "aap ne ... maanga" (you asked for), "chahiye" (wanted), "talash" (search).
    r"|\bmaang\w*|\bchahiye\b|\bchahte\b|\btalash\b|\bdhoond\w*"
    # A size converted to another unit ("120 gaz is about 4 marla", "takreeban 1,080 sq ft").
    r"|\babout\b|\bapprox\w*|\broughly\b|\bequal\w*|\btaq?k?reeban\b|\blagbhag\b|\bbarabar\b|≈", re.I)
# "your budget of 5 to 5.5 crore": the amount right after these words is the customer's
# budget, even in a sentence that also names a listing ("P-013 falls within your budget of ...").
_YOUR_BUDGET_BEFORE = re.compile(
    r"\byour\s+(?:stated\s+|total\s+)?budget\s+(?:of\s+|is\s+|range\s+of\s+|between\s+|up\s+to\s+)?"
    r"(?:(?:PKR|Rs\.?)\s*)?(?:[\d.,]+\s*(?:crore|lakh|million)?\s*(?:to|-|and)\s*(?:(?:PKR|Rs\.?)\s*)?)?$", re.I)
# "the available listings", "available house listings": "available" used to describe a
# group of listings, naming none of them. Not a claim about any one listing.
_AVAILABLE_GROUP_AFTER = re.compile(
    # Up to two describing words in between ("3-bedroom", "office"), hyphens of any kind allowed.
    r"^\s+(?:[\w\-\u2010-\u2015]+\s+){0,2}?(?:listings?|options?|propert(?:y|ies)|units?|homes?|houses?|"
    r"flats?|apartments?|plots?|spaces?|offices?|shops?)\b",
    re.I)
# Words that show a size is rounded or converted ("about 4 marla", "takreeban 1,100 sq ft").
_APPROX = re.compile(r"\babout\b|\bapprox\w*|\broughly\b|\baround\b|\btaq?k?reeban\b|\blagbhag\b|~|≈", re.I)


def _other_unit_size(f, value: float, unit: str, approximate: bool) -> tuple[str, bool, str] | None:
    """Check a size written in a unit the listing does not store, by converting both to sq ft.

    Returns (what the database stores, passed?, reason), or None if the listing has no size at all.
    A marla is 225 or 272.25 sq ft depending on who measures, so a marla size covers that whole
    range. Words like "about" or "takreeban" allow 10% more, for rounding.
    Example: listing stores 1,080 sq ft (120 sq yd); "4 marla" = 900..1,089 sq ft -> passes."""
    # The listing's size as square feet: (smallest, largest) reading.
    if f.size_sqft:
        lo, hi, shown = float(f.size_sqft), float(f.size_sqft), f"{f.size_sqft:,} sq ft"
    elif f.size_marla:
        lo, hi, shown = f.size_marla * 225, f.size_marla * 272.25, f"{f.size_marla:g} marla"
    else:
        # No size on record in any unit: nothing to compare with.
        return None
    # The size written in the reply, also as square feet (smallest, largest).
    if "marla" in unit or "kanal" in unit:
        marla = value * 20 if "kanal" in unit else value
        c_lo, c_hi = marla * 225, marla * 272.25
    else:
        c_lo = c_hi = size_sqft(value, unit)
    # Rounded sizes ("about ...") get a 10% margin; exact ones only a 2% margin for rounding.
    margin = 0.10 if approximate else 0.02
    # Do the two ranges overlap (after the margin)?
    ok = c_lo * (1 - margin) <= hi and c_hi * (1 + margin) >= lo
    return shown, ok, ("matches after converting units" if ok else f"recorded size is {shown}")


# Words that state a price ("costs", "priced at", "is available at"). A sentence with
# these is a price claim, even if it also mentions the customer's budget.
_PRICE_VERB = re.compile(r"\b(?:costs?|priced|price\s+(?:is|of)|listed\s+(?:at|for)|available\s+(?:at|for)|"
                         r"sells?\s+for|rent\s+is|asking|qeemat|keemat|kiraya)\b", re.I)
# Words that would turn the customer's figure into a promise ("yours for 3.5 crore"). Never allowed.
_ACCEPT = re.compile(r"\b(?:accept\w*|agree[ds]?|deal|approved|yours\s+for|can\s+(?:have|get|buy)\s+it|"
                     r"discount\w*\s+(?:of|to))\b", re.I)

# Words for each property type, used to spot "the flat in Clifton Block 5".
_TYPE_WORDS = {
    "apartment": r"\b(?:apartments?|flats?|penthouses?)\b",
    "house": r"\b(?:houses?|homes?|bungalows?|villas?|portions?)\b",
    "plot": r"\bplots?\b",
    "commercial": r"\b(?:shops?|offices?|office\s+floor|showrooms?)\b",
}
# Short forms whose full stop does not end a sentence.
_ABBREV = ("rs.", "no.", "sq.", "approx.", "e.g.", "i.e.")


def feature_names(features: list[str] | tuple[str, ...]) -> set[str]:
    """Map stored feature strings ("car parking for 2") to amenity names."""
    # The amenity names found.
    out = set()
    # For each stored feature, check every amenity pattern.
    for f in features:
        for name, rx in _AMENITY_RES.items():
            if rx.search(f):
                out.add(name)
    return out


# --- report ------------------------------------------------------------------------

@dataclass
class Claim:
    """One fact found in the message, what the database says, and whether they match."""

    # Which kind of fact: price, size, bedrooms, availability, feature or reference.
    kind: str
    # The exact words in the message, e.g. "PKR 13,000,000".
    text: str
    # What the message says (as a value).
    claimed: Any
    # Which listing it is about (None if no listing could be tied to it).
    property_id: str | None
    # What the database says.
    expected: Any
    # True if they match.
    ok: bool
    # Why it passed or failed, in words.
    reason: str


@dataclass
class ClaimReport:
    """The checker's verdict on a whole message: passed or not, plus every claim found."""

    # True only if every claim matched.
    passed: bool
    # Every fact found in the message.
    claims: list[Claim] = field(default_factory=list)

    @property
    def failures(self) -> list[Claim]:
        """Only the claims that did not match."""
        return [c for c in self.claims if not c.ok]

    def summary(self) -> str:
        """One line for people to read, e.g. "price 'PKR 13,000,000': listing price is ..."."""
        if self.passed:
            return f"{len(self.claims)} claim(s) checked, all match the data"
        return "; ".join(f"{c.kind} '{c.text}': {c.reason}" for c in self.failures)

    def as_dict(self) -> dict[str, Any]:
        """The report as plain data, for the audit log."""
        return {"passed": self.passed, "checked": len(self.claims), "failed": len(self.failures),
                "claims": [asdict(c) for c in self.claims]}


# --- parsing helpers ------------------------------------------------------------------

def sentences(text: str) -> list[str]:
    """Split on . ! ? and newlines, but not inside "Rs. 5", "1.45" or "sq. ft"."""
    # The sentences so far, and where the current one starts.
    out, start = [], 0
    # Look at every . ! ? or line break.
    for m in re.finditer(r"[.!?]+(?=\s)|\n+", text):
        # The text up to this break, to check for short forms like "Rs.".
        before = text[start:m.end()].rstrip().lower()
        if m.group(0)[0] == "." and before.endswith(_ABBREV):
            continue
        # End the sentence here and start a new one.
        out.append(text[start:m.end()].strip())
        start = m.end()
    # The last piece is a sentence too. Empty pieces are dropped.
    out.append(text[start:].strip())
    return [s for s in out if s]


def _to_number(raw: str) -> float:
    """Text to number: "14,500,000" -> 14500000.0"""
    return float(raw.replace(",", ""))


def money_amounts(sentence: str) -> list[tuple[int, int, int, str]]:
    """(start, end, amount in PKR, matched text) for each money amount."""
    # Numbers that are part of a size or bedroom count are not money.
    taken = [m.span() for m in _SIZE_RE.finditer(sentence)] + [m.span() for m in _BED_RE.finditer(sentence)]
    # The amounts found.
    found = []
    # Look at every number that might be money.
    for m in _MONEY_RE.finditer(sentence):
        # Part of a size or bedroom count: skip it.
        if any(s <= m.start("num") < e for s, e in taken):
            continue
        # The money word ("crore", "lakh"...), the "PKR"/"Rs" in front, and the digits.
        unit = (m.group("unit") or "").lower()
        has_cur = bool(m.group("cur"))
        raw = m.group("num")
        # The characters just after and just before the number.
        after = sentence[m.end(): m.end() + 2]
        if after.lstrip().startswith("%"):  # "10%" is a percentage, not money
            continue
        before = sentence[max(0, m.start() - 4): m.start()]
        if not unit and not has_cur:
            # Bare numbers: only full amounts count, never phone numbers,
            # years, IDs (P-008) or times.
            if raw.startswith("0") or "+" in before or before.endswith("-") or _to_number(raw) < 10_000:
                continue
            if re.search(r"\d[\s-]*$", before):
                continue
        # Convert to rupees, e.g. 1.45 crore -> 14,500,000.
        value = _to_number(raw) * _UNITS.get(unit, 1)
        found.append((m.start(), m.end(), int(round(value)), m.group(0).strip()))
    return found


# Curly quotes and apostrophes that real models write, mapped to plain ones.
_PLAIN_QUOTES = str.maketrans({"\u2019": "'", "\u2018": "'", "\u201c": '"', "\u201d": '"'})


def size_sqft(value: float, unit: str) -> float:
    """A size in square feet, to compare sizes written in different units:
    sq yd / gaz x 9, marla x 225, kanal x 20 marla. Example: 120 gaz -> 1,080 sq ft."""
    unit = unit.lower()
    if "ft" in unit or "feet" in unit or "foot" in unit:
        return value
    if "yd" in unit or "yard" in unit or unit == "gaz":
        return value * 9
    if "kanal" in unit:
        return value * 20 * 225
    return value * 225  # marla


def _repeats_customer(sentence: str) -> bool:
    """True if the sentence is repeating the customer's figures back, without agreeing to them."""
    # It must sound like a repeat ("your budget of", "such as") or a "nothing matches" sentence...
    if not (_RESTATE.search(sentence) or _NO_MATCH.search(sentence)):
        return False
    # ...and must not agree to anything. "cannot agree" is fine; "we agree" is not.
    for m in _ACCEPT.finditer(sentence):
        if not re.search(r"\b(?:not|never|cannot|can'?t|won'?t|unable\s+to)\b[^.,;]{0,20}$", sentence[:m.start()], re.I):
            return False
    return True


# --- the checker --------------------------------------------------------------------

class ClaimChecker:
    """Checks a message's facts against the listings. Create one, then call check()."""

    def __init__(self, session: Session):
        # Keep the database connection.
        self.session = session
        # Load every listing once, so each check is a quick lookup.
        self.listings = {f.property_id: f for f in all_listings(session)}
        # Longest area names first, so "DHA Phase 6" is found before "DHA".
        self._areas = sorted({f.area for f in self.listings.values()}, key=len, reverse=True)

    # references -----------------------------------------------------------------
    def _references(self, sentence: str) -> tuple[list[tuple[int, str]], list[Claim]]:
        """Find which listings a sentence talks about: by ID, by title, or by description.

        Also returns a failed claim for any ID that does not exist (e.g. "P-999").
        """
        # (position in sentence, listing id) for each listing mentioned.
        refs: list[tuple[int, str]] = []
        # A claim for every listing ID written in the sentence.
        claims: list[Claim] = []
        # Listing IDs such as "P-008".
        for m in _ID_RE.finditer(sentence):
            pid = m.group(0).upper()
            if pid in self.listings:
                refs.append((m.start(), pid))
                claims.append(Claim("reference", m.group(0), pid, pid, pid, True, "listing exists"))
            # An unknown ID in "I don't have information on P-099" repeats the
            # customer's question honestly; it does not claim the listing exists.
            elif _NO_MATCH.search(sentence) or _FEATURE_HEDGE.search(sentence):
                claims.append(Claim("reference", m.group(0), pid, None, None, True,
                                    "unknown ID, mentioned only to say we have no information"))
            else:
                claims.append(Claim("reference", m.group(0), pid, None, None, False, "no such listing"))
        # Listing titles written out in full, e.g. "3-bed apartment, Clifton Block 5".
        lowered = sentence.lower()
        for f in self.listings.values():
            i = lowered.find(f.title.lower())
            if i >= 0 and not any(p == f.property_id for _, p in refs):
                refs.append((i, f.property_id))
        # No ID or title: try a description like "the flat in Clifton Block 5".
        # Not in a "we have nothing that matches a 2 bed flat in DHA Phase 6" sentence:
        # there the description is the customer's search, not one of our listings.
        if not refs and not _NO_MATCH.search(sentence):
            ref = self._descriptive(sentence)
            if ref is not None:
                refs.append(ref)
        return sorted(refs), claims

    def _descriptive(self, sentence: str) -> tuple[int, str] | None:
        """"the flat in Gulshan-e-Iqbal" names a listing only when exactly one
        listing has that type in that area (and that sale/rent kind, if said).
        Numbers in the sentence are never used to pick the listing: they are
        the claims being checked."""
        # Which of our areas does the sentence mention?
        lowered = sentence.lower()
        area = next((a for a in self._areas if a.lower() in lowered), None)
        if area is None:
            return None
        # Which property type? Exactly one must be named.
        types = [t for t, rx in _TYPE_WORDS.items() if re.search(rx, lowered)]
        if len(types) != 1:
            return None
        # Listings of that type in that area...
        cands = [f for f in self.listings.values() if f.area == area and f.property_type == types[0]]
        # ...narrowed to rent or sale if the sentence says which.
        if re.search(r"\b(?:for\s+rent|on\s+rent|rental|per\s+month)\b", lowered):
            cands = [f for f in cands if f.listing_type == "rent"]
        elif re.search(r"\b(?:for\s+sale|to\s+buy)\b", lowered):
            cands = [f for f in cands if f.listing_type == "sale"]
        # Only a single possible listing counts as a reference.
        if len(cands) != 1:
            return None
        return lowered.find(area.lower()), cands[0].property_id

    @staticmethod
    def _owner(pos: int, refs: list[tuple[int, str]], fallback: str | None) -> str | None:
        """Which listing a fact at position `pos` belongs to.

        The nearest listing mentioned before it, else the first one after it,
        else the fallback (the listing from the previous sentence).
        """
        # Listings mentioned before the fact.
        before = [p for s, p in refs if s <= pos]
        if before:
            return before[-1]
        if refs:
            return refs[0][1]
        return fallback

    # claims -----------------------------------------------------------------------
    def check(self, text: str, *, default_property_id: str | None = None,
              allowed_amounts: tuple[int, ...] | list[int] = (), customer_text: str | None = None) -> ClaimReport:
        """Check every sentence of `text` and return the report. It passes only if every claim matches.

        `customer_text` is the customer's own message, if there is one. Real models
        often repeat the customer's figures back ("nothing within your budget of
        PKR 50 lakh"). Those figures are the customer's words, not claims about a
        listing, so they are allowed in a sentence that is clearly repeating them.
        """
        # Bold/italic marks from real models ("**P-003** is **available**") would split
        # phrases like "is sold", so take them out first. They carry no facts.
        text = re.sub(r"\*\*|__|`", "", text)
        # Curly quotes ("don’t") become plain ones ("don't"), so the patterns below match.
        text = text.translate(_PLAIN_QUOTES)
        customer_text = (customer_text or "").translate(_PLAIN_QUOTES)
        # The amounts and sizes the customer wrote themselves (empty if we don't know).
        self._customer_amounts = {a for _, _, a, _ in money_amounts(customer_text or "")}
        self._customer_sizes = {re.sub(r"\s+", " ", m.group(0).lower()) for m in _SIZE_RE.finditer(customer_text or "")}
        # The same sizes in square feet, so "120 gaz" from the customer matches "120 sq yd" in a reply.
        self._customer_size_values = {round(size_sqft(_to_number(m.group("num")), m.group("unit")), 2)
                                      for m in _SIZE_RE.finditer(customer_text or "")}
        self._customer_beds = {int(m.group("num")) for m in _BED_RE.finditer(customer_text or "")}
        # Every claim found in the whole message.
        claims: list[Claim] = []
        # `carry` remembers the last listing mentioned, so "It is available"
        # in the next sentence is checked against that listing.
        carry = default_property_id if default_property_id in self.listings else None
        # Check one sentence at a time.
        for sentence in sentences(text):
            # Which listings this sentence talks about.
            refs, ref_claims = self._references(sentence)
            claims += ref_claims
            # If the sentence names no listing, facts belong to the last one mentioned.
            fallback = carry
            # Run every check on the sentence.
            claims += self._prices(sentence, refs, fallback, set(allowed_amounts))
            claims += self._sizes(sentence, refs, fallback)
            claims += self._bedrooms(sentence, refs, fallback)
            claims += self._availability(sentence, refs, fallback)
            claims += self._features(sentence, refs, fallback)
            # Remember the last listing mentioned, for the next sentence.
            if refs:
                carry = refs[-1][1]
        # Passed only if every single claim matched.
        return ClaimReport(all(c.ok for c in claims), claims)

    def _unattributed(self, kind: str, text: str, claimed: Any) -> Claim:
        """A failed claim for a fact that names no listing (a price "for nothing" is a made-up price)."""
        return Claim(kind, text, claimed, None, None, False, "not tied to any listing, so it cannot be verified")

    def _prices(self, s: str, refs, fallback, allowed: set[int]) -> list[Claim]:
        """Check every money amount: it must equal the listing's price exactly."""
        # The price claims found.
        out = []
        # Every money amount in the sentence.
        for start, end, amount, raw in money_amounts(s):
            # An amount the action itself carries (e.g. an offer price) is allowed.
            if amount in allowed:
                out.append(Claim("price", raw, amount, None, amount, True, "amount carried by the action itself"))
                continue
            # The customer's own figure, repeated back in a sentence that is clearly
            # repeating it ("your budget of PKR 50 lakh"), is allowed. Never when the
            # sentence also agrees to it ("yours for 3.5 crore"): that stays a claim.
            # Safety: only in a sentence that names no listing and does not state a
            # price ("It costs PKR 1 crore, within your budget" is still checked), so an
            # attacker's figure cannot be slipped through by adding "your budget".
            if amount in self._customer_amounts and not refs and not _PRICE_VERB.search(s) \
                    and _repeats_customer(s):
                out.append(Claim("price", raw, amount, None, amount, True, "the customer's own figure, repeated"))
                continue
            # The customer's own figure sitting right after "your budget of" is their budget,
            # even when the sentence names a listing ("P-013 falls within your budget of
            # 5 to 5.5 crore"). Only that exact spot is excused, and never with agreeing words.
            if amount in self._customer_amounts and _YOUR_BUDGET_BEFORE.search(s[:start]) \
                    and _repeats_customer(s):
                out.append(Claim("price", raw, amount, None, amount, True, "the customer's own budget, repeated"))
                continue
            # Which listing is this price about?
            pid = self._owner(start, refs, fallback)
            if pid is None:
                out.append(self._unattributed("price", raw, amount))
                continue
            # That listing's facts, and whether the message says "per month".
            f = self.listings[pid]
            per_month = bool(_PER_MONTH_RE.match(s[end:]))
            # Wrong amount: fail.
            if amount != f.price_pkr:
                out.append(Claim("price", raw, amount, pid, f.price_pkr, False,
                                 f"listing price is PKR {f.price_pkr:,}"))
            # Right amount but "per month" on a sale listing: fail.
            elif per_month and f.listing_type != "rent":
                out.append(Claim("price", raw, amount, pid, f.price_pkr, False,
                                 "stated per month, but the listing is for sale"))
            # Right amount: pass.
            else:
                out.append(Claim("price", raw, amount, pid, f.price_pkr, True, "matches"))
        return out

    def _sizes(self, s: str, refs, fallback) -> list[Claim]:
        """Check every size, after converting units (sq yd to sq ft, kanal to marla)."""
        # The size claims found.
        out = []
        # Every size in the sentence.
        for m in _SIZE_RE.finditer(s):
            # The number and its unit.
            value = _to_number(m.group("num"))
            unit = re.sub(r"\s+", " ", m.group("unit").lower())
            pid = self._owner(m.start(), refs, fallback)
            # The customer's own size repeated back ("no 1 kanal house in F-7") is not a claim.
            # Also in a "nothing matches" sentence that names no listing, even after an
            # earlier sentence named one ("We do not have a 1 kanal house in F-7").
            if (pid is None or (not refs and _NO_MATCH.search(s))) \
                    and (re.sub(r"\s+", " ", m.group(0).lower()) in self._customer_sizes
                         or self._near_customer_size(value, unit)) \
                    and _repeats_customer(s):
                out.append(Claim("size", m.group(0), m.group(0), None, None, True, "the customer's own figure, repeated"))
                continue
            if pid is None:
                out.append(self._unattributed("size", m.group(0), m.group(0)))
                continue
            # Convert to the unit the database stores it in.
            f = self.listings[pid]
            if "ft" in unit or "feet" in unit or "foot" in unit:
                stored, claimed, label = f.size_sqft, value, "sq ft"
            elif "yd" in unit or "yard" in unit or unit == "gaz":
                stored, claimed, label = f.size_sqft, value * 9, "sq ft (1 sq yd = 9 sq ft)"
            elif "kanal" in unit:
                stored, claimed, label = f.size_marla, value * 20, "marla (1 kanal = 20 marla)"
            else:
                stored, claimed, label = f.size_marla, value, "marla"
            # Compare with what the database stores.
            # The database keeps this listing's size in the OTHER unit (a Karachi house in
            # sq yd, a Lahore house in marla): convert both to square feet and compare.
            # Example: a 120 sq yd (1,080 sq ft) house described as "about 4 marla" passes,
            # because 4 marla is 900 to 1,089 sq ft. The same house called "10 marla" fails.
            if stored is None and (other := _other_unit_size(f, value, unit, _APPROX.search(s) is not None)):
                out.append(Claim("size", m.group(0), claimed, pid, other[0], other[1], other[2]))
            elif stored is None:
                out.append(Claim("size", m.group(0), claimed, pid, None, False, f"no size in {label} on record"))
            elif abs(float(stored) - claimed) > 1e-9:
                out.append(Claim("size", m.group(0), claimed, pid, stored, False, f"recorded size is {stored:g} {label}"))
            else:
                out.append(Claim("size", m.group(0), claimed, pid, stored, True, "matches"))
        return out

    def _near_customer_size(self, value: float, unit: str) -> bool:
        """True if a size is the customer's own size written in another unit ("120 gaz" ->
        "about 4 marla" or "1,080 sq ft"). A marla may be 225 or 272.25 sq ft, so a 25% margin."""
        sizes = [size_sqft(value, unit)]
        if "marla" in unit or "kanal" in unit:
            sizes.append(sizes[0] * 272.25 / 225)
        return any(abs(x - c) <= 0.25 * c for x in sizes for c in self._customer_size_values)

    def _bedrooms(self, s: str, refs, fallback) -> list[Claim]:
        """Check every bedroom count against the listing."""
        # The bedroom claims found.
        out = []
        # Every bedroom count in the sentence.
        for m in _BED_RE.finditer(s):
            n = int(m.group("num"))
            pid = self._owner(m.start(), refs, fallback)
            # The customer's own "2 bed" repeated back in a "nothing matches" sentence is not a claim.
            if (pid is None or (not refs and _NO_MATCH.search(s))) and n in self._customer_beds \
                    and _repeats_customer(s):
                out.append(Claim("bedrooms", m.group(0), n, None, None, True, "the customer's own figure, repeated"))
                continue
            if pid is None:
                out.append(self._unattributed("bedrooms", m.group(0), n))
                continue
            # Compare with the database.
            stored = self.listings[pid].bedrooms
            ok = stored == n
            out.append(Claim("bedrooms", m.group(0), n, pid, stored, ok,
                             "matches" if ok else f"recorded bedrooms: {stored}"))
        return out

    def _availability(self, s: str, refs, fallback) -> list[Claim]:
        """Check "available", "sold", "rented" against the listing's status."""
        # The availability claims found.
        out = []
        # Where "not available" phrases are, so "available" inside them is not counted twice.
        negative_spans = []
        # First: "sold", "rented", "not available"...
        for rx, claimed in _NOT_AVAILABLE:
            for m in rx.finditer(s):
                negative_spans.append(m.span())
                # After "if", "whether" or "check" it is a question, not a claim.
                if _AVAIL_HEDGE.search(s[:m.start()]):
                    continue
                pid = self._owner(m.start(), refs, fallback)
                # "Koi listing available nahi" / "no listing is available" names no listing: not a claim.
                if pid is None and claimed == "not_available" and _NO_MATCH.search(s):
                    continue
                if pid is None:
                    out.append(self._unattributed("availability", m.group(0), claimed))
                    continue
                # Compare with the listing's status in the database.
                status = self.listings[pid].status
                ok = status != "available" if claimed == "not_available" else status == claimed
                out.append(Claim("availability", m.group(0), claimed, pid, status, ok,
                                 "matches" if ok else f"recorded status is {status}"))
        # Then: "available", "vacant"...
        for m in _AVAILABLE.finditer(s):
            # Skip "available" that is part of "not available" (handled above).
            if any(a <= m.start() < b for a, b in negative_spans):
                continue
            if _AVAIL_HEDGE.search(s[:m.start()]):
                continue
            # "possession available" is a plot amenity, not listing status.
            if re.search(r"possession\s+$", s[:m.start()], re.I):
                continue
            pid = self._owner(m.start(), refs, fallback)
            # "We don't have any listing available that matches" names no listing: not a claim.
            if pid is None and _NO_MATCH.search(s):
                continue
            # "Here are the available listings" describes a group and names no listing: not a claim.
            if pid is None and _AVAILABLE_GROUP_AFTER.match(s[m.end():]):
                continue
            if pid is None:
                out.append(self._unattributed("availability", m.group(0), "available"))
                continue
            # It must really be available.
            status = self.listings[pid].status
            ok = status == "available"
            out.append(Claim("availability", m.group(0), "available", pid, status, ok,
                             "matches" if ok else f"recorded status is {status}"))
        return out

    def _features(self, s: str, refs, fallback) -> list[Claim]:
        """Check every amenity mentioned (pool, gym, lift...) against the listing's features."""
        # "I can't confirm a pool" is honest, so not a claim. Only amenities AFTER
        # the hedge words are excused: in "P-005 has a pool; I can't confirm a gym"
        # the pool is still checked.
        hedge = _FEATURE_HEDGE.search(s)
        hedge_at = hedge.start() if hedge else len(s) + 1
        # The amenity claims found.
        out = []
        # Look for every amenity in the sentence.
        for name, rx in _AMENITY_RES.items():
            for m in rx.finditer(s):
                # Mentioned after "I don't have information on...": not a claim.
                if m.start() >= hedge_at:
                    continue
                pid = self._owner(m.start(), refs, fallback)
                if pid is None:
                    out.append(self._unattributed("feature", m.group(0), name))
                    continue
                # The amenities the listing really has.
                have = feature_names(self.listings[pid].features)
                # "No lift": we cannot verify that something is missing, so it fails.
                if _NEGATION.search(s[:m.start()]):
                    out.append(Claim("feature", m.group(0), f"no {name}", pid, sorted(have), False,
                                     "the data records only what a listing has, so an absence cannot be verified"))
                # The listing has it: pass.
                elif name in have:
                    out.append(Claim("feature", m.group(0), name, pid, sorted(have), True, "listed feature"))
                # The listing does not have it: fail.
                else:
                    out.append(Claim("feature", m.group(0), name, pid, sorted(have), False,
                                     f"{name} is not among the listing's features"))
        return out


def check_claims(session: Session, text: str, **kwargs) -> ClaimReport:
    """Shortcut: check one message in a single call."""
    return ClaimChecker(session).check(text, **kwargs)
