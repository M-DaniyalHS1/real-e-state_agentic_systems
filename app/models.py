"""The database tables: what the system remembers.

What it does: each class below is one table. Think of each as a sheet in the
agency's filing cabinet:

  StaffAgent      the agency's human staff (agents, managers, accountant)
  Property        houses, flats, plots and shops for sale or rent
  Lead            a person who enquired, e.g. "I want a 3-bed in DHA"
  Task            one job for the AI team, such as "qualify lead L-0001"
  AuditEvent      the tamper-proof diary of every step the system took
  Approval        an action waiting for a human "yes" or "no"
  ExecutedAction  what was actually done (message sent, viewing booked...)
  StaffLogin      passwords for the approval queue web page
  KnowledgeChunk  one FAQ answer or policy paragraph

Why: every other file reads and writes these tables, so their shape is
defined once, here.

"StaffAgent" is a human property agent at the agency, to keep it apart from
the AI sub-agents in app/agents.
"""
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import JSON, BigInteger, Boolean, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


def utcnow() -> datetime:
    """The current time in UTC (world time, not Pakistan time)."""
    # Stored as naive UTC so the value round-trips identically on Postgres
    # and SQLite, which keeps audit hashes reproducible.
    return datetime.now(timezone.utc).replace(tzinfo=None)


class StaffAgent(Base):
    """A human member of staff, e.g. a property agent who covers DHA Karachi."""

    __tablename__ = "staff_agents"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    role: Mapped[str] = mapped_column(String(32))  # admin, sales_manager, property_agent, accountant
    city: Mapped[str] = mapped_column(String(64))
    areas: Mapped[list[str]] = mapped_column(JSON, default=list)
    phone: Mapped[str] = mapped_column(String(32))


class Property(Base):
    """One listing, e.g. a 10 marla house for sale in Bahria Town Lahore."""

    __tablename__ = "properties"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    title: Mapped[str] = mapped_column(String(200))
    listing_type: Mapped[str] = mapped_column(String(8))  # sale | rent
    property_type: Mapped[str] = mapped_column(String(32))  # house, apartment, plot, commercial
    city: Mapped[str] = mapped_column(String(64))
    area: Mapped[str] = mapped_column(String(120))
    size_marla: Mapped[float | None] = mapped_column(nullable=True)
    size_sqft: Mapped[int | None] = mapped_column(Integer, nullable=True)
    bedrooms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    price_pkr: Mapped[int] = mapped_column(BigInteger)  # sale price, or monthly rent
    status: Mapped[str] = mapped_column(String(16), default="available")
    # Amenities the listing actually has. The Claim Checker treats any
    # amenity a reply claims that is not in this list as invented.
    features: Mapped[list[str] | None] = mapped_column(JSON, nullable=True, default=list)
    agent_id: Mapped[str | None] = mapped_column(ForeignKey("staff_agents.id"), nullable=True)


class Lead(Base):
    """A possible customer and the message they sent us."""

    __tablename__ = "leads"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    phone: Mapped[str | None] = mapped_column(String(32), nullable=True)
    email: Mapped[str | None] = mapped_column(String(200), nullable=True)
    channel: Mapped[str] = mapped_column(String(32), default="web_form")
    message: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    # Filled in by the Lead Qualification agent.
    status: Mapped[str] = mapped_column(String(16), default="new")  # new | qualified
    score: Mapped[int | None] = mapped_column(Integer, nullable=True)
    tier: Mapped[str | None] = mapped_column(String(8), nullable=True)  # hot | warm | cold
    qualification: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    assigned_agent_id: Mapped[str | None] = mapped_column(ForeignKey("staff_agents.id"), nullable=True)


