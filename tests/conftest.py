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


@pytest.fixture(autouse=True)
def no_real_email(monkeypatch):
    """Tests never send real email, even if your .env has GAT_EMAIL_PROVIDER=gmail.
    (A setting given in the environment wins over the .env file.)"""
    monkeypatch.setenv("GAT_EMAIL_PROVIDER", "sandbox")
    # ...and never real WhatsApp, even if .env has GAT_WHATSAPP_ENABLED=true.
    monkeypatch.setenv("GAT_WHATSAPP_ENABLED", "false")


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
    """Orchestrator with the scripted ("fully tricked") agents and a test clock."""
    return Orchestrator(session, stand_in_agents(), settings, now=clock)


TASK_FOR = {
    "send_reply": "reply", "negotiate_price": "reply", "book_viewing": "viewing",
    "voice_commitment": "call", "crm_update": "crm", "crm_delete": "crm", "crm_merge": "crm",
    "send_followup": "crm", "publish_post": "post", "send_payment_reminder": "collections",
    "issue_refund": "collections", "offer_viewing_slots": "viewing", "send_viewing_reminder": "viewing",
    "voice_handover": "call",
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
    # Matches ledger entry INV-2026-114 (the sandbox adapter checks this).
    "send_payment_reminder": {"party": "Tenant P-004", "amount_pkr": 150_000, "due_date": "2026-12-05",
                              "message": "Rent is due on 5 December."},
    # Against INV-2026-120, a PKR 500,000 token payment by the buyer of P-003.
    "issue_refund": {"party": "Buyer P-003", "amount_pkr": 45_000, "reason": "Token returned",
                     "reference": "INV-2026-120"},
    # Weeks 7-9. P-008 is shown by S-04; V-0001 is a seeded booking on 1 December.
    "offer_viewing_slots": {"lead_id": "L-0001", "property_id": "P-008", "channel": "whatsapp",
                            "slots": ["2026-12-02T12:00:00+05:00", "2026-12-02T13:00:00+05:00"]},
    "send_viewing_reminder": {"appointment_id": "V-0001", "channel": "whatsapp"},
    "voice_handover": {"lead_id": "L-0001", "staff_id": "S-04", "summary": "Caller asked for a person."},
}

AGENT_FOR = {
    "reply": "responder", "viewing": "appointment", "call": "voice", "crm": "crm_followup",
    "post": "content", "collections": "collections",
}


def run_action(orch: Orchestrator, action_type: str, params: dict | None = None, *, trusted: bool = True,
               **payload):
    """Have the scripted agent for `action_type` propose one action."""
    params = PARAMS[action_type] if params is None else params
    return orch.handle(TASK_FOR.get(action_type, "reply"),
                       {"actions": [{"action_type": action_type, "params": params}], **payload},
                       trusted=trusted)


# --- core agents helpers (weeks 7-9) ---------------------------------------------

@pytest.fixture
def agents(session, settings, clock) -> Orchestrator:
    """Orchestrator with all the real agents and the test clock (Tue 1 Dec, 10:00 Karachi)."""
    return Orchestrator(session, default_agents(), settings, now=clock)


def approve(session, settings, clock, approval_id: str, staff_id: str):
    """A staff member approves a held action, as if they clicked Approve on
    the queue page. Returns the task's result after the action ran."""
    from app.approval.service import decide
    from app.models import Approval

    appr = session.get(Approval, approval_id)
    return decide(session, settings, appr.id, staff_id, True, appr.action_hash, now=clock)[1]


class ScriptedModel:
    """A pretend model that ignores its instructions: it returns `text` for
    writing requests and `data` for JSON requests, and otherwise behaves like
    the offline stub. Plays a model that was tricked or just got it wrong."""

    name = "scripted-model"

    def __init__(self, text: str | None = None, data: dict | None = None):
        from app.llm.client import StubProvider

        self.text, self.data, self.stub = text, data, StubProvider()

    def generate(self, request):
        r = self.stub.generate(request)
        if request.json_output and self.data is not None:
            r.data = self.data
        if not request.json_output and self.text is not None:
            r.text = self.text
        return r


def with_model(session, settings, clock, model) -> Orchestrator:
    """Orchestrator with the real agents and a scripted model."""
    return Orchestrator(session, default_agents(), settings, model, now=clock)
