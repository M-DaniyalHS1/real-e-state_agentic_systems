"""Run with GAT_TEST_POSTGRES_URL set, e.g. against docker-compose:
    GAT_TEST_POSTGRES_URL=postgresql+psycopg://gat:gat@localhost:5432/gat pytest tests/test_postgres.py
"""
import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.audit import AuditLog
from app.orchestrator import Orchestrator
from app.orchestrator.orchestrator import default_agents


def test_enquiry_end_to_end_on_postgres(pg_engine, settings):
    with Session(pg_engine) as s:
        result = Orchestrator(s, default_agents(), settings).handle("new_enquiry", {"lead_id": "L-0001"})
        assert result.status == "completed"
        assert AuditLog(s).verify().ok


@pytest.mark.parametrize("sql", [
    "UPDATE audit_events SET actor = 'attacker'",
    "DELETE FROM audit_events",
    "TRUNCATE audit_events",
])
def test_database_refuses_to_change_audit_rows(pg_engine, settings, sql):
    with Session(pg_engine) as s:
        Orchestrator(s, default_agents(), settings).handle("new_enquiry", {"lead_id": "L-0002"})
    with pg_engine.connect() as conn:
        with pytest.raises(DBAPIError, match="append-only"):
            conn.execute(text(sql))


# --- approval gate on Postgres --------------------------------------------------

def _held_reply(pg_engine, settings):
    from app.agents.scripted import stand_in_agents
    from app.models import Approval

    with Session(pg_engine, expire_on_commit=False) as s:
        orch = Orchestrator(s, stand_in_agents(), settings)
        r = orch.handle("reply", {"actions": [{"action_type": "send_reply", "params": {
            "lead_id": "L-0001", "channel": "sms", "message": "Hello"}}]}, trusted=True)
        appr = s.get(Approval, r.actions[0]["approval_id"])
        orch.gate.decide(appr.id, "S-03", True, appr.action_hash)
        s.commit()
        return appr.id


def test_two_sessions_racing_to_use_one_approval(pg_engine, settings):
    """Real concurrency: two connections both see the approval as approved;
    the conditional UPDATE lets only one consume it."""
    import threading

    from app.approval import GateRefusal
    from app.approval.gate import ApprovalGate, stored_action
    from app.models import Approval

    approval_id = _held_reply(pg_engine, settings)
    sessions = [Session(pg_engine) for _ in range(2)]
    rows = [s.get(Approval, approval_id) for s in sessions]
    assert all(r.status == "approved" for r in rows)
    barrier = threading.Barrier(2)
    results: list[str] = []

    def use(s, row):
        gate = ApprovalGate(s, AuditLog(s), settings)
        barrier.wait()
        try:
            gate.consume(approval_id, stored_action(row))
            s.commit()
            results.append("ok")
        except GateRefusal as e:
            s.commit()
            results.append(e.code)
        except DBAPIError:  # a serialisation failure also counts as refused
            s.rollback()
            results.append("db_refused")

    threads = [threading.Thread(target=use, args=(s, r)) for s, r in zip(sessions, rows)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    for s in sessions:
        s.close()
    assert sorted(results)[0] in ("already_used", "db_refused") and results.count("ok") == 1
    with Session(pg_engine) as s:
        assert AuditLog(s).verify().ok


def test_week1_database_is_upgraded(pg_engine, settings):
    """A database created before the gate gets the new tasks column."""
    from app.db import init_db

    with pg_engine.begin() as conn:
        conn.execute(text("ALTER TABLE tasks DROP COLUMN untrusted"))
    init_db(pg_engine)
    with Session(pg_engine) as s:
        r = Orchestrator(s, default_agents(), settings).handle("new_enquiry", {"lead_id": "L-0003"})
        assert r.status == "completed"
