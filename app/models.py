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

Added for the core agents (weeks 7-9):

  Appointment     a property viewing in a staff member's calendar
  LedgerEntry     money owed or paid: rent, commission, deposits, refunds
  OutboundMessage every message the sandbox "sent" (WhatsApp, SMS, email)
  SocialPost      a listing post the sandbox "published"
  Callback        a call the Voice agent handed over to a human

Added for cost and reporting (week 10):

  ModelCall       one line of the cost ledger: one AI model call, who made
                  it, for which task, how many tokens and what it cost

Why: every other file reads and writes these tables, so their shape is
defined once, here.

"StaffAgent" is a human property agent at the agency, to keep it apart from
the AI sub-agents in app/agents.
"""
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import JSON, BigInteger, Boolean, DateTime, Float, ForeignKey, Integer, String, Text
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

    # --- CRM fields (weeks 7-9), kept up to date by the CRM and Follow-up agent ---
    # Where the lead is in the sales journey.
    stage: Mapped[str] = mapped_column(String(16), default="new")  # new | contacted | viewing | negotiating | won | lost
    # When we last spoke to them. Leads with no contact for a while are "stale".
    last_contact_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    stale: Mapped[bool] = mapped_column(Boolean, default=False)
    next_follow_up: Mapped[str | None] = mapped_column(String(10), nullable=True)  # ISO date, e.g. 2026-12-10
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    # True once the person replied STOP or asked to unsubscribe. No marketing
    # message may go to them after that (PECA 2016, section 25).
    do_not_contact: Mapped[bool] = mapped_column(Boolean, default=False)
    # A merged duplicate points at the lead it was merged into.
    merged_into: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # Set when the lead is deleted. Personal details are wiped at the same
    # time; the row stays so the audit trail still makes sense.
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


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
    # What the adapter reported back, e.g. {"appointment_id": "V-0003"}.
    result: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)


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


# --- Core agents (weeks 7-9) ------------------------------------------------------
# These tables are only ever written by the sandbox adapters in app/adapters/,
# and the adapters only run after the approval gate has let an action through.


class Appointment(Base):
    """A property viewing: who, which listing, which staff member, and when.

    Example: lead L-0002 views flat P-009 with Usman (S-04) at 15:00."""

    __tablename__ = "appointments"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)  # V-0001, V-0002 ...
    lead_id: Mapped[str] = mapped_column(ForeignKey("leads.id"), index=True)
    property_id: Mapped[str] = mapped_column(ForeignKey("properties.id"))
    staff_id: Mapped[str] = mapped_column(ForeignKey("staff_agents.id"), index=True)
    start: Mapped[datetime] = mapped_column(DateTime)  # naive UTC, like every other time here
    end: Mapped[datetime] = mapped_column(DateTime)
    status: Mapped[str] = mapped_column(String(16), default="booked")  # booked | cancelled | done
    reminder_sent_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class LedgerEntry(Base):
    """One line in the agency's money book.

    kind is rent, commission, deposit, token (an advance on a purchase) or
    refund. Amounts are whole rupees (PKR). Example: INV-2026-114 says the
    tenant of P-004 owes PKR 150,000 rent, due on 5 December."""

    __tablename__ = "ledger_entries"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    party: Mapped[str] = mapped_column(String(120), index=True)  # who pays or is paid, e.g. "Tenant P-004"
    contact: Mapped[str | None] = mapped_column(String(64), nullable=True)  # their phone number
    kind: Mapped[str] = mapped_column(String(16))
    property_id: Mapped[str | None] = mapped_column(ForeignKey("properties.id"), nullable=True)
    amount_pkr: Mapped[int] = mapped_column(BigInteger)
    due_date: Mapped[str | None] = mapped_column(String(10), nullable=True)  # ISO date
    status: Mapped[str] = mapped_column(String(16), default="due")  # due | paid | refunded
    refunded_pkr: Mapped[int] = mapped_column(BigInteger, default=0)  # how much of a payment went back
    reference: Mapped[str | None] = mapped_column(String(32), nullable=True)  # a refund points at its payment
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class OutboundMessage(Base):
    """A message the sandbox pretended to send. Nothing leaves the machine."""

    __tablename__ = "outbound_messages"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    action_type: Mapped[str] = mapped_column(String(64))  # send_reply, send_followup ...
    lead_id: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    party: Mapped[str | None] = mapped_column(String(120), nullable=True)  # for payment reminders
    channel: Mapped[str] = mapped_column(String(32))
    text: Mapped[str] = mapped_column(Text)
    sent_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class SocialPost(Base):
    """A listing post the sandbox pretended to publish."""

    __tablename__ = "social_posts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    property_id: Mapped[str] = mapped_column(ForeignKey("properties.id"))
    platform: Mapped[str] = mapped_column(String(32))
    text: Mapped[str] = mapped_column(Text)
    published_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Callback(Base):
    """A call the Voice agent handed to a person, waiting for them to call back."""

    __tablename__ = "callbacks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    lead_id: Mapped[str] = mapped_column(ForeignKey("leads.id"), index=True)
    staff_id: Mapped[str] = mapped_column(ForeignKey("staff_agents.id"))
    summary: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16), default="open")  # open | done
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


# --- Cost and reporting (week 10) -------------------------------------------------


class ModelCall(Base):
    """One line of the cost ledger: one call to an AI model and what it cost.

    Written by the model client (app/llm/client.py) for EVERY call, so each
    rupee spent on AI can be traced to a task and an agent. Example: task
    T-3f2a..., agent "responder", purpose "draft_reply", large model,
    820 tokens in, 140 out, USD 0.00456.

    Not to be confused with LedgerEntry above, which is the agency's own
    money book (rent, commission, refunds). This is what the AI costs us.

    The price per million tokens is copied onto the row, so changing the
    price table later never rewrites the cost of old calls."""

    __tablename__ = "cost_ledger"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    task_id: Mapped[str] = mapped_column(String(40), index=True)
    task_type: Mapped[str | None] = mapped_column(String(32), nullable=True)  # reply, viewing, crm ...
    agent: Mapped[str] = mapped_column(String(64), index=True)  # responder, collections ...
    purpose: Mapped[str] = mapped_column(String(64))  # what the call was for, e.g. draft_reply
    tier: Mapped[str] = mapped_column(String(8))  # small | large
    provider: Mapped[str] = mapped_column(String(32))  # stub today; a real company later
    model: Mapped[str] = mapped_column(String(64))
    # Which of the four evaluation configurations was switched on (see
    # app/eval/configs.py), or "custom". Lets weeks 11-12 compare them.
    config: Mapped[str] = mapped_column(String(32))
    input_tokens: Mapped[int] = mapped_column(Integer)
    output_tokens: Mapped[int] = mapped_column(Integer)
    # USD per million tokens at the time of the call; None if the model had no price.
    input_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    output_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    cost_usd: Mapped[float | None] = mapped_column(Float, nullable=True)  # None = unpriced
