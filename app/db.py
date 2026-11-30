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
# Iterator = something that hands out values one at a time.
from collections.abc import Iterator

# Engine = the database connection; create_engine opens one; text = raw SQL.
from sqlalchemy import Engine, create_engine, text
# DeclarativeBase = parent of all tables; Session = a conversation; sessionmaker = makes sessions.
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

# Loads the settings (database address etc.).
from app.config import get_settings


# Every table in app/models.py is a "child" of this class.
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


# Open a connection to a database.
def make_engine(url: str | None = None) -> Engine:
    """Open a connection to the database at `url` (or the one in settings)."""
    # Use the address given, or the one in the settings (GAT_DATABASE_URL).
    url = url or get_settings().database_url
    # Extra options, empty by default.
    kwargs = {}
    # SQLite (used in tests) needs special options.
    if url.startswith("sqlite"):
        # Allow the connection to be used from more than one thread.
        kwargs = {"connect_args": {"check_same_thread": False}}
        # An in-memory database (lives only while the program runs).
        if url in ("sqlite://", "sqlite:///:memory:"):
            # One shared connection, or each thread would see an empty database.
            from sqlalchemy.pool import StaticPool

            kwargs["poolclass"] = StaticPool
    # Create and return the engine.
    return create_engine(url, future=True, **kwargs)


# Columns added after week 1. create_all() does not alter existing tables, so
# a database created in week 1 gets them here. Remove once Alembic arrives.
# (When you add a new column to a table in models.py, add a matching line here.)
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


# The SQL that adds the meaning-search column (dim = how many numbers per text).
def pgvector_sql(dim: int) -> str:
    """SQL that adds the "meaning search" column (pgvector) to the FAQ table."""
    return f"""
CREATE EXTENSION IF NOT EXISTS vector;
ALTER TABLE knowledge_chunks ADD COLUMN IF NOT EXISTS embedding_vec vector({dim});
CREATE INDEX IF NOT EXISTS knowledge_chunks_embedding_hnsw
    ON knowledge_chunks USING hnsw (embedding_vec vector_cosine_ops);
"""


# Try to switch on pgvector.
def setup_pgvector(engine: Engine, dim: int) -> bool:
    """Install pgvector and the vector column. Returns False, and leaves the
    database as it was, when the extension is not available on the server;
    retrieval then falls back to cosine similarity in Python."""
    # Only Postgres has pgvector.
    if engine.dialect.name != "postgresql":
        return False
    try:
        # Run the SQL in one transaction (all or nothing).
        with engine.begin() as conn:
            conn.execute(text(pgvector_sql(dim)))
    except Exception:  # extension not installed on this server
        return False
    # It worked.
    return True


# Is pgvector ready in this database?
def has_pgvector(session: Session) -> bool:
    """True when this database has the vector column ready."""
    # Not Postgres: no.
    if session.get_bind().dialect.name != "postgresql":
        return False
    # Ask Postgres whether the column exists.
    row = session.execute(text(
        "SELECT 1 FROM information_schema.columns "
        "WHERE table_name = 'knowledge_chunks' AND column_name = 'embedding_vec'")).first()
    # Found a row = the column exists.
    return row is not None


# Create all tables (safe to run every start-up).
def init_db(engine: Engine) -> None:
    """Create tables, and on Postgres install the append-only audit triggers."""
    from app import models  # noqa: F401  (registers tables)

    # Create any tables that do not exist yet.
    Base.metadata.create_all(engine)
    # Postgres-only extras.
    if engine.dialect.name == "postgresql":
        with engine.begin() as conn:
            # Add columns that were introduced after week 1.
            conn.execute(text(UPGRADE_SQL))
            # Make the audit diary append-only.
            conn.execute(text(AUDIT_APPEND_ONLY_SQL))
        # Switch on meaning-search if possible.
        setup_pgvector(engine, get_settings().embedding_dim)


# The app keeps one shared connection, made the first time it is needed.
_engine: Engine | None = None
_SessionLocal: sessionmaker[Session] | None = None


# Get the shared connection.
def get_engine() -> Engine:
    """Return the shared database connection, creating it the first time."""
    # "global" lets this function change the shared variables above.
    global _engine, _SessionLocal
    # First time: create the connection and the session maker.
    if _engine is None:
        _engine = make_engine()
        _SessionLocal = sessionmaker(bind=_engine, expire_on_commit=False)
    return _engine


# Used by the website: one session per page request.
def get_session() -> Iterator[Session]:
    """Hand out a database session for one web request, and close it after."""
    # Make sure the connection exists.
    get_engine()
    assert _SessionLocal is not None
    # Open a session, hand it out ("yield"), and close it when the request is done.
    with _SessionLocal() as session:
        yield session
