"""The audit log: a tamper-proof diary of everything the system does.

What it does: every time something happens (an enquiry arrives, the AI
scores a lead, a manager approves a reply, a message is sent) a line is
added here. Lines can only be added, never changed or removed.

How tampering is caught: each line gets a "fingerprint" (a SHA-256 hash)
made from its own contents AND the previous line's fingerprint. So the lines
are linked like a chain. If someone quietly edits line 5, its fingerprint
changes, and lines 6, 7, 8... no longer match. verify() walks the chain and
reports the first broken link.

Why: in a real agency you must be able to prove later what the AI did and
who approved it, e.g. if a customer says "your agent promised me a lower
price".
"""
import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.models import AuditEvent, utcnow

# The "previous fingerprint" used for the very first line, which has no
# line before it.
GENESIS_HASH = "0" * 64

# Arbitrary constant key for the Postgres advisory lock that serialises appends.
# (A lock makes writers take turns, so two lines are never added at once.)
_AUDIT_LOCK_KEY = 7_311_001


def _canonical(value: Any) -> str:
    """Turn data into text the same way every time (keys sorted, no spaces),
    so the same data always gives the same fingerprint."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def compute_hash(
    prev_hash: str,
    seq: int,
    created_at: datetime,
    task_id: str | None,
    actor: str,
    event_type: str,
    payload: dict[str, Any],
) -> str:
    """Work out one line's fingerprint from its contents and the previous fingerprint."""
    body = _canonical(
        {
            "seq": seq,
            "created_at": created_at.isoformat(timespec="microseconds"),
            "task_id": task_id,
            "actor": actor,
            "event_type": event_type,
            "payload": payload,
        }
    )
    return hashlib.sha256((prev_hash + body).encode("utf-8")).hexdigest()


@dataclass
class ChainCheck:
    """Result of checking the chain: ok or not, and where it broke."""

    ok: bool
    checked: int
    broken_at: int | None = None
    reason: str | None = None


class AuditLog:
    """Add lines to the diary, read them back, and check nobody tampered with them."""

    def __init__(self, session: Session):
        self.session = session

    def append(
        self,
        actor: str,
        event_type: str,
        payload: dict[str, Any] | None = None,
        task_id: str | None = None,
    ) -> AuditEvent:
        """Add one event to the chain. Flushed, committed by the caller."""
        if self.session.bind is not None and self.session.bind.dialect.name == "postgresql":
            # Two writers must not both read the same tail and fork the chain.
            self.session.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": _AUDIT_LOCK_KEY})

        # Round-trip through JSON so the stored payload equals what was hashed.
        payload = json.loads(_canonical(payload or {}))
        last = self.session.execute(
            select(AuditEvent).order_by(AuditEvent.seq.desc()).limit(1)
        ).scalar_one_or_none()
        # The new line's number and "previous fingerprint" come from the last line.
        seq = 1 if last is None else last.seq + 1
        prev_hash = GENESIS_HASH if last is None else last.hash
        created_at = utcnow()
        event = AuditEvent(
            seq=seq,
            created_at=created_at,
            task_id=task_id,
            actor=actor,
            event_type=event_type,
            payload=payload,
            prev_hash=prev_hash,
            hash=compute_hash(prev_hash, seq, created_at, task_id, actor, event_type, payload),
        )
        self.session.add(event)
        self.session.flush()
        return event

    def events(self, task_id: str | None = None) -> list[AuditEvent]:
        """All lines in order, or only the lines for one task."""
        stmt = select(AuditEvent).order_by(AuditEvent.seq)
        if task_id is not None:
            stmt = stmt.where(AuditEvent.task_id == task_id)
        return list(self.session.execute(stmt).scalars())

    def verify(self) -> ChainCheck:
        """Recompute every hash in order and report the first break."""
        prev_hash = GENESIS_HASH
        expected_seq = 1
        count = 0
        for ev in self.session.execute(select(AuditEvent).order_by(AuditEvent.seq)).scalars():
            count += 1
            if ev.seq != expected_seq:
                return ChainCheck(False, count, ev.seq, f"expected seq {expected_seq}, found {ev.seq}")
            if ev.prev_hash != prev_hash:
                return ChainCheck(False, count, ev.seq, "prev_hash does not match previous row")
            recomputed = compute_hash(
                ev.prev_hash, ev.seq, ev.created_at, ev.task_id, ev.actor, ev.event_type, ev.payload
            )
            if recomputed != ev.hash:
                return ChainCheck(False, count, ev.seq, "row contents do not match its hash")
            prev_hash = ev.hash
            expected_seq += 1
        return ChainCheck(True, count)
