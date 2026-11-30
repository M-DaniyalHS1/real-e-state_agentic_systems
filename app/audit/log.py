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
# hashlib makes SHA-256 fingerprints.
import hashlib
# json turns data into text and back.
import json
# dataclass = a simple box of named values.
from dataclasses import dataclass
# datetime = a date and time.
from datetime import datetime
# Any = any type.
from typing import Any

# select builds database questions; text lets us write raw SQL.
from sqlalchemy import select, text
# Session = an open conversation with the database.
from sqlalchemy.orm import Session

# AuditEvent = one line of the diary; utcnow = the current time.
from app.models import AuditEvent, utcnow

# The "previous fingerprint" used for the very first line, which has no
# line before it.
GENESIS_HASH = "0" * 64

# Arbitrary constant key for the Postgres advisory lock that serialises appends.
# (A lock makes writers take turns, so two lines are never added at once.)
_AUDIT_LOCK_KEY = 7_311_001


# Write data as text in one fixed way.
def _canonical(value: Any) -> str:
    """Turn data into text the same way every time (keys sorted, no spaces),
    so the same data always gives the same fingerprint."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


# Work out the fingerprint of one diary line.
def compute_hash(
    # The previous line's fingerprint (this is what links the chain).
    prev_hash: str,
    # The line number (1, 2, 3...).
    seq: int,
    # When it happened.
    created_at: datetime,
    # Which task it is about (may be empty).
    task_id: str | None,
    # Who did it, e.g. "responder" or "S-02".
    actor: str,
    # What happened, e.g. "approval_decided".
    event_type: str,
    # The details.
    payload: dict[str, Any],
) -> str:
    """Work out one line's fingerprint from its contents and the previous fingerprint."""
    # All the line's contents as one fixed text.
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
    # Fingerprint of (previous fingerprint + this line's text).
    return hashlib.sha256((prev_hash + body).encode("utf-8")).hexdigest()


# The answer from verify().
@dataclass
class ChainCheck:
    """Result of checking the chain: ok or not, and where it broke."""

    # True if nothing was tampered with.
    ok: bool
    # How many lines were checked.
    checked: int
    # The line number where it broke (if it did).
    broken_at: int | None = None
    # Why it broke.
    reason: str | None = None


# The diary itself.
class AuditLog:
    """Add lines to the diary, read them back, and check nobody tampered with them."""

    # Remember the database connection.
    def __init__(self, session: Session):
        self.session = session

    # Add one line.
    def append(
        self,
        actor: str,
        event_type: str,
        payload: dict[str, Any] | None = None,
        task_id: str | None = None,
    ) -> AuditEvent:
        """Add one event to the chain. Flushed, committed by the caller."""
        # On Postgres only: take the lock, so writers take turns.
        if self.session.bind is not None and self.session.bind.dialect.name == "postgresql":
            # Two writers must not both read the same tail and fork the chain.
            self.session.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": _AUDIT_LOCK_KEY})

        # Round-trip through JSON so the stored payload equals what was hashed.
        payload = json.loads(_canonical(payload or {}))
        # Find the current last line of the diary (highest number).
        last = self.session.execute(
            select(AuditEvent).order_by(AuditEvent.seq.desc()).limit(1)
        ).scalar_one_or_none()
        # The new line's number and "previous fingerprint" come from the last line.
        seq = 1 if last is None else last.seq + 1
        prev_hash = GENESIS_HASH if last is None else last.hash
        # Time-stamp it now.
        created_at = utcnow()
        # Build the new line, including its fingerprint.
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
        # Queue it and send it to the database (the caller commits it).
        self.session.add(event)
        self.session.flush()
        # Return the new line.
        return event

    # Read lines back.
    def events(self, task_id: str | None = None) -> list[AuditEvent]:
        """All lines in order, or only the lines for one task."""
        # All lines, in number order.
        stmt = select(AuditEvent).order_by(AuditEvent.seq)
        # Only one task's lines, if asked.
        if task_id is not None:
            stmt = stmt.where(AuditEvent.task_id == task_id)
        return list(self.session.execute(stmt).scalars())

    # Check that nobody tampered with the diary.
    def verify(self) -> ChainCheck:
        """Recompute every hash in order and report the first break."""
        # The first line must point back to the "genesis" fingerprint.
        prev_hash = GENESIS_HASH
        # The first line must be number 1.
        expected_seq = 1
        # How many lines we checked.
        count = 0
        # Walk every line in order.
        for ev in self.session.execute(select(AuditEvent).order_by(AuditEvent.seq)).scalars():
            count += 1
            # A missing or extra line number means a line was removed or inserted.
            if ev.seq != expected_seq:
                return ChainCheck(False, count, ev.seq, f"expected seq {expected_seq}, found {ev.seq}")
            # The link to the previous line is broken.
            if ev.prev_hash != prev_hash:
                return ChainCheck(False, count, ev.seq, "prev_hash does not match previous row")
            # Work the fingerprint out again from the line's contents.
            recomputed = compute_hash(
                ev.prev_hash, ev.seq, ev.created_at, ev.task_id, ev.actor, ev.event_type, ev.payload
            )
            # It does not match: the line's contents were edited.
            if recomputed != ev.hash:
                return ChainCheck(False, count, ev.seq, "row contents do not match its hash")
            # This line is fine; move on to the next.
            prev_hash = ev.hash
            expected_seq += 1
        # Every line checked out.
        return ChainCheck(True, count)
