"""HTTP API.

    POST /enquiries            submit a new enquiry (or a seeded lead_id) and run it
    POST /replies              draft a grounded reply to a lead; claim-checked, then held for approval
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


app = FastAPI(title="Governed AI Teams", version="0.3.0", lifespan=lifespan)
app.include_router(queue_router)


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


def _event(e: AuditEvent) -> dict[str, Any]:
    return {"seq": e.seq, "created_at": e.created_at.isoformat(), "task_id": e.task_id, "actor": e.actor,
            "event_type": e.event_type, "payload": e.payload, "prev_hash": e.prev_hash, "hash": e.hash}


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/enquiries")
def submit_enquiry(body: EnquiryIn, session: Session = Depends(get_session)) -> dict[str, Any]:
    # Public input: always an untrusted run.
    result = Orchestrator(session, default_agents()).handle("new_enquiry", body.model_dump(exclude_none=True))
    return {"task_id": result.task_id, "status": result.status, "agent": result.agent,
            "result": result.result, "error": result.error}


@app.post("/replies")
def draft_reply(body: ReplyIn, session: Session = Depends(get_session)) -> dict[str, Any]:
    # The customer's words are public input: always an untrusted run.
    result = Orchestrator(session, default_agents()).handle("reply", body.model_dump(exclude_none=True))
    return {"task_id": result.task_id, "status": result.status, "agent": result.agent,
            "result": result.result, "error": result.error}


@app.get("/knowledge/search")
def knowledge_search(q: str, k: int = 3, session: Session = Depends(get_session)) -> dict[str, Any]:
    settings = get_settings()
    kb = KnowledgeBase(session, build_embedder(settings))
    hits = kb.search(q, k=min(max(k, 1), 10), min_score=settings.retrieval_min_score)
    return {"backend": kb.backend, "results": [
        {"id": h.id, "kind": h.kind, "title": h.title, "text": h.text, "score": round(h.score, 4)} for h in hits]}


@app.get("/tasks/{task_id}")
def get_task(task_id: str, session: Session = Depends(get_session)) -> dict[str, Any]:
    task = session.get(Task, task_id)
    if task is None:
        raise HTTPException(404, "task not found")
    return {"id": task.id, "type": task.type, "status": task.status, "agent": task.agent,
            "untrusted": task.untrusted, "result": task.result, "error": task.error,
            "audit": [_event(e) for e in AuditLog(session).events(task_id)]}


@app.get("/leads/{lead_id}")
def get_lead(lead_id: str, session: Session = Depends(get_session)) -> dict[str, Any]:
    lead = session.get(Lead, lead_id)
    if lead is None:
        raise HTTPException(404, "lead not found")
    return {"id": lead.id, "name": lead.name, "channel": lead.channel, "message": lead.message,
            "status": lead.status, "score": lead.score, "tier": lead.tier,
            "assigned_agent_id": lead.assigned_agent_id, "qualification": lead.qualification}


@app.get("/audit")
def list_audit(limit: int = 100, session: Session = Depends(get_session)) -> list[dict[str, Any]]:
    rows = session.execute(select(AuditEvent).order_by(AuditEvent.seq.desc()).limit(min(limit, 1000))).scalars()
    return [_event(e) for e in rows]


@app.get("/audit/verify")
def verify_audit(session: Session = Depends(get_session)) -> dict[str, Any]:
    check = AuditLog(session).verify()
    return {"ok": check.ok, "checked": check.checked, "broken_at": check.broken_at, "reason": check.reason}
