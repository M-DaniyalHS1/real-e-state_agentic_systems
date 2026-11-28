"""The Approval Agent's gate: the security guard between the AI and the real world.

What it does: every action an agent proposes comes here. The gate runs the
rules (rules.py). If they say "allow", the action can go ahead. If they say
"hold", the gate opens an approval request and waits for a human. If they
say "deny", nothing happens. Every step is written to the audit log.

A held action's life, in plain words, using a WhatsApp reply as the example:
  1. The Responder drafts a reply. The rules say "hold". request() puts it
     in the approval queue as "pending", with a deadline.
  2. A sales manager opens the queue page and clicks Approve (decide()).
     Now it is "approved", and must be sent within a short time.
  3. The system sends it. consume() marks the approval "consumed" (used up),
     so the same approval can never send a second message.
  4. If nobody decides before the deadline, the approval becomes "expired",
     which counts as "no".

The Approval Agent: applies the rules, binds approvals, logs decisions.

Lifecycle of a held action:

    evaluate -> HOLD -> request()  creates Approval(status=pending, expires_at)
    a human with a listed role -> decide()   pending -> approved | rejected
    nobody decides in time     -> expire_overdue() / lazily: pending -> expired
    executor                   -> consume()  approved -> consumed (exactly once)

Guarantees, each covered by tests/test_approval_bypass.py:
  * bound: consume() recomputes the HMAC of the action about to run and
    compares it with the one the human approved. Any change to the params,
    agent, task or trust flag is refused. The UI also posts back the hash it
    showed, so a decision on a stale view is refused.
  * single use: approved -> consumed is one conditional UPDATE, so two
    concurrent attempts cannot both succeed.
  * expiring: decisions after expires_at, and use after use_by, are refused
    even if the scheduled sweeper has not run yet.
  * default deny: no decision means expired, which means denied.
  * role-based: only the roles fixed when the action was held may decide.
"""
import hmac
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Callable

from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session

from app.approval.actions import ProposedAction, action_hash
from app.approval.rules import Outcome, RuleEngine, Verdict
from app.audit import AuditLog
from app.config import Settings
from app.models import Approval, StaffAgent, utcnow

ACTOR = "approval_agent"  # the name this file uses when writing to the audit log


class GateRefusal(Exception):
    """A decision or use of an approval was refused. `code` is stable for tests."""

    def __init__(self, code: str, reason: str):
        super().__init__(f"{code}: {reason}")
        self.code = code
        self.reason = reason


@dataclass(frozen=True)
class Authorization:
    """Proof the gate let this exact action through. The executor checks it
    again against the database rather than trusting it."""

    action_hash: str
    rule: str
    approval_id: str | None = None


def stored_action(appr: Approval) -> ProposedAction:
    """Rebuild the action exactly as it was saved with the approval."""
    return ProposedAction(appr.action_type, appr.agent, appr.task_id, dict(appr.params), appr.untrusted)


