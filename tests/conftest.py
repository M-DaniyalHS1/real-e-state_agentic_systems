import os

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.config import Settings
from app.db import make_engine
from app.orchestrator import Orchestrator
from app.orchestrator.orchestrator import default_agents
from app.sandbox.seed import seed_engine

# Set GAT_TEST_POSTGRES_URL (e.g. the docker-compose database) to also run
# the Postgres-only tests. Everything else runs on in-memory SQLite.
POSTGRES_URL = os.environ.get("GAT_TEST_POSTGRES_URL")


@pytest.fixture
def settings() -> Settings:
    return Settings(model_provider="stub")


@pytest.fixture
def engine():
    engine = make_engine("sqlite://")
    seed_engine(engine)
    yield engine
    engine.dispose()


@pytest.fixture
def session(engine):
    with Session(engine, expire_on_commit=False) as s:
        yield s


@pytest.fixture
def orchestrator(session, settings) -> Orchestrator:
    return Orchestrator(session, default_agents(), settings)


@pytest.fixture
def pg_engine():
    if not POSTGRES_URL:
        pytest.skip("GAT_TEST_POSTGRES_URL not set")
    engine = make_engine(POSTGRES_URL)
    with engine.begin() as conn:
        conn.execute(text("DROP SCHEMA public CASCADE; CREATE SCHEMA public;"))
    seed_engine(engine)
    yield engine
    engine.dispose()
