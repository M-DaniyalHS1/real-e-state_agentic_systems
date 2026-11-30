"""The "hands" of the system: the only place where actions actually happen.

What it does: once an action (say "send this WhatsApp reply to Ali") has
been allowed or approved, this executor carries it out. It hands the
action to its sandbox adapter in app/adapters/ (calendar, messaging, CRM,
social, payments, voice), which does the pretend version of it: a viewing
row in the calendar, a message row in outbound_messages, a refund line in
the ledger. Then it writes a row in executed_actions saying what was done.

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
later. If an adapter refuses (slot taken meanwhile, invoice already paid),
nothing it wrote is kept and the action is refused with code
"adapter_refused".
"""
# hmac.compare_digest compares fingerprints safely.
import hmac

# select builds database questions.
from sqlalchemy import select
# Session = an open conversation with the database.
from sqlalchemy.orm import Session

# The sandbox adapters (the pretend outside world).
from app import adapters
# The action "form" and its fingerprint function.
from app.approval.actions import ProposedAction, action_hash
# The list of known action types and their details.
from app.approval.catalog import CATALOG
# Authorization = the permission slip; GateRefusal = the "no" error.
from app.approval.gate import Authorization, GateRefusal
# The rule engine and its possible answers (allow / hold / deny).
from app.approval.rules import Outcome, RuleEngine
# The tamper-proof diary.
from app.audit import AuditLog
# The settings (holds the secret key).
from app.config import Settings
# Approval = approval requests; ExecutedAction = record of done actions; utcnow = the time.
from app.models import Approval, ExecutedAction, utcnow


# The executor: the only thing allowed to carry out actions.
class SandboxExecutor:
    """Carries out allowed or approved actions, after checking the paperwork again."""

    # The name written in the audit log for its entries.
    actor = "executor"

    # Remember the database, the diary, the settings and the clock.
    def __init__(self, session: Session, audit: AuditLog, settings: Settings, now=utcnow):
        self.session = session
        self.audit = audit
        self.settings = settings
        self.now = now

    # Carry out one action, given its permission slip.
    def execute(self, action: ProposedAction, auth: Authorization) -> ExecutedAction:
        """Do the action if its permission checks out; otherwise refuse and log why."""
        # Work out the action's fingerprint ourselves.
        h = action_hash(action, self.settings.secret_key)
        # Check 1: is the permission slip for this exact action?
        if not hmac.compare_digest(h, auth.action_hash):
            raise self._refuse(action, "action_mismatch", "authorization is for a different action")
        # The slip mentions an approval: a human said yes.
        if auth.approval_id is not None:
            # Check 2 (human-approved actions): the approval must be marked as
            # used for this action, and must not have produced an action before.
            appr = self.session.get(Approval, auth.approval_id)
            # Missing, not marked "used", or for a different fingerprint: refuse.
            if appr is None or appr.status != "consumed" or not hmac.compare_digest(appr.action_hash, h):
                raise self._refuse(action, "not_consumed", "approval was not consumed for this action")
            # Has this approval already been used to do something? (One approval = one action.)
            used = self.session.execute(
                select(ExecutedAction.id).where(ExecutedAction.approval_id == appr.id)).first()
            # Yes: refuse, so nobody can reuse an old "yes".
            if used is not None:
                raise self._refuse(action, "already_used", "approval already produced an action")
        else:
            # Check 2 (no human needed): ask the rules again; they must still say "allow".
            verdict = RuleEngine(self.settings).evaluate(action, self.now())
            if verdict.outcome is not Outcome.ALLOW:
                raise self._refuse(action, "not_allowed", f"rules say {verdict.outcome.value}")

        # All permission checks passed. Now hand the action to its sandbox
        # adapter (app/adapters/), which checks the facts on the ground once
        # more (is the slot still free? is the invoice still unpaid?) and then
        # does it: books the viewing, "sends" the message, issues the refund.
        # Details about this action type (e.g. which adapter handles it).
        spec = CATALOG[action.action_type]
        # The action's details, exactly as covered by the fingerprint.
        params = action.binding_body()["params"]
        # The adapter's toolbox: database, settings, current time.
        env = adapters.Env(self.session, self.settings, self.now())
        try:
            # A savepoint: if the adapter refuses half-way, everything it
            # wrote is undone, and no executed_actions row is left behind.
            with self.session.begin_nested():
                # Do it (e.g. book the viewing).
                result = adapters.apply(env, action.action_type, params)
                # Record what was done in executed_actions.
                row = ExecutedAction(task_id=action.task_id, approval_id=auth.approval_id, agent=action.agent,
                                     action_type=action.action_type, adapter=spec.adapter, params=params,
                                     action_hash=h, executed_at=self.now(), result=result)
                self.session.add(row)
                self.session.flush()
        # The outside world said no (e.g. slot taken): refuse with that reason.
        except adapters.AdapterError as exc:
            raise self._refuse(action, "adapter_refused", str(exc))
        except Exception as exc:  # a bug in an adapter must not crash the orchestrator
            raise self._refuse(action, "adapter_error", f"{type(exc).__name__}: {exc}")
        # Success: write it in the audit diary.
        self.audit.append(self.actor, "action_executed", {
            "action_type": action.action_type, "adapter": spec.adapter, "approval_id": auth.approval_id,
            "action_hash": h, "executed_id": row.id, "result": result}, action.task_id)
        # Return the record of what was done.
        return row

    # Helper: log a refusal and build the error to raise.
    def _refuse(self, action: ProposedAction, code: str, reason: str) -> GateRefusal:
        """Log the refusal in the audit diary and build the error to raise."""
        # Write the refusal (with a short code and the reason) in the diary.
        self.audit.append(self.actor, "execution_refused", {
            "action_type": action.action_type, "code": code, "reason": reason}, action.task_id)
        # Build (not raise) the error; the caller raises it.
        return GateRefusal(code, reason)
