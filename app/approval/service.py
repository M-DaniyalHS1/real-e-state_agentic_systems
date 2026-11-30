"""What happens after a human decides, or after an approval runs out of time.

What it does: the gate records the decision; then this file tells the
orchestrator to pick the paused task back up. If the manager approved the
reply, it gets sent. If they rejected it, or nobody answered in time, the
task is closed without sending.

Entry points that combine the gate with the orchestrator: a human
decision, and the timeout sweep. Both resume the held task afterwards."""
# "Callable" = a function we can call; here, one that tells the time.
from collections.abc import Callable
# "datetime" is Python's date-and-time type.
from datetime import datetime

# A Session is our open connection to the database.
from sqlalchemy.orm import Session

# GateRefusal is the error the gate raises when it says "no" (wrong person, expired...).
from app.approval.gate import GateRefusal
# Settings holds all the system's switches.
from app.config import Settings
# Approval = the table of approval requests; utcnow = "what time is it now".
from app.models import Approval, utcnow


# Small helper: builds an orchestrator (the "manager" of all agents).
# The leading underscore means "only used inside this file".
def _orchestrator(session: Session, settings: Settings, now: Callable[[], datetime]):
    """Make an orchestrator that can resume held tasks (it needs no sub-agents for that)."""
    from app.orchestrator import Orchestrator  # late import: orchestrator imports the gate

    # Create it with an empty agent list "[]": resuming a task needs no agents.
    return Orchestrator(session, [], settings, now=now)


# Called when a staff member presses Approve or Reject on the queue page.
# approval_id = which request; staff_id = who decided (e.g. "S-02");
# approve = True for yes, False for no; shown_hash = the fingerprint of the
# exact action the person saw (so nobody can swap the action behind their back);
# note = an optional comment.
def decide(session: Session, settings: Settings, approval_id: str, staff_id: str, approve: bool,
           shown_hash: str, note: str | None = None, now: Callable[[], datetime] = utcnow):
    """Record a decision, then carry the task forward. Refusals are logged
    and committed before GateRefusal is re-raised."""
    # Build the orchestrator, which owns the approval gate.
    orch = _orchestrator(session, settings, now)
    # "try" means: attempt this, and handle a refusal if it happens.
    try:
        # Ask the gate to record the decision. It checks the person is allowed to decide.
        appr = orch.gate.decide(approval_id, staff_id, approve, shown_hash, note)
    # If the gate refused (for example, an agent tried to approve a refund)...
    except GateRefusal:
        # ...save the refusal note in the audit log first...
        session.commit()
        # ...then pass the error on, so the web page can show it.
        raise
    # The decision was accepted: save it permanently.
    session.commit()
    # Return the decision and what happened when the paused task was resumed
    # (for example, the reply was sent).
    return appr, orch.resume(appr.id)


# Run on a timer (see sweeper.py): closes approvals nobody answered in time.
def sweep(session: Session, settings: Settings, now: Callable[[], datetime] = utcnow) -> list[Approval]:
    """The scheduled timeout job: expire overdue approvals (expired means
    denied) and finish their tasks."""
    # Build the orchestrator, which owns the approval gate.
    orch = _orchestrator(session, settings, now)
    # Mark every overdue approval as expired. Expired counts as "no".
    expired = orch.gate.expire_overdue()
    # Save that permanently.
    session.commit()
    # For each expired approval...
    for appr in expired:
        # ...close its paused task without carrying out the action.
        orch.resume(appr.id)
    # Return the list of approvals that just expired.
    return expired
