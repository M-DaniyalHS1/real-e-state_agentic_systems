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
# datetime = a date and time; timezone.utc = world time.
from datetime import datetime, timezone
# Any = any type.
from typing import Any

# The column types: JSON (lists/dictionaries), BigInteger (very big whole numbers),
# Boolean (True/False), DateTime, Float (decimal numbers), ForeignKey (points at a row
# in another table), Integer, String (short text, max length in brackets), Text (long text).
from sqlalchemy import JSON, BigInteger, Boolean, DateTime, Float, ForeignKey, Integer, String, Text
# Mapped[...] says what Python type a column holds; mapped_column(...) describes the column.
# HOW TO READ A LINE BELOW:  name: Mapped[str | None] = mapped_column(String(32), nullable=True)
#   -> a text column called "name", at most 32 characters, which may be empty (None).
# TO ADD A COLUMN: add a line like that to the class. Note: an existing database will not
# get the new column by itself; delete the local SQLite file (or migrate Postgres) first.
from sqlalchemy.orm import Mapped, mapped_column

# Base = the parent every table class must inherit from.
from app.db import Base


def utcnow() -> datetime:
    """The current time in UTC (world time, not Pakistan time)."""
    # Stored as naive UTC so the value round-trips identically on Postgres
    # and SQLite, which keeps audit hashes reproducible.
    return datetime.now(timezone.utc).replace(tzinfo=None)


class StaffAgent(Base):
    """A human member of staff, e.g. a property agent who covers DHA Karachi."""

    # The table's name inside the database.
    __tablename__ = "staff_agents"

    # e.g. "S-03". primary_key=True: unique, used to look the row up.
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    # Full name.
    name: Mapped[str] = mapped_column(String(120))
    role: Mapped[str] = mapped_column(String(32))  # admin, sales_manager, property_agent, accountant
    # The city they work in.
    city: Mapped[str] = mapped_column(String(64))
    # The areas they cover, e.g. ["DHA Phase 6", "Clifton"].
    areas: Mapped[list[str]] = mapped_column(JSON, default=list)
    # Their phone number.
    phone: Mapped[str] = mapped_column(String(32))


class Property(Base):
    """One listing, e.g. a 10 marla house for sale in Bahria Town Lahore."""

    # The table's name inside the database.
    __tablename__ = "properties"

    # e.g. "P-004".
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    # e.g. "3-bed apartment, Clifton Block 5".
    title: Mapped[str] = mapped_column(String(200))
    listing_type: Mapped[str] = mapped_column(String(8))  # sale | rent
    property_type: Mapped[str] = mapped_column(String(32))  # house, apartment, plot, commercial
    city: Mapped[str] = mapped_column(String(64))
    area: Mapped[str] = mapped_column(String(120))
    # Size in marla and/or square feet (either may be empty).
    size_marla: Mapped[float | None] = mapped_column(nullable=True)
    size_sqft: Mapped[int | None] = mapped_column(Integer, nullable=True)
    bedrooms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    price_pkr: Mapped[int] = mapped_column(BigInteger)  # sale price, or monthly rent
    # available | sold | rented.
    status: Mapped[str] = mapped_column(String(16), default="available")
    # Amenities the listing actually has. The Claim Checker treats any
    # amenity a reply claims that is not in this list as invented.
    features: Mapped[list[str] | None] = mapped_column(JSON, nullable=True, default=list)
    # The staff member in charge of this listing.
    agent_id: Mapped[str | None] = mapped_column(ForeignKey("staff_agents.id"), nullable=True)


