"""Every action type the gate knows, who may propose it, its parameters,
who may approve it and how long it waits.

An action type that is not in this catalogue is denied. Defaults follow the
brief (section 4); roles and timeouts can be overridden in settings
(GAT_APPROVAL_ROLES, GAT_APPROVAL_TIMEOUTS).
"""
from dataclasses import dataclass

from app.config import Settings

ROLES = ("admin", "sales_manager", "property_agent", "accountant")

STR, INT, DICT = "str", "int", "dict"


@dataclass(frozen=True)
class ActionSpec:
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


_SPECS = [
    # Responder: replies, prices, negotiation.
    ActionSpec("send_reply", frozenset({"responder"}),
               {"lead_id": STR, "channel": STR, "message": STR},
               ("property_agent", "sales_manager", "admin"), 30, "messaging"),
    ActionSpec("negotiate_price", frozenset({"responder"}),
               {"lead_id": STR, "property_id": STR, "offer_pkr": INT, "message": STR},
               ("sales_manager", "admin"), 120, "messaging"),
    # Appointment: bookings outside business hours.
    ActionSpec("book_viewing", frozenset({"appointment"}),
               {"lead_id": STR, "property_id": STR, "staff_id": STR, "start": STR},
               ("property_agent", "sales_manager", "admin"), 120, "calendar", human_approval=True),
    # Voice: any commitment. A caller is waiting, so the timeout is short.
    ActionSpec("voice_commitment", frozenset({"voice"}),
               {"lead_id": STR, "commitment": STR},
               ("sales_manager", "admin"), 10, "voice"),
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

CATALOG: dict[str, ActionSpec] = {s.name: s for s in _SPECS}


def roles_for(spec: ActionSpec, settings: Settings) -> list[str]:
    roles = settings.approval_roles.get(spec.name, list(spec.roles))
    return [r for r in roles if r in ROLES]


def timeout_for(spec: ActionSpec | None, action_type: str, settings: Settings) -> int:
    if action_type in settings.approval_timeouts:
        return settings.approval_timeouts[action_type]
    return spec.timeout_minutes if spec else settings.approval_default_timeout_minutes
