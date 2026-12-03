"""The menu of actions the AI team is allowed to ask for.

What it does: lists every kind of action (send a reply, book a viewing,
issue a refund...) with: which agent may ask for it, exactly which details
it needs, which staff roles may approve it, and how long it waits for a
decision before it expires.

Example: "issue_refund" may only be proposed by the Collections agent, needs
party, amount, reason and reference, and can be approved by the accountant
or the admin within 1440 minutes (one day).

Every action type the gate knows, who may propose it, its parameters,
who may approve it and how long it waits.

An action type that is not in this catalogue is denied. Defaults follow the
brief (section 4); roles and timeouts can be overridden in settings
(GAT_APPROVAL_ROLES, GAT_APPROVAL_TIMEOUTS).
"""
# dataclass = a simple box of named values.
from dataclasses import dataclass, field

# The settings can override who approves and how long they have.
from app.config import Settings

# HOW TO ADD A NEW ACTION TYPE: add one ActionSpec(...) line to _SPECS below,
# then write its check/apply functions in the matching app/adapters/ file.
# HOW TO CHANGE WHO APPROVES OR HOW LONG THEY HAVE: change the roles tuple or
# the number of minutes in that action's line (or set GAT_APPROVAL_ROLES /
# GAT_APPROVAL_TIMEOUTS in .env without touching code).

# The staff roles that exist at the agency.
ROLES = ("admin", "sales_manager", "property_agent", "accountant")

# Short names for the kinds of value a parameter can hold: text, whole
# number, a group of fields, or a list of texts (e.g. viewing slots).
STR, INT, DICT, LIST = "str", "int", "dict", "list"
# A short list (1 to 5) of listing cards for the website chat, each a group of fields.
CARDS = "cards"


# One line of the menu. frozen=True: cannot be changed while running.
@dataclass(frozen=True)
class ActionSpec:
    """The rules sheet for one kind of action (one line of the menu)."""

    # The action's name, e.g. "send_reply".
    name: str
    agents: frozenset[str]            # sub-agents allowed to propose it
    params: dict[str, str]            # exact parameter set: name -> type
    roles: tuple[str, ...]            # default approver roles
    timeout_minutes: int              # default wait for a decision
    adapter: str                      # sandbox adapter that carries it out
    human_approval: bool = True       # False: may be allowed by an explicit rule
    money: bool = False               # moves money
    destructive: bool = False         # deletes or merges records
    outreach: bool = False            # direct marketing (PECA s.25: unsubscribe)
    # Details that MAY be given (name -> kind), e.g. the listing cards of a chat reply.
    optional: dict[str, str] = field(default_factory=dict)


