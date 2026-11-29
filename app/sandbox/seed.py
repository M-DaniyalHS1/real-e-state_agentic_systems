"""Fill the database with the pretend agency used for testing and demos.

What it does: reads the JSON files in app/sandbox/data/ (staff, properties,
leads, FAQ answers, viewings already booked, the money ledger) and inserts them into the database. Running it twice is
safe: rows that already exist are skipped. It also prepares the FAQ for
search and gives every staff member the demo password.

Why: we cannot test with a real agency's customers, so the project uses a
made-up agency in Karachi, Lahore and Islamabad instead.

    python -m app.sandbox.seed          # create tables and load data (idempotent)
"""
import json
from datetime import datetime
from importlib import resources

from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from app.approval.auth import seed_logins
from app.config import get_settings
from app.db import get_engine, init_db
from app.models import Appointment, KnowledgeChunk, LedgerEntry, Lead, Property, StaffAgent
from app.retrieval import build_embedder, index_knowledge


# Columns that hold a date-time. JSON has no date type, so the files store
# ISO text such as "2026-12-01T10:00:00" (UTC) and we turn it into a datetime.
# Leads carry the date their enquiry first arrived (September 2026), so the
# weekly report does not count the sandbox's old leads as "new this week".
_DATETIME_FIELDS = {"last_contact_at", "start", "end", "created_at"}


def _row(row: dict) -> dict:
    """Turn ISO date-time text in a data row into real datetimes."""
    return {k: datetime.fromisoformat(v) if k in _DATETIME_FIELDS and isinstance(v, str) else v
            for k, v in row.items()}


def load(name: str) -> list[dict]:
    """Read one data file, e.g. load("properties") reads data/properties.json."""
    return json.loads(resources.files("app.sandbox").joinpath(f"data/{name}.json").read_text("utf-8"))


def seed(session: Session) -> dict[str, int]:
    """Insert any sandbox rows that are missing. Existing rows are left as is."""
    counts = {}
    settings = get_settings()
    for model, name in [(StaffAgent, "staff_agents"), (Property, "properties"), (Lead, "leads"),
                        (KnowledgeChunk, "knowledge"), (Appointment, "appointments"),
                        (LedgerEntry, "ledger")]:
        existing = set(session.execute(select(model.id)).scalars())
        rows = [model(**_row(row)) for row in load(name) if row["id"] not in existing]
        session.add_all(rows)
        session.flush()  # staff must exist before properties reference them
        counts[name] = len(rows)
    # Listings seeded before weeks 5-6 have no amenities yet.
    features = {row["id"]: row.get("features") or [] for row in load("properties")}
    for prop in session.execute(select(Property).where(Property.features.is_(None))).scalars():
        prop.features = features.get(prop.id, [])
    # Leads seeded before weeks 7-9 have no "last contacted" time yet.
    last = {row["id"]: row.get("last_contact_at") for row in load("leads")}
    for lead in session.execute(select(Lead).where(Lead.last_contact_at.is_(None))).scalars():
        if last.get(lead.id):
            lead.last_contact_at = datetime.fromisoformat(last[lead.id])
    counts["knowledge_embedded"] = index_knowledge(session, build_embedder(settings))
    counts["staff_logins"] = seed_logins(session, settings.demo_password)
    session.commit()
    return counts


def seed_engine(engine: Engine) -> dict[str, int]:
    """Create the tables if needed, then load the sandbox data."""
    init_db(engine)
    with Session(engine) as session:
        return seed(session)


if __name__ == "__main__":
    print(seed_engine(get_engine()))
