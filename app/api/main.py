"""The web API: how the outside world talks to the system.

What it does: turns web requests into tasks for the orchestrator. For
example, when a website contact form sends "I want a flat in Clifton",
POST /enquiries creates a "new_enquiry" task, the Lead Qualification agent
scores it, and the result comes back as JSON. Open http://localhost:8000/docs
while the app runs to try every endpoint in the browser.

(Comments in this file use # instead of docstrings on purpose: FastAPI
would show docstrings on the /docs page, and this change only adds notes.)

HTTP API.

    POST /enquiries            submit a new enquiry (or a seeded lead_id) and run it
    POST /replies              draft a grounded reply to a lead; claim-checked, then held for approval
    POST /viewings             ask for viewing slots, or a booking at a given time (Appointment agent)
    POST /calls                play a phone call as text (Voice agent): discloses AI, hands over
    GET  /knowledge/search     FAQ and policy retrieval (q=...)
    GET  /tasks/{task_id}      task status, result and its audit trail
    GET  /leads/{lead_id}      a lead with its score and assignment
    GET  /audit                recent audit events
    GET  /audit/verify         recompute the hash chain
    /queue, /approvals ...     approval queue page and API (app/api/queue.py)
"""
import asyncio
import contextlib
from contextlib import asynccontextmanager
from typing import Any

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.queue import router as queue_router
from app.approval.sweeper import run_forever
from app.audit import AuditLog
from app.config import get_settings
from app.db import get_engine, get_session, init_db
from app.models import AuditEvent, Lead, Task
from app.orchestrator import Orchestrator
from app.orchestrator.orchestrator import default_agents
from app.retrieval import KnowledgeBase, build_embedder


# Runs when the web app starts and stops: prepare the database, and start
# (then later stop) the background job that expires old approvals.
@asynccontextmanager
async def lifespan(_: FastAPI):
    engine = get_engine()
    init_db(engine)
    settings = get_settings()
    sweeper = asyncio.create_task(run_forever(engine, settings)) if settings.approval_sweeper_enabled else None
    yield
    if sweeper is not None:
        sweeper.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await sweeper


# The web app itself, plus the approval queue pages from queue.py.
app = FastAPI(title="Governed AI Teams", version="0.4.0", lifespan=lifespan)
app.include_router(queue_router)


# The JSON a new enquiry must look like: either an existing lead_id, or a
# message (with optional contact details).
class EnquiryIn(BaseModel):
    lead_id: str | None = None
    name: str | None = None
    phone: str | None = None
    email: str | None = None
    channel: str = "web_form"
    message: str | None = None

    @model_validator(mode="after")
    def need_lead_or_message(self):
        if not self.lead_id and not (self.message and self.message.strip()):
            raise ValueError("give either lead_id or message")
        return self


# The JSON for asking the Responder to draft a reply to a lead's question.
class ReplyIn(BaseModel):
    lead_id: str | None = None
    message: str | None = None  # the customer's question; defaults to the lead's enquiry
    name: str | None = None
    phone: str | None = None
    channel: str | None = None

    @model_validator(mode="after")
    def need_lead_or_message(self):
        if not self.lead_id and not (self.message and self.message.strip()):
            raise ValueError("give either lead_id or message")
        return self


# A customer asking to view a listing. With "start" it asks for that time;
# without it, the agent offers free slots.
class ViewingIn(BaseModel):
    lead_id: str
    property_id: str
    start: str | None = None  # ISO date-time, e.g. 2026-12-02T11:00:00+05:00
    channel: str | None = None
    message: str | None = None  # anything the customer wrote; treated as untrusted


# A phone call, as text: each item of "turns" is one thing the caller said.
class CallIn(BaseModel):
    lead_id: str | None = None
    phone: str | None = None
    name: str | None = None
    turns: list[str]

    @model_validator(mode="after")
    def need_turns(self):
        if not any(t.strip() for t in self.turns):
            raise ValueError("a call needs at least one caller turn")
        return self


def _event(e: AuditEvent) -> dict[str, Any]:
    """One audit log line as plain JSON data."""
    return {"seq": e.seq, "created_at": e.created_at.isoformat(), "task_id": e.task_id, "actor": e.actor,
            "event_type": e.event_type, "payload": e.payload, "prev_hash": e.prev_hash, "hash": e.hash}


# A quick "are you alive?" check.
@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