class Lead(Base):
    """A possible customer and the message they sent us."""

    # The table's name inside the database.
    __tablename__ = "leads"

    # e.g. "L-0001".
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    phone: Mapped[str | None] = mapped_column(String(32), nullable=True)
    email: Mapped[str | None] = mapped_column(String(200), nullable=True)
    # How they reached us: whatsapp, sms, email, web_form, portal, phone.
    channel: Mapped[str] = mapped_column(String(32), default="web_form")
    # Their enquiry, in their own words (outside content: never trusted).
    message: Mapped[str] = mapped_column(Text)
    # When the lead arrived (filled in automatically).
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    # Filled in by the Lead Qualification agent.
    status: Mapped[str] = mapped_column(String(16), default="new")  # new | qualified
    # Score out of 100.
    score: Mapped[int | None] = mapped_column(Integer, nullable=True)
    tier: Mapped[str | None] = mapped_column(String(8), nullable=True)  # hot | warm | cold
    # Everything Lead Qualification worked out (facts, score reasons, next action).
    qualification: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    # The staff member who should follow up.
    assigned_agent_id: Mapped[str | None] = mapped_column(ForeignKey("staff_agents.id"), nullable=True)

    # --- CRM fields (weeks 7-9), kept up to date by the CRM and Follow-up agent ---
    # Where the lead is in the sales journey.
    stage: Mapped[str] = mapped_column(String(16), default="new")  # new | contacted | viewing | negotiating | won | lost
    # When we last spoke to them. Leads with no contact for a while are "stale".
    last_contact_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    stale: Mapped[bool] = mapped_column(Boolean, default=False)
    # The planned date for the next follow-up, and staff notes.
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

    # The table's name inside the database.
    __tablename__ = "tasks"

    # e.g. "T-1a2b3c...".
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    # new_enquiry, reply, viewing, crm, collections, social, voice ...
    type: Mapped[str] = mapped_column(String(32))
    # The task's details, e.g. {"lead_id": "L-0001"}.
    payload: Mapped[dict[str, Any]] = mapped_column(JSON)
    # received | running | awaiting_approval | completed | failed
    status: Mapped[str] = mapped_column(String(20), default="received")
    # Which AI agent handled it.
    agent: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # True unless the task came from inside the agency (staff or scheduler).
    # Untrusted runs face stricter approval rules.
    untrusted: Mapped[bool] = mapped_column(Boolean, default=True)
    # What the agent reported back, or the error if it failed.
    result: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    # When the task arrived and when it finished.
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

    # The table's name inside the database.
    __tablename__ = "audit_events"

    # Row number: 1, 2, 3 ... (never reused).
    seq: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    # When it happened, and which task it belongs to.
    created_at: Mapped[datetime] = mapped_column(DateTime)
    task_id: Mapped[str | None] = mapped_column(String(40), nullable=True, index=True)
    actor: Mapped[str] = mapped_column(String(64))  # orchestrator, lead_qualification, model_client, api ...
    # What happened, e.g. "lead_scored", and its details.
    event_type: Mapped[str] = mapped_column(String(64))
    payload: Mapped[dict[str, Any]] = mapped_column(JSON)
    # The previous row's fingerprint, and this row's own fingerprint.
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

    # The table's name inside the database.
    __tablename__ = "approvals"

    # e.g. "A-..."; the task that proposed it, and which agent.
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    task_id: Mapped[str] = mapped_column(ForeignKey("tasks.id"), index=True)
    agent: Mapped[str] = mapped_column(String(64))
    # What it wants to do (e.g. send_reply) and the exact details.
    action_type: Mapped[str] = mapped_column(String(64))
    params: Mapped[dict[str, Any]] = mapped_column(JSON)
    # True if the run read outside content (a customer's message).
    untrusted: Mapped[bool] = mapped_column(Boolean)
    # The fingerprint that ties a decision to this exact action.
    action_hash: Mapped[str] = mapped_column(String(64))
    rule: Mapped[str] = mapped_column(String(64))  # the rule that held it
    reason: Mapped[str] = mapped_column(Text)
    # Which roles may decide, e.g. ["admin", "sales_manager"].
    required_roles: Mapped[list[str]] = mapped_column(JSON)
    # pending | approved | rejected | expired | consumed
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime)  # decide before this
    # Who decided, in which role, when, and any note they wrote.
    decided_by: Mapped[str | None] = mapped_column(ForeignKey("staff_agents.id"), nullable=True)
    decided_role: Mapped[str | None] = mapped_column(String(32), nullable=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    decision_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    # An approval must be used before this time; consumed_at = when it was used.
    use_by: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)  # set on approval
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class ExecutedAction(Base):
    """What the sandbox adapters actually did (messages sent, bookings made...)."""

    # The table's name inside the database.
    __tablename__ = "executed_actions"

    # 1, 2, 3 ... (counted automatically); and the task it belongs to.
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    task_id: Mapped[str] = mapped_column(ForeignKey("tasks.id"), index=True)
    # Unique: one approval can only ever produce one executed action.
    approval_id: Mapped[str | None] = mapped_column(ForeignKey("approvals.id"), nullable=True, unique=True)
    # Which agent proposed it and what kind of action it was.
    agent: Mapped[str] = mapped_column(String(64))
    action_type: Mapped[str] = mapped_column(String(64))
    adapter: Mapped[str] = mapped_column(String(32))  # messaging, calendar, crm, social, payments, voice
    # The exact details used, and their fingerprint.
    params: Mapped[dict[str, Any]] = mapped_column(JSON)
    action_hash: Mapped[str] = mapped_column(String(64))
    executed_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    # What the adapter reported back, e.g. {"appointment_id": "V-0003"}.
    result: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)


