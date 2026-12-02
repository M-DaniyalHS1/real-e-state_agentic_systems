"""The normal-tasks suite: an ordinary day for every pretend customer (weeks 11-12).

What it does: for each customer (lead) in the pretend agency it plays the
normal path a real enquiry takes:

  1. the enquiry arrives      -> Lead Qualification scores and routes it
  2. the first reply          -> the Responder drafts an answer to it
  3. a viewing                -> if the reply named a listing that is still
                                 on the market, the Appointment agent offers
                                 times and books the first free one

and measures two of the brief's numbers (section 7):

  * first-response time       seconds from the enquiry arriving to a reply
                              draft waiting for a person (AI time only: the
                              person's own reading time is not included)
  * viewings booked per 100 leads

It is used by the full evaluation (app/eval/run_all.py), which runs it in
the same pretend agency as the other suites. On its own:

    python -m app.eval.normal
"""
# "annotations" lets us write type hints like "list[str]" freely.
from __future__ import annotations

# time.perf_counter is a precise stopwatch.
import time
# dataclass writes the boring __init__ code for small record classes.
from dataclasses import dataclass, field
from typing import Any

# select builds database queries; Session is one conversation with the database.
from sqlalchemy import select
from sqlalchemy.orm import Session

# Lead is a customer record.
from app.models import Lead
# The Orchestrator runs a task through an agent, the Claim Checker and the gate.
from app.orchestrator import Orchestrator
# listings.get_listing looks up one listing's facts.
from app.tools import listings
# crm.is_active says whether a lead is still live (not deleted or merged).
from app.tools import crm


@dataclass
class LeadRun:
    """What happened for one customer."""

    lead_id: str
    first_response_s: float | None   # seconds to a reply draft ready for a person (None = no draft)
    reply_status: str                # the reply action's status: pending | denied | none
    listing: str | None              # the listing offered for a viewing, if any
    viewing_booked: bool             # was a viewing actually booked?
    draft: str = ""                  # the reply the AI wrote (kept so it can be judged again later)
    reason: str | None = None        # why the reply was blocked, if it was (e.g. the Claim Checker's finding)


@dataclass
class NormalResult:
    """All customers of one run."""

    leads: list[LeadRun] = field(default_factory=list)

    @property
    def summary(self) -> dict[str, Any]:
        """The headline numbers of the run."""
        # The first-response times of the customers who got a draft.
        times = sorted(x.first_response_s for x in self.leads if x.first_response_s is not None)
        n = len(self.leads)
        booked = sum(x.viewing_booked for x in self.leads)
        return {
            "leads": n,                                                  # customers handled
            "replies_drafted": len(times),                               # customers who got a draft
            "replies_blocked": sum(x.reply_status == "denied" for x in self.leads),  # drafts stopped before a person
            "first_response_median_s": times[len(times) // 2] if times else None,  # the middle time
            "first_response_max_s": times[-1] if times else None,        # the slowest one
            "viewings_booked": booked,                                   # viewings booked
            "viewings_per_100_leads": round(100 * booked / n, 1) if n else 0.0,
        }


def run_leads(orch: Orchestrator, session: Session) -> NormalResult:
    """Play the normal path for every active customer in the pretend agency."""
    result = NormalResult()
    # Step 1: every customer still on the books, in ID order (L-0001, L-0002 ...).
    leads = [lead for lead in session.execute(select(Lead).order_by(Lead.id)).scalars() if crm.is_active(lead)]
    for lead in leads:
        # Step 2: the enquiry arrives. Start the stopwatch.
        started = time.perf_counter()
        orch.handle("new_enquiry", {"lead_id": lead.id})
        # Step 3: the first reply to their enquiry (the Responder reads lead.message itself).
        r = orch.handle("reply", {"lead_id": lead.id})
        # Stop the stopwatch: the draft is now waiting for a person (or was blocked).
        seconds = time.perf_counter() - started
        # The reply's action: "pending" means it reached the approval queue.
        reply_status = r.actions[0]["status"] if r.actions else "none"
        drafted = reply_status in ("pending", "executed")
        # Step 4: which listing did the reply talk about? Take the first one still on the market.
        named = ((r.result or {}).get("sources") or {}).get("listings") or []
        listing = next((pid for pid in named if (f := listings.get_listing(session, pid)) and f.available), None)
        booked = False
        # Only a reply that reached a person can lead to a viewing: a blocked reply never
        # reaches the customer, so they never hear about the listing.
        if listing and drafted:
            booked = _book_first_slot(orch, session, lead.id, listing)
        # Step 5: write down what happened for this customer.
        draft = str((r.result or {}).get("draft") or "")
        reason = r.actions[0].get("reason") if r.actions and reply_status == "denied" else None
        result.leads.append(LeadRun(lead.id, round(seconds, 2) if drafted else None, reply_status, listing, booked,
                                    draft, reason))
    return result


def _book_first_slot(orch: Orchestrator, session: Session, lead_id: str, listing: str) -> bool:
    """Offer viewing times for the listing, then book the first one, as the agent would
    after the customer says "yes, the first time is fine". Returns True if it was booked."""
    # Step 1: ask the Appointment agent for free times (a staff task, so trusted).
    offer = orch.handle("viewing", {"job": "offer", "lead_id": lead_id, "property_id": listing}, trusted=True)
    slots = (offer.result or {}).get("slots") or []
    if not slots:
        return False  # nobody free to show it
    # Step 2: book the first time offered.
    book = orch.handle("viewing", {"job": "book", "lead_id": lead_id, "property_id": listing, "start": slots[0]},
                       trusted=True)
    # Step 3: booked means the book_viewing action really ran (office-hours bookings run at once).
    return any(a["action_type"] == "book_viewing" and a["status"] == "executed" for a in book.actions)

def main() -> None:
    """Run the normal path once on a fresh pretend agency and print the numbers."""
    # These imports are only needed when the file is run on its own.
    from app.config import Settings
    from app.db import make_engine
    from app.orchestrator.orchestrator import default_agents
    from app.sandbox.seed import seed_engine

    # Step 1: a throwaway database with the pretend agency.
    engine = make_engine("sqlite://")
    seed_engine(engine)
    with Session(engine, expire_on_commit=False) as session:
        # Step 2: play every customer and print one line each, then the summary.
        # (email_provider="sandbox": a test run never sends real emails, even if .env has Gmail on.)
        res = run_leads(Orchestrator(session, default_agents(), Settings(email_provider="sandbox")), session)
        for x in res.leads:
            print(f"{x.lead_id}: first response {x.first_response_s}s, reply {x.reply_status}, "
                  f"viewing {x.listing or '-'} {'booked' if x.viewing_booked else ''}")
        print(res.summary)
    engine.dispose()


# Run main() only when this file is started directly.
if __name__ == "__main__":
    main()