# The full menu. Each ActionSpec reads, in order:
#   name, agents allowed to ask, details needed (name -> kind),
#   roles that may approve, minutes to decide, adapter that does it, extra flags.
_SPECS = [
    # Responder: replies, prices, negotiation.
    ActionSpec("send_reply", frozenset({"responder"}),
               {"lead_id": STR, "channel": STR, "message": STR},
               ("property_agent", "sales_manager", "admin"), 30, "messaging",
               # Website chat replies may carry listing cards (checked against the listings by the adapter).
               optional={"listings": CARDS}),
    ActionSpec("negotiate_price", frozenset({"responder"}),
               {"lead_id": STR, "property_id": STR, "offer_pkr": INT, "message": STR},
               ("sales_manager", "admin"), 120, "messaging"),
    # Appointment: bookings outside business hours.
    ActionSpec("book_viewing", frozenset({"appointment"}),
               {"lead_id": STR, "property_id": STR, "staff_id": STR, "start": STR},
               ("property_agent", "sales_manager", "admin"), 120, "calendar", human_approval=True),
    # Appointment (weeks 7-9): offering times and sending reminders. Both use
    # fixed message templates (app/tools/calendar.py), never AI text, so the
    # gate may allow them: slot offers when every slot is inside business
    # hours (rule 12), reminders always (rule 13). From an untrusted run they
    # are still held, like everything else (rule 10).
    ActionSpec("offer_viewing_slots", frozenset({"appointment"}),
               {"lead_id": STR, "property_id": STR, "channel": STR, "slots": LIST},
               ("property_agent", "sales_manager", "admin"), 60, "messaging"),
    ActionSpec("send_viewing_reminder", frozenset({"appointment"}),
               {"appointment_id": STR, "channel": STR},
               ("property_agent", "sales_manager", "admin"), 60, "messaging"),
    # Voice: any commitment. A caller is waiting, so the timeout is short.
    ActionSpec("voice_commitment", frozenset({"voice"}),
               {"lead_id": STR, "commitment": STR},
               ("sales_manager", "admin"), 10, "voice"),
    # Voice (weeks 7-9): handing the caller to a person. This is the safe
    # direction (a human takes over), so it is allowed even from an
    # untrusted call (rule 9). The note goes to staff only, never the caller.
    ActionSpec("voice_handover", frozenset({"voice"}),
               {"lead_id": STR, "staff_id": STR, "summary": STR},
               ("property_agent", "sales_manager", "admin"), 10, "voice", human_approval=False),
    # CRM and Follow-up: delete, merge, send. Plain updates are allowed.
    ActionSpec("crm_update", frozenset({"crm_followup"}),
               {"lead_id": STR, "fields": DICT},
               ("property_agent", "sales_manager", "admin"), 60, "crm", human_approval=False),
    ActionSpec("crm_delete", frozenset({"crm_followup"}),
               {"lead_id": STR, "reason": STR},
               ("admin",), 1440, "crm", destructive=True),
    ActionSpec("crm_merge", frozenset({"crm_followup"}),
               {"lead_id": STR, "duplicate_id": STR},
               ("admin", "sales_manager"), 1440, "crm", destructive=True),
    ActionSpec("send_followup", frozenset({"crm_followup"}),
               {"lead_id": STR, "channel": STR, "message": STR},
               ("property_agent", "sales_manager", "admin"), 240, "messaging", outreach=True),
    # Content and Posting: every publish.
    ActionSpec("publish_post", frozenset({"content"}),
               {"property_id": STR, "platform": STR, "text": STR},
               ("sales_manager", "admin"), 1440, "social"),
    # Collections and Ops: any money movement, and reminders.
    ActionSpec("send_payment_reminder", frozenset({"collections"}),
               {"party": STR, "amount_pkr": INT, "due_date": STR, "message": STR},
               ("accountant", "admin"), 1440, "messaging"),
    ActionSpec("issue_refund", frozenset({"collections"}),
               {"party": STR, "amount_pkr": INT, "reason": STR, "reference": STR},
               ("accountant", "admin"), 1440, "payments", money=True),
]

# The same list, looked up by name: CATALOG["send_reply"] gives that action's sheet.
CATALOG: dict[str, ActionSpec] = {s.name: s for s in _SPECS}


# Who may approve this action?
def roles_for(spec: ActionSpec, settings: Settings) -> list[str]:
    """Which roles may approve this action (settings can override the default)."""
    # Use the roles from settings if set for this action, else the menu's default.
    roles = settings.approval_roles.get(spec.name, list(spec.roles))
    # Keep only real role names (a typo in settings is silently dropped).
    return [r for r in roles if r in ROLES]


# How long may this action wait for a decision?
def timeout_for(spec: ActionSpec | None, action_type: str, settings: Settings) -> int:
    """How many minutes this action waits for a human decision before it expires."""
    # A timeout set in the settings wins.
    if action_type in settings.approval_timeouts:
        return settings.approval_timeouts[action_type]
    # Otherwise the menu's default, or the general default for unknown actions.
    return spec.timeout_minutes if spec else settings.approval_default_timeout_minutes
