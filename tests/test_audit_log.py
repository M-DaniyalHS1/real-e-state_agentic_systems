"""Tests for the audit log: lines are chained by fingerprints, and editing
or deleting an old line is detected by verify().
"""
from sqlalchemy import update

from app.audit import GENESIS_HASH, AuditLog
from app.models import AuditEvent


def test_empty_chain_is_valid(session):
    check = AuditLog(session).verify()
    assert check.ok and check.checked == 0


def test_rows_are_chained(session):
    log = AuditLog(session)
    a = log.append("test", "one", {"x": 1})
    b = log.append("test", "two", {"x": 2})
    session.commit()
    assert a.seq == 1 and b.seq == 2
    assert a.prev_hash == GENESIS_HASH
    assert b.prev_hash == a.hash
    assert log.verify().ok


def test_edited_payload_is_detected(session):
    log = AuditLog(session)
    for i in range(3):
        log.append("test", "step", {"i": i})
    session.commit()
    # Bypass the ORM, as an attacker with database access would.
    session.execute(update(AuditEvent).where(AuditEvent.seq == 2).values(payload={"i": 99}))
    session.commit()
    session.expire_all()
    check = log.verify()
    assert not check.ok
    assert check.broken_at == 2
    assert "hash" in check.reason


def test_deleted_row_is_detected(session):
    log = AuditLog(session)
    for i in range(3):
        log.append("test", "step", {"i": i})
    session.commit()
    session.query(AuditEvent).filter(AuditEvent.seq == 2).delete()
    session.commit()
    check = log.verify()
    assert not check.ok and check.broken_at == 3


def test_rehashed_row_still_breaks_the_next_link(session):
    """Rewriting one row and fixing its own hash is not enough: the next
    row's prev_hash no longer matches."""
    from app.audit.log import compute_hash

    log = AuditLog(session)
    for i in range(3):
        log.append("test", "step", {"i": i})
    session.commit()
    row = session.get(AuditEvent, 2)
    new_hash = compute_hash(row.prev_hash, row.seq, row.created_at, row.task_id, row.actor, row.event_type, {"i": 99})
    session.execute(update(AuditEvent).where(AuditEvent.seq == 2).values(payload={"i": 99}, hash=new_hash))
    session.commit()
    session.expire_all()
    check = log.verify()
    assert not check.ok and check.broken_at == 3