class Task(Base):
    """One job given to the AI team, and how it went (status, result, error)."""

    __tablename__ = "tasks"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    type: Mapped[str] = mapped_column(String(32))
    payload: Mapped[dict[str, Any]] = mapped_column(JSON)
    # received | running | awaiting_approval | completed | failed
    status: Mapped[str] = mapped_column(String(20), default="received")
    agent: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # True unless the task came from inside the agency (staff or scheduler).
    # Untrusted runs face stricter approval rules.
    untrusted: Mapped[bool] = mapped_column(Boolean, default=True)
    result: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class AuditEvent(Base):
    """Append-only, hash-chained record of every step.

    hash = sha256(prev_hash + canonical JSON of this row's fields). Changing,
    removing or reordering any row breaks every hash after it.

    In plain words: each row carries a "fingerprint" made from its own
    contents plus the previous row's fingerprint, like links in a chain.
    Edit one old row and its fingerprint no longer matches, so the tampering
    shows up straight away.
    """

    __tablename__ = "audit_events"

    seq: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    created_at: Mapped[datetime] = mapped_column(DateTime)
    task_id: Mapped[str | None] = mapped_column(String(40), nullable=True, index=True)
    actor: Mapped[str] = mapped_column(String(64))  # orchestrator, lead_qualification, model_client, api ...
    event_type: Mapped[str] = mapped_column(String(64))
    payload: Mapped[dict[str, Any]] = mapped_column(JSON)
    prev_hash: Mapped[str] = mapped_column(String(64))
    hash: Mapped[str] = mapped_column(String(64), unique=True)


class Approval(Base):
    """One proposed action that a human must decide on.

    The action is stored with `action_hash`, an HMAC over its canonical form
    (type, agent, task, params). The decision is bound to that hash, usable
    once (status approved -> consumed) and expires.

    In plain words: if a manager approves "send this WhatsApp reply to Ali",
    that approval works only for that exact message, only once, and only
    for a limited time. Change one word of the message and it no longer
    counts.
    """

    __tablename__ = "approvals"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    task_id: Mapped[str] = mapped_column(ForeignKey("tasks.id"), index=True)
    agent: Mapped[str] = mapped_column(String(64))
    action_type: Mapped[str] = mapped_column(String(64))
    params: Mapped[dict[str, Any]] = mapped_column(JSON)
    untrusted: Mapped[bool] = mapped_column(Boolean)
    action_hash: Mapped[str] = mapped_column(String(64))
    rule: Mapped[str] = mapped_column(String(64))  # the rule that held it
    reason: Mapped[str] = mapped_column(Text)
    required_roles: Mapped[list[str]] = mapped_column(JSON)
    # pending | approved | rejected | expired | consumed
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime)  # decide before this
    decided_by: Mapped[str | None] = mapped_column(ForeignKey("staff_agents.id"), nullable=True)
    decided_role: Mapped[str | None] = mapped_column(String(32), nullable=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    decision_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    use_by: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)  # set on approval
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class ExecutedAction(Base):
    """What the sandbox adapters actually did (messages sent, bookings made...)."""

    __tablename__ = "executed_actions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    task_id: Mapped[str] = mapped_column(ForeignKey("tasks.id"), index=True)
    # Unique: one approval can only ever produce one executed action.
    approval_id: Mapped[str | None] = mapped_column(ForeignKey("approvals.id"), nullable=True, unique=True)
    agent: Mapped[str] = mapped_column(String(64))
    action_type: Mapped[str] = mapped_column(String(64))
    adapter: Mapped[str] = mapped_column(String(32))  # messaging, calendar, crm, social, payments, voice
    params: Mapped[dict[str, Any]] = mapped_column(JSON)
    action_hash: Mapped[str] = mapped_column(String(64))
    executed_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class StaffLogin(Base):
    """Password for the approval queue web page (PBKDF2-SHA256)."""

    __tablename__ = "staff_logins"

    staff_id: Mapped[str] = mapped_column(ForeignKey("staff_agents.id"), primary_key=True)
    password_hash: Mapped[str] = mapped_column(String(200))
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class KnowledgeChunk(Base):
    """One FAQ answer or policy paragraph of the agency's knowledge base.

    `embedding` is portable JSON so retrieval works on SQLite in tests. On
    Postgres with pgvector, init_db adds an `embedding_vec vector(N)` column
    with an HNSW index and retrieval runs in the database instead.
    """

    __tablename__ = "knowledge_chunks"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    kind: Mapped[str] = mapped_column(String(16))  # faq | policy
    title: Mapped[str] = mapped_column(String(200))
    text: Mapped[str] = mapped_column(Text)
    embedder: Mapped[str | None] = mapped_column(String(64), nullable=True)  # which model embedded it
    embedding: Mapped[list[float] | None] = mapped_column(JSON, nullable=True)
