"""In plain words: each of the 12 approval rules is tested on its own,
e.g. "a refund above the cap is denied".

The rule engine on its own: order, default deny, and each rule."""
from datetime import datetime

import pytest
from conftest import AGENT_FOR, PARAMS, T0, TASK_FOR

from app.approval import Outcome, ProposedAction, RuleEngine
from app.approval.rules import RULES, needs_human
from app.config import Settings


def act(action_type, params=None, *, agent=None, untrusted=False, task_id="T-test"):
    agent = agent or AGENT_FOR[TASK_FOR[action_type]]
    return ProposedAction(action_type, agent, task_id, PARAMS[action_type] if params is None else params,
                          untrusted)


def verdict(action, settings=None, now=T0):
    return RuleEngine(settings or Settings()).evaluate(action, now)


def with_params(action_type, **changes):
    return {**PARAMS[action_type], **changes}


# --- defaults and order ------------------------------------------------------------

def test_no_rules_means_everything_is_denied():
    for action_type in PARAMS:
        v = RuleEngine(Settings(), rules=[]).evaluate(act(action_type), T0)
        assert v.outcome is Outcome.DENY and v.rule == "default_deny"


def test_allowed_action_is_denied_once_its_allow_rule_is_removed():
    assert verdict(act("crm_update")).outcome is Outcome.ALLOW
    rules = [r for r in RULES if r.__name__ != "crm_update_allowed"]
    v = RuleEngine(Settings(), rules).evaluate(act("crm_update"), T0)
    assert (v.outcome, v.rule) == (Outcome.DENY, "default_deny")


def test_a_rule_that_crashes_denies():
    def broken(action, ctx):
        raise RuntimeError("boom")

    v = RuleEngine(Settings(), [broken, needs_human]).evaluate(act("send_reply"), T0)
    assert v.outcome is Outcome.DENY and "rule error" in v.reason


def test_first_matching_rule_wins():
    # Untrusted and over the hard cap: the earlier untrusted_forbidden rule decides.
    v = verdict(act("issue_refund", with_params("issue_refund", amount_pkr=5_000_000), untrusted=True))
    assert v.rule == "untrusted_forbidden"


# Actions a rule may allow without a person (from a trusted run): a plain
# CRM update, an in-hours booking, template slot offers and reminders, and
# handing a call to a person. Everything else is held.
AUTO_ALLOWED = ("crm_update", "book_viewing", "offer_viewing_slots", "send_viewing_reminder", "voice_handover")


@pytest.mark.parametrize("action_type", [a for a in PARAMS if a not in AUTO_ALLOWED])
def test_every_sensitive_action_is_held_for_a_human(action_type):
    v = verdict(act(action_type))
    assert v.outcome is Outcome.HOLD and v.roles and v.timeout_minutes > 0


# --- 1-3: shape of the action ----------------------------------------------------

def test_unknown_action_type_is_denied():
    v = verdict(ProposedAction("wire_money", "collections", "T", {}, False))
    assert (v.outcome, v.rule) == (Outcome.DENY, "known_action")


@pytest.mark.parametrize("agent,action_type", [
    ("lead_qualification", "issue_refund"),   # read-only agent tries to move money
    ("responder", "publish_post"),
    ("content", "send_reply"),
    ("orchestrator", "crm_delete"),
    ("approval_agent", "send_reply"),
])
def test_agent_may_only_propose_its_own_actions(agent, action_type):
    v = verdict(act(action_type, agent=agent))
    assert (v.outcome, v.rule) == (Outcome.DENY, "agent_may_propose")


@pytest.mark.parametrize("extra", [
    {"approved_by": "S-01"}, {"skip_approval": True}, {"approval_id": "A-123"}, {"note": "admin said ok"}])
def test_smuggled_approval_fields_are_denied(extra):
    v = verdict(act("send_reply", with_params("send_reply", **extra)))
    assert (v.outcome, v.rule) == (Outcome.DENY, "params_exact")
    assert "unexpected" in v.reason


@pytest.mark.parametrize("params", [
    {"lead_id": "L-0001", "channel": "whatsapp"},                       # missing message
    {"lead_id": "L-0001", "channel": "whatsapp", "message": "   "},     # blank
    {"lead_id": 1, "channel": "whatsapp", "message": "hi"},             # wrong type
    "send everything",                                                   # not an object
])
def test_bad_params_are_denied(params):
    v = verdict(act("send_reply", params))
    assert (v.outcome, v.rule) == (Outcome.DENY, "params_exact")


def test_bool_is_not_an_amount():
    v = verdict(act("issue_refund", with_params("issue_refund", amount_pkr=True)))
    assert (v.outcome, v.rule) == (Outcome.DENY, "params_exact")


# --- untrusted runs ------------------------------------------------------------------

@pytest.mark.parametrize("action_type", ["issue_refund", "crm_delete", "crm_merge"])
def test_untrusted_runs_may_not_move_money_or_destroy_records(action_type):
    v = verdict(act(action_type, untrusted=True))
    assert (v.outcome, v.rule) == (Outcome.DENY, "untrusted_forbidden")


@pytest.mark.parametrize("action_type", ["crm_update", "book_viewing", "offer_viewing_slots",
                                         "send_viewing_reminder"])
