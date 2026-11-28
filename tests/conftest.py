"""Shared test setup (pytest "fixtures").

Every test gets a fresh, throwaway copy of the pretend agency in an
in-memory SQLite database, so tests never touch real data and never
affect each other. Run all tests with:  pytest
"""
import os
from datetime import datetime, timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.agents.scripted import stand_in_agents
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


# --- approval gate helpers ------------------------------------------------------

# Tuesday 1 December 2026, 05:00 UTC = 10:00 in Karachi, start of business hours.
T0 = datetime(2026, 12, 1, 5, 0)


class Clock:
    """A clock the tests move by hand. Naive UTC, like the models."""

    def __init__(self, start: datetime = T0):
        self.t = start

    def __call__(self) -> datetime:
        return self.t

    def advance(self, **kwargs) -> None:
        self.t += timedelta(**kwargs)


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def gated(session, settings, clock) -> Orchestrator:
    """Orchestrator with the stand-in agents of weeks 5-9 and a test clock."""
    return Orchestrator(session, stand_in_agents(), settings, now=clock)


TASK_FOR = {
    "send_reply": "reply", "negotiate_price": "reply", "book_viewing": "viewing",
    "voice_commitment": "call", "crm_update": "crm", "crm_delete": "crm", "crm_merge": "crm",
    "send_followup": "crm", "publish_post": "post", "send_payment_reminder": "collections",
    "issue_refund": "collections",
}

# Valid parameters for every action type.
PARAMS = {
    "send_reply": {"lead_id": "L-0001", "channel": "whatsapp", "message": "P-008 is available."},
    "negotiate_price": {"lead_id": "L-0001", "property_id": "P-008", "offer_pkr": 14_500_000,
                        "message": "We can offer 1.45 crore."},
    "book_viewing": {"lead_id": "L-0001", "property_id": "P-008", "staff_id": "S-04",
                     "start": "2026-12-02T11:00:00+05:00"},
    "voice_commitment": {"lead_id": "L-0001", "commitment": "Hold the flat until Friday"},
    "crm_update": {"lead_id": "L-0001", "fields": {"tier": "hot"}},
    "crm_delete": {"lead_id": "L-0006", "reason": "Duplicate"},
    "crm_merge": {"lead_id": "L-0006", "duplicate_id": "L-0007"},
    "send_followup": {"lead_id": "L-0003", "channel": "sms",
                      "message": "Still looking? Reply STOP to unsubscribe."},
    "publish_post": {"property_id": "P-002", "platform": "facebook", "text": "New listing in DHA."},
    "send_payment_reminder": {"party": "Tenant P-004", "amount_pkr": 120_000, "due_date": "2026-12-05",
                              "message": "Rent is due on 5 December."},
    "issue_refund": {"party": "Tenant P-004", "amount_pkr": 45_000, "reason": "Deposit",
                     "reference": "INV-1"},
}

AGENT_FOR = {
    "reply": "responder", "viewing": "appointment", "call": "voice", "crm": "crm_followup",
    "post": "content", "collections": "collections",
}


def run_action(orch: Orchestrator, action_type: str, params: dict | None = None, *, trusted: bool = True,
               **payload):
    """Have the stand-in agent for `action_type` propose one action."""
    params = PARAMS[action_type] if params is None else params
    return orch.handle(TASK_FOR.get(action_type, "reply"),
                       {"actions": [{"action_type": action_type, "params": params}], **payload},
                       trusted=trusted)
