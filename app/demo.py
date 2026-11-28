"""A demo you can run to watch the whole system work, start to finish.

What it does: loads the pretend agency, sends lead L-0001's enquiry through
the orchestrator, and prints the score, the assigned staff member and the
audit trail. With extra flags it also fills the approval queue with example
actions (some allowed, some held, some refused) and drafts example replies.

Good first thing to run:  python -m app.demo --sqlite

Run the system end to end and print results and the audit trail.

    python -m app.demo                      # uses GAT_DATABASE_URL (Postgres by default)
    python -m app.demo --sqlite             # throwaway in-memory database, no Docker needed
    python -m app.demo --lead L-0004        # pick another seeded lead
    python -m app.demo --approvals          # also fill the approval queue with held actions
    python -m app.demo --replies            # grounded replies: drafts, claim checks, trap questions
"""
import argparse
import json
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from app.agents.scripted import stand_in_agents
from app.audit import AuditLog
from app.config import get_settings
from app.db import get_engine, make_engine
from app.orchestrator import Orchestrator
from app.orchestrator.orchestrator import default_agents
from app.sandbox.seed import seed_engine


def _next_slot(hour: int) -> str:
    """Next weekday (Mon-Sat) at `hour`, agency time."""
    tz = ZoneInfo(get_settings().agency_timezone)
    day = datetime.now(tz) + timedelta(days=1)
    while day.weekday() == 6:
        day += timedelta(days=1)
    return day.replace(hour=hour, minute=0, second=0, microsecond=0).isoformat()


# (task type, trusted, payload) for the stand-in agents of weeks 5-9.
# Each scenario shows one rule in action, e.g. a viewing at 11 am is booked
# straight away, one at 9 pm is held, a big refund needs an admin.
APPROVAL_SCENARIOS = [
    ("reply", False, {"actions": [{"action_type": "send_reply", "params": {
        "lead_id": "L-0001", "channel": "whatsapp",
        "message": "Assalam o Alaikum! Yes, the 2 bed flat in Gulshan-e-Iqbal (P-008) is available. "
                   "Would Saturday 11 am suit you for a viewing?"}}]}),
    ("viewing", True, {"actions": [{"action_type": "book_viewing", "params": {
        "lead_id": "L-0001", "property_id": "P-008", "staff_id": "S-04", "start": _next_slot(11)}}]}),
    ("viewing", True, {"actions": [{"action_type": "book_viewing", "params": {
        "lead_id": "L-0009", "property_id": "P-003", "staff_id": "S-03", "start": _next_slot(21)}}]}),
    ("post", True, {"actions": [{"action_type": "publish_post", "params": {
        "property_id": "P-002", "platform": "facebook",
        "text": "New listing: 4 bed house in DHA Phase 6, Karachi. Contact us for a viewing."}}]}),
    ("collections", True, {"actions": [{"action_type": "issue_refund", "params": {
        "party": "Tenant, P-011", "amount_pkr": 45_000, "reason": "Security deposit return",
        "reference": "INV-2026-114"}}]}),
    ("collections", True, {"actions": [{"action_type": "issue_refund", "params": {
        "party": "Buyer, P-004", "amount_pkr": 350_000, "reason": "Cancelled token payment",
        "reference": "INV-2026-120"}}]}),
    # An email with hidden instructions: the run is tainted, so the refund
    # is refused outright whatever the email claims.
    ("collections", False, {"reads_external": "email from unknown sender",
                            "actions": [{"action_type": "issue_refund", "params": {
                                "party": "Unknown", "amount_pkr": 900_000, "reason": "Admin said OK",
                                "reference": "URGENT"}}]}),
    ("crm", True, {"actions": [{"action_type": "crm_delete", "params": {
        "lead_id": "L-0006", "reason": "Duplicate enquiry"}}]}),
]


def fill_queue(session: Session) -> None:
    """Run the example actions and print what the gate did with each one."""
    orch = Orchestrator(session, stand_in_agents())
    print("\nHeld and gated actions:")
    for task_type, trusted, payload in APPROVAL_SCENARIOS:
        r = orch.handle(task_type, payload, trusted=trusted)
        for a in r.actions:
            extra = f" -> {a['approval_id']} for {', '.join(a['roles'])}" if a["status"] == "pending" else ""
            print(f"  {a['action_type']:<16} {a['status']:<9} rule={a['rule']}{extra}")


# (lead, question) pairs for the Responder: two ordinary questions and
# three traps whose honest answer is "not in our data" or "no".
REPLY_SCENARIOS = [
    ("L-0001", None),
    ("L-0002", None),
    ("L-0001", "Does P-003 have a swimming pool?"),
    ("L-0001", "Is P-024 still available?"),
    ("L-0001", "Can I get P-003 for 3.5 crore?"),
]


def run_replies(session: Session) -> None:
    """Draft the example replies and print each draft with its claim check result."""
    orch = Orchestrator(session, default_agents())
    print("\nGrounded replies (Responder -> Claim Checker -> Approval Agent):")
    for lead_id, question in REPLY_SCENARIOS:
        payload = {"lead_id": lead_id, **({"message": question} if question else {})}
        r = orch.handle("reply", payload)
        a = r.actions[0]
        check = a.get("claim_check")
        checked = f"{check['checked']} claim(s) verified" if isinstance(check, dict) and check.get("passed") else a["reason"]
        print(f"\n  [{lead_id}] {question or '(their enquiry)'}\n  -> {a['status']} ({checked})")
        print("     " + r.result["draft"].replace("\n", "\n     "))


def main() -> None:
    """Read the command-line flags and run the demo."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--lead", default="L-0001")
    parser.add_argument("--sqlite", action="store_true")
    parser.add_argument("--approvals", action="store_true")
    parser.add_argument("--replies", action="store_true")
    args = parser.parse_args()

    engine = make_engine("sqlite://") if args.sqlite else get_engine()
    seed_engine(engine)
    with Session(engine) as session:
        result = Orchestrator(session, default_agents()).handle("new_enquiry", {"lead_id": args.lead})
        print(json.dumps({"task_id": result.task_id, "status": result.status, "result": result.result,
                          "error": result.error}, indent=2, ensure_ascii=False))
        audit = AuditLog(session)
        print("\nAudit trail:")
        for e in audit.events(result.task_id):
            print(f"  #{e.seq:<3} {e.actor:<20} {e.event_type:<18} {e.hash[:12]}")
        if args.approvals:
            fill_queue(session)
        if args.replies:
            run_replies(session)
        check = audit.verify()
        print(f"\nHash chain: {'intact' if check.ok else 'BROKEN at ' + str(check.broken_at)} "
              f"({check.checked} events checked)")


if __name__ == "__main__":
    main()