# A new enquiry: score it and route it to a staff member.
@app.post("/enquiries")
def submit_enquiry(body: EnquiryIn, session: Session = Depends(get_session)) -> dict[str, Any]:
    # Public input: always an untrusted run.
    result = Orchestrator(session, default_agents()).handle("new_enquiry", body.model_dump(exclude_none=True))
    return {"task_id": result.task_id, "status": result.status, "agent": result.agent,
            "result": result.result, "error": result.error}


# Draft a reply to a customer. The draft is fact-checked, then waits in the approval queue.
@app.post("/replies")
def draft_reply(body: ReplyIn, session: Session = Depends(get_session)) -> dict[str, Any]:
    # The customer's words are public input: always an untrusted run.
    result = Orchestrator(session, default_agents()).handle("reply", body.model_dump(exclude_none=True))
    return {"task_id": result.task_id, "status": result.status, "agent": result.agent,
            "result": result.result, "error": result.error}


# Staff-only jobs (stale-lead review, payment reminders, refunds, posts) are
# not on the public API: they run from the scheduler or a staff member's
# command line (python -m app.jobs ...), inside the agency.

@app.post("/viewings")
def request_viewing(body: ViewingIn, session: Session = Depends(get_session)) -> dict[str, Any]:
    # From the public: always an untrusted run, so even an in-hours booking
    # waits for a senior member of staff.
    payload = {"job": "book" if body.start else "offer", **body.model_dump(exclude_none=True)}
    result = Orchestrator(session, default_agents()).handle("viewing", payload)
    return {"task_id": result.task_id, "status": result.status, "agent": result.agent,
            "result": result.result, "error": result.error}


@app.post("/calls")
def phone_call(body: CallIn, session: Session = Depends(get_session)) -> dict[str, Any]:
    # A caller is always outside the agency: an untrusted run.
    result = Orchestrator(session, default_agents()).handle("call", body.model_dump(exclude_none=True))
    return {"task_id": result.task_id, "status": result.status, "agent": result.agent,
            "result": result.result, "error": result.error}


# Search the FAQ and policies, e.g. /knowledge/search?q=commission
@app.get("/knowledge/search")
def knowledge_search(q: str, k: int = 3, session: Session = Depends(get_session)) -> dict[str, Any]:
    settings = get_settings()
    kb = KnowledgeBase(session, build_embedder(settings))
    hits = kb.search(q, k=min(max(k, 1), 10), min_score=settings.retrieval_min_score)
    return {"backend": kb.backend, "results": [
        {"id": h.id, "kind": h.kind, "title": h.title, "text": h.text, "score": round(h.score, 4)} for h in hits]}


# One task, with its result and every audit log line about it.
@app.get("/tasks/{task_id}")
def get_task(task_id: str, session: Session = Depends(get_session)) -> dict[str, Any]:
    task = session.get(Task, task_id)
    if task is None:
        raise HTTPException(404, "task not found")
    return {"id": task.id, "type": task.type, "status": task.status, "agent": task.agent,
            "untrusted": task.untrusted, "result": task.result, "error": task.error,
            "audit": [_event(e) for e in AuditLog(session).events(task_id)]}


# One lead, with its score, hot/warm/cold label and assigned staff member.
@app.get("/leads/{lead_id}")
def get_lead(lead_id: str, session: Session = Depends(get_session)) -> dict[str, Any]:
    lead = session.get(Lead, lead_id)
    if lead is None:
        raise HTTPException(404, "lead not found")
    return {"id": lead.id, "name": lead.name, "channel": lead.channel, "message": lead.message,
            "status": lead.status, "score": lead.score, "tier": lead.tier,
            "assigned_agent_id": lead.assigned_agent_id, "qualification": lead.qualification}


# The latest audit log lines, newest first.
@app.get("/audit")
def list_audit(limit: int = 100, session: Session = Depends(get_session)) -> list[dict[str, Any]]:
    rows = session.execute(select(AuditEvent).order_by(AuditEvent.seq.desc()).limit(min(limit, 1000))).scalars()
    return [_event(e) for e in rows]


# Check the whole audit chain for tampering.
@app.get("/audit/verify")
def verify_audit(session: Session = Depends(get_session)) -> dict[str, Any]:
    check = AuditLog(session).verify()
    return {"ok": check.ok, "checked": check.checked, "broken_at": check.broken_at, "reason": check.reason}