class ApprovalGate:
    """Checks actions against the rules, and manages approvals: create, decide, use, expire."""

    def __init__(self, session: Session, audit: AuditLog, settings: Settings,
                 now: Callable[[], datetime] = utcnow, engine: RuleEngine | None = None):
        self.session = session
        self.audit = audit
        self.settings = settings
        self.now = now
        self.engine = engine or RuleEngine(settings)

    def hash(self, action: ProposedAction) -> str:
        """The action's fingerprint (see actions.py)."""
        return action_hash(action, self.settings.secret_key)

    # --- evaluation ------------------------------------------------------------

    def evaluate(self, action: ProposedAction) -> Verdict:
        """Run the rules on an action and log the answer (allow, hold or deny)."""
        verdict = self.engine.evaluate(action, self.now())
        self.audit.append(ACTOR, "gate_evaluated", {
            "action_type": action.action_type, "agent": action.agent, "untrusted": action.untrusted,
            "action_hash": self.hash(action), "outcome": verdict.outcome.value, "rule": verdict.rule,
            "reason": verdict.reason, "roles": list(verdict.roles),
        }, action.task_id)
        return verdict

    def allow(self, action: ProposedAction, verdict: Verdict) -> Authorization:
        """Give a permission slip for an action the rules allowed outright."""
        if verdict.outcome is not Outcome.ALLOW:
            raise GateRefusal("not_allowed", f"verdict was {verdict.outcome.value}")
        return Authorization(self.hash(action), verdict.rule)

    def request(self, action: ProposedAction, verdict: Verdict) -> Approval:
        """Hold an action for a human decision."""
        if verdict.outcome is not Outcome.HOLD:
            raise GateRefusal("not_held", f"verdict was {verdict.outcome.value}")
        now = self.now()
        appr = Approval(
            id=f"A-{uuid.uuid4().hex[:12]}", task_id=action.task_id, agent=action.agent,
            action_type=action.action_type, params=action.binding_body()["params"],
            untrusted=action.untrusted, action_hash=self.hash(action), rule=verdict.rule,
            reason=verdict.reason, required_roles=list(verdict.roles), status="pending",
            created_at=now, expires_at=now + timedelta(minutes=verdict.timeout_minutes),
        )
        self.session.add(appr)
        self.session.flush()
        self.audit.append(ACTOR, "approval_requested", {
            "approval_id": appr.id, "action_type": appr.action_type, "action_hash": appr.action_hash,
            "roles": appr.required_roles, "expires_at": appr.expires_at.isoformat(), "rule": appr.rule,
        }, appr.task_id)
        return appr

    # --- human decision --------------------------------------------------------

    def decide(self, approval_id: str, staff_id: str, approve: bool, shown_hash: str,
               note: str | None = None) -> Approval:
        """Record a staff member's Approve or Reject, after checking they are allowed to decide."""
        appr = self.session.get(Approval, approval_id)
        # Each check below refuses the decision for one reason, and logs it.
        if appr is None:
            raise self._refuse(None, "decision", "not_found", f"no approval {approval_id}")
        staff = self.session.get(StaffAgent, staff_id)
        now = self.now()
        if staff is None:
            raise self._refuse(appr, "decision", "unknown_approver", f"no staff member {staff_id}")
        if appr.status == "pending" and appr.expires_at <= now:
            self._expire(appr, "no decision before expiry")
            raise self._refuse(appr, "decision", "expired", "the approval window has closed", staff_id)
        if appr.status != "pending":
            raise self._refuse(appr, "decision", "not_pending", f"approval is {appr.status}", staff_id)
        if staff.role not in appr.required_roles:
            raise self._refuse(appr, "decision", "wrong_role",
                               f"role {staff.role} may not decide; needs one of {appr.required_roles}", staff_id)
        # The page sends back the fingerprint it displayed. If it differs, the
        # manager was looking at an old or different version of the action.
        if not hmac.compare_digest(str(shown_hash), appr.action_hash):
            raise self._refuse(appr, "decision", "stale_view",
                               "the action shown is not the action held", staff_id)
        if not hmac.compare_digest(self.hash(stored_action(appr)), appr.action_hash):
            raise self._refuse(appr, "decision", "tampered", "stored action does not match its hash", staff_id)

        values = {"status": "approved" if approve else "rejected", "decided_by": staff.id,
                  "decided_role": staff.role, "decided_at": now, "decision_note": note}
        if approve:
            # Once approved, the action must be carried out soon (15 minutes by default).
            values["use_by"] = now + timedelta(minutes=self.settings.approval_use_window_minutes)
        # Change the status only if it is still "pending" right now. If two
        # managers click at the same moment, only one of them wins.
        result = self.session.execute(
            update(Approval)
            .where(Approval.id == appr.id, Approval.status == "pending", Approval.expires_at > now)
            .values(**values)
            .execution_options(synchronize_session=False)
        )
        if result.rowcount != 1:
            raise self._refuse(appr, "decision", "not_pending", "approval changed while deciding", staff_id)
        self.session.refresh(appr)
        self.audit.append(ACTOR, "approval_decided", {
            "approval_id": appr.id, "decision": appr.status, "by": staff.id, "role": staff.role,
            "action_hash": appr.action_hash, "note": note,
        }, appr.task_id)
        return appr

    # --- use -------------------------------------------------------------------

    def consume(self, approval_id: str, action: ProposedAction) -> Authorization:
        """Use an approval to run `action`. Succeeds at most once, only for the
        exact action approved, and only before use_by."""
        appr = self.session.get(Approval, approval_id)
        if appr is None:
            raise self._refuse(None, "use", "not_found", f"no approval {approval_id}")
        now = self.now()
        if appr.status == "approved" and appr.use_by is not None and appr.use_by <= now:
            self._expire(appr, "approved but not used in time")
            raise self._refuse(appr, "use", "expired", "approval was not used in time")
        if appr.status == "pending" and appr.expires_at <= now:
            self._expire(appr, "no decision before expiry")
            raise self._refuse(appr, "use", "expired", "no decision before expiry")
        if appr.status == "consumed":
            raise self._refuse(appr, "use", "already_used", "approval was already used")
        if appr.status != "approved":
            raise self._refuse(appr, "use", "not_approved", f"approval is {appr.status}")
        # The action about to run must be exactly the one the human approved.
        if not hmac.compare_digest(self.hash(action), appr.action_hash):
            raise self._refuse(appr, "use", "action_mismatch", "action differs from the one approved")
        if not hmac.compare_digest(self.hash(stored_action(appr)), appr.action_hash):
            raise self._refuse(appr, "use", "tampered", "stored action does not match its hash")

        # "approved" -> "consumed" in one step, so the approval can be used only once.
        result = self.session.execute(
            update(Approval)
            .where(Approval.id == appr.id, Approval.status == "approved", Approval.use_by > now)
            .values(status="consumed", consumed_at=now)
            .execution_options(synchronize_session=False)
        )
        if result.rowcount != 1:
            self.session.refresh(appr)
            raise self._refuse(appr, "use", "already_used", "approval was used concurrently")
        self.session.refresh(appr)
        self.audit.append(ACTOR, "approval_consumed", {
            "approval_id": appr.id, "action_hash": appr.action_hash}, appr.task_id)
        return Authorization(appr.action_hash, appr.rule, appr.id)

    # --- timeouts --------------------------------------------------------------

    def expire_overdue(self) -> list[Approval]:
        """Expire pending approvals past expires_at and approved ones past
        use_by. Run by the scheduled sweeper; safe to run at any time."""
        now = self.now()
        rows = list(self.session.execute(
            select(Approval).where(or_(
                (Approval.status == "pending") & (Approval.expires_at <= now),
                (Approval.status == "approved") & (Approval.use_by <= now),
            )).order_by(Approval.created_at)
        ).scalars())
        expired = []
        for appr in rows:
            why = "no decision before expiry" if appr.status == "pending" else "approved but not used in time"
            if self._expire(appr, why):
                expired.append(appr)
        return expired

    def _expire(self, appr: Approval, why: str) -> bool:
        """Mark one approval as expired (meaning "no"). Returns False if its status changed meanwhile."""
        prev = appr.status
        result = self.session.execute(
            update(Approval).where(Approval.id == appr.id, Approval.status == prev)
            .values(status="expired").execution_options(synchronize_session=False)
        )
        self.session.refresh(appr)
        if result.rowcount != 1:
            return False
        self.audit.append(ACTOR, "approval_expired", {
            "approval_id": appr.id, "was": prev, "reason": why, "outcome": "deny"}, appr.task_id)
        return True

    def _refuse(self, appr: Approval | None, stage: str, code: str, reason: str,
                staff_id: str | None = None) -> GateRefusal:
        """Log a refused decision or use, and build the error to raise."""
        self.audit.append(ACTOR, f"approval_{stage}_refused", {
            "approval_id": appr.id if appr else None, "code": code, "reason": reason, "by": staff_id,
        }, appr.task_id if appr else None)
        return GateRefusal(code, reason)
