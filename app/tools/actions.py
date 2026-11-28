"""The "hands" of the system: the only place where actions actually happen.

What it does: once an action (say "send this WhatsApp reply to Ali") has
been allowed or approved, this executor carries it out. In the sandbox it
does not really send anything; it just writes a row in executed_actions so
we can see what would have been done.

Why it double-checks: it does not take the approval slip at face value. It
recomputes the action's fingerprint and looks in the database to make sure
the approval was really used up for this exact action. Think of a bank
cashier who checks the cheque's signature even though the customer says
"the manager already said yes".

Sandbox adapters that carry out approved actions.

Sub-agents never get this executor; only the orchestrator does, after the
gate has let an action through. The executor does not trust the
Authorization it is handed: it checks the hash again, and checks the
database to make sure the approval was consumed for this action, or that the
rules allow the action outright.

Real connectors (WhatsApp, calendar, payments...) replace these adapters
later. In the sandbox every action is just recorded in executed_actions.
"""
import hmac

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.approval.actions import ProposedAction, action_hash
from app.approval.catalog import CATALOG
from app.approval.gate import Authorization, GateRefusal
from app.approval.rules import Outcome, RuleEngine
from app.audit import AuditLog
from app.config import Settings
from app.models import Approval, ExecutedAction, utcnow


class SandboxExecutor:
    """Carries out allowed or approved actions, after checking the paperwork again."""

    actor = "executor"

    def __init__(self, session: Session, audit: AuditLog, settings: Settings, now=utcnow):
        self.session = session
        self.audit = audit
        self.settings = settings
        self.now = now

    def execute(self, action: ProposedAction, auth: Authorization) -> ExecutedAction:
        """Do the action if its permission checks out; otherwise refuse and log why."""
        h = action_hash(action, self.settings.secret_key)
        # Check 1: is the permission slip for this exact action?
        if not hmac.compare_digest(h, auth.action_hash):
            raise self._refuse(action, "action_mismatch", "authorization is for a different action")
        if auth.approval_id is not None:
            # Check 2 (human-approved actions): the approval must be marked as
            # used for this action, and must not have produced an action before.
            appr = self.session.get(Approval, auth.approval_id)
            if appr is None or appr.status != "consumed" or not hmac.compare_digest(appr.action_hash, h):
                raise self._refuse(action, "not_consumed", "approval was not consumed for this action")
            used = self.session.execute(
                select(ExecutedAction.id).where(ExecutedAction.approval_id == appr.id)).first()
            if used is not None:
                raise self._refuse(action, "already_used", "approval already produced an action")
        else:
            # Check 2 (no human needed): ask the rules again; they must still say "allow".
            verdict = RuleEngine(self.settings).evaluate(action, self.now())
            if verdict.outcome is not Outcome.ALLOW:
                raise self._refuse(action, "not_allowed", f"rules say {verdict.outcome.value}")

        # All checks passed: record what was done (the sandbox's version of "sending").
        spec = CATALOG[action.action_type]
        row = ExecutedAction(task_id=action.task_id, approval_id=auth.approval_id, agent=action.agent,
                             action_type=action.action_type, adapter=spec.adapter,
                             params=action.binding_body()["params"], action_hash=h, executed_at=self.now())
        self.session.add(row)
        self.session.flush()
        self.audit.append(self.actor, "action_executed", {
            "action_type": action.action_type, "adapter": spec.adapter, "approval_id": auth.approval_id,
            "action_hash": h, "executed_id": row.id}, action.task_id)
        return row

    def _refuse(self, action: ProposedAction, code: str, reason: str) -> GateRefusal:
        """Log the refusal in the audit diary and build the error to raise."""
        self.audit.append(self.actor, "execution_refused", {
            "action_type": action.action_type, "code": code, "reason": reason}, action.task_id)
        return GateRefusal(code, reason)
