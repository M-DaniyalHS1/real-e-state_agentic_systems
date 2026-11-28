"""Load the synthetic agency into the database.

    python -m app.sandbox.seed          # create tables and load data (idempotent)
"""
import json
from importlib import resources

from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from app.approval.auth import seed_logins
from app.config import get_settings
from app.db import get_engine, init_db
from app.models import KnowledgeChunk, Lead, Property, StaffAgent
from app.retrieval import build_embedder, index_knowledge


def load(name: str) -> list[dict]:
    return json.loads(resources.files("app.sandbox").joinpath(f"data/{name}.json").read_text("utf-8"))


def seed(session: Session) -> dict[str, int]:
    """Insert any sandbox rows that are missing. Existing rows are left as is."""
    counts = {}
    settings = get_settings()
    for model, name in [(StaffAgent, "staff_agents"), (Property, "properties"), (Lead, "leads"),
                        (KnowledgeChunk, "knowledge")]:
        existing = set(session.execute(select(model.id)).scalars())
        rows = [model(**row) for row in load(name) if row["id"] not in existing]
        session.add_all(rows)
        session.flush()  # staff must exist before properties reference them
        counts[name] = len(rows)
    # Listings seeded before weeks 5-6 have no amenities yet.
    features = {row["id"]: row.get("features") or [] for row in load("properties")}
    for prop in session.execute(select(Property).where(Property.features.is_(None))).scalars():
        prop.features = features.get(prop.id, [])
    counts["knowledge_embedded"] = index_knowledge(session, build_embedder(settings))
    counts["staff_logins"] = seed_logins(session, settings.demo_password)
    session.commit()
    return counts


def seed_engine(engine: Engine) -> dict[str, int]:
    init_db(engine)
    with Session(engine) as session:
        return seed(session)


if __name__ == "__main__":
    print(seed_engine(get_engine()))