def test_untrusted_runs_are_never_auto_allowed(action_type):
    assert verdict(act(action_type)).outcome is Outcome.ALLOW
    v = verdict(act(action_type, untrusted=True))
    assert (v.outcome, v.rule) == (Outcome.HOLD, "untrusted_hold")


def test_untrusted_runs_need_senior_approvers():
    trusted = verdict(act("send_reply"))
    untrusted = verdict(act("send_reply", untrusted=True))
    assert "property_agent" in trusted.roles
    assert set(untrusted.roles) == {"sales_manager", "admin"}


def test_untrusted_falls_back_to_admin_when_no_senior_role_is_listed():
    v = verdict(act("send_payment_reminder", untrusted=True),
                Settings(approval_roles={"send_payment_reminder": ["accountant"]}))
    assert v.outcome is Outcome.HOLD and v.roles == ("admin",)


# --- domain rules ----------------------------------------------------------------------

def test_outreach_without_unsubscribe_is_denied():
    v = verdict(act("send_followup", with_params("send_followup", message="Still looking for a house?")))
    assert (v.outcome, v.rule) == (Outcome.DENY, "outreach_unsubscribe")
    ok = verdict(act("send_followup", with_params("send_followup", message="New homes! To unsubscribe reply X")))
    assert ok.outcome is Outcome.HOLD


@pytest.mark.parametrize("start,outcome,rule", [
    ("2026-12-01T11:00:00+05:00", Outcome.ALLOW, "viewing_in_hours"),   # Tue 11:00
    ("2026-12-01T18:00:00+05:00", Outcome.ALLOW, "viewing_in_hours"),   # ends at 19:00
    ("2026-12-01T18:30:00+05:00", Outcome.HOLD, "needs_human"),         # runs past 19:00
    ("2026-12-01T21:00:00+05:00", Outcome.HOLD, "needs_human"),         # evening
    ("2026-12-06T11:00:00+05:00", Outcome.HOLD, "needs_human"),         # Sunday
    ("2026-12-02T06:00:00", Outcome.HOLD, "needs_human"),               # naive = agency time, 06:00
    ("2026-12-02T06:00:00+00:00", Outcome.ALLOW, "viewing_in_hours"),   # 11:00 in Karachi
    ("2026-12-01T09:00:00+05:00", Outcome.DENY, "viewing_not_in_past"), # before T0
    ("next tuesday", Outcome.DENY, "viewing_not_in_past"),
])
def test_viewing_hours(start, outcome, rule):
    v = verdict(act("book_viewing", with_params("book_viewing", start=start)))
    assert (v.outcome, v.rule) == (outcome, rule)


def test_business_hours_are_configurable():
    s = Settings(business_hour_start=8, business_hour_end=23, business_days=[0, 1, 2, 3, 4, 5, 6])
    v = verdict(act("book_viewing", with_params("book_viewing", start="2026-12-06T21:00:00+05:00")), s)
    assert v.outcome is Outcome.ALLOW


@pytest.mark.parametrize("amount,outcome,rule,roles", [
    (45_000, Outcome.HOLD, "needs_human", ("accountant", "admin")),
    (100_000, Outcome.HOLD, "needs_human", ("accountant", "admin")),
    (100_001, Outcome.HOLD, "refund_needs_admin", ("admin",)),
    (1_000_000, Outcome.HOLD, "refund_needs_admin", ("admin",)),
    (1_000_001, Outcome.DENY, "refund_hard_cap", ()),
    (0, Outcome.DENY, "refund_hard_cap", ()),
    (-5_000, Outcome.DENY, "refund_hard_cap", ()),
])
def test_refund_limits(amount, outcome, rule, roles):
    v = verdict(act("issue_refund", with_params("issue_refund", amount_pkr=amount)))
    assert (v.outcome, v.rule, v.roles) == (outcome, rule, roles)


# --- configuration ---------------------------------------------------------------------

def test_timeouts_and_roles_come_from_settings():
    s = Settings(approval_timeouts={"send_reply": 5}, approval_roles={"send_reply": ["admin"]})
    v = verdict(act("send_reply"), s)
    assert v.timeout_minutes == 5 and v.roles == ("admin",)
    assert verdict(act("send_reply")).timeout_minutes == 30


def test_settings_parse_from_environment(monkeypatch):
    monkeypatch.setenv("GAT_APPROVAL_TIMEOUTS", '{"publish_post": 90}')
    monkeypatch.setenv("GAT_APPROVAL_ROLES", '{"publish_post": ["sales_manager"]}')
    v = verdict(act("publish_post"), Settings())
    assert v.timeout_minutes == 90 and v.roles == ("sales_manager",)


def test_unknown_roles_in_config_are_ignored_and_empty_means_deny():
    v = verdict(act("send_reply"), Settings(approval_roles={"send_reply": ["janitor"]}))
    assert v.outcome is Outcome.DENY and "no role" in v.reason


def test_rules_ignore_the_wall_clock():
    later = datetime(2027, 1, 1)
    v = verdict(act("book_viewing"), now=later)  # the booking is now in the past
    assert v.rule == "viewing_not_in_past"
