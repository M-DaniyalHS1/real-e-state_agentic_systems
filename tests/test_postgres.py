"""Tests that need a real Postgres database (they are skipped otherwise),
e.g. that the database itself blocks edits to the audit log.

Run with GAT_TEST_POSTGRES_URL set, e.g. against docker-compose:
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


# --- pgvector retrieval (weeks 5-6) --------------------------------------------------

def test_pgvector_matches_python_retrieval(pg_engine, settings):
    """Same embeddings, same nearest chunks, whether Postgres or Python ranks them."""
    from app.db import has_pgvector
    from app.models import KnowledgeChunk
    from app.retrieval import KnowledgeBase, build_embedder
    from app.retrieval.embeddings import cosine

    with Session(pg_engine) as s:
        if not has_pgvector(s):
            pytest.skip("pgvector extension is not installed on this server")
        kb = KnowledgeBase(s, build_embedder(settings))
        assert kb.backend == "pgvector"
        filled = s.execute(text("SELECT count(*) FROM knowledge_chunks WHERE embedding_vec IS NOT NULL")).scalar()
        assert filled == s.query(KnowledgeChunk).count() > 0
        chunks = s.query(KnowledgeChunk).all()
        for q in ["Are you open on Sunday?", "Can I pay in cash?", "How much commission on a sale?",
                  "Are pets allowed?", "Does it have a swimming pool?"]:
            db_hits = kb.search(q, k=3, min_score=settings.retrieval_min_score)
            qv = kb.embedder.embed(q)
            py = sorted(chunks, key=lambda c: (-cosine(qv, c.embedding), c.id))[:3]
            expected = [c.id for c in py if cosine(qv, c.embedding) >= settings.retrieval_min_score]
            assert [h.id for h in db_hits] == [i for i in expected if i in {h.id for h in db_hits}]
            if db_hits:
                assert db_hits[0].id == expected[0]
                assert abs(db_hits[0].score - cosine(qv, py[0].embedding)) < 1e-4


def test_grounded_reply_on_postgres(pg_engine, settings):
    with Session(pg_engine) as s:
        r = Orchestrator(s, default_agents(), settings).handle(
            "reply", {"lead_id": "L-0001", "message": "Is P-008 available, and can I pay in cash?"})
        assert r.status == "awaiting_approval"
        assert r.actions[0]["claim_check"]["passed"] is True
        assert "K-07" in r.result["sources"]["knowledge"]
        assert AuditLog(s).verify().ok
