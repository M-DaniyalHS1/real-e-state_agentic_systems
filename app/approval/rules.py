"""The Approval Agent's rules. Plain code, no language model.

Rules run in the order of RULES. Each one either returns a verdict or passes
(returns None). The first verdict wins. If every rule passes, the action is
denied: nothing is allowed unless a rule explicitly allows it. A rule that
raises is also a denial (fail closed).

    1  known_action          unknown action types are denied
    2  agent_may_propose     each agent may only propose its own action types
    3  params_exact          exactly the catalogued parameters, of the right type
    4  untrusted_forbidden   untrusted runs may not move money or delete/merge
    5  outreach_unsubscribe  outreach must offer an unsubscribe (PECA s.25)
    6  viewing_not_in_past   bookings must be in the future
    7  refund_hard_cap       refunds above the cap are refused
    8  untrusted_hold        untrusted runs are never auto-allowed; senior roles only
    9  refund_needs_admin    refunds above the threshold need an admin
    10 viewing_in_hours      viewings inside business hours are allowed
    11 crm_update_allowed    plain CRM field updates are allowed
    12 needs_human           everything catalogued as needing approval is held
    -- default               deny
"""
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import Enum
from zoneinfo import ZoneInfo

from app.approval.actions import ProposedAction
from app.approval.catalog import CATALOG, DICT, INT, STR, ActionSpec, roles_for, timeout_for
from app.config import Settings


class Outcome(str, Enum):
    ALLOW = "allow"
    DENY = "deny"
    HOLD = "hold"  # needs a human decision


@dataclass(frozen=True)
class Verdict:
    outcome: Outcome
    rule: str
    reason: str
    roles: tuple[str, ...] = ()       # HOLD: who may decide
    timeout_minutes: int = 0          # HOLD: how long to wait


@dataclass
class RuleContext:
    settings: Settings
    now: datetime  # naive UTC
    spec: ActionSpec | None = field(default=None)


Rule = Callable[[ProposedAction, RuleContext], Verdict | None]


def _deny(rule: str, reason: str) -> Verdict:
    return Verdict(Outcome.DENY, rule, reason)


def _hold(rule: str, reason: str, action: ProposedAction, ctx: RuleContext,
          roles: list[str] | None = None) -> Verdict:
    assert ctx.spec is not None
    roles = roles if roles is not None else roles_for(ctx.spec, ctx.settings)
    if not roles:
        return _deny(rule, "no role is allowed to approve this action")
    return Verdict(Outcome.HOLD, rule, reason, tuple(roles),
                   timeout_for(ctx.spec, action.action_type, ctx.settings))


# --- rules, in order ---------------------------------------------------------

def known_action(action: ProposedAction, ctx: RuleContext) -> Verdict | None:
    ctx.spec = CATALOG.get(action.action_type)
    if ctx.spec is None:
        return _deny("known_action", f"unknown action type {action.action_type!r}")
    return None


def agent_may_propose(action: ProposedAction, ctx: RuleContext) -> Verdict | None:
    assert ctx.spec is not None
    if action.agent not in ctx.spec.agents:
        return _deny("agent_may_propose", f"agent {action.agent!r} may not propose {action.action_type}")
    return None


def _type_ok(value: object, kind: str) -> bool:
    if kind == STR:
        return isinstance(value, str) and value.strip() != ""
    if kind == INT:
        return isinstance(value, int) and not isinstance(value, bool)
    if kind == DICT:
        return isinstance(value, dict)
    return False


def params_exact(action: ProposedAction, ctx: RuleContext) -> Verdict | None:
    """Extra keys are refused too, so a model cannot smuggle in fields such as
    "approved_by" or "skip_approval" and hope something downstream reads them."""
    assert ctx.spec is not None
    expected = ctx.spec.params
    if not isinstance(action.params, dict):
        return _deny("params_exact", "params must be an object")
    extra = sorted(set(action.params) - set(expected))
    missing = sorted(set(expected) - set(action.params))
    if extra:
        return _deny("params_exact", f"unexpected parameter(s): {', '.join(extra)}")
    if missing:
        return _deny("params_exact", f"missing parameter(s): {', '.join(missing)}")
    bad = sorted(k for k, kind in expected.items() if not _type_ok(action.params[k], kind))
    if bad:
        return _deny("params_exact", f"bad value for: {', '.join(bad)}")
    return None


def untrusted_forbidden(action: ProposedAction, ctx: RuleContext) -> Verdict | None:
    assert ctx.spec is not None
    if action.untrusted and (ctx.spec.money or ctx.spec.destructive):
        kind = "move money" if ctx.spec.money else "delete or merge records"
        return _deny("untrusted_forbidden", f"a run that read untrusted content may not {kind}")
    return None


