"""Approval Agent (weeks 3-4).

Rule-based, no language model. Rules run in order and default to deny; each
approval is bound to the exact action by an HMAC of its parameters, can be
used once, and expires. No decision means denial.

    actions.py   ProposedAction and the binding hash
    catalog.py   known action types, proposers, parameters, roles, timeouts
    rules.py     the ordered rules and the engine
    gate.py      hold, decide, consume, expire
    service.py   decision and timeout sweep, which resume the held task
    sweeper.py   the scheduled timeout job
    auth.py      logins for the approval queue page
"""
from app.approval.actions import ProposedAction, action_hash
from app.approval.gate import ApprovalGate, Authorization, GateRefusal
from app.approval.rules import Outcome, RuleEngine, Verdict

__all__ = ["ProposedAction", "action_hash", "ApprovalGate", "Authorization", "GateRefusal",
           "Outcome", "RuleEngine", "Verdict"]
