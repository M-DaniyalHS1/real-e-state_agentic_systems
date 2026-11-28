"""What happens after a human decides, or after an approval runs out of time.

What it does: the gate records the decision; then this file tells the
orchestrator to pick the paused task back up. If the manager approved the
reply, it gets sent. If they rejected it, or nobody answered in time, the
task is closed without sending.

Entry points that combine the gate with the orchestrator: a human
decision, and the timeout sweep. Both resume the held task afterwards."""
from collections.abc import Callable
from datetime import datetime

from sqlalchemy.orm import Session

from app.approval.gate import GateRefusal
from app.config import Settings
from app.models import Approval, utcnow


def _orchestrator(session: Session, settings: Settings, now: Callable[[], datetime]):
    """Make an orchestrator that can resume held tasks (it needs no sub-agents for that)."""
    from app.orchestrator import Orchestrator  # late import: orchestrator imports the gate

    return Orchestrator(session, [], settings, now=now)


def decide(session: Session, settings: Settings, approval_id: str, staff_id: str, approve: bool,
           shown_hash: str, note: str | None = None, now: Callable[[], datetime] = utcnow):
    """Record a decision, then carry the task forward. Refusals are logged
    and committed before GateRefusal is re-raised."""
    orch = _orchestrator(session, settings, now)
    try:
        appr = orch.gate.decide(approval_id, staff_id, approve, shown_hash, note)
    except GateRefusal:
        session.commit()
        raise
    session.commit()
    return appr, orch.resume(appr.id)


def sweep(session: Session, settings: Settings, now: Callable[[], datetime] = utcnow) -> list[Approval]:
    """The scheduled timeout job: expire overdue approvals (expired means
    denied) and finish their tasks."""
    orch = _orchestrator(session, settings, now)
    expired = orch.gate.expire_overdue()
    session.commit()
    for appr in expired:
        orch.resume(appr.id)
    return expired