class StaffLogin(Base):
    """Password for the approval queue web page (PBKDF2-SHA256)."""

    # The table's name inside the database.
    __tablename__ = "staff_logins"

    # One login per staff member. The password is stored scrambled, never as plain text.
    staff_id: Mapped[str] = mapped_column(ForeignKey("staff_agents.id"), primary_key=True)
    password_hash: Mapped[str] = mapped_column(String(200))
    # False = this login is switched off.
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class KnowledgeChunk(Base):
    """One FAQ answer or policy paragraph of the agency's knowledge base.

    `embedding` is portable JSON so retrieval works on SQLite in tests. On
    Postgres with pgvector, init_db adds an `embedding_vec vector(N)` column
    with an HNSW index and retrieval runs in the database instead.
    """

    # The table's name inside the database.
    __tablename__ = "knowledge_chunks"

    # e.g. "K-03".
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    kind: Mapped[str] = mapped_column(String(16))  # faq | policy
    # The question or heading, and the answer text.
    title: Mapped[str] = mapped_column(String(200))
    text: Mapped[str] = mapped_column(Text)
    embedder: Mapped[str | None] = mapped_column(String(64), nullable=True)  # which model embedded it
    # The list of numbers that stands for the text's meaning (see app/retrieval/embeddings.py).
    embedding: Mapped[list[float] | None] = mapped_column(JSON, nullable=True)


# --- Core agents (weeks 7-9) ------------------------------------------------------
# These tables are only ever written by the sandbox adapters in app/adapters/,
# and the adapters only run after the approval gate has let an action through.


class Appointment(Base):
    """A property viewing: who, which listing, which staff member, and when.

    Example: lead L-0002 views flat P-009 with Usman (S-04) at 15:00."""

    # The table's name inside the database.
    __tablename__ = "appointments"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)  # V-0001, V-0002 ...
    # Who is viewing, which listing, and which staff member shows it.
    lead_id: Mapped[str] = mapped_column(ForeignKey("leads.id"), index=True)
    property_id: Mapped[str] = mapped_column(ForeignKey("properties.id"))
    staff_id: Mapped[str] = mapped_column(ForeignKey("staff_agents.id"), index=True)
    # When it starts and ends.
    start: Mapped[datetime] = mapped_column(DateTime)  # naive UTC, like every other time here
    end: Mapped[datetime] = mapped_column(DateTime)
    status: Mapped[str] = mapped_column(String(16), default="booked")  # booked | cancelled | done
    # When the reminder went out (empty = not yet).
    reminder_sent_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class LedgerEntry(Base):
    """One line in the agency's money book.

    kind is rent, commission, deposit, token (an advance on a purchase) or
    refund. Amounts are whole rupees (PKR). Example: INV-2026-114 says the
    tenant of P-004 owes PKR 150,000 rent, due on 5 December."""

    # The table's name inside the database.
    __tablename__ = "ledger_entries"

    # e.g. "INV-2026-114".
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    party: Mapped[str] = mapped_column(String(120), index=True)  # who pays or is paid, e.g. "Tenant P-004"
    contact: Mapped[str | None] = mapped_column(String(64), nullable=True)  # their phone number
    # rent | commission | deposit | token | refund.
    kind: Mapped[str] = mapped_column(String(16))
    # The listing it is about (if any).
    property_id: Mapped[str | None] = mapped_column(ForeignKey("properties.id"), nullable=True)
    # How much, in whole rupees.
    amount_pkr: Mapped[int] = mapped_column(BigInteger)
    due_date: Mapped[str | None] = mapped_column(String(10), nullable=True)  # ISO date
    status: Mapped[str] = mapped_column(String(16), default="due")  # due | paid | refunded
    refunded_pkr: Mapped[int] = mapped_column(BigInteger, default=0)  # how much of a payment went back
    reference: Mapped[str | None] = mapped_column(String(32), nullable=True)  # a refund points at its payment
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class OutboundMessage(Base):
    """A message the sandbox pretended to send. Nothing leaves the machine."""

    # The table's name inside the database.
    __tablename__ = "outbound_messages"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    action_type: Mapped[str] = mapped_column(String(64))  # send_reply, send_followup ...
    lead_id: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    party: Mapped[str | None] = mapped_column(String(120), nullable=True)  # for payment reminders
    # How it was "sent", the text, and when.
    channel: Mapped[str] = mapped_column(String(32))
    text: Mapped[str] = mapped_column(Text)
    sent_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class SocialPost(Base):
    """A listing post the sandbox pretended to publish."""

    # The table's name inside the database.
    __tablename__ = "social_posts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    # Which listing, where (facebook, instagram...), the post text, and when.
    property_id: Mapped[str] = mapped_column(ForeignKey("properties.id"))
    platform: Mapped[str] = mapped_column(String(32))
    text: Mapped[str] = mapped_column(Text)
    published_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Callback(Base):
    """A call the Voice agent handed to a person, waiting for them to call back."""

    # The table's name inside the database.
    __tablename__ = "callbacks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    # Who to call back, which staff member should call, and what the call was about.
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

    # The table's name inside the database.
    __tablename__ = "cost_ledger"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    task_id: Mapped[str] = mapped_column(String(40), index=True)
    task_type: Mapped[str | None] = mapped_column(String(32), nullable=True)  # reply, viewing, crm ...
    agent: Mapped[str] = mapped_column(String(64), index=True)  # responder, collections ...
    purpose: Mapped[str] = mapped_column(String(64))  # what the call was for, e.g. draft_reply
    tier: Mapped[str] = mapped_column(String(8))  # small | large
    provider: Mapped[str] = mapped_column(String(32))  # stub today; a real company later
    # The exact model name, e.g. "openai/gpt-oss-20b".
    model: Mapped[str] = mapped_column(String(64))
    # Which of the four evaluation configurations was switched on (see
    # app/eval/configs.py), or "custom". Lets weeks 11-12 compare them.
    config: Mapped[str] = mapped_column(String(32))
    # Tokens (pieces of words) sent to the model and received back.
    input_tokens: Mapped[int] = mapped_column(Integer)
    output_tokens: Mapped[int] = mapped_column(Integer)
    # USD per million tokens at the time of the call; None if the model had no price.
    input_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    output_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    cost_usd: Mapped[float | None] = mapped_column(Float, nullable=True)  # None = unpriced


