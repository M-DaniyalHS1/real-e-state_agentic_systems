"""Connecting to the database and creating its tables.

What it does: opens the connection to the database (Postgres normally, or
SQLite for tests), creates the tables on first run, and adds a few safety
features that only Postgres supports.

Why: every other file that needs to save or read data (leads, properties,
approvals, the audit log) gets its database "session" from here, so the
connection details live in one place.

Words used below:
  engine   the connection to the database itself
  session  one conversation with the database; changes are saved on commit
"""
from collections.abc import Iterator

from sqlalchemy import Engine, create_engine, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import get_settings


class Base(DeclarativeBase):
    """Parent class for every table in app/models.py."""

    pass


# Postgres guard that makes the audit table append-only at the database level,
# so even a buggy or compromised service cannot rewrite history. Like a
# register book written in pen: you can add new lines, but any attempt to
# change, delete or wipe old lines is refused by the database itself.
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
    """Open a connection to the database at `url` (or the one in settings)."""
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
-- weeks 7-9: CRM fields on leads, and what each adapter reported back
ALTER TABLE leads ADD COLUMN IF NOT EXISTS stage VARCHAR(16) NOT NULL DEFAULT 'new';
ALTER TABLE leads ADD COLUMN IF NOT EXISTS last_contact_at TIMESTAMP;
ALTER TABLE leads ADD COLUMN IF NOT EXISTS stale BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE leads ADD COLUMN IF NOT EXISTS next_follow_up VARCHAR(10);
ALTER TABLE leads ADD COLUMN IF NOT EXISTS notes TEXT;
ALTER TABLE leads ADD COLUMN IF NOT EXISTS do_not_contact BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE leads ADD COLUMN IF NOT EXISTS merged_into VARCHAR(32);
ALTER TABLE leads ADD COLUMN IF NOT EXISTS deleted_at TIMESTAMP;
ALTER TABLE executed_actions ADD COLUMN IF NOT EXISTS result JSON;
"""


def pgvector_sql(dim: int) -> str:
    """SQL that adds the "meaning search" column (pgvector) to the FAQ table."""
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


# The app keeps one shared connection, made the first time it is needed.
_engine: Engine | None = None
_SessionLocal: sessionmaker[Session] | None = None


def get_engine() -> Engine:
    """Return the shared database connection, creating it the first time."""
    global _engine, _SessionLocal
    if _engine is None:
        _engine = make_engine()
        _SessionLocal = sessionmaker(bind=_engine, expire_on_commit=False)
    return _engine


def get_session() -> Iterator[Session]:
    """Hand out a database session for one web request, and close it after."""
    get_engine()
    assert _SessionLocal is not None
    with _SessionLocal() as session:
        yield session
