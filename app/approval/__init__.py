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
# Bring the main pieces up to this folder's level, so other files can write
# "from app.approval import X" instead of naming the exact file.
from app.approval.actions import ProposedAction, action_hash
from app.approval.gate import ApprovalGate, Authorization, GateRefusal
from app.approval.rules import Outcome, RuleEngine, Verdict

# __all__ = the names this folder offers to the rest of the project.
# If you add a new piece above, add its name here too.
__all__ = ["ProposedAction", "action_hash", "ApprovalGate", "Authorization", "GateRefusal",
           "Outcome", "RuleEngine", "Verdict"]
