"""Fill the database with the pretend agency used for testing and demos.

What it does: reads the JSON files in app/sandbox/data/ (staff, properties,
leads, FAQ answers, viewings already booked, the money ledger) and inserts them into the database. Running it twice is
safe: rows that already exist are skipped. It also prepares the FAQ for
search and gives every staff member the demo password.

Why: we cannot test with a real agency's customers, so the project uses a
made-up agency in Karachi, Lahore and Islamabad instead.

    python -m app.sandbox.seed          # create tables and load data (idempotent)
"""
# json reads the data files.
import json
# datetime = a date and time.
from datetime import datetime
# resources finds files that ship inside the app folder.
from importlib import resources

# Engine opens database connections; select builds database questions.
from sqlalchemy import Engine, select
# Session = an open conversation with the database.
from sqlalchemy.orm import Session

# Creates a login (with the demo password) for each staff member.
from app.approval.auth import seed_logins
# Loads the settings.
from app.config import get_settings
# Connect to the database and create the tables.
from app.db import get_engine, init_db
# The tables we fill.
from app.models import Appointment, KnowledgeChunk, LedgerEntry, Lead, Property, StaffAgent
# Prepares the FAQ answers for search by meaning.
from app.retrieval import build_embedder, index_knowledge


# Columns that hold a date-time. JSON has no date type, so the files store
# ISO text such as "2026-12-01T10:00:00" (UTC) and we turn it into a datetime.
# Leads carry the date their enquiry first arrived (September 2026), so the
# weekly report does not count the sandbox's old leads as "new this week".
_DATETIME_FIELDS = {"last_contact_at", "start", "end", "created_at"}


# Fix up one row from a data file before saving it.
def _row(row: dict) -> dict:
    """Turn ISO date-time text in a data row into real datetimes."""
    # For each field: if it is a date-time field holding text, convert it; otherwise keep it as is.
    return {k: datetime.fromisoformat(v) if k in _DATETIME_FIELDS and isinstance(v, str) else v
            for k, v in row.items()}


# Read one data file and return its list of rows.
def load(name: str) -> list[dict]:
    """Read one data file, e.g. load("properties") reads data/properties.json."""
    # Find app/sandbox/data/<name>.json, read its text, and turn the JSON into Python lists.
    return json.loads(resources.files("app.sandbox").joinpath(f"data/{name}.json").read_text("utf-8"))


# The main job: put all missing sandbox rows into the database.
def seed(session: Session) -> dict[str, int]:
    """Insert any sandbox rows that are missing. Existing rows are left as is."""
    # We will count how many rows were added per file.
    counts = {}
    # Load the settings.
    settings = get_settings()
    # Go through each (table, data file) pair. Order matters: staff first, because
    # properties point to staff, leads point to staff, and so on.
    for model, name in [(StaffAgent, "staff_agents"), (Property, "properties"), (Lead, "leads"),
                        (KnowledgeChunk, "knowledge"), (Appointment, "appointments"),
                        (LedgerEntry, "ledger")]:
        # The ids already in the database.
        existing = set(session.execute(select(model.id)).scalars())
        # Build rows only for ids that are not there yet (so running twice is safe).
        rows = [model(**_row(row)) for row in load(name) if row["id"] not in existing]
        # Queue them all to be saved.
        session.add_all(rows)
        session.flush()  # staff must exist before properties reference them
        # Remember how many were added.
        counts[name] = len(rows)
    # FAQ answers edited in knowledge.json since they were loaded (e.g. "Areas we cover",
    # December 2026): copy the new wording, and mark them to be prepared for search again.
    faq = {row["id"]: row for row in load("knowledge")}
    for chunk in session.execute(select(KnowledgeChunk)).scalars():
        row = faq.get(chunk.id)
        if row and (chunk.title, chunk.text) != (row["title"], row["text"]):
            chunk.title, chunk.text, chunk.embedder = row["title"], row["text"], ""
    # Listings seeded before weeks 5-6 have no amenities yet.
    # Make a lookup: property id -> its features list from the file.
    features = {row["id"]: row.get("features") or [] for row in load("properties")}
    # For every listing in the database with no features yet...
    for prop in session.execute(select(Property).where(Property.features.is_(None))).scalars():
        # ...fill them in from the file.
        prop.features = features.get(prop.id, [])
    # Leads seeded before weeks 7-9 have no "last contacted" time yet.
    # Make a lookup: lead id -> last contact time from the file.
    last = {row["id"]: row.get("last_contact_at") for row in load("leads")}
    # For every lead with no last-contact time...
    for lead in session.execute(select(Lead).where(Lead.last_contact_at.is_(None))).scalars():
        # ...if the file has one...
        if last.get(lead.id):
            # ...fill it in, converted to a date-time.
            lead.last_contact_at = datetime.fromisoformat(last[lead.id])
    # Prepare the FAQ answers for search, and count how many were prepared.
    counts["knowledge_embedded"] = index_knowledge(session, build_embedder(settings))
    # Give every staff member a login with the demo password.
    counts["staff_logins"] = seed_logins(session, settings.demo_password)
    # Save everything permanently.
    session.commit()
    # Return the counts so the caller can print them.
    return counts


# Create tables if needed, then fill them.
def seed_engine(engine: Engine) -> dict[str, int]:
    """Create the tables if needed, then load the sandbox data."""
    # Make sure all tables exist.
    init_db(engine)
    # Open a session and run seed() inside it.
    with Session(engine) as session:
        return seed(session)


# Runs when you type "python -m app.sandbox.seed": fills the database and prints the counts.
if __name__ == "__main__":
    print(seed_engine(get_engine()))