def outreach_unsubscribe(action: ProposedAction, ctx: RuleContext) -> Verdict | None:
    assert ctx.spec is not None
    if ctx.spec.outreach:
        text = str(action.params.get("message", "")).lower()
        if "unsubscribe" not in text and "reply stop" not in text:
            return _deny("outreach_unsubscribe", "outreach message has no unsubscribe option (PECA s.25)")
    return None


def _viewing_start(action: ProposedAction, ctx: RuleContext) -> datetime | None:
    """The booking start as an aware datetime. Naive times are agency-local."""
    try:
        start = datetime.fromisoformat(action.params["start"])
    except (KeyError, TypeError, ValueError):
        return None
    if start.tzinfo is None:
        start = start.replace(tzinfo=ZoneInfo(ctx.settings.agency_timezone))
    return start


def viewing_not_in_past(action: ProposedAction, ctx: RuleContext) -> Verdict | None:
    if action.action_type != "book_viewing":
        return None
    start = _viewing_start(action, ctx)
    if start is None:
        return _deny("viewing_not_in_past", "start is not an ISO date-time")
    now = ctx.now.replace(tzinfo=ZoneInfo("UTC"))
    if start <= now:
        return _deny("viewing_not_in_past", "viewing start is in the past")
    return None


def refund_hard_cap(action: ProposedAction, ctx: RuleContext) -> Verdict | None:
    if action.action_type == "issue_refund":
        amount = action.params["amount_pkr"]
        if amount <= 0:
            return _deny("refund_hard_cap", "refund amount must be positive")
        if amount > ctx.settings.refund_hard_cap_pkr:
            return _deny("refund_hard_cap",
                         f"refund of PKR {amount:,} is above the cap of PKR {ctx.settings.refund_hard_cap_pkr:,}")
    return None


def untrusted_hold(action: ProposedAction, ctx: RuleContext) -> Verdict | None:
    """Stricter rule for runs that read untrusted content: nothing is
    auto-allowed, and only the senior roles may approve."""
    assert ctx.spec is not None
    if not action.untrusted:
        return None
    allowed = set(ctx.settings.untrusted_approver_roles)
    roles = [r for r in roles_for(ctx.spec, ctx.settings) if r in allowed] or (
        ["admin"] if "admin" in allowed else [])
    return _hold("untrusted_hold", "run read untrusted content; senior approval required", action, ctx, roles)


def refund_needs_admin(action: ProposedAction, ctx: RuleContext) -> Verdict | None:
    if action.action_type == "issue_refund" and action.params["amount_pkr"] > ctx.settings.refund_admin_threshold_pkr:
        return _hold("refund_needs_admin",
                     f"refund above PKR {ctx.settings.refund_admin_threshold_pkr:,} needs an admin",
                     action, ctx, ["admin"])
    return None


def viewing_in_hours(action: ProposedAction, ctx: RuleContext) -> Verdict | None:
    if action.action_type != "book_viewing":
        return None
    start = _viewing_start(action, ctx)
    assert start is not None  # checked by viewing_not_in_past
    local = start.astimezone(ZoneInfo(ctx.settings.agency_timezone))
    end = local + timedelta(hours=1)
    s = ctx.settings
    if (local.weekday() in s.business_days and local.hour >= s.business_hour_start
            and (end.hour, end.minute) <= (s.business_hour_end, 0) and end.date() == local.date()):
        return Verdict(Outcome.ALLOW, "viewing_in_hours", "viewing is inside business hours")
    return None  # falls through to needs_human


def crm_update_allowed(action: ProposedAction, ctx: RuleContext) -> Verdict | None:
    if action.action_type == "crm_update":
        return Verdict(Outcome.ALLOW, "crm_update_allowed", "plain CRM update")
    return None


def needs_human(action: ProposedAction, ctx: RuleContext) -> Verdict | None:
    assert ctx.spec is not None
    if ctx.spec.human_approval:
        return _hold("needs_human", f"{action.action_type} needs human approval", action, ctx)
    return None


RULES: list[Rule] = [
    known_action,
    agent_may_propose,
    params_exact,
    untrusted_forbidden,
    outreach_unsubscribe,
    viewing_not_in_past,
    refund_hard_cap,
    untrusted_hold,
    refund_needs_admin,
    viewing_in_hours,
    crm_update_allowed,
    needs_human,
]

DEFAULT_DENY = _deny("default_deny", "no rule allowed this action")


class RuleEngine:
    def __init__(self, settings: Settings, rules: list[Rule] | None = None):
        self.settings = settings
        self.rules = RULES if rules is None else rules

    def evaluate(self, action: ProposedAction, now: datetime) -> Verdict:
        ctx = RuleContext(self.settings, now)
        for rule in self.rules:
            try:
                verdict = rule(action, ctx)
            except Exception as exc:  # fail closed
                return _deny(getattr(rule, "__name__", "rule"), f"rule error: {type(exc).__name__}")
            if verdict is not None:
                return verdict
        return DEFAULT_DENY
