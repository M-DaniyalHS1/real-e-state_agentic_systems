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
