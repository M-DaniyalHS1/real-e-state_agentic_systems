"""Database engine, session factory and schema setup."""
from collections.abc import Iterator

from sqlalchemy import Engine, create_engine, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import get_settings


class Base(DeclarativeBase):
    pass


# Postgres guard that makes the audit table append-only at the database level,
# so even a buggy or compromised service cannot rewrite history.
AUDIT_APPEND_ONLY_SQL = """
CREATE OR REPLACE FUNCTION audit_events_block_change() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'audit_events is append-only (% blocked)', TG_OP;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS audit_events_no_update ON audit_events;
CREATE TRIGGER audit_events_no_update
    BEFORE UPDATE OR DELETE ON audit_events
    FOR EACH ROW EXECUTE FUNCTION audit_events_block_change();

DROP TRIGGER IF EXISTS audit_events_no_truncate ON audit_events;
CREATE TRIGGER audit_events_no_truncate
    BEFORE TRUNCATE ON audit_events
    FOR EACH STATEMENT EXECUTE FUNCTION audit_events_block_change();
"""


def make_engine(url: str | None = None) -> Engine:
    url = url or get_settings().database_url
    kwargs = {}
    if url.startswith("sqlite"):
        kwargs = {"connect_args": {"check_same_thread": False}}
        if url in ("sqlite://", "sqlite:///:memory:"):
            # One shared connection, or each thread would see an empty database.
            from sqlalchemy.pool import StaticPool

            kwargs["poolclass"] = StaticPool
    return create_engine(url, future=True, **kwargs)


# Columns added after week 1. create_all() does not alter existing tables, so
# a database created in week 1 gets them here. Remove once Alembic arrives.
UPGRADE_SQL = """
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS untrusted BOOLEAN NOT NULL DEFAULT TRUE;
ALTER TABLE tasks ALTER COLUMN status TYPE VARCHAR(20);
ALTER TABLE properties ADD COLUMN IF NOT EXISTS features JSON;
"""


def pgvector_sql(dim: int) -> str:
    return f"""
CREATE EXTENSION IF NOT EXISTS vector;
ALTER TABLE knowledge_chunks ADD COLUMN IF NOT EXISTS embedding_vec vector({dim});
CREATE INDEX IF NOT EXISTS knowledge_chunks_embedding_hnsw
    ON knowledge_chunks USING hnsw (embedding_vec vector_cosine_ops);
"""


def setup_pgvector(engine: Engine, dim: int) -> bool:
    """Install pgvector and the vector column. Returns False, and leaves the
    database as it was, when the extension is not available on the server;
    retrieval then falls back to cosine similarity in Python."""
    if engine.dialect.name != "postgresql":
        return False
    try:
        with engine.begin() as conn:
            conn.execute(text(pgvector_sql(dim)))
    except Exception:  # extension not installed on this server
        return False
    return True


def has_pgvector(session: Session) -> bool:
    """True when this database has the vector column ready."""
    if session.get_bind().dialect.name != "postgresql":
        return False
    row = session.execute(text(
        "SELECT 1 FROM information_schema.columns "
        "WHERE table_name = 'knowledge_chunks' AND column_name = 'embedding_vec'")).first()
    return row is not None


def init_db(engine: Engine) -> None:
    """Create tables, and on Postgres install the append-only audit triggers."""
    from app import models  # noqa: F401  (registers tables)

    Base.metadata.create_all(engine)
    if engine.dialect.name == "postgresql":
        with engine.begin() as conn:
            conn.execute(text(UPGRADE_SQL))
            conn.execute(text(AUDIT_APPEND_ONLY_SQL))
        setup_pgvector(engine, get_settings().embedding_dim)


_engine: Engine | None = None
_SessionLocal: sessionmaker[Session] | None = None


def get_engine() -> Engine:
    global _engine, _SessionLocal
    if _engine is None:
        _engine = make_engine()
        _SessionLocal = sessionmaker(bind=_engine, expire_on_commit=False)
    return _engine


def get_session() -> Iterator[Session]:
    get_engine()
    assert _SessionLocal is not None
    with _SessionLocal() as session:
        yield session
