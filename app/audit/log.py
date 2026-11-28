"""Append-only, hash-chained audit log."""
import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.models import AuditEvent, utcnow

GENESIS_HASH = "0" * 64

# Arbitrary constant key for the Postgres advisory lock that serialises appends.
_AUDIT_LOCK_KEY = 7_311_001


def _canonical(value: Any) -> str:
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
    ok: bool
    checked: int
    broken_at: int | None = None
    reason: str | None = None


class AuditLog:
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