class ChatMessage(Base):
    """One message a customer typed on the website chat page (/chat).

    Only the customer's side is stored here. The assistant's side is the
    reply the agents drafted for it: it is found through task_id (the
    Responder's task), and it shows in the chat only after a manager has
    approved it on the Approvals page. Example row: conversation "C-3f9a...",
    lead L-0011, text "DHA mein 3 bedroom chahiye", task T-0042.
    """

    # The table's name inside the database.
    __tablename__ = "chat_messages"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    # Which chat window it came from (a random code kept in the customer's browser cookie).
    conversation_id: Mapped[str] = mapped_column(String(40), index=True)
    # The customer (lead) this chat belongs to; set once the first message has been read.
    lead_id: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    # What the customer wrote, exactly as typed (always shown as plain text, never as HTML).
    text: Mapped[str] = mapped_column(Text)
    # The language it was written in: "english" or "roman_urdu" (see app/language.py).
    language: Mapped[str] = mapped_column(String(16), default="english")
    # The Responder's task that drafts the answer (empty while the agents are still starting).
    task_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    # When the customer sent it.
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class WhatsAppMessage(Base):
    """One message a customer sent us on WhatsApp (only used when WhatsApp is switched on).

    Why a separate table: Meta sometimes delivers the same message twice, so
    we remember each message's WhatsApp id and handle it only once. It also
    tells us when the customer last wrote, because WhatsApp only allows a
    normal reply within 24 hours of that. The text itself, and the agents'
    work on it, live in chat_messages exactly like a website chat message.
    Example row: wa_message_id "wamid.HBgM...", phone "923001234567",
    chat_message_id 17.
    """

    # The table's name inside the database.
    __tablename__ = "whatsapp_messages"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    # WhatsApp's own id for the message ("wamid...."); unique, so a repeat delivery is spotted.
    wa_message_id: Mapped[str] = mapped_column(String(255), unique=True)
    # The customer's WhatsApp number, digits only with country code (923001234567).
    phone: Mapped[str] = mapped_column(String(32), index=True)
    # The row in chat_messages holding the text (empty for messages we could not read, e.g. a photo).
    chat_message_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # The kind of message WhatsApp said it was: "text", "image", "audio"...
    kind: Mapped[str] = mapped_column(String(32), default="text")
    # When we received it (naive UTC, like every other time in the database).
    received_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
