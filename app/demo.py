"""Run one synthetic enquiry end to end and print the result and its audit trail.

    python -m app.demo                      # uses GAT_DATABASE_URL (Postgres by default)
    python -m app.demo --sqlite             # throwaway in-memory database, no Docker needed
    python -m app.demo --lead L-0004        # pick another seeded lead
"""
import argparse
import json

from sqlalchemy.orm import Session

from app.audit import AuditLog
from app.db import get_engine, make_engine
from app.orchestrator import Orchestrator
from app.orchestrator.orchestrator import default_agents
from app.sandbox.seed import seed_engine


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--lead", default="L-0001")
    parser.add_argument("--sqlite", action="store_true")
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
        check = audit.verify()
        print(f"\nHash chain: {'intact' if check.ok else 'BROKEN at ' + str(check.broken_at)} "
              f"({check.checked} events checked)")


if __name__ == "__main__":
    main()
