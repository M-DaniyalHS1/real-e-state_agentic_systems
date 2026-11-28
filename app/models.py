"""Core entities for week 1: Property, Lead, StaffAgent, Task, AuditEvent.

"StaffAgent" is a human property agent at the agency, to keep it apart from
the AI sub-agents in app/agents.
"""
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import JSON, BigInteger, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


def utcnow() -> datetime:
    # Stored as naive UTC so the value round-trips identically on Postgres
    # and SQLite, which keeps audit hashes reproducible.
    return datetime.now(timezone.utc).replace(tzinfo=None)


class StaffAgent(Base):
    __tablename__ = "staff_agents"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    role: Mapped[str] = mapped_column(String(32))  # admin, sales_manager, property_agent, accountant
    city: Mapped[str] = mapped_column(String(64))
    areas: Mapped[list[str]] = mapped_column(JSON, default=list)
    phone: Mapped[str] = mapped_column(String(32))


class Property(Base):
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
    agent_id: Mapped[str | None] = mapped_column(ForeignKey("staff_agents.id"), nullable=True)


class Lead(Base):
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
    __tablename__ = "tasks"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    type: Mapped[str] = mapped_column(String(32))
    payload: Mapped[dict[str, Any]] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String(16), default="received")  # received | running | completed | failed
    agent: Mapped[str | None] = mapped_column(String(64), nullable=True)
    result: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class AuditEvent(Base):
    """Append-only, hash-chained record of every step.

    hash = sha256(prev_hash + canonical JSON of this row's fields). Changing,
    removing or reordering any row breaks every hash after it.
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
